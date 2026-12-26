"""Small text helpers: pull a SQL statement out of free-form model output."""

from __future__ import annotations

import re

_FENCE = re.compile(r"```(?:sql|sqlite)?\s*(.*?)```", re.DOTALL | re.IGNORECASE)
_START = re.compile(r"\b(WITH|SELECT)\b", re.IGNORECASE)


def extract_sql(text: str) -> str | None:
    """Return the first SQL statement found in `text` (fence-aware), or None."""
    if not text:
        return None
    m = _FENCE.search(text)
    cand = m.group(1) if m else text
    m2 = _START.search(cand)
    if not m2:
        return None
    sql = cand[m2.start():].strip()
    # cut at the closing fence if it leaked through
    sql = sql.split("```")[0].strip()
    return sql.rstrip(";").strip() or None


def is_cannot_answer(text: str) -> bool:
    return "CANNOT_ANSWER" in (text or "").upper()
