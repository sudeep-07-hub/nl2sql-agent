"""Shared fixtures: temp settings, a temp sample SQLite DB, a scripted fake LLM."""

from __future__ import annotations

import sqlite3
import sys
import threading
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from nl2sql.app.settings import Settings  # noqa: E402
from nl2sql.llm import LLMResponse  # noqa: E402

TERMINAL = {"completed", "cannot_answer", "failed", "cancelled"}
CSRF = {"X-Requested-With": "nl2sql-analyst"}


class FakeLLM:
    """Scripted stand-in for OllamaClient: no network, records every prompt."""

    def __init__(self, replies=None, default="", tags=None, tags_error=None, delay=0.0):
        self.replies = list(replies or [])
        self.default = default
        self.calls: list[list[dict]] = []
        self.model = "fake-model"
        self.tags_list = ["qwen3:4b"] if tags is None else tags
        self.tags_error = tags_error
        self.delay = delay
        self._lock = threading.Lock()

    def chat(self, messages, **overrides):  # noqa: ARG002
        with self._lock:
            self.calls.append(messages)
            reply = self.replies.pop(0) if self.replies else self.default
        if self.delay:
            time.sleep(self.delay)
        if isinstance(reply, Exception):
            raise reply
        meta = {"done_reason": "stop", "reasoning": ""}
        if isinstance(reply, dict):
            meta.update(reply.get("meta") or {})
            text = reply.get("text", "")
        else:
            text = reply
        return LLMResponse(text=text, model=self.model, prompt_tokens=11,
                           completion_tokens=7, latency_ms=1.0, cached=False, meta=meta)

    def tags(self):
        if self.tags_error:
            raise RuntimeError(self.tags_error)
        return list(self.tags_list)


def sql_reply(sql: str) -> str:
    return f"```sql\n{sql}\n```"


def make_settings(tmp_path: Path) -> Settings:
    return Settings(
        app_data_dir=tmp_path / "app",
        db_roots=[tmp_path / "dbs"],
        model="qwen3:4b",
        ollama_url="http://127.0.0.1:9",
        num_predict=64,
        max_rows=100,
        timeout_s=2.0,
        frontend_dist=tmp_path / "dist",
    )


def create_sample_db(path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(path)
    con.executescript(
        """
        CREATE TABLE departments (id INTEGER PRIMARY KEY, name TEXT NOT NULL);
        CREATE TABLE employees (
            id INTEGER PRIMARY KEY, name TEXT NOT NULL,
            dept_id INTEGER REFERENCES departments(id),
            salary REAL, is_active INTEGER);
        CREATE TABLE orders (
            id INTEGER PRIMARY KEY,
            employee_id INTEGER REFERENCES employees(id),
            amount REAL, status TEXT);
        INSERT INTO departments VALUES (1,'Engineering'),(2,'Sales'),(3,'Support');
        INSERT INTO employees VALUES
            (1,'Alice',1,90000.0,1),(2,'Bob',1,85000.0,1),(3,'Cara',2,70000.0,0),
            (4,'Dan',2,72000.0,1),(5,'Eve',3,60000.0,1);
        INSERT INTO orders VALUES
            (1,1,1200.5,'paid'),(2,1,300.0,'pending'),(3,2,450.0,'paid'),
            (4,3,999.0,'paid'),(5,4,50.0,'cancelled');
        """)
    con.commit()
    con.close()
    return path


@pytest.fixture
def settings(tmp_path):
    return make_settings(tmp_path)


@pytest.fixture
def sample_db(tmp_path) -> Path:
    return create_sample_db(tmp_path / "dbs" / "shop.db")


@pytest.fixture
def manager(settings):
    from nl2sql.app.db_manager import ConnectionManager
    return ConnectionManager(settings)


def wait_for(client, query_id: str, timeout: float = 10.0) -> dict:
    deadline = time.time() + timeout
    last = None
    while time.time() < deadline:
        r = client.get(f"/api/query/{query_id}")
        assert r.status_code == 200, r.text
        last = r.json()
        if last["status"] in TERMINAL:
            return last
        time.sleep(0.02)
    raise AssertionError(f"query did not finish in time: {last}")


def wait_state(service, query_id: str, timeout: float = 10.0) -> dict:
    deadline = time.time() + timeout
    last = None
    while time.time() < deadline:
        last = service.state(query_id)
        if last and last["status"] in TERMINAL:
            return last
        time.sleep(0.01)
    raise AssertionError(f"query did not finish in time: {last}")
