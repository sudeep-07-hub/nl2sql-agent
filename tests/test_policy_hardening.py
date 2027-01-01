"""Correction pass: fail-closed policy loading, restricted-catalog privacy and
policy enforcement hardening (quoted identifiers, case, rowid, nested views,
policy file replacement while connected).
"""

from __future__ import annotations

import builtins
import json
import os
import re
import sqlite3
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from conftest import (
    CSRF, FakeLLM, create_policy_db, db_id_of, make_settings, sql_reply, wait_state,
    write_policy,
)
from nl2sql.agent import Agent
from nl2sql.api.app import create_app
from nl2sql.app import policy as policy_mod
from nl2sql.app.db_manager import ConnectionManager, PolicyInvalid
from nl2sql.app.policy import PolicyError, apply_policy, load_policy
from nl2sql.app.query_service import PathExecutor, QueryService
from nl2sql.catalog import catalog_summary, render_schema
from nl2sql.executor import GuardedExecutor
from nl2sql.linker import fallback_tables

DENIED_ERROR = ("permission denied: the query references data outside "
                "the current access policy")


def _setup(tmp_path, policy_doc=None, sub=""):
    db = create_policy_db(tmp_path / sub / "dbs" / "pol.db")
    settings = make_settings(tmp_path / sub)
    if policy_doc is not None:
        write_policy(settings, db, policy_doc)
    return db, settings, ConnectionManager(settings)


def _patch_open(monkeypatch, match, exc_factory):
    """Make builtins.open raise for paths matching `match(path_str)`."""
    real_open = builtins.open

    def fake_open(file, *args, **kwargs):
        try:
            s = os.fspath(file)
        except TypeError:
            s = str(file)
        if isinstance(s, bytes):
            s = s.decode("utf-8", "replace")
        if match(s):
            raise exc_factory(s)
        return real_open(file, *args, **kwargs)

    monkeypatch.setattr(builtins, "open", fake_open)


# --- Correction 1: policy loading fails closed -------------------------------

def test_missing_policy_file_follows_configured_mode(tmp_path):
    db = create_policy_db(tmp_path / "dbs" / "pol.db")
    settings = make_settings(tmp_path)          # policy file genuinely absent
    db_id = db_id_of(db)
    assert load_policy(settings.policy_dir, db_id, "unrestricted").mode == "unrestricted"
    deny = load_policy(settings.policy_dir, db_id, "restricted")
    assert deny.mode == "restricted" and deny.source == "config" and deny.tables == {}


def test_valid_readable_policy_loads(tmp_path):
    db = create_policy_db(tmp_path / "dbs" / "pol.db")
    settings = make_settings(tmp_path)
    write_policy(settings, db, {"version": 1, "allowed_tables": {"pub": ["id", "name"]}})
    pol = load_policy(settings.policy_dir, db_id_of(db), "unrestricted")
    assert pol.mode == "restricted" and pol.source == "file"
    assert pol.allows_read("pub", "name") and not pol.allows_read("pub", "note")


@pytest.mark.parametrize("doc", [
    "not json {",
    "[]",
    '{"version": 1}',
    '{"version": true, "allowed_tables": {"pub": "*"}}',
])
def test_invalid_json_or_structure_raises_policy_error(tmp_path, doc):
    db = create_policy_db(tmp_path / "dbs" / "pol.db")
    settings = make_settings(tmp_path)
    write_policy(settings, db, doc)
    with pytest.raises(PolicyError):
        load_policy(settings.policy_dir, db_id_of(db), "unrestricted")
    mgr = ConnectionManager(settings)
    with pytest.raises(PolicyInvalid):
        mgr.connect(str(db))
    assert mgr.status()["connected"] is False


@pytest.mark.parametrize("doc", [
    '{"version": 1, "allowed_tables": {"pub": ["nope"]}}',
    '{"version": 1, "allowed_tables": {"ghost": "*"}}',
])
def test_policy_referencing_unknown_objects_fails_closed_at_connect(tmp_path, doc):
    db = create_policy_db(tmp_path / "dbs" / "pol.db")
    settings = make_settings(tmp_path)
    write_policy(settings, db, doc)
    # Schema validation happens when the policy is checked against the catalog.
    mgr = ConnectionManager(settings)
    with pytest.raises(PolicyInvalid) as ei:
        mgr.connect(str(db))
    msg = ei.value.message.lower()
    for leak in ("nope", "ghost", "pub"):
        assert leak not in msg
    assert mgr.status()["connected"] is False


