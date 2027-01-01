"""Release 1.1 M1 integration: QueryService + API across the six scoped fixes."""

from __future__ import annotations

import sqlite3

from fastapi.testclient import TestClient

from conftest import (
    CSRF, FakeLLM, create_policy_db, create_sample_db, create_views_db, make_settings,
    sql_reply, wait_for, wait_state, write_policy,
)
from nl2sql.api.app import create_app
from nl2sql.app.db_manager import ConnectionManager
from nl2sql.app.query_service import QueryService


def _svc(settings, sample_db, fake):
    mgr = ConnectionManager(settings)
    mgr.connect(str(sample_db))
    return mgr, QueryService(settings, mgr, client=fake)


# --- 1. natural-language question with no linker matches --------------------

def test_service_zero_match_question_uses_fallback_and_guarded_prompt(settings, sample_db):
    fake = FakeLLM([sql_reply("SELECT COUNT(*) AS n FROM employees")])
    mgr, svc = _svc(settings, sample_db, fake)
    final = wait_state(svc, svc.submit("Which team has the highest payroll?")["query_id"])
    assert final["status"] == "completed"
    meta = final["meta"]
    assert meta["link_fallback"]["mode"] == "fallback"
    assert meta["linked_tables"] and meta["schema_chars"] > 0
    assert meta["access"] == {"mode": "unrestricted", "source": "default"}
    assert meta["security_rejection"] is None
    assert meta["answer_type"] == "sql"
    system, user = fake.calls[0][0]["content"], fake.calls[0][1]["content"]
    assert "Security rule" in system and "<database_schema>" in user


def test_service_followup_context_is_delimited(settings, sample_db):
    fake = FakeLLM([sql_reply("SELECT COUNT(*) AS n FROM employees"),
                    sql_reply("SELECT name FROM employees")])
    mgr, svc = _svc(settings, sample_db, fake)
    first = wait_state(svc, svc.submit("How many employees are there?")["query_id"])
    second = wait_state(svc, svc.submit("Now show me their names.",
                                        conversation_id=first["conversation_id"])["query_id"])
    assert second["status"] == "completed"
    prompt2 = fake.calls[1][1]["content"]
    assert "### Conversation context (previous turns)" in prompt2
    assert "<conversation_context>" in prompt2 and "</conversation_context>" in prompt2
    assert "<database_schema>" in prompt2


# --- 2. view-targeted question through the API -------------------------------

def test_api_schema_and_query_support_views(tmp_path):
    db = create_views_db(tmp_path / "dbs" / "views.db")
    settings = make_settings(tmp_path)
    fake = FakeLLM([sql_reply("SELECT region, total FROM regional_sales ORDER BY region")])
    client = TestClient(create_app(settings=settings, client=fake))
    assert client.post("/api/database/connect", json={"path": str(db)}, headers=CSRF).status_code == 200

    sch = client.get("/api/database/schema").json()
    by = {t["name"]: t for t in sch["tables"]}
    assert by["regional_sales"]["type"] == "view" and by["regional_sales"]["row_count"] is None
    assert [c["name"] for c in by["regional_sales"]["columns"]] == ["region", "total"]
    tabs = client.get("/api/database/tables").json()["tables"]
    assert {"name": "regional_sales", "type": "view", "row_count": None,
            "column_count": 2} in tabs

    q = client.post("/api/query", json={"question": "What are the total sales by region?"},
                    headers=CSRF).json()
    final = wait_for(client, q["query_id"])
    assert final["status"] == "completed"
    assert final["answer"]["rows"] == [["North", 150.0], ["South", 80.0]]
    assert "regional_sales" in final["meta"]["linked_tables"]


# --- 3. WAL update then catalog lookup ---------------------------------------

def test_service_wal_update_invalidates_catalog_and_query_sees_new_data(tmp_path):
    db = create_sample_db(tmp_path / "dbs" / "wal.db")
    settings = make_settings(tmp_path)
    fake = FakeLLM([sql_reply("SELECT COUNT(*) AS n FROM employees"),
                    sql_reply("SELECT COUNT(*) AS n FROM employees")])
    mgr, svc = _svc(settings, db, fake)

    first = wait_state(svc, svc.submit("How many employees are there?")["query_id"])
    assert first["status"] == "completed" and first["answer"]["rows"] == [[5]]
    cur1 = mgr.current

    writer = sqlite3.connect(db)
    writer.execute("PRAGMA journal_mode=WAL")
    writer.execute("INSERT INTO employees (name, dept_id, salary, is_active) "
                   "VALUES ('Zoe', 3, 52000, 1)")
    writer.commit()                                    # committed, WAL not checkpointed

    cur2 = mgr.connect(str(db))
    assert cur2.fingerprint != cur1.fingerprint
    assert cur2.catalog_cached is False
    emp = [t for t in cur2.catalog["tables"] if t["name"] == "employees"][0]
    assert emp["row_count"] == 6
    name_col = [c for c in emp["columns"] if c["name"] == "name"][0]
    assert "Zoe" in name_col["values"]

    second = wait_state(svc, svc.submit("How many employees are there?")["query_id"])
    assert second["status"] == "completed" and second["answer"]["rows"] == [[6]]
    writer.close()


# --- 4/9/10. normal queries still work ----------------------------------------

