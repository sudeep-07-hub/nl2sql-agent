"""Stage 3: the agent - link -> prompt -> generate -> guarded execute -> repair.

Two policies for the experiment:
  direct : question + linked schema -> SQL
  plan   : question + linked schema -> JSON plan -> SQL
Each run returns a trace dict (and the batch runner appends it as JSONL).
"""

from __future__ import annotations

import json
from datetime import datetime, timezone

from .catalog import load_catalog, render_schema
from .executor import GuardedExecutor, preview_rows
from .linker import build_index, rank_tables
from .llm import OllamaClient
from .parsing import extract_json_object, extract_sql, is_cannot_answer
from .prompts import (
    SYSTEM_DIRECT, SYSTEM_PLAN, SYSTEM_REPAIR, build_repair_user, build_user_plan,
    build_user_sql,
)

DEFAULT_K_TABLES = 3
DEFAULT_MAX_REPAIRS = 2


def _llm_rec(stage: str, r) -> dict:
    return {
        "stage": stage,
        "prompt_tokens": r.prompt_tokens,
        "completion_tokens": r.completion_tokens,
        "latency_ms": r.latency_ms,
        "cached": r.cached,
        "done_reason": r.meta.get("done_reason"),
        "reasoning_chars": len(r.meta.get("reasoning") or ""),
        "model": r.model,
    }


class Agent:
    def __init__(self, client: OllamaClient | None = None,
                 executor: GuardedExecutor | None = None,
                 k_tables: int = DEFAULT_K_TABLES, max_repairs: int = DEFAULT_MAX_REPAIRS):
        self.client = client or OllamaClient()
        self.executor = executor or GuardedExecutor()
        self.k_tables = k_tables
        self.max_repairs = max_repairs
        self._cats: dict[str, dict] = {}
        self._idxs: dict[str, object] = {}

    def catalog(self, db_id: str) -> dict:
        if db_id not in self._cats:
            self._cats[db_id] = load_catalog(db_id)
        return self._cats[db_id]

    def index(self, db_id: str):
        if db_id not in self._idxs:
            self._idxs[db_id] = build_index(self.catalog(db_id))
        return self._idxs[db_id]

    def link(self, question: str, db_id: str) -> tuple[list[str], dict]:
        rk = rank_tables(question, self.catalog(db_id), index=self.index(db_id),
                         use_values=True, use_names=True, fk_expansion=True)
        top = rk["ranking"][: self.k_tables]
        return [t for t, _ in top], {t: round(s, 3) for t, s in top}

    # ------------------------------------------------------------------
    def _chat(self, messages, stage: str, trace: dict, llm_ms: float) -> object:
        r = self.client.chat(messages)
        trace["llm"].append(_llm_rec(stage, r))
        trace["llm_ms_total"] = round(trace.get("llm_ms_total", 0) + r.latency_ms, 1)
        return r

    def _generate_and_execute(self, db_id: str, base_messages: list[dict],
                              trace: dict) -> None:
        """Send the SQL prompt, execute, repair on SQLite errors; fills trace in place."""
        r = self._chat(base_messages, "sql", trace, 0)
        if is_cannot_answer(r.text):
            trace["answer"] = "cannot_answer"
            return
        sql = extract_sql(r.text)
        if not sql:
            trace["answer"] = "no_sql"
            trace["no_sql_raw_tail"] = r.text[-300:]
            return

        attempts: list[dict] = []
        trace["attempts"] = attempts
        last_error: str | None = None

        for step in range(self.max_repairs + 1):
            res = self.executor.run(db_id, sql)
            attempts.append({
                "step": step,
                "sql": sql,
                "ok": res.ok,
                "error": res.error,
                "rows": res.n_rows if res.ok else None,
                "truncated": bool(res.truncated) if res.ok else None,
                "exec_ms": res.elapsed_ms,
            })
            if res.ok:
                trace["answer"] = "sql"
                trace["final_sql"] = sql
                trace["exec_ok"] = True
                trace["row_count"] = res.n_rows
                trace["row_count_truncated"] = res.truncated
                trace["columns"] = res.columns
                trace["rows_preview"] = preview_rows(res.rows)
                return
            # failed: repair if budget left and the error is new
            if step >= self.max_repairs:
                break
            if last_error is not None and res.error == last_error:
                trace["repair_stopped"] = "error repeated"
                break
            last_error = res.error
            repair_msgs = list(base_messages) + [
                {"role": "assistant", "content": r.text or ""},
                {"role": "user", "content": build_repair_user(res.error or "", sql)},
            ]
            r = self._chat(repair_msgs, f"repair_{step + 1}", trace, 0)
            if is_cannot_answer(r.text):
                trace["answer"] = "cannot_answer"
                return
            new_sql = extract_sql(r.text)
            if not new_sql:
                trace["answer"] = "no_sql"
                trace["no_sql_raw_tail"] = r.text[-300:]
                return
            sql = new_sql

        trace["answer"] = "sql_failed"
        trace["final_sql"] = sql
        trace["exec_ok"] = False
        trace["exec_error"] = attempts[-1]["error"] if attempts else None

    # ------------------------------------------------------------------
    def run(self, item: dict, policy: str = "direct") -> dict:
        q = item["question"]
        db_id = item["db_id"]
        tables, scores = self.link(q, db_id)
        schema = render_schema(self.catalog(db_id), tables=tables,
                               include_values=True, include_samples=False)
        trace: dict = {
            "id": item["id"], "db_id": db_id, "question": q,
            "policy": policy, "unanswerable": bool(item.get("unanswerable")),
            "complexity": item.get("complexity"),
            "linked_tables": tables, "link_scores": scores,
            "schema_chars": len(schema),
            "started_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "llm": [], "attempts": [], "answer": None, "final_sql": None,
            "exec_ok": None, "row_count": None,
        }

        if policy == "direct":
            trace["prompt_chars"] = len(SYSTEM_DIRECT) + len(schema) + len(q)
            base = [{"role": "system", "content": SYSTEM_DIRECT},
                    {"role": "user", "content": build_user_sql(schema, q)}]
            self._generate_and_execute(db_id, base, trace)

        elif policy == "plan":
            plan_base = [{"role": "system", "content": SYSTEM_PLAN},
                         {"role": "user", "content": build_user_plan(schema, q)}]
            rp = self._chat(plan_base, "plan", trace, 0)
            plan = extract_json_object(rp.text)
            trace["plan"] = plan
            trace["plan_raw"] = rp.text[:1500]
            if plan is None:
                trace["answer"] = "plan_unparseable"
                return trace
            if plan.get("answerable") is False:
                trace["answer"] = "cannot_answer"
                trace["refusal_reason"] = str(plan.get("reason", ""))[:300]
                return trace
            plan_text = json.dumps(plan, ensure_ascii=False, separators=(",", ":"))
            prompt = build_user_sql(schema, q, plan_text=plan_text)
            trace["prompt_chars"] = len(SYSTEM_DIRECT) + len(schema) + len(q) + len(plan_text)
            base = [{"role": "system", "content": SYSTEM_DIRECT},
                    {"role": "user", "content": prompt}]
            self._generate_and_execute(db_id, base, trace)

        else:
            raise ValueError(f"unknown policy {policy!r}")

        trace["finished_utc"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
        return trace
