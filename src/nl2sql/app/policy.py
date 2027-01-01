"""Per-database table/column access policy (Release 1.1, R11-009).

A policy is an optional JSON file ` <policy_dir>/<db_id>.json ` where db_id is the
stable identity the application already uses for the database path
(`db_manager.db_id_for`). Policy modes:

- **unrestricted (default)** — no policy file and `NL2SQL_ACCESS_MODE=unrestricted`:
  the legacy Release 1 behaviour (read-only local access to every object). This is
  compatibility, not authorization.
- **restricted** — a valid policy file exists, or `NL2SQL_ACCESS_MODE=restricted`
  with no file (deny-all). The policy is default-deny: only the listed tables /
  views and their listed columns are visible in the schema/prompts and readable
  by the executor. Anything else is denied.

Policy file format (top-level keys: version, allowed_tables, optional note/database):

    {
      "version": 1,
      "allowed_tables": {
        "departments": "*",                        // all columns
        "employees": ["id", "name", "role"]        // only these columns
      }
    }

Failure handling is fail-closed: a policy file that is unreadable, not JSON, has an
unknown shape, or references a table/column missing from the database raises
`PolicyError` and the connect is refused (the app never silently falls back to
unrestricted mode when a policy file exists).
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

POLICY_VERSION = 1
_TOP_KEYS = {"version", "allowed_tables", "note", "database"}


class PolicyError(Exception):
    """The configured access policy cannot be trusted; callers must fail closed."""


@dataclass(frozen=True)
class AccessPolicy:
    mode: str = "unrestricted"          # "unrestricted" | "restricted"
    source: str = "default"             # "default" | "file" | "config"
    tables: dict[str, frozenset[str] | None] = field(default_factory=dict)
    _by_fold: dict[str, tuple[str, frozenset[str] | None]] = field(
        default_factory=dict, repr=False, compare=False)

    def __post_init__(self) -> None:
        folded: dict[str, tuple[str, frozenset[str] | None]] = {}
        for name, cols in self.tables.items():
            folded[name.casefold()] = (
                name, None if cols is None else frozenset(c.casefold() for c in cols))
        object.__setattr__(self, "_by_fold", folded)

    # -- behaviour ---------------------------------------------------------
    @property
    def restricted(self) -> bool:
        return self.mode == "restricted"

    def allows_read(self, table: str | None, column: str | None) -> bool:
        """True when the policy permits reading `table.column` (SQLite authorizer view)."""
        if not self.restricted:
            return True
        if not table:
            return False
        rec = self._by_fold.get(str(table).casefold())
        if rec is None:
            return False
        _name, cols = rec
        if cols is None:
            return True
        if column is None or column == "":
            # table-level read (COUNT(*), rowid access): allowed for an allowed table
            return True
        return str(column).casefold() in cols

    def summary(self) -> dict:
        if not self.restricted:
            return {"mode": "unrestricted", "source": self.source}
        partial = any(cols is not None for cols in self.tables.values())
        return {"mode": "restricted", "source": self.source,
                "tables_allowed": len(self.tables), "column_restricted": partial}

    @property
    def key(self) -> str:
        """Stable signature used to key derived caches (e.g. link indexes)."""
        payload = {
            "mode": self.mode,
            "tables": {name: (None if cols is None else sorted(cols))
                       for name, cols in self.tables.items()},
        }
        return hashlib.sha256(
            json.dumps(payload, sort_keys=True).encode()).hexdigest()[:16]


def unrestricted_policy() -> AccessPolicy:
    return AccessPolicy(mode="unrestricted", source="default", tables={})


def policy_path(policy_dir: str | Path, db_id: str) -> Path:
    return Path(policy_dir) / f"{db_id}.json"


def _read_policy_text(path: Path) -> str:
    """Read the policy file, distinguishing "absent" from every other failure.

    `Path.exists()` is deliberately NOT used to decide absence: it reports
    False for permission/IO failures too (and Python 3.14 suppresses more
    OSError cases), which would let an inaccessible policy look like a missing
    one and silently fall back to unrestricted access. Only a genuine
    FileNotFoundError on a non-existing entry is reported as absent; everything
    else raises PolicyError (fail closed).
    """
    try:
        with open(path, "r", encoding="utf-8") as f:
            return f.read()
    except FileNotFoundError:
        raise
    except IsADirectoryError as e:
        raise PolicyError("policy path is a directory, not a regular file") from e
    except PermissionError as e:
        raise PolicyError("policy file cannot be read (permission denied)") from e
    except (OSError, ValueError, UnicodeError) as e:
        raise PolicyError("policy file could not be read") from e


def _parse_allowed_tables(doc: Any) -> dict[str, frozenset[str] | None]:
    if not isinstance(doc, dict):
        raise PolicyError("policy document must be a JSON object")
    extra = set(doc) - _TOP_KEYS
    if extra:
        raise PolicyError("policy contains unknown keys")
    if "version" in doc:
        v = doc["version"]
        if isinstance(v, bool) or not isinstance(v, int) or v != POLICY_VERSION:
            raise PolicyError("unsupported policy version")
    tables = doc.get("allowed_tables")
    if not isinstance(tables, dict):
        raise PolicyError("allowed_tables must be an object")
    out: dict[str, frozenset[str] | None] = {}
    for name, spec in tables.items():
        if not isinstance(name, str) or not name.strip():
            raise PolicyError("table names must be non-empty strings")
        if spec == "*":
            out[name] = None
            continue
        if not isinstance(spec, list) or not spec:
            raise PolicyError("each table needs \"*\" or a non-empty column list")
        if not all(isinstance(c, str) and c.strip() for c in spec):
            raise PolicyError("column names must be non-empty strings")
        if "*" in spec:
            if len(spec) != 1:
                raise PolicyError("\"*\" cannot be combined with column names")
            out[name] = None
            continue
        out[name] = frozenset(spec)
    return out


def load_policy(policy_dir: str | Path, db_id: str,
                access_mode: str = "unrestricted") -> AccessPolicy:
    """Load the policy for `db_id`.

    ONLY a genuinely absent policy file follows the configured missing-policy
    behaviour (unrestricted compatibility, or deny-all in "restricted" default
    mode). An unreadable file, a permission/IO error, a directory, a dangling
    symlink, an unresolvable path or malformed/invalid content all raise
    PolicyError -> the caller fails closed (connect refused).
    """
    import os
    path = policy_path(policy_dir, db_id)
    try:
        raw = _read_policy_text(path)
    except FileNotFoundError:
        # A dangling symlink or broken entry is not "absent": fail closed.
        if os.path.lexists(path):
            raise PolicyError("policy path exists but cannot be resolved")
        if access_mode == "restricted":
            # Global restricted mode with no per-database policy: deny everything.
            return AccessPolicy(mode="restricted", source="config", tables={})
        return unrestricted_policy()
    try:
        doc = json.loads(raw)
    except json.JSONDecodeError as e:
        raise PolicyError("policy file is not valid JSON") from e
    tables = _parse_allowed_tables(doc)
    return AccessPolicy(mode="restricted", source="file", tables=tables)


def validate_policy(policy: AccessPolicy, catalog: dict) -> None:
    """Reject a policy that references objects missing from the database (fail closed)."""
    if not policy.restricted:
        return
    known = {t["name"]: {c["name"] for c in t["columns"]} for t in catalog.get("tables", [])}
    for tname, cols in policy.tables.items():
        if tname not in known:
            raise PolicyError("policy references a table or view not present in the database")
        if cols is not None:
            for c in cols:
                if c not in known[tname]:
                    raise PolicyError("policy references a column not present in its table")


def apply_policy(catalog: dict, policy: AccessPolicy) -> dict:
    """Return the model/UI-visible catalog for `policy`.

    Unrestricted mode returns the catalog unchanged (Release 1 compatibility).
    Restricted mode keeps only allowed tables/views and columns with their
    structural metadata (name, type, key flags, FK links), sets every visible
    table's/view's `row_count` to None (unknown cardinality — never 0), drops
    sample rows, value dictionaries and all data-derived column statistics, and
    filters FK metadata / join edges so nothing derived from data leaks into
    schema, summary or prompt. The raw catalog on disk is not modified.
    """
    if not policy.restricted:
        return catalog
    allowed = policy.tables
    visible_cols: dict[str, set[str]] = {}
    out_tables: list[dict] = []
    for t in catalog.get("tables", []):
        spec = allowed.get(t["name"])
        if t["name"] not in allowed:
            continue
        all_names = [c["name"] for c in t["columns"]]
        visible_cols[t["name"]] = set(all_names) if spec is None else set(spec) & set(all_names)
        cols = [c for c in t["columns"]
                if spec is None or c["name"] in visible_cols[t["name"]]]
        out_tables.append({"orig": t, "cols": cols})

    def fk_ok(fk: dict) -> bool:
        rt = fk.get("ref_table")
        rc = fk.get("ref_column")
        if rt not in visible_cols:
            return False
        if rc is not None and rc not in visible_cols[rt]:
            return False
        return True

    result_tables: list[dict] = []
    for item in out_tables:
        t, cols = item["orig"], item["cols"]
        vis = visible_cols[t["name"]]
        fks = [dict(f) for f in (t.get("fks") or [])
               if f.get("column") in vis and fk_ok(f)]
        fk_cols = {f.get("column") for f in fks}
        new_cols = []
        for c in cols:
            cc = dict(c)
            if "fk" in cc and (cc["name"] not in fk_cols):
                cc.pop("fk", None)
            # Restricted mode must not expose value dictionaries OR any data-derived
            # statistics (counts, ranges, date formats, distinct counts): only the
            # structural metadata needed for SQL generation (name, type, key/notnull/
            # FK flags) is kept. The stored raw catalog is not modified.
            cc["values"] = []
            for stat in ("distinct", "nulls", "min", "max", "date_format"):
                cc[stat] = None
            new_cols.append(cc)
        new_t = dict(t)
        # Table-level cardinality is data-derived too: restricted mode must not
        # expose row counts (or substitute 0 for "unknown"). Views already carry
        # row_count None; base tables are cleared here. Raw catalog is unchanged.
        new_t["row_count"] = None
        new_t["columns"] = new_cols
        new_t["fks"] = fks
        new_t["sample_rows"] = []          # never expose raw rows in restricted mode
        result_tables.append(new_t)

    edges = []
    for e in catalog.get("join_graph", []):
        lt, _, lc = e.get("left", "").partition(".")
        rt, _, rc = e.get("right", "").partition(".")
        if lt in visible_cols and rt in visible_cols and lc in visible_cols[lt] \
                and (not rc or rc in visible_cols[rt]):
            edges.append(dict(e))

    out = {"db_id": catalog.get("db_id"), "tables": result_tables, "join_graph": edges}
    if catalog.get("warnings"):
        out["warnings"] = list(catalog["warnings"])
    return out
