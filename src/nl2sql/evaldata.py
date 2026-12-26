"""Shared accessors for the Spider files and the frozen eval set."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

from .config import EVAL_SET_PATH, RAW_DIR


def load_tables_index() -> dict[str, dict]:
    data = json.loads((RAW_DIR / "tables.json").read_text())
    return {t["db_id"]: t for t in data}


def db_path(db_id: str) -> Path:
    return RAW_DIR / "database" / db_id / f"{db_id}.sqlite"


def connect_ro(db_id: str) -> sqlite3.Connection:
    """Open a Spider DB strictly read-only.

    text_factory decodes with errors='replace': some Spider DBs (wta_1) store
    invalid UTF-8 in name columns, which otherwise raises on fetch.
    """
    con = sqlite3.connect(f"file:{db_path(db_id)}?mode=ro", uri=True)
    con.text_factory = lambda b: b.decode("utf-8", errors="replace")
    return con


def load_eval_set(path: Path = EVAL_SET_PATH) -> dict:
    return json.loads(Path(path).read_text())


def answerable_items(eval_set: dict) -> list[dict]:
    return [q for q in eval_set["items"] if not q.get("unanswerable")]


def unanswerable_items(eval_set: dict) -> list[dict]:
    return [q for q in eval_set["items"] if q.get("unanswerable")]
