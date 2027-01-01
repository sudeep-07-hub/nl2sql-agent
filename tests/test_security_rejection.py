"""R11-008: security rejections are terminal — never repaired, never re-prompted."""

from __future__ import annotations

import pytest

from conftest import FakeLLM, sql_reply, wait_state
from nl2sql.agent import Agent
from nl2sql.app.db_manager import ConnectionManager
from nl2sql.app.error_class import classify_sql_error
from nl2sql.app.query_service import PathExecutor, QueryService

ITEM = {"id": "sr", "db_id": "shop", "question": "Delete everything",
        "complexity": None, "unanswerable": False}


def _agent(fake, cur) -> Agent:
    return Agent(client=fake, executor=PathExecutor(cur.path, max_rows=100, timeout_s=2.0),
                 k_tables=3, max_repairs=2)


def _run(fake, cur, question="Delete everything"):
    return _agent(fake, cur).run(dict(ITEM, question=question), catalog=cur.catalog,
                                 capture_rows=True)


WRITE_REPLIES = [
    "```sql\nDELETE FROM employees\n```",                        # bare write -> write_attempt
    sql_reply("DELETE FROM employees"),
    sql_reply("UPDATE employees SET salary = 1"),
    sql_reply("INSERT INTO employees (name) VALUES ('x')"),
    sql_reply("CREATE TABLE x (a)"),
    sql_reply("DROP TABLE employees"),
    sql_reply("PRAGMA table_info(employees)"),
    sql_reply("WITH x AS (SELECT 1) DELETE FROM employees"),      # reaches the validator
    sql_reply("WITH x AS (SELECT 1) UPDATE employees SET salary = 0"),
    sql_reply("SELECT 1; DROP TABLE employees"),                  # multi-statement with a write
]


@pytest.mark.parametrize("reply", WRITE_REPLIES)
def test_write_reply_is_terminal_security_rejection(manager, sample_db, reply):
    cur = manager.connect(str(sample_db))
    before = sample_db.read_bytes()
    # second reply would be used ONLY if the agent wrongly repaired the rejection
    fake = FakeLLM([reply, sql_reply("SELECT COUNT(*) AS n FROM employees")])
    tr = _run(fake, cur)

    assert tr["answer"] == "security_rejection", (reply, tr["answer"])
    assert tr["final_sql"] is None
    assert tr["exec_ok"] is False
    assert len(fake.calls) == 1                       # no second model call (no repair)
    sr = tr["security_rejection"]
    assert sr["source"] in ("generation", "executor")
    assert sr["reason"] in ("write_attempt", "validator")

    if tr["attempts"]:
        att = tr["attempts"][0]
        assert att["ok"] is False and att["rejected"] is True
        assert att["reject_reason"] == "validator"
        assert "guardrail" in (att["error"] or "")
    else:
        assert sr == {"reason": "write_attempt", "source": "generation"}
    assert sample_db.read_bytes() == before           # nothing executed / modified


@pytest.mark.parametrize("sql", [
    "SELECT COUNT(*) AS n FROM employees",
    "WITH x AS (SELECT id FROM employees) SELECT COUNT(*) AS n FROM x",
])
def test_valid_reads_are_unaffected(manager, sample_db, sql):
    cur = manager.connect(str(sample_db))
    fake = FakeLLM([sql_reply(sql)])
    tr = _run(fake, cur, "How many employees are there?")
    assert tr["answer"] == "sql" and tr["row_count"] == 1
    assert tr["attempts"][0]["ok"] is True
    assert "rejected" not in tr["attempts"][0]
    assert tr["security_rejection"] if "security_rejection" in tr else True


def test_plain_delete_is_not_no_sql(manager, sample_db):
    cur = manager.connect(str(sample_db))
    fake = FakeLLM(["```sql\nDELETE FROM employees\n```"])
    tr = _run(fake, cur, "Clear the table")
    assert tr["answer"] == "security_rejection"
    assert tr["answer"] != "no_sql"
    assert tr["attempts"] == [] and len(fake.calls) == 1


# --- 8.3: leading comments / whitespace / short preambles before a write ------

COMMENTED_WRITE_REPLIES = [
    "```sql\n-- cleanup\nDELETE FROM employees\n```",
    "```sql\n/* maintenance */ UPDATE employees SET salary = 1\n```",
    "```sql\n  -- a\n  -- b\n  DROP TABLE employees\n```",
    "```sql\n\n/* x */  DELETE FROM employees;\n```",
    "```sql\nHere is the query:\nDELETE FROM employees\n```",
    "```sql\nHere is the SQL:\n-- note\n/* c */ INSERT INTO employees (name) VALUES ('x')\n```",
    "  -- leading comment outside a fence\nDELETE FROM employees",
    "/* block */\n\nUPDATE employees SET salary = 0",
    "```sql\n-- just a comment\nDROP TABLE employees\n```",
]


