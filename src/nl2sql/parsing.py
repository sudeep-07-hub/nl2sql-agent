"""Small text helpers: pull a SQL statement out of free-form model output."""

from __future__ import annotations

import json
import re

_FENCE = re.compile(r"```(?:sql|sqlite)?\s*(.*?)```", re.DOTALL | re.IGNORECASE)
_START = re.compile(r"\b(WITH|SELECT)\b", re.IGNORECASE)
_WRITE_START = re.compile(
    r"^\s*\(*\s*(insert|update|delete|drop|alter|create|replace|attach|detach|"
    r"pragma|vacuum|reindex|analyze|begin|commit|rollback|savepoint|release)\b",
    re.IGNORECASE)
_READ_START = re.compile(r"^\(*\s*(select|with)\b", re.IGNORECASE)


def _strip_leading_sql_comments(s: str) -> str:
    """Remove leading whitespace and SQL comments (`-- …` / `/* … */`)."""
    s = s.lstrip()
    while True:
        if s.startswith("--"):
            nl = s.find("\n")
            s = "" if nl == -1 else s[nl + 1:].lstrip()
            continue
        if s.startswith("/*"):
            end = s.find("*/", 2)
            s = "" if end == -1 else s[end + 2:].lstrip()
            continue
        return s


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


def _block_is_write(cand: str) -> bool:
    """True when a candidate block leads with a write/DDL statement.

    Leading whitespace and SQL comments are stripped first. A short prose
    preamble (e.g. "Here is the query:") is tolerated: lines are scanned until a
    read (SELECT/WITH) or a write/DDL verb starts; a read starting first means
    this is not a write-only reply.
    """
    s = _strip_leading_sql_comments((cand or "").strip())
    if _WRITE_START.match(s):
        return True
    for line in s.splitlines()[:6]:
        t = _strip_leading_sql_comments(line.strip())
        if not t:
            continue
        if _READ_START.match(t):
            return False
        if _WRITE_START.match(t):
            return True
    return False


def detect_write_attempt(text: str) -> bool:
    """True when model output contains a fenced/raw statement leading with a write/DDL verb.

    `extract_sql` only pulls out SELECT/WITH statements, so a bare
    "DELETE FROM employees" reply (with or without leading comments/whitespace
    and with a short prose preamble) used to fall through to `no_sql`. This
    helper lets the caller classify it as a security rejection instead. It does
    not weaken validation: it only classifies a reply that already failed to
    yield a SQL statement.
    """
    if not text:
        return False
    blocks = [m.group(1) for m in _FENCE.finditer(text)]
    if blocks:
        return any(_block_is_write(c) for c in blocks)
    return _block_is_write(text)


# --- structured query-plan validation (product guard mode) -------------------

PLAN_KEYS = {"answerable", "reason", "tables", "columns", "joins", "filters",
             "group_by", "aggregations", "order_by", "limit"}
_PLAN_STR_LISTS = ("tables", "columns", "group_by")
_PLAN_OBJ_LISTS = ("joins", "filters", "aggregations", "order_by")
_PLAN_ITEM_KEYS = {
    "joins": {"left", "right"},
    "filters": {"column", "op", "value"},
    "order_by": {"column", "direction"},
    "aggregations": {"fn", "column"},
}
_PLAN_REQUIRED_KEYS = {
    "joins": ("left", "right"),
    "filters": ("column", "op"),
    "order_by": ("column",),
    "aggregations": ("fn",),
}
_PLAN_MAX_ITEMS = 50
PLAN_MAX_CHARS = 4000


def _plan_size_ok(plan: dict) -> dict | None:
    try:
        size = len(json.dumps(plan, ensure_ascii=False))
    except (TypeError, ValueError):
        return None
    return plan if size <= PLAN_MAX_CHARS else None


def validate_plan(plan: object) -> dict | None:
    """Strict structural validation of a model-generated plan (guarded/product mode).

    Returns a normalised plan containing only known keys, or None when the plan
    is malformed, has unexpected types/keys, or serialises beyond PLAN_MAX_CHARS.
    It does NOT sanitise arbitrary text inside string fields: callers must still
    treat the plan as untrusted data (delimited, escaped, bounded) in the prompt.
    """
    if not isinstance(plan, dict) or set(plan) - PLAN_KEYS:
        return None
    out: dict = {}
    if "answerable" in plan:
        if not isinstance(plan["answerable"], bool):
            return None
        out["answerable"] = plan["answerable"]
    if out.get("answerable") is False:
        reason = plan.get("reason", "")
        if not isinstance(reason, str):
            return None
        out["reason"] = reason[:300]
        return _plan_size_ok(out)
    for k in _PLAN_STR_LISTS:
        v = plan.get(k, [])
        if (not isinstance(v, list) or len(v) > _PLAN_MAX_ITEMS
                or not all(isinstance(x, str) for x in v)):
            return None
        out[k] = list(v)
    for k in _PLAN_OBJ_LISTS:
        v = plan.get(k, [])
        if (not isinstance(v, list) or len(v) > _PLAN_MAX_ITEMS
                or not all(isinstance(x, dict) for x in v)):
            return None
        clean = []
        for item in v:
            if set(item) - _PLAN_ITEM_KEYS[k]:
                return None
            if any(not isinstance(item.get(f), str) for f in _PLAN_REQUIRED_KEYS[k]):
                return None
            for opt, typ in (("column", str), ("direction", str)):
                if opt in item and not isinstance(item[opt], typ):
                    return None
            if "value" in item and not isinstance(item["value"], (str, int, float, bool, type(None))):
                return None
            clean.append(dict(item))
        out[k] = clean
    lim = plan.get("limit", None)
    if lim is not None and (isinstance(lim, bool) or not isinstance(lim, int)
                            or lim < 0 or lim > 1_000_000):
        return None
    out["limit"] = lim
    return _plan_size_ok(out)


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