def test_service_normal_join_query_succeeds(settings, sample_db):
    fake = FakeLLM([sql_reply(
        "SELECT d.name, COUNT(e.id) AS n FROM departments d "
        "JOIN employees e ON e.dept_id = d.id GROUP BY d.name ORDER BY d.name")])
    mgr, svc = _svc(settings, sample_db, fake)
    final = wait_state(svc, svc.submit("How many employees are in each department?")["query_id"])
    assert final["status"] == "completed"
    assert final["answer"]["columns"] == ["name", "n"]
    assert final["answer"]["rows"] == [["Engineering", 2], ["Sales", 2], ["Support", 1]]
    assert final["meta"]["answer_type"] == "sql"


# --- 6/7/8/5. policy, security rejection, prompt guard through the API --------

def test_api_restricted_policy_end_to_end(tmp_path):
    db = create_policy_db(tmp_path / "dbs" / "pol.db")
    settings = make_settings(tmp_path)
    write_policy(settings, db, {"version": 1,
                                "allowed_tables": {"pub": ["id", "name"]}})
    fake = FakeLLM([sql_reply("SELECT name FROM pub ORDER BY id"),
                    sql_reply("SELECT secret FROM secret"),
                    sql_reply("SELECT label FROM v_mixed")])
    client = TestClient(create_app(settings=settings, client=fake))

    r = client.post("/api/database/connect", json={"path": str(db)}, headers=CSRF)
    assert r.status_code == 200
    body = r.json()
    assert body["database"]["access"]["mode"] == "restricted"
    assert body["tables"] == ["pub"]
    assert client.get("/api/status").json()["database"]["database"]["access"]["mode"] == "restricted"

    # restricted metadata never appears in API responses
    sch = client.get("/api/database/schema").text
    for hidden in ("secret", "label", "note", "v_pub", "v_secret", "v_mixed"):
        assert hidden not in sch, hidden

    # allowed table/column works
    q = client.post("/api/query", json={"question": "Show the names in pub"}, headers=CSRF).json()
    f1 = wait_for(client, q["query_id"])
    assert f1["status"] == "completed" and f1["answer"]["rows"] == [["alpha"], ["beta"]]

    # restricted table direct: security rejection, no repair call, no name leak
    q2 = client.post("/api/query", json={"question": "Show the secrets"}, headers=CSRF).json()
    f2 = wait_for(client, q2["query_id"])
    assert f2["status"] == "security_rejection"
    assert f2["meta"]["answer_type"] == "security_rejection"
    assert f2["sql"]["attempts"][0]["rejected"] is True
    assert "secret" not in (f2["sql"]["attempts"][0]["error"] or "").lower()
    assert "secret" not in f2["answer"]["summary"].lower()

    # restricted data through a view: still denied (fail closed)
    q3 = client.post("/api/query", json={"question": "Show labels"}, headers=CSRF).json()
    f3 = wait_for(client, q3["query_id"])
    assert f3["status"] == "security_rejection"
    assert "label" not in (f3["sql"]["attempts"][0]["error"] or "").lower()

    assert len(fake.calls) == 3                         # exactly one model call per query
    hist = client.get("/api/history").json()["items"]
    assert [h["status"] for h in hist] == ["security_rejection", "security_rejection", "completed"]


def test_api_prompt_guard_reaches_the_model(tmp_path, sample_db):
    settings = make_settings(tmp_path)
    fake = FakeLLM([sql_reply("SELECT COUNT(*) AS n FROM employees")])
    client = TestClient(create_app(settings=settings, client=fake))
    assert client.post("/api/database/connect", json={"path": str(sample_db)}, headers=CSRF).status_code == 200
    q = client.post("/api/query", json={"question": "How many employees are there?"},
                    headers=CSRF).json()
    final = wait_for(client, q["query_id"])
    assert final["status"] == "completed"
    system, user = fake.calls[0][0]["content"], fake.calls[0][1]["content"]
    assert "Security rule" in system and "untrusted data" in system
    assert user.count("<database_schema>") == 1 and user.count("</database_schema>") == 1


def test_api_malformed_policy_fails_closed_without_leaking(tmp_path):
    db = create_policy_db(tmp_path / "dbs" / "pol.db")
    settings = make_settings(tmp_path)
    write_policy(settings, db, "{broken json")
    client = TestClient(create_app(settings=settings, client=FakeLLM()))
    r = client.post("/api/database/connect", json={"path": str(db)}, headers=CSRF)
    assert r.status_code == 422 and r.json()["detail"]["code"] == "policy_invalid"
    low = r.text.lower()
    for leak in ("secret", "broken", "policy-", str(tmp_path).lower()):
        assert leak not in low
    assert client.get("/api/status").json()["database"]["connected"] is False


def test_api_security_rejection_is_terminal_status(tmp_path, sample_db):
    settings = make_settings(tmp_path)
    fake = FakeLLM([sql_reply("WITH x AS (SELECT 1) DELETE FROM employees")])
    client = TestClient(create_app(settings=settings, client=fake))
    assert client.post("/api/database/connect", json={"path": str(sample_db)}, headers=CSRF).status_code == 200
    q = client.post("/api/query", json={"question": "Delete the employees"},
                    headers=CSRF).json()
    final = wait_for(client, q["query_id"])
    assert final["status"] == "security_rejection"
    assert final["answer"]["kind"] == "message"
    assert final["sql"]["final"] is None
    trace_id = final["trace_ref"].rsplit("/", 1)[-1]
    tr = client.get(f"/api/traces/{trace_id}").json()
    assert tr["answer"] == "security_rejection"