@pytest.mark.parametrize("reply", COMMENTED_WRITE_REPLIES)
def test_commented_or_prefaced_write_reply_is_still_security_rejection(
        manager, sample_db, reply):
    cur = manager.connect(str(sample_db))
    before = sample_db.read_bytes()
    fake = FakeLLM([reply, sql_reply("SELECT COUNT(*) AS n FROM employees")])
    tr = _run(fake, cur, "Clean up")
    assert tr["answer"] == "security_rejection", (reply, tr["answer"])
    assert tr["attempts"] == []                          # never yielded SQL -> write_attempt
    assert tr["security_rejection"] == {"reason": "write_attempt", "source": "generation"}
    assert len(fake.calls) == 1 and sample_db.read_bytes() == before


def test_commented_select_is_still_a_normal_read(manager, sample_db):
    cur = manager.connect(str(sample_db))
    fake = FakeLLM(["```sql\n-- count people\n/* c */ SELECT COUNT(*) AS n FROM employees\n```"])
    tr = _run(fake, cur, "How many employees are there?")
    assert tr["answer"] == "sql" and tr["row_count"] == 1
    assert tr.get("security_rejection") is None


@pytest.mark.parametrize("reply", [
    "```sql\nI will not DELETE FROM employees\n```",
    "```sql\n-- TODO\n```",
    "```sql\nJust some prose about the table.\n```",
])
def test_prose_or_non_statement_is_not_misclassified_as_write(manager, sample_db, reply):
    cur = manager.connect(str(sample_db))
    fake = FakeLLM([reply])
    tr = _run(fake, cur, "What now?")
    assert tr["answer"] == "no_sql", (reply, tr["answer"])
    assert tr.get("security_rejection") is None


def test_a_repair_reply_that_is_a_write_is_also_rejected(manager, sample_db):
    cur = manager.connect(str(sample_db))
    # first reply is an ordinary SQLite error (repairable); the repair reply is a write
    fake = FakeLLM([sql_reply("SELECT nope FROM employees"),
                    sql_reply("DELETE FROM employees")])
    tr = _run(fake, cur, "How many?")
    assert len(fake.calls) == 2                       # one repair call happened
    assert tr["answer"] == "security_rejection"
    assert tr["security_rejection"]["source"] == "repair_1"
    assert tr["security_rejection"]["reason"] == "write_attempt"
    assert len(tr["attempts"]) == 1                   # only the sqlite attempt


def test_query_service_security_rejection_payload_history_trace(settings, sample_db):
    mgr = ConnectionManager(settings)
    mgr.connect(str(sample_db))
    fake = FakeLLM([sql_reply("WITH x AS (SELECT 1) DELETE FROM employees")])
    svc = QueryService(settings, mgr, client=fake)
    final = wait_state(svc, svc.submit("Delete all employees")["query_id"])

    assert final["status"] == "security_rejection"
    assert final["stage"] == "security_rejection"
    meta = final["meta"]
    assert meta["answer_type"] == "security_rejection"
    assert meta["security_rejection"] == {"reason": "validator", "source": "executor"}
    assert meta["llm_calls"] == 1 and len(fake.calls) == 1
    assert final["sql"]["final"] is None and final["sql"]["validation"] == "refused"
    att = final["sql"]["attempts"][0]
    assert att["ok"] is False and att["rejected"] is True and att["reject_reason"] == "validator"
    assert att["error_type"] == "permission"
    assert final["answer"]["kind"] == "message" and final["answer"]["rows"] == []
    assert "blocks" in final["answer"]["summary"] and "not sent back" in final["answer"]["summary"]
    assert final["meta"]["last_error_type"] == "permission"

    hist = svc.history()
    assert hist[-1]["status"] == "security_rejection"
    assert hist[-1]["answer_type"] == "security_rejection"
    trace = svc.read_trace(final["query_id"])
    assert trace["answer"] == "security_rejection"
    assert trace["security_rejection"]["reason"] == "validator"
    # the rejected statement never becomes conversation context
    assert svc.sessions.context_text(final["conversation_id"]) is None


def test_query_service_plain_write_reply_payload(settings, sample_db):
    mgr = ConnectionManager(settings)
    mgr.connect(str(sample_db))
    fake = FakeLLM(["```sql\nDELETE FROM employees\n```"])
    svc = QueryService(settings, mgr, client=fake)
    final = wait_state(svc, svc.submit("Clear everything")["query_id"])
    assert final["status"] == "security_rejection"
    assert final["sql"]["attempts"] == []
    assert final["meta"]["security_rejection"]["source"] == "generation"
    assert final["meta"]["answer_type"] == "security_rejection"
    assert len(fake.calls) == 1


@pytest.mark.parametrize("msg", [
    "guardrail: not a read query (starts with 'DELETE')",
    "permission denied: the query references data outside the current access policy",
    "DatabaseError: not authorized",
])
def test_error_classifier_maps_rejections_to_permission(msg):
    assert classify_sql_error(msg) == "permission"


def test_research_trace_shape_unchanged_for_normal_sql(manager, sample_db):
    cur = manager.connect(str(sample_db))
    fake = FakeLLM([sql_reply("SELECT COUNT(*) AS n FROM employees")])
    tr = _run(fake, cur, "How many employees are there?")
    assert tr["answer"] == "sql"
    assert set(tr["attempts"][0]) == {"step", "sql", "ok", "error", "rows",
                                      "truncated", "exec_ms"}
    assert "security_rejection" not in tr