def test_unreadable_policy_file_never_falls_back_to_unrestricted(tmp_path, monkeypatch):
    db, settings, mgr = _setup(tmp_path, {"version": 1, "allowed_tables": {"pub": "*"}})
    policy_file = settings.policy_dir / f"{db_id_of(db)}.json"
    assert policy_file.exists() and policy_file.read_text().startswith("{")  # really there
    _patch_open(monkeypatch, lambda s: os.path.abspath(s) == str(policy_file),
                lambda s: PermissionError(13, "Permission denied", s))
    # Default mode is unrestricted: the inaccessible file MUST NOT look "missing".
    with pytest.raises(PolicyError):
        load_policy(settings.policy_dir, db_id_of(db), "unrestricted")
    with pytest.raises(PolicyInvalid) as ei:
        mgr.connect(str(db))
    assert ei.value.code == "policy_invalid" and ei.value.status == 422
    assert mgr.status()["connected"] is False
    msg = ei.value.message.lower()
    assert str(settings.policy_dir).lower() not in msg
    assert "permission" not in msg and "errno" not in msg


def test_inaccessible_policy_directory_fails_closed_even_without_file(tmp_path, monkeypatch):
    db = create_policy_db(tmp_path / "dbs" / "pol.db")
    settings = make_settings(tmp_path)
    settings.policy_dir.mkdir(parents=True, exist_ok=True)
    assert list(settings.policy_dir.iterdir()) == []          # no policy file at all
    prefix = str(settings.policy_dir)
    _patch_open(monkeypatch, lambda s: os.path.abspath(s).startswith(prefix),
                lambda s: PermissionError(13, "Permission denied", s))
    mgr = ConnectionManager(settings)
    with pytest.raises(PolicyInvalid):
        mgr.connect(str(db))
    assert mgr.status()["connected"] is False


def test_policy_path_that_is_a_directory_fails_closed(tmp_path):
    db = create_policy_db(tmp_path / "dbs" / "pol.db")
    settings = make_settings(tmp_path)
    settings.policy_dir.mkdir(parents=True, exist_ok=True)
    (settings.policy_dir / f"{db_id_of(db)}.json").mkdir()
    mgr = ConnectionManager(settings)
    with pytest.raises(PolicyInvalid) as ei:
        mgr.connect(str(db))
    assert ei.value.status == 422 and mgr.status()["connected"] is False


def test_policy_filesystem_io_failure_fails_closed(tmp_path, monkeypatch):
    db, settings, mgr = _setup(tmp_path)        # no policy file on disk
    policy_file = settings.policy_dir / f"{db_id_of(db)}.json"
    _patch_open(monkeypatch, lambda s: os.path.abspath(s) == str(policy_file),
                lambda s: OSError(5, "Input/output error", s))
    with pytest.raises(PolicyError):
        load_policy(settings.policy_dir, db_id_of(db), "unrestricted")
    with pytest.raises(PolicyInvalid) as ei:
        mgr.connect(str(db))
    assert ei.value.code == "policy_invalid"
    assert "input/output" not in ei.value.message.lower()


def test_invalid_or_unresolvable_policy_path_fails_closed(tmp_path, monkeypatch):
    db = create_policy_db(tmp_path / "dbs" / "pol.db")
    settings = make_settings(tmp_path)
    bad = Path(str(settings.policy_dir) + "/bad\x00name.json")
    monkeypatch.setattr(policy_mod, "policy_path", lambda policy_dir, db_id: bad)
    with pytest.raises(PolicyError):
        load_policy(settings.policy_dir, db_id_of(db), "unrestricted")
    with pytest.raises(PolicyInvalid):
        ConnectionManager(settings).connect(str(db))


