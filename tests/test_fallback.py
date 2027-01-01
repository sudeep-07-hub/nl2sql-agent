"""R11-001: deterministic linker fallback when lexical retrieval finds nothing."""

from __future__ import annotations

import sqlite3

from conftest import FakeLLM, sql_reply, wait_state, write_policy
from nl2sql.agent import Agent
from nl2sql.app.db_manager import ConnectionManager
from nl2sql.app.query_service import PathExecutor, QueryService
from nl2sql.catalog import render_schema
from nl2sql.linker import fallback_tables

ITEM = {"id": "fb", "db_id": "shop", "question": "", "complexity": None,
        "unanswerable": False}


def _agent(fake, cur) -> Agent:
    return Agent(client=fake, executor=PathExecutor(cur.path, max_rows=100, timeout_s=2.0),
                 k_tables=3, max_repairs=2)


def _run(fake, cur, question):
    # Product-path run: QueryService always passes link_fallback=True explicitly.
    item = dict(ITEM, question=question)
    return _agent(fake, cur).run(item, catalog=cur.catalog, capture_rows=True,
                                 link_fallback=True)


def test_zero_overlap_questions_get_nonempty_schema(manager, sample_db):
    cur = manager.connect(str(sample_db))
    for q in ["Which team has the highest payroll?",
              "How much money does the company spend?",
              "Give me a summary of everything."]:
        fake = FakeLLM([sql_reply("SELECT COUNT(*) AS n FROM employees")])
        tr = _run(fake, cur, q)
        assert tr["linked_tables"], (q, tr["linked_tables"])
        assert tr["schema_chars"] > 0
        assert tr["link_fallback"] and tr["link_fallback"]["mode"] == "fallback"
        assert tr["link_fallback"]["reason"] == "no_lexical_match"
        user = fake.calls[0][1]["content"]
        assert "### Database schema" in user
        assert any(t in user for t in tr["linked_tables"])
        assert tr["answer"] == "sql"


def test_normal_ranking_is_preserved_and_fallback_not_flagged(manager, sample_db):
    cur = manager.connect(str(sample_db))
    expected, _ = _agent(FakeLLM(), cur).link_with(
        "How many employees are there?", cur.catalog)
    fake = FakeLLM([sql_reply("SELECT COUNT(*) AS n FROM employees")])
    tr = _run(fake, cur, "How many employees are there?")
    assert tr["linked_tables"] == expected
    assert tr["linked_tables"][0] == "employees"
    assert tr["link_fallback"] is None
    assert tr["link_scores"]


def test_fallback_is_deterministic_and_bounded(manager, sample_db):
    cur = manager.connect(str(sample_db))
    a = fallback_tables(cur.catalog, k=3)
    b = fallback_tables(cur.catalog, k=3)
    assert a == b and 1 <= len(a) <= 3
    # most connected object first (employees has two FK edges), then row count, name
    assert a[0] == "employees"
    assert fallback_tables({"db_id": "x", "tables": [], "join_graph": []}) == []


def test_fallback_respects_access_policy(manager, sample_db, settings):
    write_policy(settings, sample_db, {"version": 1,
                                       "allowed_tables": {"departments": "*"}})
    cur = manager.connect(str(sample_db))
    fake = FakeLLM([sql_reply("SELECT name FROM departments")])
    tr = _run(fake, cur, "Which team has the highest payroll?")
    assert tr["linked_tables"] == ["departments"]
    assert tr["link_fallback"]["mode"] == "fallback"
    prompt = fake.calls[0][1]["content"]
    assert "departments" in prompt
    for hidden in ("employees", "orders", "salary"):
        assert hidden not in prompt


def test_empty_database_gives_no_schema_objects(manager, tmp_path):
    db = tmp_path / "dbs" / "empty.db"
    db.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(db)
    con.execute("CREATE TABLE placeholder (x INTEGER)")
    con.execute("DROP TABLE placeholder")
    con.commit()
    con.close()
    cur = manager.connect(str(db))
    assert cur.catalog["tables"] == []
    fake = FakeLLM([sql_reply("SELECT 1")])
    tr = _run(fake, cur, "How many employees are there?")
    assert tr["answer"] == "no_schema_objects"
    assert tr["linked_tables"] == [] and tr["schema_chars"] == 0
    assert fake.calls == []                    # no model call without a schema


def test_restricted_deny_all_gives_no_schema_objects(manager, sample_db, settings):
    write_policy(settings, sample_db, {"version": 1, "allowed_tables": {}})
    cur = manager.connect(str(sample_db))
    assert cur.catalog["tables"] == []
    fake = FakeLLM([sql_reply("SELECT 1")])
    tr = _run(fake, cur, "How many employees are there?")
    assert tr["answer"] == "no_schema_objects"
    assert fake.calls == []


