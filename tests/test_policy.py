"""R11-009: per-database table/column allow-list policy (schema, prompt, executor)."""

from __future__ import annotations

import json
import sqlite3

import pytest

from conftest import create_policy_db, make_settings, write_policy
from nl2sql.app.db_manager import ConnectionManager, PolicyInvalid
from nl2sql.app.settings import Settings
from nl2sql.executor import GuardedExecutor

FULL = {"version": 1, "allowed_tables": {"pub": ["id", "name"],
                                          "v_pub": ["id", "name"]}}
DENIED_ERROR = ("permission denied: the query references data outside "
                "the current access policy")


def _setup(tmp_path, policy_doc=None):
    db = create_policy_db(tmp_path / "dbs" / "pol.db")
    settings = make_settings(tmp_path)
    if policy_doc is not None:
        write_policy(settings, db, policy_doc)
    mgr = ConnectionManager(settings)
    return db, settings, mgr


# --- unrestricted compatibility mode ---------------------------------------

def test_default_unrestricted_mode_is_explicit_and_legacy_compatible(tmp_path):
    db, settings, mgr = _setup(tmp_path)
    cur = mgr.connect(str(db))
    assert cur.policy.mode == "unrestricted"
    assert cur.access == {"mode": "unrestricted", "source": "default"}
    assert {t["name"] for t in mgr.tables()} == {
        "pub", "secret", "v_pub", "v_secret", "v_mixed"}
    sch = mgr.schema()
    assert "secret" in json.dumps(sch) and "note" in json.dumps(sch)
    assert mgr.status()["database"]["access"]["mode"] == "unrestricted"
    # Release 1 behaviour: unrestricted catalog processing is unchanged
    pub = [t for t in cur.catalog["tables"] if t["name"] == "pub"][0]
    assert pub["sample_rows"] and any(c["name"] == "note" for c in pub["columns"])
    ex = GuardedExecutor(max_rows=20, timeout_s=2.0)
    assert ex.run_path(db, "SELECT secret FROM secret").ok


def test_global_restricted_default_without_policy_denies_everything(tmp_path):
    db = create_policy_db(tmp_path / "dbs" / "pol.db")
    settings = make_settings(tmp_path)
    settings.access_mode = "restricted"
    mgr = ConnectionManager(settings)
    cur = mgr.connect(str(db))
    assert cur.access["mode"] == "restricted" and cur.access["source"] == "config"
    assert cur.access.get("tables_allowed") == 0
    assert mgr.tables() == [] and cur.summary["tables"] == 0
    assert mgr.schema()["tables"] == []
    r = GuardedExecutor(access_policy=cur.policy).run_path(db, "SELECT * FROM pub")
    assert not r.ok and r.rejected and r.reject_reason == "access_policy"


def test_invalid_access_mode_setting_is_rejected(tmp_path):
    with pytest.raises(ValueError):
        Settings(app_data_dir=tmp_path / "app", db_roots=[tmp_path],
                 access_mode="whatever")


# --- restricted mode: schema, catalog, summary ------------------------------

def test_restricted_policy_filters_schema_catalog_and_summary(tmp_path):
    db, settings, mgr = _setup(tmp_path, FULL)
    cur = mgr.connect(str(db))
    assert cur.access["mode"] == "restricted" and cur.access["source"] == "file"
    tabs = mgr.tables()
    assert [t["name"] for t in tabs] == ["pub", "v_pub"]
    assert [t["type"] for t in tabs] == ["table", "view"]
    assert cur.summary["tables"] == 1 and cur.summary["views"] == 1
    assert cur.summary["rows"] is None                     # restricted: cardinality is unknown, never 0

    sch_text = json.dumps(mgr.schema())
    for hidden in ("secret", "label", "note", "v_secret", "v_mixed", "s-one"):
        assert hidden not in sch_text, hidden

    cat = cur.catalog
    pub = [t for t in cat["tables"] if t["name"] == "pub"][0]
    assert [c["name"] for c in pub["columns"]] == ["id", "name"]
    assert pub["sample_rows"] == []                       # no raw rows in restricted mode
    assert "public note" not in json.dumps(cat)
    view = [t for t in cat["tables"] if t["name"] == "v_pub"][0]
    assert view["type"] == "view" and view["sample_rows"] == []
    assert all("secret" not in e["left"] and "secret" not in e["right"]
               for e in cat["join_graph"])
    # restricted catalogs must not contain hidden value dictionaries
    assert '"note"' not in json.dumps(pub["columns"])
    assert "public note" not in json.dumps(pub["columns"])


