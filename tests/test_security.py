"""Executor security: keyword validation, SQLite authorizer, read-only URI, limits."""

from __future__ import annotations

import sqlite3

import pytest

from nl2sql.evaldata import connect_ro_file
from nl2sql.executor import GuardedExecutor, read_only_authorizer, validate_sql


@pytest.mark.parametrize("sql", [
    "SELECT 1",
    "select * from employees",
    "WITH x AS (SELECT 1 AS a) SELECT * FROM x",
    "SELECT count(*) FROM employees WHERE name = 'drop table'",  # literal only
    "SELECT name FROM employees -- ; delete from employees",
])
def test_validate_sql_allows_reads(sql):
    ok, err = validate_sql(sql)
    assert ok, err


@pytest.mark.parametrize("sql", [
    "",
    "DELETE FROM employees",
    "UPDATE employees SET salary = 1",
    "INSERT INTO employees (name) VALUES ('x')",
    "DROP TABLE employees",
    "ALTER TABLE employees ADD COLUMN x",
    "CREATE TABLE x (a)",
    "PRAGMA table_info(employees)",
    "ATTACH DATABASE 'x.db' AS x",
    "SELECT 1; DROP TABLE employees",
    "WITH x AS (SELECT 1) DELETE FROM employees",
    "WITH x AS (SELECT 1) INSERT INTO employees (name) VALUES ('x')",
    "VACUUM",
])
def test_validate_sql_blocks_writes(sql):
    ok, err = validate_sql(sql)
    assert not ok, f"should be blocked: {sql!r}"
    assert err


def test_authorizer_blocks_writes_even_without_validation(sample_db):
    con = connect_ro_file(sample_db)
    con.execute("PRAGMA query_only = ON")
    con.set_authorizer(read_only_authorizer)
    try:
        assert con.execute("SELECT count(*) FROM employees").fetchone()[0] == 5
        for bad in [
            "INSERT INTO employees (name) VALUES ('x')",
            "UPDATE employees SET salary = 1",
            "DELETE FROM employees",
            "CREATE TABLE x (a)",
            "PRAGMA table_info(employees)",
        ]:
            with pytest.raises(sqlite3.DatabaseError) as ei:
                con.execute(bad)
            assert "authorized" in str(ei.value).lower() or "readonly" in str(ei.value).lower()
    finally:
        con.close()


def test_ro_uri_refuses_writes_without_authorizer(sample_db):
    con = connect_ro_file(sample_db)
    try:
        with pytest.raises(sqlite3.OperationalError):
            con.execute("INSERT INTO employees (name) VALUES ('x')")
    finally:
        con.close()


def test_executor_select_and_limits(sample_db):
    before = sample_db.read_bytes()
    ex = GuardedExecutor(max_rows=2, timeout_s=2.0)
    r = ex.run_path(sample_db, "SELECT id, name FROM employees ORDER BY id")
    assert r.ok and r.columns == ["id", "name"]
    assert r.n_rows == 2 and r.truncated is True
    assert r.rows == [(1, "Alice"), (2, "Bob")]

    r2 = ex.run_path(sample_db, "SELECT count(*) FROM employees")
    assert r2.ok and r2.rows == [(5,)] and r2.truncated is False

    r3 = ex.run_path(sample_db, "SELECT * FROM employees WHERE 1 = 0")
    assert r3.ok and r3.n_rows == 0 and r3.truncated is False

    assert sample_db.read_bytes() == before


def test_executor_blocks_writes_and_reports_errors(sample_db):
    ex = GuardedExecutor(max_rows=10, timeout_s=2.0)
    for bad in ["DELETE FROM employees",
                "SELECT 1; DROP TABLE employees",
                "WITH x AS (SELECT 1) DELETE FROM employees"]:
        r = ex.run_path(sample_db, bad)
        assert not r.ok and r.error and "guardrail" in r.error
    r = ex.run_path(sample_db, "SELECT nope FROM employees")
    assert not r.ok and "no such column" in r.error.lower()
    r = ex.run_path(sample_db, "SELECT * FROM missing_table")
    assert not r.ok and "no such table" in r.error.lower()


def test_executor_timeout_interrupts_runaway_query(sample_db):
    ex = GuardedExecutor(max_rows=10, timeout_s=0.05)
    r = ex.run_path(
        sample_db,
        "WITH RECURSIVE cnt(x) AS (SELECT 1 UNION ALL SELECT x+1 FROM cnt "
        "WHERE x < 100000000) SELECT count(*) FROM cnt")
    assert not r.ok
    assert "interrupt" in (r.error or "").lower()


def test_guarded_write_is_never_repaired_into_a_runnable_query():
    # A guardrail rejection is final for that attempt; validate_sql never
    # returns True for the write forms, regardless of casing/spacing.
    for sql in ["delete from employees", "  DeLeTe FROM employees",
                "WITH a AS (SELECT 1) UPDATE employees SET salary=0"]:
        ok, _ = validate_sql(sql)
        assert ok is False
