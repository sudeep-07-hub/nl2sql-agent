"""Small text helpers: pull a SQL statement out of free-form model output."""

from __future__ import annotations

import json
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


def extract_json_object(text: str) -> dict | None:
    """First balanced {...} object in `text` that parses as JSON, else None."""
    if not text:
        return None
    cands = []
    m = re.search(r"```(?:json)?\s*(.*?)```", text, re.S | re.I)
    if m:
        cands.append(m.group(1))
    cands.append(text)
    for cand in cands:
        start = cand.find("{")
        while start != -1:
            depth, in_str, esc = 0, False, False
            for j in range(start, len(cand)):
                ch = cand[j]
                if in_str:
                    if esc:
                        esc = False
                    elif ch == "\\":
                        esc = True
                    elif ch == '"':
                        in_str = False
                elif ch == '"':
                    in_str = True
                elif ch == "{":
                    depth += 1
                elif ch == "}":
                    depth -= 1
                    if depth == 0:
                        try:
                            obj = json.loads(cand[start:j + 1])
                            if isinstance(obj, dict):
                                return obj
                        except json.JSONDecodeError:
                            pass
                        break
            start = cand.find("{", start + 1)
    return None
