"""Guarded SQL executor for SQLite (research benchmarks + product).

Defence layers:
  1. validate_sql: first token SELECT/WITH, single statement, forbidden keyword scan
  2. read-only connection (URI mode=ro) — the DB file is never opened for writing
  3. PRAGMA query_only=ON + SQLite authorizer allowing read actions only
  4. row cap (fetchmany max_rows+1) and wall-clock timeout (progress handler)
"""

from __future__ import annotations

import re
import sqlite3
import time
from dataclasses import dataclass, field
from pathlib import Path

from .evaldata import connect_ro_file, db_path

MAX_ROWS = 5000
TIMEOUT_S = 5.0

_FORBIDDEN = re.compile(
    r"\b(insert|update|delete|drop|alter|create|replace|attach|detach|pragma|"
    r"vacuum|reindex|analyze|begin|commit|rollback|savepoint|release)\b", re.I)

# SQLite authorizer action codes that a read-only query legitimately triggers.
_READ_ACTIONS = frozenset({
    sqlite3.SQLITE_SELECT,
    sqlite3.SQLITE_READ,
    sqlite3.SQLITE_FUNCTION,
    sqlite3.SQLITE_RECURSIVE,
})


def _scrub(sql: str) -> str:
    """Blank out literals, quoted identifiers and comments for keyword checks."""
    s = re.sub(r"'(?:[^']|'')*'", "''", sql)
    s = re.sub(r'"(?:[^"]|"")*"', '""', s)
    s = re.sub(r"--[^\n]*", " ", s)
    s = re.sub(r"/\*.*?\*/", " ", s, flags=re.S)
    return s


def validate_sql(sql: str) -> tuple[bool, str | None]:
    s = (sql or "").strip()
    if not s:
        return False, "empty query"
    scrubbed = _scrub(s)
    m = re.match(r"\s*\(*\s*(select|with)\b", scrubbed, re.I)
    if not m:
        head = scrubbed.strip().split(None, 1)[0] if scrubbed.strip() else "?"
        return False, f"not a read query (starts with {head!r})"
    body = scrubbed.strip()
    while body.endswith(";"):
        body = body[:-1].rstrip()
    if ";" in body:
        return False, "multiple statements"
    bad = _FORBIDDEN.search(scrubbed)
    if bad:
        return False, f"forbidden keyword {bad.group(1).upper()!r}"
    return True, None


def read_only_authorizer(action, arg1, arg2, dbname, source):
    """Authorizer installed on every guarded connection: reads only.

    Even if validate_sql were bypassed (e.g. a write smuggled inside a CTE),
    SQLite itself refuses any operation that is not SELECT/READ/FUNCTION/RECURSIVE.
    """
    return sqlite3.SQLITE_OK if action in _READ_ACTIONS else sqlite3.SQLITE_DENY


@dataclass
class ExecResult:
    ok: bool
    rows: list[tuple] = field(default_factory=list)
    columns: list[str] = field(default_factory=list)
    n_rows: int = 0
    truncated: bool = False
    error: str | None = None
    elapsed_ms: float = 0.0


class GuardedExecutor:
    def __init__(self, max_rows: int = MAX_ROWS, timeout_s: float = TIMEOUT_S):
        self.max_rows = max_rows
        self.timeout_s = timeout_s

    def run(self, db_id: str, sql: str) -> ExecResult:
        """Research entrypoint: db_id resolves to a Spider database file."""
        return self.run_path(db_path(db_id), sql)

    def run_path(self, db_file: str | Path, sql: str) -> ExecResult:
        """Product entrypoint: any SQLite file path, opened read-only."""
        ok, err = validate_sql(sql)
        if not ok:
            return ExecResult(ok=False, error=f"guardrail: {err}")
        t0 = time.perf_counter()
        try:
            con = connect_ro_file(db_file)
        except sqlite3.Error as e:
            return ExecResult(ok=False, error=f"{type(e).__name__}: {e}",
                              elapsed_ms=round((time.perf_counter() - t0) * 1000, 2))
        try:
            return self._execute(con, sql, t0)
        finally:
            con.close()

    def _execute(self, con: sqlite3.Connection, sql: str, t0: float) -> ExecResult:
        deadline = time.monotonic() + self.timeout_s
        con.set_progress_handler(
            lambda: 1 if time.monotonic() > deadline else 0, 1000)
        try:
            con.execute("PRAGMA query_only = ON")
        except sqlite3.Error:
            pass  # belt and braces; the connection is already opened mode=ro
        con.set_authorizer(read_only_authorizer)
        try:
            cur = con.execute(sql)
            cols = [d[0] for d in cur.description] if cur.description else []
            rows = cur.fetchmany(self.max_rows + 1)
            truncated = len(rows) > self.max_rows
            rows = rows[: self.max_rows]
            elapsed = (time.perf_counter() - t0) * 1000
            return ExecResult(ok=True, rows=rows, columns=cols, n_rows=len(rows),
                              truncated=truncated, elapsed_ms=round(elapsed, 2))
        except Exception as e:  # noqa: BLE001 - every SQLite failure is a repair signal
            elapsed = (time.perf_counter() - t0) * 1000
            return ExecResult(ok=False, error=f"{type(e).__name__}: {e}",
                              elapsed_ms=round(elapsed, 2))


def preview_rows(rows: list[tuple], n: int = 3, max_chars: int = 80) -> list[list]:
    out = []
    for row in rows[:n]:
        r = []
        for v in row:
            if isinstance(v, bytes):
                v = v.decode("utf-8", errors="replace")
            if isinstance(v, str) and len(v) > max_chars:
                v = v[: max_chars - 1] + "..."
            r.append(v)
        out.append(r)
    return out
