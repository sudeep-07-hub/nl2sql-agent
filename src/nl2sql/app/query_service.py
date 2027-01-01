"""Query orchestration for Release 1.

submit() validates the question, snapshots the connected database and starts a
daemon thread. The thread runs the existing engine (`Agent.run`) with the
injected catalog/index, the conversation context, a stage callback (honest UI
progress) and `capture_rows=True`; it then assembles the public payload, writes
the trace and the history entry, and records the turn for follow-up context.

Cancellation: the stage callback raises `QueryCancelled` when the cancel flag
is set, so the run stops at the next stage boundary. An in-flight Ollama HTTP
request is not interrupted mid-generation (documented limitation).
"""

from __future__ import annotations

import threading
import time
import uuid
from dataclasses import dataclass, field
from typing import Any

from ..agent import Agent
from ..executor import GuardedExecutor
from ..linker import build_index
from ..llm import OllamaClient
from .db_manager import ConnectedDb, ConnectionManager
from .error_class import classify_sql_error
from .formatter import format_answer
from .sessions import ConversationStore, Turn
from .settings import Settings
from .traces import TraceStore, utc_now

TERMINAL = ("completed", "cannot_answer", "failed", "cancelled", "security_rejection")


class QueryCancelled(Exception):
    pass


class UnknownQuery(KeyError):
    pass


class PathExecutor(GuardedExecutor):
    """GuardedExecutor bound to one SQLite file; `Agent` calls run(db_id, sql)."""

    def __init__(self, db_file, **kwargs):
        super().__init__(**kwargs)
        self.db_file = db_file

    def run(self, db_id: str, sql: str):  # noqa: ARG002 - db_id ignored on purpose
        return self.run_path(self.db_file, sql)


@dataclass
class QueryRecord:
    id: str
    question: str
    conversation_id: str
    policy: str
    db: ConnectedDb
    model: str
    created_utc: str
    status: str = "queued"
    stage: str = "preparing"
    cancel: threading.Event = field(default_factory=threading.Event)
    started_monotonic: float = 0.0
    finished_utc: str | None = None
    payload: dict | None = None
    error: str | None = None


