"""Stage 4: execution-accuracy evaluator.

Scores result sets, never SQL strings:
- rows compared as multisets (order ignored) unless the gold SQL has ORDER BY
- values canonicalised within a row, so column order does not matter
- numeric values (and numeric-looking strings) compared with a 1e-3 tolerance
- strings compared case-insensitively after strip; NULL equals NULL only
- one primary failure label per wrong item + every matched cause
- refusal (CANNOT_ANSWER) is scored correct only on the unanswerable items
"""

from __future__ import annotations

import math
import re
from collections import Counter

from .catalog import find_value_mentions, load_catalog
from .executor import GuardedExecutor
from .linker import extract_tables

TOL = 1e-3
_ORDER_BY = re.compile(r"\border\s+by\b", re.I)
_NUM = re.compile(r"[+-]?(\d+(\.\d*)?|\.\d+)([eE][+-]?\d+)?")
_HAS_AGG = re.compile(r"\b(group\s+by|count\s*\(|sum\s*\(|avg\s*\(|min\s*\(|max\s*\(|having)\b", re.I)


def has_order_by(sql: str) -> bool:
    return bool(_ORDER_BY.search(sql or ""))


def _norm_val(v) -> tuple[str, object]:
    if v is None:
        return ("null", None)
    if isinstance(v, bool):
        return ("num", float(v))
    if isinstance(v, (int, float)):
        f = float(v)
        return ("num", f if (math.isnan(f) or math.isinf(f)) else round(f, 6))
    if isinstance(v, bytes):
        v = v.decode("utf-8", errors="replace")
    s = str(v).strip()
    if _NUM.fullmatch(s):
        f = float(s)
        return ("num", f if (math.isnan(f) or math.isinf(f)) else round(f, 6))
    return ("str", s.lower())


def _vkey(nv: tuple[str, object]):
    t, v = nv
    if t == "num":
        return (0, -math.inf if (isinstance(v, float) and math.isnan(v)) else v)
    if t == "str":
        return (1, v)
    return (2, 0.0)


def _val_eq(a: tuple, b: tuple) -> bool:
    ta, va = a
    tb, vb = b
    if ta == "null" or tb == "null":
        return ta == tb
    if ta == "num" and tb == "num":
        if isinstance(va, float) and math.isnan(va):
            return False
        if isinstance(vb, float) and math.isnan(vb):
            return False
        return math.isclose(va, vb, rel_tol=1e-4, abs_tol=TOL)
    return ta == tb and va == vb


def _row_eq(r1: tuple, r2: tuple) -> bool:
    return len(r1) == len(r2) and all(_val_eq(a, b) for a, b in zip(r1, r2))


def _canon_rows(rows) -> list[tuple]:
    out = []
    for row in rows:
        vals = [_norm_val(v) for v in row]
        vals.sort(key=_vkey)  # column order irrelevant
        out.append(tuple(vals))
    return out


def _row_key(row: tuple):
    return tuple(_vkey(nv) for nv in row)


def results_match(rows_a, rows_b, ordered: bool) -> bool:
    na, nb = _canon_rows(rows_a), _canon_rows(rows_b)
    if len(na) != len(nb):
        return False
    if na and nb and len(na[0]) != len(nb[0]):
        return False
    if ordered:
        return all(_row_eq(x, y) for x, y in zip(na, nb))
    sa = sorted(na, key=_row_key)
    sb = sorted(nb, key=_row_key)
    return all(_row_eq(x, y) for x, y in zip(sa, sb))


def _mean(xs) -> float:
    xs = list(xs)
    return round(sum(xs) / len(xs), 4) if xs else 0.0


def _pct(x: float) -> str:
    return f"{100 * x:5.1f}%"


