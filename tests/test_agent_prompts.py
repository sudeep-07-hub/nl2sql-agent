"""Agent + prompt integration with injected catalog / context / stages."""

from __future__ import annotations

import pytest

from conftest import FakeLLM, sql_reply
from nl2sql.agent import Agent
from nl2sql.app.query_service import PathExecutor
from nl2sql.prompts import build_user_sql


ITEM = {"id": "t1", "db_id": "shop", "question": "How many employees are there?",
        "complexity": None, "unanswerable": False}


def _agent(fake, cur) -> Agent:
    return Agent(client=fake,
                 executor=PathExecutor(cur.path, max_rows=100, timeout_s=2.0),
                 k_tables=3, max_repairs=2)


@pytest.fixture
def connected(manager, sample_db):
    return manager.connect(str(sample_db))


def test_build_user_sql_context_slot():
    plain = build_user_sql("SCHEMA", "How many?")
    assert "Conversation context" not in plain
    assert plain.index("### Database schema") < plain.index("### Question") < plain.index("### SQL")

    ctx = build_user_sql("SCHEMA", "Now only the paid ones",
                         conversation_context="Turn 1 SQL: SELECT status FROM orders")
    assert "### Conversation context (previous turns)" in ctx
    assert "Turn 1 SQL: SELECT status FROM orders" in ctx
    assert ctx.index("Conversation context") < ctx.index("### Question")


def test_direct_run_with_injected_catalog(connected):
    fake = FakeLLM([sql_reply("SELECT COUNT(*) AS n FROM employees")])
    stages: list[str] = []
    tr = _agent(fake, connected).run(
        ITEM, policy="direct", catalog=connected.catalog,
        on_stage=lambda s, **k: stages.append(s), capture_rows=True)

    assert tr["answer"] == "sql"
    assert tr["final_sql"] == "SELECT COUNT(*) AS n FROM employees"
    assert tr["result_rows"] == [[5]]
    assert tr["result_columns"] == ["n"]
    assert tr["row_count"] == 1
    assert stages[:2] == ["retrieving_schema", "generating"]
    assert "validating" in stages and "executing" in stages
    user = fake.calls[0][1]["content"]
    assert "employees" in user and "### Question\nHow many employees are there?" in user


def test_repair_loop_feeds_error_back(connected):
    fake = FakeLLM([sql_reply("SELECT missing_col FROM employees"),
                    sql_reply("SELECT COUNT(*) AS n FROM employees")])
    stages: list[str] = []
    tr = _agent(fake, connected).run(
        ITEM, policy="direct", catalog=connected.catalog,
        on_stage=lambda s, **k: stages.append(s), capture_rows=True)

    assert tr["answer"] == "sql"
    assert len(tr["attempts"]) == 2
    assert tr["attempts"][0]["ok"] is False
    assert "no such column" in tr["attempts"][0]["error"].lower()
    assert tr["attempts"][1]["ok"] is True
    assert "repairing" in stages
    assert len(fake.calls) == 2
    assert "no such column" in fake.calls[1][-1]["content"].lower()
    assert tr["result_rows"] == [[5]]


def test_cannot_answer(connected):
    fake = FakeLLM(["CANNOT_ANSWER"])
    tr = _agent(fake, connected).run(ITEM, catalog=connected.catalog)
    assert tr["answer"] == "cannot_answer"
    assert tr["final_sql"] is None and tr["attempts"] == []


def test_no_sql(connected):
    fake = FakeLLM(["I think the answer involves the employees table."])
    tr = _agent(fake, connected).run(ITEM, catalog=connected.catalog)
    assert tr["answer"] == "no_sql"
    assert "employees" in tr.get("no_sql_raw_tail", "")


def test_conversation_context_reaches_the_prompt(connected):
    fake = FakeLLM([sql_reply("SELECT COUNT(*) FROM employees")])
    _agent(fake, connected).run(
        ITEM, catalog=connected.catalog,
        conversation_context="Turn 1 question: how many?\nTurn 1 SQL: SELECT count(*) FROM employees")
    user = fake.calls[0][1]["content"]
    assert "### Conversation context (previous turns)" in user
    assert "Turn 1 SQL: SELECT count(*) FROM employees" in user


def test_stage_callback_exception_aborts_before_execution(connected):
    class Stop(Exception):
        pass

    fake = FakeLLM([sql_reply("SELECT COUNT(*) FROM employees")])

    def cb(stage, **k):
        if stage == "executing":
            raise Stop()

    with pytest.raises(Stop):
        _agent(fake, connected).run(ITEM, catalog=connected.catalog, on_stage=cb)
    assert len(fake.calls) == 1  # model answered, but the query never ran


def test_capture_rows_off_keeps_old_trace_shape(connected):
    fake = FakeLLM([sql_reply("SELECT COUNT(*) AS n FROM employees")])
    tr = _agent(fake, connected).run(ITEM, catalog=connected.catalog)
    assert tr["answer"] == "sql"
    assert "result_rows" not in tr
    assert tr["row_count"] == 1