# --- executor enforcement ----------------------------------------------------

def test_executor_enforces_table_and_column_policy(tmp_path):
    db, settings, mgr = _setup(tmp_path, FULL)
    cur = mgr.connect(str(db))
    ex = GuardedExecutor(max_rows=50, timeout_s=2.0, access_policy=cur.policy)

    # allowed
    assert ex.run_path(db, "SELECT name FROM pub ORDER BY id").rows == [("alpha",), ("beta",)]
    assert ex.run_path(db, "SELECT COUNT(*) FROM pub").rows == [(2,)]
    assert ex.run_path(db, "SELECT p.name FROM pub p WHERE p.id = 1").rows == [("alpha",)]
    assert ex.run_path(db, "SELECT name FROM pub WHERE id IN (SELECT id FROM pub)").ok
    assert ex.run_path(db, "SELECT name FROM v_pub ORDER BY id").rows == [("alpha",), ("beta",)]

    denied = [
        "SELECT * FROM secret",                                   # restricted table
        "SELECT secret FROM secret",
        "SELECT note FROM pub",                                   # restricted column
        "SELECT * FROM pub",                                      # star reads hidden column
        "SELECT p.name, s.label FROM pub p JOIN secret s ON p.id = s.id",   # join
        "SELECT name FROM pub WHERE id IN (SELECT id FROM secret)",         # subquery
        "SELECT (SELECT COUNT(*) FROM secret) FROM pub",                    # scalar subquery
        "SELECT name FROM (SELECT name, note FROM pub) AS sub",             # derived table
        "SELECT label FROM v_mixed",                              # view exposes restricted data
        "SELECT secret FROM v_secret",                            # view over restricted table
    ]
    for sql in denied:
        r = ex.run_path(db, sql)
        assert not r.ok, sql
        assert r.rejected is True and r.reject_reason == "access_policy", (sql, r)
        assert r.error == DENIED_ERROR, (sql, r.error)
        for leak in ("secret", "label", "note", "v_mixed", "v_secret"):
            assert leak not in r.error.lower(), (sql, leak)


def test_views_cannot_bypass_policy_fail_closed(tmp_path):
    # Policy allows the view but NOT its underlying table: fail closed.
    db, settings, mgr = _setup(tmp_path, {"version": 1,
                                          "allowed_tables": {"v_pub": ["id", "name"]}})
    cur = mgr.connect(str(db))
    ex = GuardedExecutor(max_rows=20, timeout_s=2.0, access_policy=cur.policy)
    r = ex.run_path(db, "SELECT name FROM v_pub")
    assert not r.ok and r.rejected and r.reject_reason == "access_policy"
    # Policy allows base table but view is not listed: the view itself is denied.
    db2, settings2, mgr2 = _setup(tmp_path / "other",
                                  {"version": 1,
                                   "allowed_tables": {"pub": ["id", "name"]}})
    cur2 = mgr2.connect(str(db2))
    ex2 = GuardedExecutor(max_rows=20, timeout_s=2.0, access_policy=cur2.policy)
    r2 = ex2.run_path(db2, "SELECT name FROM v_pub")
    assert not r2.ok and r2.rejected and r2.reject_reason == "access_policy"
    assert ex2.run_path(db2, "SELECT name FROM pub").ok


def test_restricted_sqlite_authorizer_still_read_only(tmp_path):
    db, settings, mgr = _setup(tmp_path, FULL)
    cur = mgr.connect(str(db))
    ex = GuardedExecutor(max_rows=20, timeout_s=2.0, access_policy=cur.policy)
    for bad in ["DELETE FROM pub", "PRAGMA table_info(pub)", "ATTACH DATABASE ':x:' AS x"]:
        r = ex.run_path(db, bad)
        assert not r.ok and r.rejected