def test_dangling_symlink_policy_fails_closed(tmp_path):
    db = create_policy_db(tmp_path / "dbs" / "pol.db")
    settings = make_settings(tmp_path)
    settings.policy_dir.mkdir(parents=True, exist_ok=True)
    link = settings.policy_dir / f"{db_id_of(db)}.json"
    target = settings.policy_dir / "does-not-exist.json"
    try:
        os.symlink(target, link)
    except (OSError, NotImplementedError):
        pytest.skip("symlinks not supported on this platform")
    with pytest.raises(PolicyError):
        load_policy(settings.policy_dir, db_id_of(db), "unrestricted")
    with pytest.raises(PolicyInvalid):
        ConnectionManager(settings).connect(str(db))


# --- Correction 3: restricted mode exposes no value dictionaries/samples ------


def _create_sensitive_db(path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(path)
    con.executescript(
        """
        CREATE TABLE customers (id INTEGER PRIMARY KEY, name TEXT, city TEXT, balance INTEGER);
        CREATE TABLE internal_audit (id INTEGER PRIMARY KEY, memo TEXT);
        INSERT INTO customers VALUES
            (1, 'CONFIDENTIAL_CUSTOMER_123', 'INTERNAL_PROJECT_XYZ', 900000),
            (2, 'SECOND_SENTINEL_456', 'Pune', 12345);
        INSERT INTO internal_audit VALUES (1, 'INTERNAL_PROJECT_XYZ secret memo');
        """)
    con.commit()
    con.close()
    return path


SENTINELS = ("CONFIDENTIAL_CUSTOMER_123", "INTERNAL_PROJECT_XYZ", "SECOND_SENTINEL_456")
POLICY = {"version": 1, "allowed_tables": {"customers": ["id", "name", "city"]}}


def test_restricted_catalog_strips_value_dictionaries_samples_and_stats(tmp_path):
    db = _create_sensitive_db(tmp_path / "dbs" / "cust.db")
    settings = make_settings(tmp_path)
    write_policy(settings, db, POLICY)
    mgr = ConnectionManager(settings)
    cur = mgr.connect(str(db))
    assert cur.access["mode"] == "restricted"

    names = {t["name"] for t in cur.catalog["tables"]}
    assert names == {"customers"}                       # allowed names stay visible
    customers = cur.catalog["tables"][0]
    cols = {c["name"]: c for c in customers["columns"]}
    assert set(cols) == {"id", "name", "city"}          # allowed column names visible

    # restricted table/column names absent
    cat_json = json.dumps(cur.catalog)
    for hidden in ("internal_audit", "balance", "memo"):
        assert hidden not in cat_json

    # no sample rows, no value dictionaries, no data-derived statistics anywhere
    assert customers["sample_rows"] == []
    for c in customers["columns"]:
        assert c["values"] == []
        for stat in ("distinct", "nulls", "min", "max", "date_format"):
            assert c.get(stat) is None
    for s in SENTINELS:
        assert s not in cat_json

    # rendered schema + API schema: allowed names yes, sensitive values no
    rendered = render_schema(cur.catalog, include_values=True, include_samples=True)
    for keep in ("customers", "name", "city", "id"):
        assert keep in rendered
    for s in (*SENTINELS, "secret memo"):
        assert s not in rendered
    schema_text = json.dumps(mgr.schema())
    for s in (*SENTINELS, "internal_audit", "balance"):
        assert s not in schema_text
    tables_text = json.dumps(mgr.tables())
    for s in (*SENTINELS, "internal_audit", "balance"):
        assert s not in tables_text

    # prompt: schema names present, sensitive values never reach the model
    fake = FakeLLM([sql_reply("SELECT name FROM customers")])
    item = {"id": "p", "db_id": "c", "question": "List customer names",
            "complexity": None, "unanswerable": False}
    tr = Agent(client=fake, executor=PathExecutor(cur.path, max_rows=50, timeout_s=2.0),
               k_tables=3, max_repairs=2).run(item, catalog=cur.catalog,
                                               link_fallback=True, untrusted_guard=True,
                                               capture_rows=True)
    assert tr["linked_tables"] == ["customers"]
    prompt = fake.calls[0][1]["content"]
    for keep in ("customers", "name", "city"):
        assert keep in prompt
    for s in (*SENTINELS, "internal_audit", "balance", "secret memo"):
        assert s not in prompt

    # execution still enforces the access policy (restricted columns/tables denied)
    ex = GuardedExecutor(max_rows=50, timeout_s=2.0, access_policy=cur.policy)
    assert ex.run_path(db, "SELECT name FROM customers ORDER BY id").rows == [
        ("CONFIDENTIAL_CUSTOMER_123",), ("SECOND_SENTINEL_456",)]
    for bad in ("SELECT balance FROM customers", "SELECT * FROM customers",
                "SELECT memo FROM internal_audit"):
        r = ex.run_path(db, bad)
        assert not r.ok and r.rejected and r.reject_reason == "access_policy", bad
        assert r.error == DENIED_ERROR


def test_unrestricted_compatibility_still_keeps_values_and_samples(tmp_path):
    db = _create_sensitive_db(tmp_path / "dbs" / "cust.db")
    settings = make_settings(tmp_path)                  # no policy -> unrestricted
    mgr = ConnectionManager(settings)
    cur = mgr.connect(str(db))
    assert cur.access == {"mode": "unrestricted", "source": "default"}
    assert {t["name"] for t in cur.catalog["tables"]} == {"customers", "internal_audit"}
    customers = [t for t in cur.catalog["tables"] if t["name"] == "customers"][0]
    assert customers["sample_rows"]
    assert any(c["values"] for c in customers["columns"])
    rendered = render_schema(cur.catalog, include_values=True, include_samples=False)
    assert "CONFIDENTIAL_CUSTOMER_123" in rendered
    assert "INTERNAL_PROJECT_XYZ" in rendered


# --- Correction 9 review: quoted identifiers, case, rowid, nested views ------


def _create_hardening_db(path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(path)
    con.executescript(
        """
        CREATE TABLE pub (id INTEGER PRIMARY KEY, name TEXT, note TEXT);
        CREATE TABLE secret (id INTEGER PRIMARY KEY, secret TEXT);
        INSERT INTO pub VALUES (1, 'alpha', 'n1'), (2, 'beta', 'n2');
        INSERT INTO secret VALUES (1, 's-one');
        CREATE VIEW v_pub AS SELECT id, name FROM pub;
        CREATE VIEW v_nested AS SELECT name FROM v_pub;
        CREATE VIEW v_secret AS SELECT id, secret FROM secret;
        """)
    con.commit()
    con.close()
    return path


def test_quoted_identifiers_case_rowid_and_count_enforcement(tmp_path):
    db = _create_hardening_db(tmp_path / "dbs" / "hard.db")
    settings = make_settings(tmp_path)
    write_policy(settings, db, {"version": 1, "allowed_tables": {
        "pub": ["id", "name"], "v_pub": ["id", "name"], "v_nested": ["name"]}})
    mgr = ConnectionManager(settings)
    cur = mgr.connect(str(db))
    ex = GuardedExecutor(max_rows=50, timeout_s=2.0, access_policy=cur.policy)

    allowed = [
        "SELECT NAME FROM PUB",                          # identifier case differs
        'SELECT name FROM "pub"',                        # double-quoted identifier
        "SELECT name FROM [pub]",                        # bracket-quoted
        "SELECT name FROM `pub`",                        # backtick-quoted
        'SELECT "name" FROM "PUB"',
        "SELECT rowid FROM pub",                         # rowid of an allowed table
        "SELECT COUNT(*) FROM pub",
        "SELECT name FROM v_nested",                     # nested view, all allowed
        'SELECT "name" FROM "V_NESTED"',
    ]
    for sql in allowed:
        r = ex.run_path(db, sql)
        assert r.ok, (sql, r.error)

    denied = [
        "SELECT secret FROM secret",
        'SELECT "secret" FROM "secret"',
        'SELECT "note" FROM "pub"',
        "SELECT note FROM [pub]",
        "SELECT COUNT(*) FROM secret",
        "SELECT rowid FROM secret",
        "SELECT name FROM v_secret",
        'SELECT "name" FROM "v_secret"',
    ]
    for sql in denied:
        r = ex.run_path(db, sql)
        assert not r.ok and r.rejected and r.reject_reason == "access_policy", sql
        assert r.error == DENIED_ERROR
        for leak in ("secret", "note", "v_secret"):
            assert leak not in r.error.lower()


def test_nested_views_fail_closed_unless_view_and_underlying_objects_allowed(tmp_path):
    # v_nested -> v_pub -> pub. Allowing v_nested but not its dependencies must deny.
    for sub, allowed in [
        ("a", {"v_nested": ["name"]}),                                  # neither dependency
        ("b", {"v_nested": ["name"], "v_pub": ["id", "name"]}),         # pub missing
        ("c", {"v_nested": ["name"], "pub": ["id", "name"]}),           # v_pub missing
    ]:
        db = _create_hardening_db(tmp_path / sub / "dbs" / "hard.db")
        settings = make_settings(tmp_path / sub)
        write_policy(settings, db, {"version": 1, "allowed_tables": allowed})
        mgr = ConnectionManager(settings)
        cur = mgr.connect(str(db))
        ex = GuardedExecutor(max_rows=20, timeout_s=2.0, access_policy=cur.policy)
        r = ex.run_path(db, "SELECT name FROM v_nested")
        assert not r.ok and r.rejected and r.reject_reason == "access_policy", (sub, r)


def test_policy_edit_while_connected_applies_on_reconnect_only(tmp_path):
    db, settings, mgr = _setup(tmp_path, {"version": 1, "allowed_tables": {
        "pub": ["id", "name"], "v_pub": ["id", "name"]}})
    cur1 = mgr.connect(str(db))
    ex1 = GuardedExecutor(max_rows=20, timeout_s=2.0, access_policy=cur1.policy)
    assert ex1.run_path(db, "SELECT name FROM pub").ok

    # Policy file tightened while the database is connected (name revoked).
    write_policy(settings, db, {"version": 1, "allowed_tables": {"pub": ["id"]}})

    # The active connection keeps the policy it was opened with (connect-time snapshot).
    assert cur1.policy.allows_read("pub", "name")
    assert mgr.current is cur1
    assert [c["name"] for c in mgr.schema()["tables"][0]["columns"]] == ["id", "name"]
    assert ex1.run_path(db, "SELECT name FROM pub").ok

    # Reconnecting loads and validates the edited policy.
    cur2 = mgr.connect(str(db))
    assert cur2 is not cur1
    ex2 = GuardedExecutor(max_rows=20, timeout_s=2.0, access_policy=cur2.policy)
    r = ex2.run_path(db, "SELECT name FROM pub")
    assert not r.ok and r.rejected and r.reject_reason == "access_policy"
    assert ex2.run_path(db, "SELECT id FROM pub").ok
    assert mgr.schema()["tables"][0]["columns"][0]["name"] == "id"
    assert len(mgr.schema()["tables"][0]["columns"]) == 1
    assert ex2.run_path(db, "SELECT name FROM v_pub").rejected


# --- Final privacy correction: restricted row-count exposure ------------------

ROWCOUNT_POLICY = {"version": 1, "allowed_tables": {
    "big_public": ["id", "note"],
    "small_public": ["id", "label"],
    "public_view": ["id", "note"],
}}
ROWCOUNT_SENTINELS = ("987654", "12345", "765432")
ROWCOUNT_TOTAL_UNRESTRICTED = 987654 + 12345 + 765432      # 1,765,431


def _has_rowcount(text: str) -> bool:
    """True when a distinctive table row count appears as a standalone number."""
    return any(re.search(rf"(?<!\d){s}(?!\d)", text) for s in ROWCOUNT_SENTINELS)


@pytest.fixture(scope="module")
def rowcount_db(tmp_path_factory) -> Path:
    """DB whose table row counts are distinctive sentinels (987654, 12345, 765432)."""
    path = tmp_path_factory.mktemp("rowcount") / "rowcount.db"
    con = sqlite3.connect(path)
    con.executescript(
        """
        CREATE TABLE big_public (id INTEGER PRIMARY KEY, note TEXT);
        CREATE TABLE small_public (id INTEGER PRIMARY KEY, label TEXT);
        CREATE TABLE hidden_big (id INTEGER PRIMARY KEY, secret TEXT);
        CREATE VIEW public_view AS SELECT id, note FROM big_public;
        """)
    con.execute("WITH RECURSIVE c(x) AS (SELECT 1 UNION ALL SELECT x+1 FROM c WHERE x < 987654) "
                "INSERT INTO big_public(note) SELECT 'row' FROM c")
    con.execute("WITH RECURSIVE c(x) AS (SELECT 1 UNION ALL SELECT x+1 FROM c WHERE x < 12345) "
                "INSERT INTO small_public(label) SELECT 'row' FROM c")
    con.execute("WITH RECURSIVE c(x) AS (SELECT 1 UNION ALL SELECT x+1 FROM c WHERE x < 765432) "
                "INSERT INTO hidden_big(secret) SELECT 'row' FROM c")
    con.commit()
    con.close()
    return path


@pytest.fixture(scope="module")
def rc_unrestricted(tmp_path_factory, rowcount_db):
    """Unrestricted settings for the row-count fixture DB (catalog cached per module)."""
    settings = make_settings(tmp_path_factory.mktemp("rowcount_u"))
    settings.db_roots = [rowcount_db.parent]
    return settings


@pytest.fixture(scope="module")
def rc_restricted(tmp_path_factory, rowcount_db):
    """Restricted settings (policy allows big_public/small_public/public_view)."""
    settings = make_settings(tmp_path_factory.mktemp("rowcount_r"))
    settings.db_roots = [rowcount_db.parent]
    write_policy(settings, rowcount_db, ROWCOUNT_POLICY)
    return settings


def test_apply_policy_clears_visible_row_counts_and_keeps_raw_catalog(rc_unrestricted, rc_restricted, rowcount_db):
    raw_cur = ConnectionManager(rc_unrestricted).connect(
        str(rowcount_db))
    raw_catalog = raw_cur.catalog
    raw_counts = {t["name"]: t["row_count"] for t in raw_catalog["tables"]}
    assert raw_counts == {"big_public": 987654, "hidden_big": 765432,
                          "public_view": None, "small_public": 12345}
    raw_big = next(t for t in raw_catalog["tables"] if t["name"] == "big_public")
    assert raw_big["sample_rows"] and any(c["values"] for c in raw_big["columns"])

    res_cur = ConnectionManager(rc_restricted).connect(
        str(rowcount_db))
    visible = apply_policy(raw_catalog, res_cur.policy)
    by = {t["name"]: t for t in visible["tables"]}
    assert set(by) == {"big_public", "small_public", "public_view"}   # hidden_big excluded
    # P1/P2: every visible table AND view has row_count None (unknown, never 0)
    assert all(t["row_count"] is None for t in by.values())
    assert by["big_public"]["row_count"] is None
    assert by["small_public"]["row_count"] is None
    assert by["public_view"]["type"] == "view" and by["public_view"]["row_count"] is None
    # structural metadata is preserved (contract unchanged)
    assert [c["name"] for c in by["big_public"]["columns"]] == ["id", "note"]
    assert by["big_public"]["columns"][0]["pk"] is True
    assert all(c["values"] == [] and c["distinct"] is None for c in by["big_public"]["columns"])
    assert by["big_public"]["sample_rows"] == []
    assert by["big_public"] is not raw_big
    # P9: the raw catalog object is untouched
    assert {t["name"]: t["row_count"] for t in raw_catalog["tables"]} == raw_counts
    assert raw_big["sample_rows"] and any(c["values"] for c in raw_big["columns"])
    assert "hidden_big" in raw_counts
    # visible catalog carries no sentinel count anywhere (catalog JSON)
    assert not _has_rowcount(json.dumps(visible))


def test_schema_renderer_unknown_rows_restricted_and_real_rows_unrestricted(rc_unrestricted, rc_restricted, rowcount_db):
    res_cur = ConnectionManager(rc_restricted).connect(
        str(rowcount_db))
    restricted = render_schema(res_cur.catalog, include_values=True, include_samples=True)
    assert "TABLE big_public (rows unknown)" in restricted
    assert "TABLE small_public (rows unknown)" in restricted
    assert "VIEW public_view (read-only view; rows unknown)" in restricted
    assert "rows=None" not in restricted and "rows=0" not in restricted
    assert not _has_rowcount(restricted)
    assert "hidden_big" not in restricted
    for keep in ("big_public", "small_public", "public_view", "note", "label"):
        assert keep in restricted

    raw_cur = ConnectionManager(rc_unrestricted).connect(
        str(rowcount_db))
    unrestricted = render_schema(raw_cur.catalog, include_values=True, include_samples=False)
    assert "TABLE big_public (rows=987654)" in unrestricted
    assert "TABLE small_public (rows=12345)" in unrestricted
    assert "TABLE hidden_big (rows=765432)" in unrestricted
    assert "TABLE big_public (rows unknown)" not in unrestricted


def test_summary_unknown_rows_restricted_and_unchanged_unrestricted(rc_unrestricted, rc_restricted, rowcount_db):
    res_cur = ConnectionManager(rc_restricted).connect(
        str(rowcount_db))
    s = res_cur.summary
    assert s["rows"] is None                       # unknown, NOT 0 / NOT a partial sum
    assert s["rows"] != 0
    assert s["tables"] == 2 and s["views"] == 1 and s["columns"] == 6
    assert s["columns_with_values"] == 0 and s["value_entries"] == 0
    assert s["join_edges"] == 0
    assert catalog_summary(res_cur.catalog) == s
    assert not _has_rowcount(json.dumps(s))

    raw_cur = ConnectionManager(rc_unrestricted).connect(
        str(rowcount_db))
    assert raw_cur.summary["rows"] == ROWCOUNT_TOTAL_UNRESTRICTED
    assert raw_cur.summary["tables"] == 3 and raw_cur.summary["views"] == 1
    # unknown is never turned into 0 in derived totals
    assert catalog_summary({"db_id": "e", "tables": [], "join_graph": []})["rows"] == 0
    views_only = {"db_id": "v", "join_graph": [], "tables": [
        {"name": "v1", "type": "view", "row_count": None, "columns": [], "fks": [],
         "sample_rows": []}]}
    assert catalog_summary(views_only)["rows"] is None
    mixed = {"db_id": "m", "join_graph": [], "tables": [
        {"name": "a", "row_count": 5, "columns": [], "fks": [], "sample_rows": []},
        {"name": "b", "row_count": None, "columns": [], "fks": [], "sample_rows": []}]}
    assert catalog_summary(mixed)["rows"] is None    # any unknown table -> unknown total


def test_api_endpoints_hide_restricted_row_counts_and_keep_unrestricted(rc_unrestricted, rc_restricted, rowcount_db):
    # --- restricted app ---
    r_settings = rc_restricted
    client = TestClient(create_app(settings=r_settings, client=FakeLLM()))
    r = client.post("/api/database/connect", json={"path": str(rowcount_db)}, headers=CSRF)
    assert r.status_code == 200
    bodies = {
        "connect": r.text,
        "tables": client.get("/api/database/tables").text,
        "schema": client.get("/api/database/schema").text,
        "db_status": client.get("/api/database/status").text,
        "status": client.get("/api/status").text,
    }
    for name, body in bodies.items():
        assert not _has_rowcount(body), (name, body[:400])
    cj = r.json()
    assert cj["database"]["summary"]["rows"] is None
    assert cj["summary"]["rows"] is None
    assert cj["tables"] == ["big_public", "small_public", "public_view"]

    tabs = {t["name"]: t for t in client.get("/api/database/tables").json()["tables"]}
    assert set(tabs) == {"big_public", "public_view", "small_public"}
    for t in tabs.values():
        assert t["row_count"] is None                       # no 0 substitution
    assert tabs["big_public"]["type"] == "table" and tabs["big_public"]["column_count"] == 2
    assert tabs["public_view"]["type"] == "view" and tabs["public_view"]["row_count"] is None

    sch = client.get("/api/database/schema").json()
    assert sch["database"]["summary"]["rows"] is None
    for t in sch["tables"]:
        assert t["row_count"] is None
    st = client.get("/api/database/status").json()
    assert st["connected"] is True and st["database"]["summary"]["rows"] is None
    app_st = client.get("/api/status").json()["database"]
    assert app_st["connected"] is True and app_st["database"]["summary"]["rows"] is None

    # --- unrestricted app (same DB, no policy): counts remain available ---
    u_settings = rc_unrestricted
    uclient = TestClient(create_app(settings=u_settings, client=FakeLLM()))
    ur = uclient.post("/api/database/connect", json={"path": str(rowcount_db)}, headers=CSRF)
    assert ur.status_code == 200
    uj = ur.json()
    assert uj["database"]["summary"]["rows"] == ROWCOUNT_TOTAL_UNRESTRICTED
    utabs = {t["name"]: t for t in uclient.get("/api/database/tables").json()["tables"]}
    assert utabs["big_public"]["row_count"] == 987654
    assert utabs["small_public"]["row_count"] == 12345
    assert utabs["hidden_big"]["row_count"] == 765432
    assert utabs["public_view"]["row_count"] is None
    usch = {t["name"]: t for t in uclient.get("/api/database/schema").json()["tables"]}
    assert usch["big_public"]["row_count"] == 987654
    assert "987654" in uclient.get("/api/database/tables").text


def test_restricted_prompt_payload_and_trace_never_expose_row_counts(rc_restricted, rowcount_db):
    settings = rc_restricted
    mgr = ConnectionManager(settings)
    mgr.connect(str(rowcount_db))
    fake = FakeLLM([
        sql_reply("SELECT id FROM small_public WHERE id = 1"),
        sql_reply("SELECT id FROM big_public WHERE id = 1"),
    ])
    svc = QueryService(settings, mgr, client=fake)

    q1 = wait_state(svc, svc.submit("Show a few ids from small_public")["query_id"])
    q2 = wait_state(svc, svc.submit("zzzz qqqq no overlap question")["query_id"])
    assert q1["status"] == "completed" and q2["status"] == "completed"
    assert q2["meta"]["link_fallback"]["mode"] == "fallback"        # fallback schema path
    assert q1["meta"]["access"]["mode"] == "restricted"

    for call in fake.calls:
        prompt = call[1]["content"]
        assert "rows unknown" in prompt                             # explicit unknown marker
        assert "rows=None" not in prompt and "rows=0" not in prompt
        assert not _has_rowcount(prompt), prompt[:600]
        assert "TABLE small_public (rows unknown)" in prompt
        assert "hidden_big" not in prompt
    # the fallback prompt carries all three visible objects, still with unknown rows
    fb_prompt = fake.calls[1][1]["content"]
    for name in ("big_public", "small_public", "public_view"):
        assert name in fb_prompt
    assert "TABLE big_public (rows unknown)" in fb_prompt

    for payload in (q1, q2):
        text = json.dumps(payload)
        assert not _has_rowcount(text), text[:600]
        assert payload["answer"]["rows"] == [[1]]
    trace_dir = settings.app_data_dir / "traces"
    trace_files = sorted(trace_dir.glob("*.json"))
    assert len(trace_files) >= 2
    for tf in trace_files:
        assert not _has_rowcount(tf.read_text())


def test_restricted_fallback_order_uses_no_hidden_row_counts(rc_unrestricted, rc_restricted, rowcount_db):
    raw_cur = ConnectionManager(rc_unrestricted).connect(
        str(rowcount_db))
    res_cur = ConnectionManager(rc_restricted).connect(
        str(rowcount_db))
    # Unrestricted: known row counts descending -> big_public, hidden_big, small_public, view
    assert fallback_tables(raw_cur.catalog, k=4) == [
        "big_public", "hidden_big", "small_public", "public_view"]
    # Restricted: counts unknown -> no hidden counts used; deterministic name order,
    # base tables before views. (Order changes vs unrestricted by design.)
    assert fallback_tables(res_cur.catalog, k=4) == [
        "big_public", "small_public", "public_view"]
    assert fallback_tables(res_cur.catalog, k=3) == [
        "big_public", "small_public", "public_view"]
    assert fallback_tables(res_cur.catalog, k=4) == fallback_tables(res_cur.catalog, k=4)
    # all restricted visible tables carry unknown counts into the render
    rendered = render_schema(res_cur.catalog, tables=fallback_tables(res_cur.catalog, k=4),
                             include_values=True, include_samples=False)
    assert not _has_rowcount(rendered)
    assert rendered.count("rows unknown") == 3
