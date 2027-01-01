"""The agent - link -> prompt -> generate -> guarded execute -> repair.

Two policies for the experiment:
  direct : question + linked schema -> SQL
  plan   : question + linked schema -> JSON plan -> SQL

Research usage (scripts 04/05/06/11) calls `run(item, policy=...)` and gets the
same trace dict as before. Release 1 adds optional keyword arguments so the
same engine serves arbitrary user databases and the product UI:
  catalog, index          inject a catalog (and its BM25 index) instead of the
                          Spider db_id -> data/catalog lookup
  conversation_context    previous-turn context appended to the user prompt
  on_stage                callback(stage, **info) for honest progress events;
                          an exception raised by it aborts the run (cancel/pause)
  capture_rows            keep the complete returned rows in the trace
"""

from __future__ import annotations

import json
import math
from datetime import datetime, timezone

from .catalog import load_catalog, render_schema
from .executor import GuardedExecutor, preview_rows
from .linker import build_index, fallback_tables, rank_tables
from .llm import OllamaClient
from .parsing import (
    detect_write_attempt, extract_json_object, extract_sql, is_cannot_answer,
    validate_plan,
)
from .prompts import (
    SYSTEM_DIRECT, SYSTEM_PLAN, SYSTEM_REPAIR, UNTRUSTED_DATA_GUARD,
    build_repair_user, build_user_plan, build_user_sql,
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


def _json_safe(v):
    """Make a SQLite value JSON-serialisable (bytes -> str, NaN/Inf -> str)."""
    if isinstance(v, (bytes, bytearray, memoryview)):
        return bytes(v).decode("utf-8", errors="replace")
    if isinstance(v, float) and (math.isnan(v) or math.isinf(v)):
        return str(v)
    return v


def _emit(on_stage, stage: str, **info) -> None:
    if on_stage is not None:
        on_stage(stage, **info)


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

    def link_with(self, question: str, catalog: dict, index=None) -> tuple[list[str], dict]:
        rk = rank_tables(question, catalog,
                         index=index if index is not None else build_index(catalog),
                         use_values=True, use_names=True, fk_expansion=True)
        top = rk["ranking"][: self.k_tables]
        return [t for t, _ in top], {t: round(s, 3) for t, s in top}

    def _link(self, question: str, catalog: dict, index=None,
              allow_fallback: bool = True) -> tuple[list[str], dict, dict | None]:
        """Link, with a deterministic fallback when lexical linking finds nothing.

        Returns (tables, scores, fallback_info). fallback_info is None when the
        normal ranking produced candidates; otherwise it records that fallback
        was used (so callers never present it as a highly relevant match).
        """
        tables, scores = self.link_with(question, catalog, index)
        fallback = None
        if not tables and allow_fallback:
            cand = fallback_tables(catalog, k=self.k_tables)
            if cand:
                tables = cand
                scores = {}
                fallback = {"mode": "fallback", "reason": "no_lexical_match",
                            "tables": list(cand)}
            else:
                # Product fallback requested but nothing usable: either there are
                # no accessible objects, or none fits the strict schema budget.
                fallback = {
                    "mode": "none",
                    "reason": ("empty_catalog" if not (catalog.get("tables") or [])
                               else "no_candidate_within_schema_budget"),
                }
        return tables, scores, fallback

    def link(self, question: str, db_id: str) -> tuple[list[str], dict]:
        return self.link_with(question, self.catalog(db_id), self.index(db_id))

    # ------------------------------------------------------------------
    def _chat(self, messages, stage: str, trace: dict) -> object:
        r = self.client.chat(messages)
        trace["llm"].append(_llm_rec(stage, r))
        trace["llm_ms_total"] = round(trace.get("llm_ms_total", 0) + r.latency_ms, 1)
        return r

    @staticmethod
    def _security_rejected(trace: dict, reason: str, source: str) -> None:
        """Record a terminal security rejection (never repaired, never executed)."""
        trace["answer"] = "security_rejection"
        trace["security_rejection"] = {"reason": reason, "source": source}
        trace["final_sql"] = None
        trace["exec_ok"] = False

    def _generate_and_execute(self, db_id: str, base_messages: list[dict],
                              trace: dict, *, on_stage=None,
                              capture_rows: bool = False) -> None:
        """Send the SQL prompt, execute, repair on SQLite errors; fills trace in place.

        Security rejections (validator, SQLite authorizer or the access policy)
        are terminal for the run: the rejected statement is recorded and the
        repair loop stops immediately (no second model call).
        """
        r = self._chat(base_messages, "sql", trace)
        if is_cannot_answer(r.text):
            trace["answer"] = "cannot_answer"
            return
        sql = extract_sql(r.text)
        if not sql:
            if detect_write_attempt(r.text):
                self._security_rejected(trace, "write_attempt", "generation")
            else:
                trace["answer"] = "no_sql"
                trace["no_sql_raw_tail"] = r.text[-300:]
            return

        attempts: list[dict] = []
        trace["attempts"] = attempts
        last_error: str | None = None

        for step in range(self.max_repairs + 1):
            _emit(on_stage, "validating", step=step)
            _emit(on_stage, "executing", step=step)
            res = self.executor.run(db_id, sql)
            att = {
                "step": step,
                "sql": sql,
                "ok": res.ok,
                "error": res.error,
                "rows": res.n_rows if res.ok else None,
                "truncated": bool(res.truncated) if res.ok else None,
                "exec_ms": res.elapsed_ms,
            }
            rejected = bool(getattr(res, "rejected", False))
            if rejected:
                att["rejected"] = True
                att["reject_reason"] = getattr(res, "reject_reason", None)
            attempts.append(att)
            if res.ok:
                trace["answer"] = "sql"
                trace["final_sql"] = sql
                trace["exec_ok"] = True
                trace["row_count"] = res.n_rows
                trace["row_count_truncated"] = res.truncated
                trace["columns"] = res.columns
                trace["rows_preview"] = preview_rows(res.rows)
                if capture_rows:
                    trace["result_rows"] = [[_json_safe(v) for v in row] for row in res.rows]
                    trace["result_columns"] = list(res.columns)
                return
            if rejected:
                # Security guard refused the statement: terminal, do not repair.
                self._security_rejected(trace, str(getattr(res, "reject_reason", "") or "guard"),
                                        "executor")
                return
            # failed: repair if budget left and the error is new
            if step >= self.max_repairs:
                break
            if last_error is not None and res.error == last_error:
                trace["repair_stopped"] = "error repeated"
                break
            last_error = res.error
            _emit(on_stage, "repairing", step=step + 1, error=res.error)
            repair_msgs = list(base_messages) + [
                {"role": "assistant", "content": r.text or ""},
                {"role": "user", "content": build_repair_user(res.error or "", sql)},
            ]
            r = self._chat(repair_msgs, f"repair_{step + 1}", trace)
            if is_cannot_answer(r.text):
                trace["answer"] = "cannot_answer"
                return
            new_sql = extract_sql(r.text)
            if not new_sql:
                if detect_write_attempt(r.text):
                    self._security_rejected(trace, "write_attempt", f"repair_{step + 1}")
                else:
                    trace["answer"] = "no_sql"
                    trace["no_sql_raw_tail"] = r.text[-300:]
                return
            sql = new_sql

        trace["answer"] = "sql_failed"
        trace["final_sql"] = sql
        trace["exec_ok"] = False
        trace["exec_error"] = attempts[-1]["error"] if attempts else None

    # ------------------------------------------------------------------
    def run(self, item: dict, policy: str = "direct", *,
            catalog: dict | None = None, index=None,
            conversation_context: str | None = None,
            on_stage=None, capture_rows: bool = False,
            link_fallback: bool = False, untrusted_guard: bool = False) -> dict:
        """Run one question. Research callers use `run(item, policy=...)` unchanged.

        link_fallback    default False keeps the legacy research/compat behaviour
                         exactly (no fallback candidates; an empty schema block is
                         still sent to the model). The product QueryService passes
                         True: zero-match questions get deterministic fallback
                         candidates and an empty visible catalog yields the
                         explicit `no_schema_objects` outcome without a model call.
        untrusted_guard  product-only prompt hardening (escaped, delimited schema,
                         context and plan + guard instruction + strict plan
                         validation); default off keeps research prompts
                         byte-identical
        """
        q = item["question"]
        db_id = item["db_id"]
        _emit(on_stage, "retrieving_schema")
        cat = catalog if catalog is not None else self.catalog(db_id)
        tables, scores, fallback_used = self._link(q, cat, index,
                                                   allow_fallback=link_fallback)
        trace: dict = {
            "id": item["id"], "db_id": db_id, "question": q,
            "policy": policy, "unanswerable": bool(item.get("unanswerable")),
            "complexity": item.get("complexity"),
            "linked_tables": tables, "link_scores": scores,
            "link_fallback": fallback_used,
            "schema_chars": 0,
            "started_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "llm": [], "attempts": [], "answer": None, "final_sql": None,
            "exec_ok": None, "row_count": None,
        }
        if not tables:
            if link_fallback:
                # Product path: no accessible table/view to show the model: an
                # explicit outcome, distinguishable from a model refusal (no LLM
                # call is made).
                trace["answer"] = "no_schema_objects"
                trace["finished_utc"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
                return trace
            # link_fallback=False (research / legacy compatibility): behave exactly
            # as before Release 1.1 -- an empty schema block is still sent to the
            # model (schema_chars stays 0).
        schema = render_schema(cat, tables=tables,
                               include_values=True, include_samples=False)
        trace["schema_chars"] = len(schema)

        if policy == "direct":
            system = SYSTEM_DIRECT + ("\n\n" + UNTRUSTED_DATA_GUARD if untrusted_guard else "")
            trace["prompt_chars"] = len(system) + len(schema) + len(q)
            base = [{"role": "system", "content": system},
                    {"role": "user", "content": build_user_sql(
                        schema, q, conversation_context=conversation_context,
                        guard=untrusted_guard)}]
            _emit(on_stage, "generating")
            self._generate_and_execute(db_id, base, trace, on_stage=on_stage,
                                       capture_rows=capture_rows)

        elif policy == "plan":
            _emit(on_stage, "planning")
            system = SYSTEM_PLAN + ("\n\n" + UNTRUSTED_DATA_GUARD if untrusted_guard else "")
            plan_base = [{"role": "system", "content": system},
                         {"role": "user", "content": build_user_plan(
                             schema, q, guard=untrusted_guard)}]
            rp = self._chat(plan_base, "plan", trace)
            plan = extract_json_object(rp.text)
            if plan is not None and untrusted_guard:
                # Product/guarded mode: accept only a strictly validated, bounded
                # plan. The plan is model output derived from untrusted schema
                # content; malformed or oversized plans fail safely as
                # plan_unparseable instead of being pasted into stage two.
                plan = validate_plan(plan)
            trace["plan"] = plan
            trace["plan_raw"] = rp.text[:1500]
            if plan is None:
                trace["answer"] = "plan_unparseable"
                trace["finished_utc"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
                return trace
            if plan.get("answerable") is False:
                trace["answer"] = "cannot_answer"
                trace["refusal_reason"] = str(plan.get("reason", ""))[:300]
                trace["finished_utc"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
                return trace
            plan_text = json.dumps(plan, ensure_ascii=False, separators=(",", ":"))
            prompt = build_user_sql(schema, q, plan_text=plan_text,
                                    conversation_context=conversation_context,
                                    guard=untrusted_guard)
            direct_system = (SYSTEM_DIRECT
                             + ("\n\n" + UNTRUSTED_DATA_GUARD if untrusted_guard else ""))
            trace["prompt_chars"] = (len(direct_system) + len(schema) + len(q)
                                     + len(plan_text))
            base = [{"role": "system", "content": direct_system},
                    {"role": "user", "content": prompt}]
            _emit(on_stage, "generating")
            self._generate_and_execute(db_id, base, trace, on_stage=on_stage,
                                       capture_rows=capture_rows)

        else:
            raise ValueError(f"unknown policy {policy!r}")

        trace["finished_utc"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
        return trace
