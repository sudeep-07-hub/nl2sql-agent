"""Single active SQLite connection: path policy, validation, catalog, status.

Security posture:
- only paths inside `settings.db_roots` are accepted (default: the user's home);
- the file must exist, be a regular file and start with the SQLite header;
- connections are opened read-only (URI mode=ro) via `connect_ro_file`;
- the source file is never copied, modified or opened for writing;
- error messages never include the absolute path or raw exception text.
"""

from __future__ import annotations

import hashlib
import re
import sqlite3
import threading
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

from ..catalog import catalog_summary
from ..evaldata import connect_ro_file
from .catalog_store import CatalogStore, CatalogUnstableError
from .policy import (
    AccessPolicy, PolicyError, apply_policy, load_policy, unrestricted_policy,
    validate_policy,
)

SQLITE_MAGIC = b"SQLite format 3\x00"


class DbError(Exception):
    code = "database_error"
    status = 400

    def __init__(self, message: str, code: str | None = None, status: int | None = None):
        super().__init__(message)
        self.message = message
        if code:
            self.code = code
        if status:
            self.status = status


class PathNotAllowed(DbError):
    code, status = "path_not_allowed", 403


class DbNotFound(DbError):
    code, status = "database_not_found", 404


class NotSqlite(DbError):
    code, status = "not_sqlite", 422


class NoDatabase(DbError):
    code, status = "no_database", 409


class PolicyInvalid(DbError):
    code, status = "policy_invalid", 422


class CatalogUnstable(DbError):
    code, status = "catalog_unstable", 503


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def db_id_for(path: Path) -> str:
    stem = re.sub(r"[^A-Za-z0-9]+", "_", path.stem).strip("_")[:24] or "db"
    return f"{stem}_{hashlib.sha1(str(path).encode()).hexdigest()[:6]}"


@dataclass
class ConnectedDb:
    path: Path
    name: str
    db_id: str
    fingerprint: str
    catalog: dict
    catalog_cached: bool
    connected_utc: str
    summary: dict = field(default_factory=dict)
    policy: AccessPolicy = field(default_factory=unrestricted_policy)
    access: dict = field(default_factory=dict)

    def public(self) -> dict:
        return {
            "name": self.name,
            "path": str(self.path),
            "db_id": self.db_id,
            "fingerprint": self.fingerprint,
            "read_only": True,
            "connected_utc": self.connected_utc,
            "summary": self.summary,
            "access": self.access or self.policy.summary(),
        }


class ConnectionManager:
    def __init__(self, settings, catalog_store: CatalogStore | None = None):
        self.settings = settings
        self.catalog_store = catalog_store or CatalogStore(settings.app_data_dir / "catalogs")
        self._current: ConnectedDb | None = None
        self._lock = threading.Lock()

    # -- validation ------------------------------------------------------
    def _resolve(self, raw: str) -> Path:
        raw = (raw or "").strip()
        if not raw:
            raise PathNotAllowed("Enter the path of a SQLite database file.")
        try:
            p = Path(raw).expanduser().resolve()
        except (OSError, RuntimeError):
            raise PathNotAllowed("That path could not be resolved.")
        if not any(p == root or root in p.parents for root in self.settings.db_roots):
            raise PathNotAllowed(
                "That path is outside the folders this app may read. "
                "Allowed folders are configured with NL2SQL_DB_ROOTS.")
        if not p.exists():
            raise DbNotFound("No file exists at that path.")
        if not p.is_file():
            raise DbNotFound("That path is not a regular file.")
        try:
            with open(p, "rb") as f:
                head = f.read(16)
        except OSError:
            raise DbNotFound("The file could not be opened for reading.")
        if head != SQLITE_MAGIC:
            raise NotSqlite("That file is not a SQLite database.")
        return p

    # -- lifecycle -------------------------------------------------------
    def connect(self, raw_path: str) -> ConnectedDb:
        p = self._resolve(raw_path)
        try:
            con = connect_ro_file(p)
            try:
                con.execute("SELECT count(*) FROM sqlite_master").fetchone()
            finally:
                con.close()
        except sqlite3.Error:
            raise NotSqlite("The file could not be opened as a readable SQLite database.")
        db_id = db_id_for(p)
        try:
            raw_catalog, fp, cached = self.catalog_store.get_or_build(p, db_id)
        except CatalogUnstableError:
            # The catalog could not be verified against a stable snapshot: refuse
            # the connect and leave any previously active connection untouched.
            raise CatalogUnstable(
                "The database kept changing while its schema was being inspected. "
                "Nothing was activated or cached; wait for writes to finish and "
                "connect again.")
        # Access policy is loaded and validated BEFORE the database becomes
        # current. A configured policy that cannot be trusted fails closed
        # (connect refused); a missing policy in "restricted" default mode is
        # deny-all. The visible catalog is the policy-filtered view.
        try:
            policy = load_policy(self.settings.policy_dir, db_id, self.settings.access_mode)
            validate_policy(policy, raw_catalog)
        except PolicyError:
            raise PolicyInvalid(
                "The access policy for this database is invalid or could not be loaded "
                "(fail closed). Fix or remove the policy file and connect again.")
        visible = apply_policy(raw_catalog, policy) if policy.restricted else raw_catalog
        cur = ConnectedDb(
            path=p, name=p.name, db_id=db_id, fingerprint=fp, catalog=visible,
            catalog_cached=cached, connected_utc=_utc_now(),
            summary=catalog_summary(visible), policy=policy, access=policy.summary())
        with self._lock:
            self._current = cur
        return cur

    def disconnect(self) -> None:
        with self._lock:
            self._current = None

    @property
    def current(self) -> ConnectedDb | None:
        return self._current

    def require(self) -> ConnectedDb:
        if self._current is None:
            raise NoDatabase("Connect a SQLite database first.")
        return self._current

    # -- read models -----------------------------------------------------
    def status(self) -> dict:
        cur = self._current
        if cur is None:
            return {"connected": False, "database": None}
        return {"connected": True, "database": cur.public(),
                "catalog": {"cached": cur.catalog_cached}}

    def tables(self) -> list[dict]:
        cur = self.require()
        return [{"name": t["name"], "type": t.get("type", "table"),
                 "row_count": t.get("row_count"),
                 "column_count": len(t["columns"])}
                for t in cur.catalog["tables"]]

    def schema(self) -> dict:
        """Schema for the UI: no sample rows, no value dictionaries, no stats."""
        cur = self.require()
        tables = []
        for t in cur.catalog["tables"]:
            tables.append({
                "name": t["name"], "type": t.get("type", "table"),
                "row_count": t.get("row_count"),
                "columns": [{
                    "name": c["name"], "type": c.get("type", ""),
                    "pk": bool(c.get("pk")), "notnull": bool(c.get("notnull")),
                    "kind": c.get("kind", "text"), "fk": c.get("fk"),
                } for c in t["columns"]],
            })
        return {"database": cur.public(), "tables": tables,
                "join_graph": cur.catalog.get("join_graph", [])}