# --- malformed / unknown policies: fail closed --------------------------------

@pytest.mark.parametrize("doc", [
    "not json {",
    "[]",
    '{"allowed_tables": ["pub"]}',
    '{"allowed_tables": {"pub": []}}',
    '{"allowed_tables": {"pub": "all"}}',
    '{"allowed_tables": {"pub": ["id", 3]}}',
    '{"allowed_tables": {"pub": ["id, name"]}}',
    '{"allowed_tables": {"pub": ["id", "nope"]}}',
    '{"allowed_tables": {"ghost": "*"}}',
    '{"allowed_tables": {"pub": "*"}, "extra": 1}',
    '{"version": 2, "allowed_tables": {"pub": "*"}}',
    '{"version": true, "allowed_tables": {"pub": "*"}}',
])
def test_malformed_or_unknown_policy_fails_closed(tmp_path, doc):
    db, settings, mgr = _setup(tmp_path, doc)
    with pytest.raises(PolicyInvalid) as ei:
        mgr.connect(str(db))
    assert ei.value.code == "policy_invalid" and ei.value.status == 422
    msg = ei.value.message.lower()
    for leak in ("secret", "ghost", "nope", "pub"):
        assert leak not in msg
    assert mgr.status()["connected"] is False


# --- identity / lifecycle -----------------------------------------------------

def test_policy_is_scoped_to_one_database_identity(tmp_path):
    db1, settings, mgr = _setup(tmp_path, FULL)
    db2 = create_policy_db(tmp_path / "dbs" / "other.db")
    c1 = mgr.connect(str(db1))
    assert c1.access["mode"] == "restricted"
    c2 = mgr.connect(str(db2))
    assert c2.access == {"mode": "unrestricted", "source": "default"}
    assert "secret" in {t["name"] for t in mgr.tables()}


def test_policy_applies_on_reconnect_and_after_replacement(tmp_path):
    db, settings, mgr = _setup(tmp_path, FULL)
    assert mgr.connect(str(db)).access["mode"] == "restricted"
    assert mgr.connect(str(db)).access["mode"] == "restricted"

    # replace the file at the same path with a DB having the same allowed objects
    repl = tmp_path / "replacement.db"
    con = sqlite3.connect(repl)
    con.executescript(
        "CREATE TABLE pub (id INTEGER PRIMARY KEY, name TEXT, note TEXT);"
        "CREATE TABLE secret (id INTEGER PRIMARY KEY, secret TEXT, label TEXT);"
        "CREATE VIEW v_pub AS SELECT id, name FROM pub;"
        "INSERT INTO pub VALUES (1,'x','new hidden note');"
        "INSERT INTO secret VALUES (1,'s','L');")
    con.commit()
    con.close()
    repl.replace(db)
    cur = mgr.connect(str(db))
    assert cur.access["mode"] == "restricted"
    assert {t["name"] for t in mgr.tables()} == {"pub", "v_pub"}
    assert "new hidden note" not in json.dumps(mgr.schema())

    # replace with a DB that no longer has the policed objects -> fail closed
    repl2 = tmp_path / "replacement2.db"
    con = sqlite3.connect(repl2)
    con.execute("CREATE TABLE unrelated (a INTEGER)")
    con.commit()
    con.close()
    repl2.replace(db)
    with pytest.raises(PolicyInvalid):
        mgr.connect(str(db))


def test_unrestricted_policy_not_invented_when_file_removed_after_restricted_use(tmp_path):
    # Documented behaviour: the policy is a property of the file/config, read on
    # every connect. Removing the file in unrestricted default mode returns the
    # database to the explicit unrestricted local mode (not silently during a
    # failed load: an unreadable/corrupt file still fails closed, tested above).
    db, settings, mgr = _setup(tmp_path, FULL)
    assert mgr.connect(str(db)).access["mode"] == "restricted"
    (settings.policy_dir / f"{mgr.connect(str(db)).db_id}.json").unlink()
    cur = mgr.connect(str(db))
    assert cur.access == {"mode": "unrestricted", "source": "default"}
