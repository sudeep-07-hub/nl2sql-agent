"""Stage 1: schema catalog per SQLite DB + value dictionary + prompt renderer.

Per table: columns (type, notnull, PK, FK), row count, per-column stats
(distinct, nulls, min/max or date format, low-cardinality value dictionary),
3 sample rows, FK edges.

The catalog is what the prompt builder consumes (render_schema) and what the
schema linker (stage 2) scores.
"""

from __future__ import annotations

import json
import re
import sqlite3
from pathlib import Path
from typing import Any

from .config import CATALOG_DIR
from .evaldata import connect_ro

MAX_CARDINALITY_VALUES = 40   # keep the full value dictionary at or below this
MAX_VALUES_RENDERED = 20      # show at most this many values per column in prompts
MAX_CELL_CHARS = 60
SAMPLE_ROWS = 3

_DATE_PATTERNS = [
    ("iso_datetime", re.compile(r"^\d{4}-\d{2}-\d{2}[ T]\d{2}:\d{2}")),
    ("iso_date", re.compile(r"^\d{4}-\d{2}-\d{2}$")),
    ("us_date", re.compile(r"^\d{1,2}/\d{1,2}/\d{4}$")),
    ("ym", re.compile(r"^\d{4}-\d{2}$")),
]

_STOP = {
    "the", "a", "an", "of", "in", "on", "at", "to", "for", "and", "or", "is", "are",
    "was", "were", "be", "by", "with", "that", "this", "from", "as", "how", "many",
    "much", "what", "which", "who", "whom", "whose", "when", "where", "why", "do",
    "does", "did", "have", "has", "had", "there", "their", "them", "they", "it",
    "its", "we", "us", "our", "you", "your", "i", "me", "my", "all", "each", "every",
    "not", "no", "yes", "if", "than", "then", "so", "but", "also", "list", "show",
    "give", "find", "get", "tell", "please", "number", "total", "count",
}


def q(name: str) -> str:
    """Quote an SQLite identifier."""
    return '"' + name.replace('"', '""') + '"'


def cell(v: Any, max_len: int = MAX_CELL_CHARS) -> Any:
    if isinstance(v, bytes):
        v = v.decode("utf-8", errors="replace")
    if isinstance(v, str):
        v = v.replace("\n", " ").strip()
        # neutralise other control characters (malformed values must stay inert)
        v = re.sub(r"[\x00-\x08\x0b-\x1f\x7f]", " ", v)
        return v if len(v) <= max_len else v[: max_len - 1] + "..."
    if isinstance(v, float):
        return round(v, 6)
    return v


def _date_format(values: list[Any]) -> str | None:
    vals = [str(x) for x in values if x is not None][:20]
    if not vals:
        return None
    for name, rx in _DATE_PATTERNS:
        if all(rx.match(v) for v in vals):
            return name
    return None


def _schema_objects(con: sqlite3.Connection) -> list[tuple[str, str]]:
    """(name, type) of application tables and views; internal sqlite_* objects excluded.

    Base tables keep the historical `ORDER BY name` order (byte-identical Spider
    catalogs); views follow, also ordered by name. Object kinds are 'table' | 'view'.
    """
    rows = con.execute(
        "SELECT name, type FROM sqlite_master WHERE type IN ('table', 'view') "
        "AND name NOT LIKE 'sqlite_%' "
        "ORDER BY CASE type WHEN 'table' THEN 0 ELSE 1 END, name").fetchall()
    return [(r[0], r[1]) for r in rows]


def _table_names(con: sqlite3.Connection) -> list[str]:
    """Base table names only (legacy helper; views are discovered via _schema_objects)."""
    rows = con.execute(
        "SELECT name FROM sqlite_master WHERE type='table' "
        "AND name NOT LIKE 'sqlite_%' ORDER BY name").fetchall()
    return [r[0] for r in rows]


def _view_columns(con: sqlite3.Connection, view: str) -> list[dict]:
    """Columns of a view from SQLite metadata only (never queries the view's rows).

    PRAGMA table_info on a view resolves the view definition; if the view is broken
    (missing/inaccessible underlying object) SQLite raises and the caller skips it.
    """
    info = con.execute(f"PRAGMA table_info({q(view)})").fetchall()
    cols = []
    for _cid, name, ctype, notnull, _dflt, _pk in info:
        cols.append({
            "name": name, "type": (ctype or "").strip(),
            "notnull": bool(notnull), "pk": False,
            "distinct": None, "nulls": None, "kind": "text",
            "values": [], "min": None, "max": None, "date_format": None,
        })
    return cols


