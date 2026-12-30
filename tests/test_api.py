"""API surface: contracts, guards (CSRF header, origin, loopback), query flow."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from conftest import CSRF, FakeLLM, sql_reply, wait_for
from nl2sql.api.app import CSRF_HEADER, CSRF_VALUE, create_app


@pytest.fixture
def client(settings):
    fake = FakeLLM([sql_reply("SELECT COUNT(*) AS n FROM employees")])
    return TestClient(create_app(settings=settings, client=fake))


def _connect(client, sample_db, headers=None):
    return client.post("/api/database/connect", json={"path": str(sample_db)},
                       headers=headers or CSRF)


def test_health_and_status(client):
    h = client.get("/api/health")
    assert h.status_code == 200 and h.json()["status"] == "ok"
    s = client.get("/api/status").json()
    assert s["database"]["connected"] is False
    assert s["app"]["version"] and s["limits"]["max_rows"] == 100
    assert s["model"]["configured"] == "qwen3:4b"


def test_csrf_header_required_for_state_changes(client, sample_db):
    r = client.post("/api/database/connect", json={"path": str(sample_db)})
    assert r.status_code == 400
    assert r.json()["detail"]["code"] == "missing_request_header"
    r = client.post("/api/database/connect", json={"path": str(sample_db)},
                    headers={CSRF_HEADER: "wrong"})
    assert r.status_code == 400
    r = client.post("/api/database/connect", json={"path": str(sample_db)},
                    headers={CSRF_HEADER: CSRF_VALUE})
    assert r.status_code == 200 and r.json()["connected"] is True


def test_origin_allowlist(client, sample_db):
    bad = {**CSRF, "Origin": "http://evil.example"}
    r = client.post("/api/database/connect", json={"path": str(sample_db)}, headers=bad)
    assert r.status_code == 403 and r.json()["detail"]["code"] == "forbidden_origin"
    ok = {**CSRF, "Origin": "http://localhost:5173"}
    r = client.post("/api/database/connect", json={"path": str(sample_db)}, headers=ok)
    assert r.status_code == 200


def test_disconnected_endpoints_return_409(client):
    r = client.post("/api/query", json={"question": "hi"}, headers=CSRF)
    assert r.status_code == 409 and r.json()["detail"]["code"] == "no_database"
    assert client.get("/api/database/schema").status_code == 409
    assert client.get("/api/database/tables").status_code == 409


def test_query_flow_history_and_trace(client, sample_db):
    assert _connect(client, sample_db).status_code == 200

    r = client.post("/api/query", json={"question": "How many employees are there?"},
                    headers=CSRF)
    assert r.status_code == 202
    q = r.json()
    assert q["query_id"].startswith("q-") and q["conversation_id"].startswith("c-")

    final = wait_for(client, q["query_id"])
    assert final["status"] == "completed"
    assert final["answer"]["rows"] == [[5]]
    assert final["sql"]["final"] == "SELECT COUNT(*) AS n FROM employees"

    sch = client.get("/api/database/schema").json()
    assert any(t["name"] == "employees" for t in sch["tables"])
    tabs = client.get("/api/database/tables").json()["tables"]
    assert {t["name"] for t in tabs} == {"departments", "employees", "orders"}

    tr = client.get(final["trace_ref"])
    assert tr.status_code == 200 and tr.json()["final_sql"]

    h = client.get("/api/history").json()["items"]
    assert len(h) == 1 and h[0]["question"].startswith("How many")

    r = client.delete("/api/history", headers=CSRF)
    assert r.status_code == 200 and r.json()["cleared"] is True
    assert client.get("/api/history").json()["items"] == []
    assert client.get(final["trace_ref"]).status_code == 404


def test_unknown_ids_are_404(client):
    assert client.get("/api/query/q-doesnotexist").status_code == 404
    r = client.post("/api/query/q-nope/cancel", headers=CSRF)
    assert r.status_code == 404 and r.json()["detail"]["code"] == "query_not_found"
    assert client.get("/api/traces/q-nope").status_code == 404


def test_invalid_body_is_422_with_detail(client, sample_db):
    r = client.post("/api/query", json={"question": ""}, headers=CSRF)
    assert r.status_code == 422
    assert r.json()["detail"]["code"] == "invalid_request"
    secret = client.post("/api/database/connect", json={"path": 123}, headers=CSRF)
    assert secret.status_code == 422


def test_model_status_endpoint(client):
    d = client.get("/api/model/status").json()
    assert d["configured_model"] == "qwen3:4b" and d["ollama_reachable"] is True
    assert d["model_available"] is True


def test_disconnect(client, sample_db):
    assert _connect(client, sample_db).status_code == 200
    r = client.post("/api/database/disconnect", headers=CSRF)
    assert r.status_code == 200 and r.json()["connected"] is False
    assert client.get("/api/status").json()["database"]["connected"] is False


def test_connect_rejects_bad_paths_with_structured_errors(client, tmp_path):
    # missing file inside an allowed root -> 404
    r = _connect(client, tmp_path / "dbs" / "missing.db")
    assert r.status_code == 404 and r.json()["detail"]["code"] == "database_not_found"
    # existing file outside the allowed roots -> 403, and no path echoed back
    outside = tmp_path / "outside.db"
    outside.write_bytes(b"SQLite format 3\x00" + b"\x00" * 100)
    r = _connect(client, outside)
    assert r.status_code == 403 and r.json()["detail"]["code"] == "path_not_allowed"
    assert str(tmp_path) not in r.text
    # non-SQLite file inside the root -> 422
    bad = tmp_path / "dbs" / "x.txt"
    bad.parent.mkdir(parents=True, exist_ok=True)
    bad.write_text("not sqlite")
    r = _connect(client, bad)
    assert r.status_code == 422 and r.json()["detail"]["code"] == "not_sqlite"
    assert str(tmp_path) not in r.text
