"""QueryService: job lifecycle, payload, persistence, conversation context, cancel."""

from __future__ import annotations

import json
import time

import pytest

from conftest import FakeLLM, sql_reply, wait_state
from nl2sql.app.db_manager import ConnectionManager, NoDatabase
from nl2sql.app.query_service import QueryService, UnknownQuery


def _setup(settings, sample_db, fake):
    manager = ConnectionManager(settings)
    manager.connect(str(sample_db))
    return manager, QueryService(settings, manager, client=fake)


def test_happy_path_payload_history_trace_turn(settings, sample_db):
    fake = FakeLLM([sql_reply("SELECT COUNT(*) AS n FROM employees")])
    manager, svc = _setup(settings, sample_db, fake)

    sub = svc.submit("How many employees are there?")
    assert sub["query_id"].startswith("q-") and sub["status"] in ("queued", "running")

    final = wait_state(svc, sub["query_id"])
    assert final["status"] == "completed" and final["stage"] == "completed"
    ans = final["answer"]
    assert ans["kind"] == "scalar" and ans["rows"] == [[5]] and ans["row_count"] == 1
    assert ans["summary"] == "n: 5"
    assert final["sql"]["final"] == "SELECT COUNT(*) AS n FROM employees"
    assert final["sql"]["validation"] == "ok"
    assert final["meta"]["linked_tables"][0] == "employees"
    assert final["meta"]["llm_calls"] == 1
    assert final["meta"]["completion_tokens"] == 7
    assert final["trace_ref"] == f"/api/traces/{sub['query_id']}"

    hist = svc.history()
    assert len(hist) == 1 and hist[0]["query_id"] == sub["query_id"]
    assert hist[0]["status"] == "completed" and hist[0]["question"].startswith("How many")

    trace = svc.read_trace(sub["query_id"])
    assert trace["final_sql"] == "SELECT COUNT(*) AS n FROM employees"
    # full rows / previews are not persisted by default
    assert "result_rows" not in trace and "rows_preview" not in trace
    assert "Alice" not in json.dumps(trace)

    # follow-up: previous SQL lands in the next prompt as conversation context
    sub2 = svc.submit("Now only the active ones", conversation_id=sub["conversation_id"])
    wait_state(svc, sub2["query_id"])
    prompt2 = fake.calls[-1][1]["content"]
    assert "### Conversation context (previous turns)" in prompt2
    assert "How many employees are there?" in prompt2
    assert "SELECT COUNT(*) AS n FROM employees" in prompt2


def test_cannot_answer_status(settings, sample_db):
    fake = FakeLLM(["CANNOT_ANSWER"])
    manager, svc = _setup(settings, sample_db, fake)
    final = wait_state(svc, svc.submit("What is the CEO's shoe size?")["query_id"])
    assert final["status"] == "cannot_answer"
    assert "cannot be answered" in final["answer"]["summary"]
    assert final["sql"]["validation"] == "refused"
    assert final["answer"]["rows"] == []


def test_failed_sql_after_repairs(settings, sample_db):
    # three distinct failing SQLs so the "error repeated" early stop does not fire
    fake = FakeLLM([sql_reply("SELECT nope1 FROM employees"),
                    sql_reply("SELECT nope2 FROM employees"),
                    sql_reply("SELECT nope3 FROM employees")])
    manager, svc = _setup(settings, sample_db, fake)
    final = wait_state(svc, svc.submit("How many employees?")["query_id"])
    assert final["status"] == "failed"
    assert len(final["sql"]["attempts"]) == 3
    assert all(not a["ok"] for a in final["sql"]["attempts"])
    assert "could not be executed" in final["answer"]["summary"]
    assert len(fake.calls) == 3
    assert final["meta"]["repair_stopped"] is None
    assert final["sql"]["attempts"][0]["error_type"] == "missing_column"
    assert final["meta"]["last_error_type"] == "missing_column"


def test_repeated_error_stops_repairs_early(settings, sample_db):
    fake = FakeLLM([sql_reply("SELECT nope FROM employees")] * 3)
    manager, svc = _setup(settings, sample_db, fake)
    final = wait_state(svc, svc.submit("How many employees?")["query_id"])
    assert final["status"] == "failed"
    assert len(final["sql"]["attempts"]) == 2
    assert final["meta"]["repair_stopped"] == "error repeated"
    assert len(fake.calls) == 2


def test_no_sql_status(settings, sample_db):
    fake = FakeLLM(["I am not able to produce SQL for this."])
    manager, svc = _setup(settings, sample_db, fake)
    final = wait_state(svc, svc.submit("Tell me something")["query_id"])
    assert final["status"] == "failed"
    assert "did not return a SQL statement" in final["answer"]["summary"]
    assert final["meta"]["answer_type"] == "no_sql"


def test_cancel_during_generation(settings, sample_db):
    fake = FakeLLM([sql_reply("SELECT 1")], delay=0.4)
    manager, svc = _setup(settings, sample_db, fake)
    sub = svc.submit("How many employees?")
    deadline = time.time() + 5
    while time.time() < deadline and svc.state(sub["query_id"])["stage"] != "generating":
        time.sleep(0.01)
    res = svc.cancel(sub["query_id"])
    assert res["cancel_requested"] is True
    final = wait_state(svc, sub["query_id"])
    assert final["status"] == "cancelled"


def test_submit_requires_connection(settings, sample_db):
    mgr = ConnectionManager(settings)
    svc = QueryService(settings, mgr, client=FakeLLM())
    with pytest.raises(NoDatabase):
        svc.submit("How many employees?")


def test_question_validation(settings, sample_db):
    manager, svc = _setup(settings, sample_db, FakeLLM())
    with pytest.raises(ValueError):
        svc.submit("   ")
    with pytest.raises(ValueError):
        svc.submit("x" * 5000)


def test_model_status(settings, sample_db):
    manager, svc = _setup(settings, sample_db, FakeLLM(tags=["qwen3:4b", "llama3:8b"]))
    st = svc.model_status()
    assert st["ollama_reachable"] is True and st["model_available"] is True
    assert st["configured_model"] == "qwen3:4b"

    manager2, svc2 = _setup(settings, sample_db, FakeLLM(tags_error="connection refused"))
    st2 = svc2.model_status()
    assert st2["ollama_reachable"] is False and st2["model_available"] is False
    assert "not reachable" in st2["error"]


def test_unknown_cancel_raises(settings, sample_db):
    manager, svc = _setup(settings, sample_db, FakeLLM())
    with pytest.raises(UnknownQuery):
        svc.cancel("q-nope")
    assert svc.state("q-nope") is None
