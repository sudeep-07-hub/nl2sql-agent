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


def make_authorizer(access_policy=None):
    """Return (authorizer, denials). With an access policy, also enforce column reads.

    SQLite calls the authorizer with SQLITE_READ(table, column) for every column
    a prepared statement reads, including through views, aliases and subqueries
    (the view's underlying tables/columns are reported too). `column == ""` is a
    table-level read (e.g. COUNT(*)); it is allowed whenever the table itself is.
    Any denial is recorded in `denials` so the executor can report a typed
    security rejection without parsing human-readable messages.
    """
    if access_policy is None:
        return read_only_authorizer, None
    denials: list[str] = []

    def auth(action, arg1, arg2, dbname, source):  # noqa: ARG001
        if action not in _READ_ACTIONS:
            denials.append("operation")
            return sqlite3.SQLITE_DENY
        if action == sqlite3.SQLITE_READ and not access_policy.allows_read(arg1, arg2):
            denials.append("access")
            return sqlite3.SQLITE_DENY
        return sqlite3.SQLITE_OK

    return auth, denials


@dataclass
class ExecResult:
    ok: bool
    rows: list[tuple] = field(default_factory=list)
    columns: list[str] = field(default_factory=list)
    n_rows: int = 0
    truncated: bool = False
    error: str | None = None
    elapsed_ms: float = 0.0
    rejected: bool = False          # True when a security guard refused the statement
    reject_reason: str | None = None  # "validator" | "access_policy" | "disallowed_operation"


class GuardedExecutor:
    def __init__(self, max_rows: int = MAX_ROWS, timeout_s: float = TIMEOUT_S,
                 access_policy=None):
        self.max_rows = max_rows
        self.timeout_s = timeout_s
        self.access_policy = access_policy

    def run(self, db_id: str, sql: str) -> ExecResult:
        """Research entrypoint: db_id resolves to a Spider database file."""
        return self.run_path(db_path(db_id), sql)

    def run_path(self, db_file: str | Path, sql: str,
                 access_policy=None) -> ExecResult:
        """Product entrypoint: any SQLite file path, opened read-only.

        `access_policy` (optional) restricts which tables/columns may be read;
        the instance-level policy is used when this argument is None.
        """
        policy = access_policy if access_policy is not None else self.access_policy
        ok, err = validate_sql(sql)
        if not ok:
            return ExecResult(ok=False, error=f"guardrail: {err}",
                              rejected=True, reject_reason="validator")
        t0 = time.perf_counter()
        try:
            con = connect_ro_file(db_file)
        except sqlite3.Error as e:
            return ExecResult(ok=False, error=f"{type(e).__name__}: {e}",
                              elapsed_ms=round((time.perf_counter() - t0) * 1000, 2))
        try:
            return self._execute(con, sql, t0, access_policy=policy)
        finally:
            con.close()

    def _execute(self, con: sqlite3.Connection, sql: str, t0: float,
                 access_policy=None) -> ExecResult:
        deadline = time.monotonic() + self.timeout_s
        con.set_progress_handler(
            lambda: 1 if time.monotonic() > deadline else 0, 1000)
        try:
            con.execute("PRAGMA query_only = ON")
        except sqlite3.Error:
            pass  # belt and braces; the connection is already opened mode=ro
        authz, denials = make_authorizer(access_policy)
        con.set_authorizer(authz)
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
            if denials:
                # Never echo the denied object/column names: SQLite's enhanced
                # message ("access to a.secret is prohibited") would leak them.
                if "access" in denials:
                    return ExecResult(
                        ok=False, elapsed_ms=round(elapsed, 2), rejected=True,
                        reject_reason="access_policy",
                        error="permission denied: the query references data outside "
                              "the current access policy")
                return ExecResult(
                    ok=False, elapsed_ms=round(elapsed, 2), rejected=True,
                    reject_reason="disallowed_operation",
                    error="permission denied: the statement uses an operation that "
                          "is not allowed by the read-only guard")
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
