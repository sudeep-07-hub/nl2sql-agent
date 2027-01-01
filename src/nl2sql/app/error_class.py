"""SQLite error classification (Release 1) for UI labels and diagnostics.

Maps the executor's error strings to a small, stable vocabulary. Used for the
`error_type` field on every SQL attempt in the query payload. Guardrail
rejections are classified as `permission` and are never repairable into
something executable — the agent's repair loop only feeds back errors that
SQLite itself reported.
"""

from __future__ import annotations

CATEGORIES = (
    "none", "sql_syntax", "missing_table", "missing_column", "type_or_value",
    "timeout", "permission", "unsupported", "internal",
)


def classify_sql_error(message: str | None) -> str:
    if not message:
        return "none"
    m = message.lower()
    if ("guardrail" in m or "not authorized" in m or "authorized" in m
            or "permission denied" in m or "readonly" in m or "read-only" in m):
        return "permission"
    if "interrupt" in m or "timeout" in m or "timed out" in m:
        return "timeout"
    if "no such table" in m:
        return "missing_table"
    if "no such column" in m:
        return "missing_column"
    if "syntax error" in m or "incomplete input" in m or "unrecognized token" in m:
        return "sql_syntax"
    if ("datatype mismatch" in m or "invalid" in m or "misuse" in m
            or "cannot store" in m or "type" in m and "mismatch" in m):
        return "type_or_value"
    if "not supported" in m or "unable to use" in m or "unsupported" in m:
        return "unsupported"
    return "internal"