def _column_stats(con: sqlite3.Connection, table: str, col: str,
                  ctype: str) -> dict:
    out: dict[str, Any] = {
        "distinct": None, "nulls": None, "kind": "text",
        "values": [], "min": None, "max": None, "date_format": None,
    }
    try:
        n_rows = con.execute(f"SELECT COUNT(*) FROM {q(table)}").fetchone()[0]
        distinct, non_null = con.execute(
            f"SELECT COUNT(DISTINCT {q(col)}), COUNT({q(col)}) FROM {q(table)}"
        ).fetchone()
    except sqlite3.Error:
        return out
    out["nulls"] = int(n_rows - (non_null or 0))
    out["distinct"] = int(distinct or 0)
    if n_rows == 0 or not non_null:
        return out

    t = (ctype or "").upper()
    out["kind"] = "numeric" if any(
        k in t for k in ("INT", "REAL", "FLOA", "DOUB", "NUM", "DEC")) else "text"

    if out["distinct"] <= MAX_CARDINALITY_VALUES:
        try:
            vrows = con.execute(
                f"SELECT {q(col)}, COUNT(*) AS n FROM {q(table)} "
                f"WHERE {q(col)} IS NOT NULL GROUP BY {q(col)} "
                f"ORDER BY n DESC, 1 LIMIT ?", (MAX_CARDINALITY_VALUES,)).fetchall()
            out["values"] = [cell(v) for v, _ in vrows]
        except sqlite3.Error:
            pass

    if out["kind"] == "numeric":
        try:
            mn, mx = con.execute(
                f"SELECT MIN({q(col)}), MAX({q(col)}) FROM {q(table)}").fetchone()
            out["min"], out["max"] = cell(mn), cell(mx)
        except sqlite3.Error:
            pass
    else:
        try:
            mn, mx = con.execute(
                f"SELECT MIN({q(col)}), MAX({q(col)}) FROM {q(table)} "
                f"WHERE {q(col)} IS NOT NULL").fetchone()
        except sqlite3.Error:
            mn = mx = None
        fmt = _date_format([mn, mx]) if mn is not None else None
        if fmt:
            out["kind"] = "date"
            out["date_format"] = fmt
            out["min"], out["max"] = cell(mn), cell(mx)
    return out


def _fk_list(con: sqlite3.Connection, table: str,
             pk_by_table: dict[str, list[str]]) -> list[dict]:
    fks = []
    for r in con.execute(f"PRAGMA foreign_key_list({q(table)})").fetchall():
        # (id, seq, table, from, to, on_update, on_delete, match)
        ref_table, frm, to = r[2], r[3], r[4]
        if to is None:  # FK declared without a target column -> target PK
            pks = pk_by_table.get(ref_table, [])
            to = pks[0] if len(pks) == 1 else None
        fks.append({"id": r[0], "column": frm, "ref_table": ref_table,
                    "ref_column": to})
    return fks


def build_catalog(db_id: str) -> dict:
    con = connect_ro(db_id)
    try:
        return build_catalog_conn(con, db_id)
    finally:
        con.close()


def build_catalog_conn(con, db_id: str) -> dict:
    """Build the catalog from an already-open connection (any SQLite file).

    Does not close `con` and never writes to it. `db_id` is only a label stored
    in the result and cached by callers. Discovers base tables and views; a view
    contributes its name and columns only (no row count, statistics, value
    dictionary, sample rows or invented relationships).
    """
    objects = _schema_objects(con)
    tables = [name for name, kind in objects if kind == "table"]
    views = [name for name, kind in objects if kind == "view"]
    warnings: list[str] = []
    pk_by_table: dict[str, list[str]] = {}
    info_by_table: dict[str, list] = {}
    for t in tables:
        info = con.execute(f"PRAGMA table_info({q(t)})").fetchall()
        info_by_table[t] = info
        pk_by_table[t] = [r[1] for r in sorted(info, key=lambda r: r[5]) if r[5] > 0]

    out_tables, join_graph = [], []
    for t in tables:
        info = info_by_table[t]
        fks = _fk_list(con, t, pk_by_table)
        fk_by_col = {f["column"]: f for f in fks}
        n_rows = con.execute(f"SELECT COUNT(*) FROM {q(t)}").fetchone()[0]
        cols = []
        for _cid, name, ctype, notnull, _dflt, pk_ord in info:
            st = _column_stats(con, t, name, ctype)
            col = {"name": name, "type": (ctype or "").strip(),
                   "notnull": bool(notnull), "pk": pk_ord > 0, **st}
            if name in fk_by_col:
                f = fk_by_col[name]
                col["fk"] = {"table": f["ref_table"], "column": f["ref_column"]}
            cols.append(col)
        try:
            srows = con.execute(
                f"SELECT * FROM {q(t)} LIMIT {SAMPLE_ROWS}").fetchall()
            samples = [[cell(v) for v in row] for row in srows]
        except sqlite3.Error:
            samples = []
        out_tables.append({
            "name": t, "row_count": int(n_rows), "columns": cols,
            "fks": fks, "sample_rows": samples,
        })
        for f in fks:
            join_graph.append({
                "left": f"{t}.{f['column']}",
                "right": f"{f['ref_table']}.{f['ref_column']}",
                "inferred": f["ref_column"] is None,
            })

    for v in views:
        try:
            cols = _view_columns(con, v)
        except sqlite3.Error:
            # A view whose underlying objects are missing/inaccessible cannot be
            # described from metadata; skip it instead of failing the whole catalog.
            warnings.append(f"skipped view {v!r}: could not resolve its columns")
            continue
        out_tables.append({
            "name": v, "type": "view", "row_count": None, "columns": cols,
            "fks": [], "sample_rows": [],
        })

    cat: dict = {"db_id": db_id, "tables": out_tables, "join_graph": join_graph}
    if warnings:
        cat["warnings"] = warnings
    return cat


