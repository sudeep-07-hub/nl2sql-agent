"""Connection manager: path policy, validation, catalog lifecycle, sanitised schema."""

from __future__ import annotations

import sqlite3

import pytest

from nl2sql.app.db_manager import (
    DbNotFound, NoDatabase, NotSqlite, PathNotAllowed,
)


def test_connect_returns_readonly_metadata(manager, sample_db):
    cur = manager.connect(str(sample_db))
    assert cur.name == "shop.db"
    assert cur.path == sample_db.resolve()
    st = manager.status()
    assert st["connected"] is True
    assert st["database"]["read_only"] is True
    assert st["database"]["summary"]["tables"] == 3
    assert cur.catalog_cached is False


def test_tables_and_schema_are_sanitized(manager, sample_db):
    manager.connect(str(sample_db))
    tabs = {t["name"]: t for t in manager.tables()}
    assert tabs["employees"]["row_count"] == 5
    assert tabs["employees"]["column_count"] == 5
    sch = manager.schema()
    emp = [t for t in sch["tables"] if t["name"] == "employees"][0]
    cols = {c["name"]: c for c in emp["columns"]}
    assert cols["dept_id"]["fk"]["table"] == "departments"
    # no value dictionaries, stats or sample rows leak into the UI payload
    assert "values" not in cols["name"]
    assert "sample_rows" not in emp
    assert "sample_rows" not in str(sch)
    assert "Alice" not in str(sch)


def test_rejects_paths_outside_allowed_roots(tmp_path, manager):
    outside = tmp_path / "elsewhere.db"
    con = sqlite3.connect(outside)
    con.execute("CREATE TABLE t (a)")
    con.commit()
    con.close()
    with pytest.raises(PathNotAllowed):
        manager.connect(str(outside))


def test_rejects_missing_file(manager, tmp_path):
    with pytest.raises(DbNotFound):
        manager.connect(str(tmp_path / "dbs" / "nope.db"))


def test_rejects_non_sqlite_file(manager, tmp_path):
    p = tmp_path / "dbs" / "notes.db"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text("this is not a database")
    with pytest.raises(NotSqlite):
        manager.connect(str(p))


def test_rejects_directory_and_empty_path(manager, tmp_path):
    d = tmp_path / "dbs" / "folder.db"
    d.mkdir(parents=True)
    with pytest.raises(DbNotFound):
        manager.connect(str(d))
    with pytest.raises(PathNotAllowed):
        manager.connect("   ")


def test_catalog_reused_then_rebuilt_after_change(manager, sample_db):
    cur1 = manager.connect(str(sample_db))
    assert cur1.catalog_cached is False
    cur2 = manager.connect(str(sample_db))
    assert cur2.catalog_cached is True
    assert cur2.fingerprint == cur1.fingerprint

    con = sqlite3.connect(sample_db)
    con.execute("INSERT INTO employees (name, dept_id, salary, is_active) "
                "VALUES ('Zoe', 3, 50000, 1)")
    con.commit()
    con.close()

    cur3 = manager.connect(str(sample_db))
    assert cur3.fingerprint != cur1.fingerprint
    assert cur3.catalog_cached is False
    emp = [t for t in cur3.catalog["tables"] if t["name"] == "employees"][0]
    assert emp["row_count"] == 6


def test_disconnect_and_require(manager, sample_db):
    manager.connect(str(sample_db))
    manager.disconnect()
    assert manager.status()["connected"] is False
    with pytest.raises(NoDatabase):
        manager.tables()
    with pytest.raises(NoDatabase):
        manager.schema()


def test_source_database_is_never_modified(manager, sample_db, tmp_path):
    before = sample_db.read_bytes()
    manager.connect(str(sample_db))
    manager.schema()
    manager.tables()
    manager.disconnect()
    assert sample_db.read_bytes() == before