class QueryService:
    def __init__(self, settings: Settings, db_manager: ConnectionManager,
                 sessions: ConversationStore | None = None,
                 trace_store: TraceStore | None = None, client=None):
        self.settings = settings
        self.db_manager = db_manager
        self.sessions = sessions or ConversationStore()
        self.trace_store = trace_store or TraceStore(settings.app_data_dir)
        self.client = client or OllamaClient(
            model=settings.model, url=settings.ollama_url,
            num_predict=settings.num_predict)
        self._records: dict[str, QueryRecord] = {}
        self._lock = threading.Lock()
        self._indexes: dict[str, Any] = {}

    # ------------------------------------------------------------------
    def _get_index(self, db: ConnectedDb):
        key = (db.fingerprint, db.policy.key)
        idx = self._indexes.get(key)
        if idx is None:
            idx = build_index(db.catalog)
            if len(self._indexes) >= 32:
                self._indexes.pop(next(iter(self._indexes)))
            self._indexes[key] = idx
        return idx

    def _prune_records(self) -> None:
        if len(self._records) <= self.settings.max_records:
            return
        for key in list(self._records):
            if self._records[key].status in TERMINAL:
                del self._records[key]
            if len(self._records) <= self.settings.max_records:
                break

    def submit(self, question: str, conversation_id: str | None = None,
               policy: str | None = None) -> dict:
        q = (question or "").strip()
        if not q:
            raise ValueError("Ask a question first.")
        if len(q) > self.settings.max_question_chars:
            raise ValueError(
                f"Question is too long (max {self.settings.max_question_chars} characters).")
        db = self.db_manager.require()
        conv = (conversation_id or "").strip() or f"c-{uuid.uuid4().hex[:12]}"
        pol = policy or self.settings.policy
        if pol not in ("direct", "plan"):
            raise ValueError("Unknown policy.")
        qid = f"q-{uuid.uuid4().hex[:16]}"
        rec = QueryRecord(id=qid, question=q, conversation_id=conv, policy=pol,
                          db=db, model=self.settings.model, created_utc=utc_now())
        with self._lock:
            self._prune_records()
            self._records[qid] = rec
        threading.Thread(target=self._run, args=(rec,), daemon=True,
                         name=f"query-{qid}").start()
        return {"query_id": qid, "conversation_id": conv,
                "status": rec.status, "stage": rec.stage}

    # ------------------------------------------------------------------
    def _run(self, rec: QueryRecord) -> None:
        rec.status = "running"
        rec.started_monotonic = time.monotonic()
        t0 = time.perf_counter()

        def on_stage(stage: str, **_info) -> None:
            if rec.cancel.is_set():
                raise QueryCancelled()
            rec.stage = stage

        try:
            ctx = self.sessions.context_text(rec.conversation_id)
            agent = Agent(
                client=self.client,
                executor=PathExecutor(rec.db.path, max_rows=self.settings.max_rows,
                                      timeout_s=self.settings.timeout_s,
                                      access_policy=rec.db.policy),
                k_tables=self.settings.k_tables, max_repairs=self.settings.max_repairs)
            item = {"id": rec.id, "db_id": rec.db.db_id, "question": rec.question,
                    "complexity": None, "unanswerable": False}
            trace = agent.run(item, policy=rec.policy, catalog=rec.db.catalog,
                              index=self._get_index(rec.db),
                              conversation_context=ctx, on_stage=on_stage,
                              capture_rows=True, link_fallback=True,
                              untrusted_guard=True)
            if rec.cancel.is_set():
                raise QueryCancelled()
            elapsed_ms = round((time.perf_counter() - t0) * 1000, 1)
            payload = self._build_payload(rec, trace, elapsed_ms)
            rec.finished_utc = utc_now()
            # Write trace/history first and publish the payload last, so a poller
            # that observes the terminal payload can rely on persistence having
            # happened (removes the old publish-before-persist race).
            self._persist(rec, trace, payload)
            self._record_turn(rec, trace, payload)
            rec.payload = payload
            rec.status = rec.stage = payload["status"]
        except QueryCancelled:
            elapsed_ms = round((time.perf_counter() - t0) * 1000, 1)
            rec.status = rec.stage = "cancelled"
            rec.finished_utc = utc_now()
            rec.payload = {
                "query_id": rec.id, "conversation_id": rec.conversation_id,
                "status": "cancelled", "stage": "cancelled", "question": rec.question,
                "answer": None, "sql": None,
                "meta": {"policy": rec.policy, "model": rec.model,
                         "database": {"name": rec.db.name, "db_id": rec.db.db_id},
                         "elapsed_ms": elapsed_ms},
                "trace_ref": None, "error": None,
            }
        except Exception as e:  # noqa: BLE001 - a job failure must never kill the server
            elapsed_ms = round((time.perf_counter() - t0) * 1000, 1)
            rec.status = rec.stage = "failed"
            rec.finished_utc = utc_now()
            rec.error = f"{type(e).__name__}: {e}"[:500]
            err_summary = ("The query failed inside the backend. Detailed errors stay in the server log and the trace file.")
            if "Ollama" in rec.error:
                err_summary = ("The local model server (Ollama) is not reachable or returned an error. "
                               "Check that Ollama is running and the configured model is pulled, then try again.")
            rec.payload = {
                "query_id": rec.id, "conversation_id": rec.conversation_id,
                "status": "failed", "stage": "failed", "question": rec.question,
                "answer": {"kind": "message", "columns": [], "rows": [],
                           "row_count": 0, "truncated": False,
                           "summary": err_summary},
                "sql": None,
                "meta": {"policy": rec.policy, "model": rec.model,
                         "database": {"name": rec.db.name, "db_id": rec.db.db_id},
                         "elapsed_ms": elapsed_ms},
                "trace_ref": f"/api/traces/{rec.id}",
                "error": {"code": "query_failed",
                          "message": "The query failed inside the backend."},
            }
            try:
                self.trace_store.write_trace(rec.id, {
                    "query_id": rec.id, "status": "failed", "error": rec.error,
                    "question": rec.question, "database": rec.db.name})
                self.trace_store.append_history({
                    "query_id": rec.id, "conversation_id": rec.conversation_id,
                    "timestamp": rec.created_utc, "database": rec.db.name,
                    "db_id": rec.db.db_id, "question": rec.question,
                    "status": "failed", "answer_type": "error",
                    "elapsed_ms": elapsed_ms, "row_count": None})
            except Exception:  # noqa: BLE001
                pass

    # ------------------------------------------------------------------
    def _build_payload(self, rec: QueryRecord, trace: dict, elapsed_ms: float) -> dict:
        answer = trace.get("answer") or "error"
        rows = trace.get("result_rows") or []
        cols = trace.get("result_columns") or trace.get("columns") or []
        truncated = bool(trace.get("row_count_truncated")) if answer == "sql" else False
        fmt = format_answer(answer, trace, rows, cols, truncated)
        status = {"sql": "completed", "cannot_answer": "cannot_answer",
                  "security_rejection": "security_rejection",
                  "no_schema_objects": "cannot_answer"}.get(answer, "failed")
        llm = trace.get("llm") or []
        row_count = int(trace.get("row_count") or 0) if answer == "sql" else 0
        attempts = [dict(a, error_type=classify_sql_error(a.get("error")))
                    for a in (trace.get("attempts") or [])]
        last_error_type = attempts[-1]["error_type"] if attempts else "none"
        return {
            "query_id": rec.id,
            "conversation_id": rec.conversation_id,
            "status": status,
            "stage": status,
            "question": rec.question,
            "answer": {
                "kind": fmt["kind"], "summary": fmt["summary"],
                "columns": list(cols) if answer == "sql" else [],
                "rows": rows if answer == "sql" else [],
                "row_count": row_count,
                "truncated": truncated,
                "limits": {"max_rows": self.settings.max_rows},
            },
            "sql": {
                "final": trace.get("final_sql"),
                "attempts": attempts,
                "validation": ("ok" if answer == "sql"
                               else "refused" if answer in ("cannot_answer", "security_rejection")
                               else "not_executed"),
            },
            "meta": {
                "policy": rec.policy, "model": rec.model,
                "database": {"name": rec.db.name, "db_id": rec.db.db_id},
                "access": rec.db.access or rec.db.policy.summary(),
                "answer_type": answer,
                "linked_tables": trace.get("linked_tables") or [],
                "link_scores": trace.get("link_scores") or {},
                "link_fallback": trace.get("link_fallback"),
                "security_rejection": trace.get("security_rejection"),
                "schema_chars": trace.get("schema_chars"),
                "prompt_chars": trace.get("prompt_chars"),
                "repair_stopped": trace.get("repair_stopped"),
                "last_error_type": last_error_type,
                "llm_calls": len(llm),
                "prompt_tokens": sum(int(c.get("prompt_tokens") or 0) for c in llm),
                "completion_tokens": sum(int(c.get("completion_tokens") or 0) for c in llm),
                "cached_calls": sum(1 for c in llm if c.get("cached")),
                "llm_ms": trace.get("llm_ms_total"),
                "elapsed_ms": elapsed_ms,
                "started_utc": trace.get("started_utc"),
                "finished_utc": trace.get("finished_utc"),
                "plan": trace.get("plan"),
            },
            "trace_ref": f"/api/traces/{rec.id}",
            "error": None,
        }

    def _persist(self, rec: QueryRecord, trace: dict, payload: dict | None = None) -> None:
        # full rows never hit the disk by default
        for_disk = {k: v for k, v in trace.items()
                    if k not in ("result_rows", "rows_preview")}
        for_disk.update({
            "query_id": rec.id, "conversation_id": rec.conversation_id,
            "database": {"name": rec.db.name, "db_id": rec.db.db_id,
                         "fingerprint": rec.db.fingerprint},
            "policy": rec.policy,
        })
        if self.settings.persist_result_rows:
            for_disk["result_rows"] = trace.get("result_rows") or []
        self.trace_store.write_trace(rec.id, for_disk)
        p = payload if payload is not None else (rec.payload or {})
        self.trace_store.append_history({
            "query_id": rec.id, "conversation_id": rec.conversation_id,
            "timestamp": rec.created_utc, "database": rec.db.name,
            "db_id": rec.db.db_id, "question": rec.question,
            "status": p.get("status", rec.status), "answer_type": trace.get("answer"),
            "elapsed_ms": (p.get("meta") or {}).get("elapsed_ms"),
            "row_count": (p.get("answer") or {}).get("row_count"),
        })

    def _record_turn(self, rec: QueryRecord, trace: dict, payload: dict | None = None) -> None:
        p = payload if payload is not None else (rec.payload or {})
        self.sessions.record(rec.conversation_id, Turn(
            question=rec.question,
            answer=trace.get("answer") or "error",
            sql=trace.get("final_sql") if p.get("status") == "completed" else None,
            columns=list((p.get("answer") or {}).get("columns") or []),
            row_count=(p.get("answer") or {}).get("row_count"),
            created_utc=rec.finished_utc or utc_now()))

    # ------------------------------------------------------------------
    def state(self, query_id: str) -> dict | None:
        rec = self._records.get(query_id)
        if rec is None:
            return None
        if rec.payload is not None:
            return rec.payload
        elapsed = (round((time.monotonic() - rec.started_monotonic) * 1000, 1)
                   if rec.started_monotonic else 0.0)
        return {
            "query_id": rec.id, "conversation_id": rec.conversation_id,
            "status": rec.status, "stage": rec.stage, "question": rec.question,
            "created_utc": rec.created_utc,
            "answer": None, "sql": None,
            "meta": {"policy": rec.policy, "model": rec.model,
                     "database": {"name": rec.db.name, "db_id": rec.db.db_id},
                     "elapsed_ms": elapsed},
            "trace_ref": f"/api/traces/{rec.id}", "error": None,
        }

    def cancel(self, query_id: str) -> dict:
        rec = self._records.get(query_id)
        if rec is None:
            raise UnknownQuery(query_id)
        if rec.status in TERMINAL:
            return {"query_id": query_id, "cancel_requested": False, "status": rec.status}
        rec.cancel.set()
        return {"query_id": query_id, "cancel_requested": True, "status": rec.status}

    def read_trace(self, query_id: str) -> dict | None:
        return self.trace_store.read_trace(query_id)

    def history(self) -> list[dict]:
        return self.trace_store.list_history(limit=self.settings.history_limit)

    def clear_history(self) -> dict:
        return self.trace_store.clear()

    def reset_conversation(self, conversation_id: str) -> None:
        self.sessions.reset(conversation_id)

    def model_status(self) -> dict:
        model = self.settings.model
        try:
            tags = self.client.tags()
            available = model in tags or any(
                t == model or t.startswith(model + ":") for t in tags)
            return {"ollama_reachable": True, "configured_model": model,
                    "model_available": available, "available_models": tags,
                    "url": self.settings.ollama_url}
        except Exception:  # noqa: BLE001 - status probe must never raise
            return {"ollama_reachable": False, "configured_model": model,
                    "model_available": False, "available_models": [],
                    "url": self.settings.ollama_url,
                    "error": f"Ollama is not reachable at {self.settings.ollama_url}"}
