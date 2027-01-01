"""R11-002: SQLite views are first-class schema objects (catalog, render, link, run)."""

from __future__ import annotations

from conftest import FakeLLM, create_views_db, sql_reply
from nl2sql.agent import Agent
from nl2sql.app.query_service import PathExecutor
from nl2sql.catalog import build_catalog_conn, render_schema
from nl2sql.evaldata import connect_ro_file
from nl2sql.linker import build_index, rank_tables


def _view_db(tmp_path):
    return create_views_db(tmp_path / "dbs" / "views.db")


def test_catalog_discovers_tables_and_views_without_view_stats(tmp_path):
    db = _view_db(tmp_path)
    con = connect_ro_file(db)
    cat = build_catalog_conn(con, "views")
    con.close()
    by = {t["name"]: t for t in cat["tables"]}
    assert set(by) == {"t_001", "regional_sales"}          # broken_view skipped
    assert by["t_001"].get("type", "table") == "table"     # base tables keep old shape
    assert "type" not in by["t_001"]
    view = by["regional_sales"]
    assert view["type"] == "view" and view["row_count"] is None
    assert [c["name"] for c in view["columns"]] == ["region", "total"]
    assert all(c.get("values") == [] and c.get("distinct") is None for c in view["columns"])
    assert view["fks"] == [] and view["sample_rows"] == []
    # the broken view is skipped with a warning, not a crash
    assert any("broken_view" in w for w in cat.get("warnings", []))
    # no invented relationships for the view
    assert all(e["left"].split(".")[0] != "regional_sales"
               and e["right"].split(".")[0] != "regional_sales"
               for e in cat["join_graph"])


def test_internal_sqlite_objects_stay_excluded(tmp_path):
    db = tmp_path / "dbs" / "auto.db"
    db.parent.mkdir(parents=True)
    import sqlite3
    con = sqlite3.connect(db)
    con.executescript("CREATE TABLE t (id INTEGER PRIMARY KEY AUTOINCREMENT, v TEXT);"
                      "INSERT INTO t (v) VALUES ('a');"
                      "CREATE INDEX ix ON t(v);")
    con.commit()
    con.close()
    con = connect_ro_file(db)
    cat = build_catalog_conn(con, "auto")
    con.close()
    names = [t["name"] for t in cat["tables"]]
    assert names == ["t"]
    assert not any(n.startswith("sqlite_") for n in names)


def test_render_marks_view_and_omits_table_stats():
    cat = {"db_id": "x", "tables": [
        {"name": "t", "row_count": 3, "columns": [
            {"name": "id", "type": "INTEGER", "pk": True, "notnull": False, "kind": "numeric",
             "values": [], "min": 1, "max": 3, "date_format": None}],
         "fks": [], "sample_rows": []},
        {"name": "v", "type": "view", "row_count": None, "columns": [
            {"name": "region", "type": "TEXT", "pk": False, "notnull": False, "kind": "text",
             "values": [], "min": None, "max": None, "date_format": None}],
         "fks": [], "sample_rows": []},
    ], "join_graph": []}
    out = render_schema(cat)
    assert "TABLE t (rows=3)" in out
    assert "VIEW v (read-only view; rows unknown)" in out
    assert "VIEW v (rows=" not in out
    assert "  region TEXT" in out


def test_linker_retrieves_view_for_relevant_question(tmp_path):
    db = _view_db(tmp_path)
    con = connect_ro_file(db)
    cat = build_catalog_conn(con, "views")
    con.close()
    rk = rank_tables("What are the regional sales total by region?",
                     cat, index=build_index(cat))
    top = [name for name, _ in rk["ranking"][:3]]
    assert "regional_sales" in top, rk["ranking"]


def test_agent_generates_and_executes_readonly_view_query(tmp_path):
    db = _view_db(tmp_path)
    before = db.read_bytes()
    from conftest import make_settings
    from nl2sql.app.db_manager import ConnectionManager
    settings = make_settings(tmp_path)
    cur = ConnectionManager(settings).connect(str(db))
    fake = FakeLLM([sql_reply(
        "SELECT region, total FROM regional_sales ORDER BY region")])
    agent = Agent(client=fake, executor=PathExecutor(db, max_rows=100, timeout_s=2.0),
                  k_tables=3, max_repairs=2)
    tr = agent.run({"id": "v1", "db_id": "views",
                    "question": "What are the regional sales totals by region?"},
                   catalog=cur.catalog, capture_rows=True)
    assert tr["answer"] == "sql", tr
    assert tr["final_sql"].startswith("SELECT region, total FROM regional_sales")
    assert tr["result_columns"] == ["region", "total"]
    assert tr["result_rows"] == [["North", 150.0], ["South", 80.0]]
    assert "regional_sales" in tr["linked_tables"]
    assert db.read_bytes() == before          # source never modified


def test_query_service_view_question_end_to_end(tmp_path):
    from conftest import make_settings, wait_state
    from nl2sql.app.db_manager import ConnectionManager
    from nl2sql.app.query_service import QueryService
    db = _view_db(tmp_path)
    settings = make_settings(tmp_path)
    mgr = ConnectionManager(settings)
    cur = mgr.connect(str(db))
    assert cur.summary["tables"] == 1 and cur.summary["views"] == 1
    fake = FakeLLM([sql_reply("SELECT region, total FROM regional_sales ORDER BY region")])
    svc = QueryService(settings, mgr, client=fake)
    final = wait_state(svc, svc.submit("What are the total sales by region?")["query_id"])
    assert final["status"] == "completed"
    assert final["answer"]["rows"] == [["North", 150.0], ["South", 80.0]]
    assert "regional_sales" in final["meta"]["linked_tables"]
