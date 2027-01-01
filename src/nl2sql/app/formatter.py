"""Deterministic result summaries.

The summary is built only from what the executor actually returned (row count,
column names, a single scalar value) or from the engine's terminal answer type.
It never calls the model and never adds facts the data does not contain.
"""

from __future__ import annotations

from typing import Any


def _fmt_value(v: Any) -> str:
    if v is None:
        return "NULL"
    if isinstance(v, bool):
        return "TRUE" if v else "FALSE"
    if isinstance(v, float):
        return f"{v:g}"
    return str(v)


def format_answer(answer: str | None, trace: dict, rows: list[list] | None,
                  columns: list[str] | None, truncated: bool) -> dict:
    """Return {'kind': 'table'|'scalar'|'message', 'summary': str}."""
    rows = rows or []
    cols = columns or trace.get("columns") or []

    if answer == "sql":
        rc = trace.get("row_count")
        if rc is None:
            rc = len(rows)
        if rc == 0:
            summary = "Query executed successfully and returned no rows."
            kind = "table"
        elif rc == 1 and len(cols) == 1 and rows:
            summary = f"{cols[0]}: {_fmt_value(rows[0][0])}"
            kind = "scalar"
        else:
            summary = f"{rc} row{'s' if rc != 1 else ''} returned"
            if cols:
                shown = ", ".join(str(c) for c in cols[:8])
                summary += f" — {shown}{'…' if len(cols) > 8 else ''}"
            kind = "table"
        if truncated:
            summary += f". The result was truncated at {rc} rows; more rows exist."
        return {"kind": kind, "summary": summary}

    if answer == "cannot_answer":
        text = ("This question cannot be answered from the connected database schema; "
                "the agent declined to write a query rather than guess.")
        reason = (trace.get("refusal_reason") or "").strip()
        if reason:
            text += f" Reason: {reason[:300]}"
        return {"kind": "message", "summary": text}

    if answer == "no_sql":
        return {"kind": "message", "summary": (
            "The local model did not return a SQL statement for this question "
            "(its reasoning budget ran out or its output could not be parsed). "
            "Try a shorter question, or raise NL2SQL_NUM_PREDICT (e.g. 4096) at the cost of latency.")}

    if answer == "sql_failed":
        return {"kind": "message", "summary": (
            "The generated SQL could not be executed, even after the repair attempts. "
            "See the SQL attempts below for the SQLite error.")}

    if answer == "security_rejection":
        return {"kind": "message", "summary": (
            "The local model proposed a statement that this application blocks "
            "(a write, schema change, or data outside the access policy). It was "
            "rejected before execution and was not sent back to the model for repair.")}

    if answer == "no_schema_objects":
        return {"kind": "message", "summary": (
            "This database has no accessible tables or views for this question "
            "(the database is empty, or the access policy allows none).")}

    return {"kind": "message",
            "summary": f"The query did not complete (status: {answer or 'unknown'})."}
