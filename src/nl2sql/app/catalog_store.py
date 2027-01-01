"""Catalog cache for arbitrary user databases (Release 1.1: WAL-aware fingerprint).

Identity is a content fingerprint of the *logical database state*: SHA-256 over
the main database file bytes and, when present, the SQLite `-wal` file bytes,
plus the main file size. SQLite in WAL mode keeps committed transactions in the
`-wal` file until a checkpoint, so hashing only the main file — or sampling its
head/tail — can miss committed changes; hashing both files sees them. The whole
file is hashed every time (no size-based sampling shortcut): an in-place change
anywhere in a large database changes the fingerprint.

Cost is linear in file size and is measured in the Release 1.1 report (about
1 GB/s on the audit machine). `-shm` is an ephemeral index rebuilt from the WAL
and is not part of the identity.

Consistency: the catalog is built from a read-only connection inside one read
transaction (one snapshot), and the fingerprint is taken before and after the
build; if the database changed in between (a concurrent writer committed) the
build is retried, so a catalog is only cached under the fingerprint of the state
it was actually built from. A commit landing after the final fingerprint read is
picked up on the next connect — closing that window would need a write lock,
which a read-only product must not take.
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
import threading
from datetime import datetime, timezone
from pathlib import Path

from ..catalog import build_catalog_conn
from ..evaldata import connect_ro_file

FP_TAG = b"nl2sql-fp-v2"
MAX_CACHED = 100
MAX_BUILD_ATTEMPTS = 3
HASH_CHUNK = 1024 * 1024


class CatalogUnstableError(Exception):
    """The database changed on every build attempt; no stable snapshot was obtained.

    Raised instead of returning a catalog whose snapshot could not be verified
    against a stable fingerprint. Callers must not activate or cache anything.
    """


def _hash_file(path: Path, h) -> None:
    with open(path, "rb") as f:
        while True:
            chunk = f.read(HASH_CHUNK)
            if not chunk:
                break
            h.update(chunk)


def fingerprint(path: str | Path) -> str:
    """WAL-aware content fingerprint of a SQLite database (read-only, no writes).

    sha256(main file bytes | wal file bytes or a marker | main size), shortened
    to 24 hex chars + '-' + main size. Any byte change in the main file or in
    the WAL changes the result; WAL creation/deletion changes it too.
    """
    p = Path(path)
    size = p.stat().st_size
    h = hashlib.sha256()
    h.update(FP_TAG + b"|main|")
    _hash_file(p, h)
    h.update(b"|wal|")
    wal = p.with_name(p.name + "-wal")
    if wal.exists():
        try:
            _hash_file(wal, h)
        except OSError:
            # The WAL vanished between exists() and open() (checkpoint/close):
            # mark distinctly so this result can never equal "no WAL".
            h.update(b"<unreadable>")
    else:
        h.update(b"<none>")
    return f"{h.hexdigest()[:24]}-{size}"


class CatalogStore:
    def __init__(self, root: str | Path):
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()

    def _file(self, fp: str) -> Path:
        return self.root / f"catalog-{fp}.json"

    def get(self, fp: str) -> dict | None:
        p = self._file(fp)
        if not p.exists():
            return None
        try:
            data = json.loads(p.read_text())
        except (OSError, json.JSONDecodeError):
            return None
        if data.get("fingerprint") != fp or "catalog" not in data:
            return None
        return data

    def put(self, fp: str, db_id: str, catalog: dict) -> Path:
        p = self._file(fp)
        tmp = p.with_suffix(".tmp")
        tmp.write_text(json.dumps({
            "fingerprint": fp, "db_id": db_id,
            "created_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "catalog": catalog,
        }, ensure_ascii=False))
        tmp.replace(p)
        self._prune()
        return p

    def _prune(self) -> None:
        with self._lock:
            files = sorted(self.root.glob("catalog-*.json"), key=lambda f: f.stat().st_mtime)
            for old in files[:-MAX_CACHED]:
                try:
                    old.unlink()
                except OSError:
                    pass

    def _build_snapshot(self, db_path: Path, db_id: str) -> dict:
        """Build a catalog from one read snapshot of the database (never writes)."""
        con = connect_ro_file(db_path)
        try:
            con.isolation_level = None
            con.execute("BEGIN")          # one read transaction = one consistent snapshot
            return build_catalog_conn(con, db_id)
        finally:
            try:
                con.execute("ROLLBACK")
            except sqlite3.Error:
                pass
            con.close()

    def get_or_build(self, db_path: str | Path, db_id: str,
                     max_attempts: int = MAX_BUILD_ATTEMPTS) -> tuple[dict, str, bool]:
        """Return (catalog, fingerprint, from_cache); rebuilds when the state changed.

        A catalog is cached/returned as freshly built ONLY when the database
        fingerprint is identical before and after the build (one read snapshot).
        If the database keeps changing for every attempt, CatalogUnstableError is
        raised: an unverified catalog is never returned, cached or activated.
        """
        db_path = Path(db_path)
        attempts = max(1, int(max_attempts))
        fp = fingerprint(db_path)
        cached = self.get(fp)
        if cached is not None:
            return cached["catalog"], fp, True

        for _ in range(attempts):
            catalog = self._build_snapshot(db_path, db_id)
            fp_after = fingerprint(db_path)
            if fp_after == fp:
                self.put(fp, db_id, catalog)
                return catalog, fp, False
            # A writer committed while the catalog was being built. Never cache a
            # catalog under the old fingerprint; retry against the new state.
            fp = fp_after
            cached = self.get(fp)
            if cached is not None:
                return cached["catalog"], fp, True
        raise CatalogUnstableError(
            "the database kept changing while its catalog was being built")
