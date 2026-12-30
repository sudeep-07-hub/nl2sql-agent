"""Product acceptance: the full user journey through the HTTP API (mock LLM)."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from conftest import CSRF, FakeLLM, sql_reply, wait_for
from nl2sql.api.app import create_app


@pytest.fixture
def client_with_script(settings):
    fake = FakeLLM(replies=[
        sql_reply("SELECT name, salary FROM employees ORDER BY salary DESC LIMIT 3"),
        sql_reply("SELECT name, salary FROM employees WHERE is_active = 1 "
                  "ORDER BY salary DESC LIMIT 3"),
    ])
    return TestClient(create_app(settings=settings, client=fake)), fake


def test_full_user_journey(client_with_script, sample_db):
    client, fake = client_with_script

    # 1. launch / health / model status
    assert client.get("/api/health").json()["status"] == "ok"
    ms = client.get("/api/model/status").json()
    assert ms["ollama_reachable"] is True

    # 2. connect
    r = client.post("/api/database/connect", json={"path": str(sample_db)}, headers=CSRF)
    assert r.status_code == 200
    db = r.json()
    assert db["connected"] and db["database"]["read_only"] is True
    assert db["database"]["name"] == "shop.db"

    # 3. inspect schema
    status = client.get("/api/database/status").json()
    assert status["connected"] is True
    sch = client.get("/api/database/schema").json()
    emp = [t for t in sch["tables"] if t["name"] == "employees"][0]
    assert {c["name"] for c in emp["columns"]} >= {"id", "name", "salary", "dept_id"}

    # 4. ask a question → 202 → poll
    r = client.post("/api/query", json={"question": "Show the top 3 paid employees"},
                    headers=CSRF)
    assert r.status_code == 202
    q1 = r.json()
    final1 = wait_for(client, q1["query_id"])
    assert final1["status"] == "completed"
    assert final1["answer"]["kind"] == "table"
    assert final1["answer"]["columns"] == ["name", "salary"]
    assert final1["answer"]["rows"][0] == ["Alice", 90000.0]
    assert final1["answer"]["row_count"] == 3
    assert "SELECT name, salary FROM employees" in final1["sql"]["final"]
    assert final1["sql"]["attempts"][0]["ok"] is True
    assert final1["meta"]["database"]["name"] == "shop.db"

    # 5. inspect SQL + trace
    tr = client.get(final1["trace_ref"])
    assert tr.status_code == 200
    assert tr.json()["final_sql"] == final1["sql"]["final"]

    # 6. follow-up retains context
    r = client.post("/api/query", json={
        "question": "Now only the active ones",
        "conversation_id": q1["conversation_id"]}, headers=CSRF)
    assert r.status_code == 202
    final2 = wait_for(client, r.json()["query_id"])
    assert final2["status"] == "completed"
    prompt2 = fake.calls[-1][1]["content"]
    assert "### Conversation context (previous turns)" in prompt2
    assert "Show the top 3 paid employees" in prompt2
    assert "SELECT name, salary FROM employees ORDER BY salary DESC LIMIT 3" in prompt2
    assert "is_active = 1" in final2["sql"]["final"]

    # 7. history
    hist = client.get("/api/history").json()["items"]
    assert len(hist) == 2
    assert [h["question"] for h in hist] == ["Now only the active ones",
                                             "Show the top 3 paid employees"]
    assert all(h["status"] == "completed" and h["database"] == "shop.db" for h in hist)

    # 8. clear history only removes app data
    assert client.delete("/api/history", headers=CSRF).status_code == 200
    assert client.get("/api/history").json()["items"] == []
    assert sample_db.exists() and sample_db.stat().st_size > 0