class Evaluator:
    def __init__(self, eval_set: dict):
        self.eval_set = eval_set
        self.items = {x["id"]: x for x in eval_set["items"]}
        self.executor = GuardedExecutor(max_rows=20000, timeout_s=15.0)
        self._cats: dict[str, dict] = {}
        self._gold: dict[str, object] = {}
        self._gold_causes: dict[str, list[str]] = {}

    def catalog(self, db_id: str) -> dict:
        if db_id not in self._cats:
            self._cats[db_id] = load_catalog(db_id)
        return self._cats[db_id]

    def gold_result(self, item: dict):
        if item["id"] not in self._gold:
            self._gold[item["id"]] = self.executor.run(item["db_id"], item["gold_sql"])
        return self._gold[item["id"]]

    # ------------------------------------------------------------------
    def _causes(self, trace: dict, item: dict, pred_sql: str) -> list[str]:
        cat = self.catalog(item["db_id"])
        known = {t["name"].lower(): t["name"] for t in cat["tables"]}
        gold_tables = extract_tables(item["gold_sql"], known)
        linked = set(trace.get("linked_tables") or [])
        low = (pred_sql or "").lower()
        causes: list[str] = []

        if gold_tables - linked:
            causes.append("schema_link_miss")

        mentions = [m for m in find_value_mentions(item["question"], cat)
                    if m["table"] in gold_tables]
        if mentions and not any(str(m["value"]).lower() in low for m in mentions):
            causes.append("value_link_miss")

        pred_tables = extract_tables(pred_sql, known) if pred_sql else set()
        if len(gold_tables) >= 2 and (gold_tables - pred_tables):
            causes.append("join_error")

        feats = item.get("features") or {}
        if (feats.get("has_agg") or feats.get("has_group") or feats.get("has_having")) \
                and not _HAS_AGG.search(low):
            causes.append("aggregation_error")
        return causes

    def judge(self, trace: dict, item: dict) -> dict:
        out = {
            "id": item["id"], "db_id": item["db_id"], "complexity": item.get("complexity"),
            "unanswerable": bool(item.get("unanswerable")),
            "answer": trace.get("answer"), "correct": False, "label": None, "causes": [],
        }
        if item.get("unanswerable"):
            if trace.get("answer") == "cannot_answer":
                out["correct"], out["label"] = True, "refused_unanswerable"
            else:
                out["label"] = ("fabricated_answer" if trace.get("answer") == "sql"
                                else (trace.get("answer") or "error"))
            return out

        gold = self.gold_result(item)
        if not gold.ok:
            out["label"] = "gold_exec_error"
            out["gold_error"] = gold.error
            return out

        ans = trace.get("answer")
        if ans == "sql" and trace.get("exec_ok"):
            pred_sql = trace.get("final_sql") or ""
            pred = self.executor.run(item["db_id"], pred_sql)
            ordered = has_order_by(item["gold_sql"])
            if pred.ok and results_match(pred.rows, gold.rows, ordered):
                out["correct"], out["label"] = True, "correct"
                return out
            out["pred_row_count"] = pred.n_rows if pred.ok else None
            out["gold_row_count"] = gold.n_rows
            out["pred_error"] = pred.error
            causes = self._causes(trace, item, pred_sql)
            out["causes"] = causes
            out["label"] = causes[0] if causes else "wrong_result"
            return out

        out["label"] = {
            "cannot_answer": "false_refusal",
            "sql_failed": "sql_error_unrepaired",
            "no_sql": "no_sql",
            "plan_unparseable": "plan_unparseable",
            "error": "error",
        }.get(ans, ans or "error")
        # No SQL to compare: the only cause we can read off the trace is whether
        # the gold table was even linked (partial SQL causes would be noise).
        cat = self.catalog(item["db_id"])
        known = {t["name"].lower(): t["name"] for t in cat["tables"]}
        gold_tables = extract_tables(item["gold_sql"], known)
        if gold_tables - set(trace.get("linked_tables") or []):
            out["causes"] = ["schema_link_miss"]
        return out

    # ------------------------------------------------------------------
    def evaluate(self, traces: dict[str, dict], policy: str) -> dict:
        judged = []
        missing = []
        for item in self.eval_set["items"]:
            tr = traces.get(item["id"])
            if tr is None:
                missing.append(item["id"])
                continue
            if tr.get("error"):
                judged.append({"id": item["id"], "db_id": item["db_id"],
                               "complexity": item.get("complexity"),
                               "unanswerable": bool(item.get("unanswerable")),
                               "answer": "error", "correct": False, "label": "error",
                               "causes": [], "trace_error": tr.get("error")})
                continue
            judged.append(self.judge(tr, item))

        ans = [j for j in judged if not j["unanswerable"]]
        unans = [j for j in judged if j["unanswerable"]]
        by_cx: dict[str, dict] = {}
        for cx in ("easy", "medium", "hard"):
            rows = [j for j in ans if j["complexity"] == cx]
            if rows:
                by_cx[cx] = {"n": len(rows),
                             "correct": sum(j["correct"] for j in rows),
                             "acc": _mean(j["correct"] for j in rows)}
        labels = Counter(j["label"] for j in ans)
        unans_labels = Counter(j["label"] for j in unans)
        cause_counts = Counter(c for j in ans if not j["correct"] for c in j["causes"])

        tlist = [traces[j["id"]] for j in judged if j["id"] in traces and not traces[j["id"]].get("error")]
        repaired = [t for t in tlist if len(t.get("attempts") or []) > 1]
        repaired_ok = [t for t in repaired if t.get("answer") == "sql" and t.get("exec_ok")]
        llm_calls = [c for t in tlist for c in (t.get("llm") or [])]

        summary = {
            "policy": policy,
            "n_items_expected": len(self.eval_set["items"]),
            "n_missing": len(missing), "missing_ids": missing,
            "answerable": {
                "n": len(ans), "correct": sum(j["correct"] for j in ans),
                "ex": _mean(j["correct"] for j in ans),
            },
            "unanswerable": {
                "n": len(unans), "refused_correct": sum(j["correct"] for j in unans),
                "refusal_rate": _mean(j["correct"] for j in unans),
            },
            "overall": _mean(j["correct"] for j in judged),
            "by_complexity": by_cx,
            "answerable_labels": dict(labels.most_common()),
            "unanswerable_labels": dict(unans_labels.most_common()),
            "failure_causes": dict(cause_counts.most_common()),
            "answer_types": dict(Counter(j["answer"] for j in judged).most_common()),
            "repairs": {"items_with_repair": len(repaired),
                        "repaired_to_success": len(repaired_ok)},
            "latency": {
                "wall_s_mean": _mean(t.get("wall_s", 0) for t in tlist),
                "llm_ms_mean": _mean(sum(c["latency_ms"] for c in (t.get("llm") or [])) for t in tlist),
                "llm_calls_total": len(llm_calls),
                "completion_tokens_total": sum(c["completion_tokens"] for c in llm_calls),
                "cached_calls": sum(1 for c in llm_calls if c.get("cached")),
            },
        }
        return {"summary": summary, "judged": judged}