def catalog_path(db_id: str) -> Path:
    return CATALOG_DIR / f"{db_id}.json"


def save_catalog(cat: dict) -> Path:
    CATALOG_DIR.mkdir(parents=True, exist_ok=True)
    p = catalog_path(cat["db_id"])
    p.write_text(json.dumps(cat, ensure_ascii=False, indent=1))
    return p


def load_catalog(db_id: str) -> dict:
    return json.loads(catalog_path(db_id).read_text())


def build_or_load(db_id: str, force: bool = False) -> dict:
    p = catalog_path(db_id)
    if p.exists() and not force:
        return json.loads(p.read_text())
    cat = build_catalog(db_id)
    save_catalog(cat)
    return cat


def catalog_summary(cat: dict) -> dict:
    tabs = cat["tables"]
    cols = [c for t in tabs for c in t["columns"]]
    # Total rows: sum of KNOWN table row counts. If any base table's count is
    # unknown -> total is unknown (None), never the sum treating unknown as 0.
    # A catalog with only views has no known counts -> None; an empty catalog is
    # genuinely 0. Unrestricted catalogs (all base tables have counts) sum
    # exactly as before; views were never included in the total.
    base_tabs = [t for t in tabs if t.get("type", "table") != "view"]
    known_counts = [int(t["row_count"]) for t in base_tabs if t.get("row_count") is not None]
    if any(t.get("row_count") is None for t in base_tabs):
        rows_total: int | None = None
    elif known_counts:
        rows_total = sum(known_counts)
    else:
        rows_total = 0 if not tabs else None
    return {
        "tables": sum(1 for t in tabs if t.get("type", "table") != "view"),
        "views": sum(1 for t in tabs if t.get("type") == "view"),
        "columns": len(cols),
        "rows": rows_total,
        "columns_with_values": sum(
            1 for c in cols if c.get("values") and c.get("kind") == "text"),
        "date_columns": sum(1 for c in cols if c.get("kind") == "date"),
        "join_edges": len(cat["join_graph"]),
        "value_entries": sum(len(c.get("values") or []) for c in cols),
        "schema_chars": len(render_schema(cat)),
    }


# --- prompt rendering --------------------------------------------------------