def test_research_default_keeps_legacy_no_fallback_behaviour(manager, sample_db):
    """Agent.run() default (link_fallback=False) must keep research behaviour exact."""
    cur = manager.connect(str(sample_db))
    fake = FakeLLM([sql_reply("SELECT COUNT(*) AS n FROM employees")])
    item = dict(ITEM, question="Which team has the highest payroll?")
    tr = _agent(fake, cur).run(item, catalog=cur.catalog, capture_rows=True)
    assert tr["linked_tables"] == []
    assert tr["link_scores"] == {}
    assert tr["schema_chars"] == 0
    assert tr["link_fallback"] is None           # no fallback without opting in
    assert len(fake.calls) == 1                  # legacy: empty schema still goes to the model
    assert tr["answer"] == "sql"


def _toy_table(name, cols, rows, values=()):
    col = lambda c: {"name": c, "type": "TEXT", "kind": "text", "pk": False,
                     "notnull": False, "values": list(values), "min": None, "max": None,
                     "date_format": None, "distinct": None, "nulls": None}
    return {"name": name, "type": "table", "row_count": rows,
            "columns": [col(c) for c in cols], "fks": [], "sample_rows": []}


def test_fallback_schema_budget_is_strict():
    cat = {"db_id": "toy", "join_graph": [],
           "tables": [_toy_table("t1", ["a"], 1), _toy_table("t2", ["a"], 1),
                      _toy_table("t3", ["a"], 1)]}
    one = render_schema(cat, tables=["t1"], include_values=True, include_samples=False)
    two = render_schema(cat, tables=["t1", "t2"], include_values=True, include_samples=False)
    assert fallback_tables(cat, k=3, max_chars=len(one)) == ["t1"]       # exactly at budget
    assert fallback_tables(cat, k=3, max_chars=len(one) - 1) == []       # first exceeds -> none
    assert fallback_tables(cat, k=3, max_chars=len(two)) == ["t1", "t2"]  # exactly at budget
    assert fallback_tables(cat, k=3, max_chars=len(two) - 1) == ["t1"]   # third skipped


def test_fallback_skips_oversized_first_candidate_and_never_truncates():
    big = _toy_table("t_big", [f"column_{i}" for i in range(8)], 5)
    small = _toy_table("t_small", ["a"], 1)
    cat = {"db_id": "toy", "join_graph": [], "tables": [big, small]}
    size_small = len(render_schema(cat, tables=["t_small"], include_values=True,
                                   include_samples=False))
    # t_big sorts first (row_count 5 > 1) but does not fit: skipped, t_small fits
    assert fallback_tables(cat, k=3, max_chars=size_small) == ["t_small"]
    assert fallback_tables(cat, k=3, max_chars=size_small - 1) == []
    picked = fallback_tables(cat, k=3, max_chars=size_small)
    rendered = render_schema(cat, tables=picked, include_values=True, include_samples=False)
    assert len(rendered) <= size_small


def test_fallback_budget_overflow_gives_controlled_no_schema_state(manager, sample_db):
    values = [f"value-{i}-" + "x" * 50 for i in range(20)]
    huge = _toy_table("huge", [f"c{i}" for i in range(12)], 2, values=values)
    cat = {"db_id": "toy", "join_graph": [], "tables": [huge]}
    from nl2sql.linker import FALLBACK_SCHEMA_BUDGET
    assert len(render_schema(cat, tables=["huge"], include_values=True,
                             include_samples=False)) > FALLBACK_SCHEMA_BUDGET
    cur = manager.connect(str(sample_db))
    fake = FakeLLM([sql_reply("SELECT 1")])
    ag = _agent(fake, cur)
    tables, scores, fb = ag._link("zzzz qqqq", cat, None, allow_fallback=True)
    assert tables == [] and scores == {}
    assert fb == {"mode": "none", "reason": "no_candidate_within_schema_budget"}
    item = dict(ITEM, question="zzzz qqqq")
    tr = ag.run(item, catalog=cat, capture_rows=True, link_fallback=True)
    assert tr["answer"] == "no_schema_objects"
    assert tr["link_fallback"]["mode"] == "none"
    assert fake.calls == []


def test_query_service_maps_no_schema_objects(settings, sample_db):
    write_policy(settings, sample_db, {"version": 1, "allowed_tables": {}})
    mgr = ConnectionManager(settings)
    mgr.connect(str(sample_db))
    fake = FakeLLM([sql_reply("SELECT 1")])
    svc = QueryService(settings, mgr, client=fake)
    final = wait_state(svc, svc.submit("How many employees are there?")["query_id"])
    assert final["status"] == "cannot_answer"
    assert final["meta"]["answer_type"] == "no_schema_objects"
    assert "no accessible tables or views" in final["answer"]["summary"]
    assert final["sql"]["validation"] == "not_executed"
    assert fake.calls == []
