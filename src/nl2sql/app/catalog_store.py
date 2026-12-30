"""Catalog cache for arbitrary user databases.

Identity is a content fingerprint (not a timestamp): sha256 of the whole file
when it is <= 64 MB, otherwise sha256 of the first and last 4 MB plus the file
size. Editing the database changes the fingerprint, so a stale catalog can
never be served for a modified file. Catalogs live under
`<app_data>/catalogs/catalog-<fingerprint>.json` and are built with the same
`catalog.build_catalog_conn` the research pipeline uses (no second implementation).
"""

from __future__ import annotations

import hashlib
import json
import threading
from datetime import datetime, timezone
from pathlib import Path

from ..catalog import build_catalog_conn
from ..evaldata import connect_ro_file

FULL_HASH_LIMIT = 64 * 1024 * 1024
CHUNK = 4 * 1024 * 1024
MAX_CACHED = 100


def fingerprint(path: str | Path) -> str:
    p = Path(path)
    size = p.stat().st_size
    h = hashlib.sha256()
    with open(p, "rb") as f:
        if size <= FULL_HASH_LIMIT:
            h.update(f.read())
        else:
            h.update(f.read(CHUNK))
            f.seek(max(0, size - CHUNK))
            h.update(f.read(CHUNK))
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

    def get_or_build(self, db_path: str | Path, db_id: str) -> tuple[dict, str, bool]:
        """Return (catalog, fingerprint, from_cache). Rebuilds when the file changed."""
        fp = fingerprint(db_path)
        cached = self.get(fp)
        if cached is not None:
            return cached["catalog"], fp, True
        con = connect_ro_file(db_path)
        try:
            catalog = build_catalog_conn(con, db_id)
        finally:
            con.close()
        self.put(fp, db_id, catalog)
        return catalog, fp, False