def render_schema(cat: dict, tables: list[str] | None = None,
                  include_values: bool = True, include_samples: bool = False,
                  max_values: int = MAX_VALUES_RENDERED) -> str:
    by = {t["name"]: t for t in cat["tables"]}
    names = list(tables) if tables is not None else [t["name"] for t in cat["tables"]]
    lines: list[str] = []
    for n in names:
        t = by.get(n)
        if t is None:
            continue
        is_view = t.get("type") == "view"
        if is_view:
            lines.append(f"VIEW {n} (read-only view; rows unknown)")
        elif t.get("row_count") is None:
            # Unknown cardinality (restricted catalogs): never print rows=None/0.
            lines.append(f"TABLE {n} (rows unknown)")
        else:
            lines.append(f"TABLE {n} (rows={t['row_count']})")
        for c in t["columns"]:
            bits = [f"  {c['name']} {c['type'] or 'TEXT'}"]
            if c.get("pk"):
                bits.append("PK")
            if c.get("fk"):
                ref_col = c["fk"]["column"] or "?"
                bits.append(f"FK->{c['fk']['table']}.{ref_col}")
            if c.get("notnull") and not c.get("pk"):
                bits.append("NOT NULL")
            vals = c.get("values") or []
            if include_values:
                if c.get("kind") == "date" and c.get("min") is not None:
                    bits.append(f"[range {c['min']} .. {c['max']}; {c['date_format']}]")
                elif c.get("kind") == "numeric":
                    # numbers: range only. Enumerating ids or years is prompt noise.
                    if c.get("min") is not None:
                        bits.append(f"[range {c['min']} .. {c['max']}]")
                elif vals and not c.get("pk"):
                    shown = ", ".join(repr(str(v)) for v in vals[:max_values])
                    more = "" if len(vals) <= max_values else f", +{len(vals) - max_values} more"
                    bits.append(f"[values: {shown}{more}]")
                elif c.get("distinct"):
                    bits.append(f"[{c['distinct']} distinct]")
            lines.append(" ".join(bits))
        if include_samples and not is_view and t.get("sample_rows"):
            header = ", ".join(c["name"] for c in t["columns"])
            lines.append(f"  sample ({header}):")
            for row in t["sample_rows"]:
                lines.append("    " + " | ".join(str(v) for v in row))
        lines.append("")

    selected = set(names)
    edges = [e for e in cat["join_graph"]
             if e["left"].split(".")[0] in selected or e["right"].split(".")[0] in selected]
    if edges:
        lines.append("RELATIONSHIPS (FK):")
        for e in edges:
            lines.append(f"  {e['left']} -> {e['right']}")
    return "\n".join(lines).rstrip()


# --- value dictionary & mentions --------------------------------------------

def normalise(s: Any) -> str:
    s = str(s).lower().strip()
    s = s.replace("_", " ")
    return re.sub(r"[^a-z0-9]+", " ", s).strip()


def build_value_index(cat: dict) -> dict[str, list[dict]]:
    """normalised value -> [{value, table, column, kind}] (deduped)."""
    idx: dict[str, list[dict]] = {}
    for t in cat["tables"]:
        for c in t["columns"]:
            if c.get("kind") == "date":
                continue
            for v in c.get("values") or []:
                k = normalise(v)
                if not k or k in ("none", "null", "nan"):
                    continue
                entry = {"value": v, "table": t["name"], "column": c["name"],
                         "kind": c.get("kind")}
                bucket = idx.setdefault(k, [])
                if entry not in bucket:
                    bucket.append(entry)
    return idx


def _import_difflib():
    import difflib
    return difflib


def find_value_mentions(question: str, cat: dict, threshold: float = 0.88,
                        max_ngram: int = 3) -> list[dict]:
    """Find spans of the question that match values in the catalog's dictionary.

    Exact matches on 1..max_ngram-word spans, plus fuzzy matches for spans of
    >=4 characters. Returns candidates for the schema linker / prompt.
    """
    difflib = _import_difflib()
    idx = build_value_index(cat)
    if not idx:
        return []
    keys = list(idx)
    tokens = re.findall(r"[A-Za-z0-9]+(?:[-'][A-Za-z0-9]+)*", question.lower())
    found: list[dict] = []
    for n in range(1, max_ngram + 1):
        for i in range(0, len(tokens) - n + 1):
            span = tokens[i:i + n]
            if all(tok in _STOP for tok in span):
                continue
            key = " ".join(span)
            if not key or (len(key) < 3 and key.isdigit()):
                continue
            if key in idx:
                for e in idx[key]:
                    found.append({"span": " ".join(span), "how": "exact",
                                  "score": 1.0, **e})
            elif len(key) >= 4:
                m = difflib.get_close_matches(key, keys, n=1, cutoff=threshold)
                if m:
                    score = round(difflib.SequenceMatcher(None, key, m[0]).ratio(), 3)
                    for e in idx[m[0]]:
                        found.append({"span": " ".join(span), "how": "fuzzy",
                                      "score": score, **e})
    # prefer longer exact spans, then score
    found.sort(key=lambda x: (-len(x["span"].split()), -x["score"], x["table"], x["column"]))
    exact_spans = {f["span"] for f in found if f["how"] == "exact"}
    seen: set[tuple] = set()
    out: list[dict] = []
    for f in found:
        k = (f["span"], f["table"], f["column"], f["value"])
        if k in seen:
            continue
        # drop a fuzzy span that merely wraps an exact match ("the english channel")
        if f["how"] == "fuzzy" and any(e in f["span"] for e in exact_spans):
            continue
        seen.add(k)
        out.append(f)
    return out
