"""R11-003: WAL-aware catalog fingerprint (detects committed changes incl. WAL)."""

from __future__ import annotations

import hashlib
import sqlite3

from conftest import create_sample_db, make_settings
from nl2sql.app import catalog_store as cs
from nl2sql.app.catalog_store import CatalogStore, fingerprint
from nl2sql.app.db_manager import ConnectionManager

BLOB = "x" * 250_000
BLOBS = 272  # ~68 MB: above the old 64 MB sampling threshold


def _cities(cat: dict) -> list:
    for t in cat["tables"]:
        if t["name"] == "customers":
            return [c for c in t["columns"] if c["name"] == "city"][0]["values"]
    return []


def _make_big_wal_db(path):
    """>64 MB WAL-mode DB; the small `customers` table sits in the middle of the file."""
    path.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(path)
    con.execute("PRAGMA journal_mode=WAL")
    con.execute("CREATE TABLE blobs (id INTEGER PRIMARY KEY, body TEXT)")
    half = BLOBS // 2
    con.executemany("INSERT INTO blobs (body) VALUES (?)", [(BLOB,)] * half)
    con.commit()
    con.execute("CREATE TABLE customers (id INTEGER PRIMARY KEY, city TEXT)")
    con.executemany("INSERT INTO customers VALUES (?,?)",
                    [(1, "Pune"), (2, "Mumbai"), (3, "Pune"), (4, "Pune")])
    con.commit()
    con.executemany("INSERT INTO blobs (body) VALUES (?)", [(BLOB,)] * (BLOBS - half))
    con.commit()
    con.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    con.close()
    return path


def test_large_wal_database_wal_commit_and_checkpoint_invalidate_catalog(tmp_path):
    db = _make_big_wal_db(tmp_path / "dbs" / "big.db")
    assert db.stat().st_size > 64 * 1024 * 1024          # the old sampled-hash regime
    settings = make_settings(tmp_path)
    mgr = ConnectionManager(settings)

    cur = mgr.connect(str(db))
    assert cur.catalog_cached is False
    fp0 = cur.fingerprint
    assert _cities(cur.catalog) == ["Pune", "Mumbai"]
    cur2 = mgr.connect(str(db))
    assert cur2.catalog_cached is True and cur2.fingerprint == fp0   # unchanged reuse

    # committed UPDATE that only lives in the -wal file (writer keeps the DB open)
    writer = sqlite3.connect(db)
    writer.execute("UPDATE customers SET city = 'Goa!' WHERE id = 1")
    writer.commit()
    assert (db.parent / (db.name + "-wal")).exists()
    fp1 = fingerprint(db)
    assert fp1 != fp0                                   # WAL-aware: main file is untouched

    cur3 = mgr.connect(str(db))                         # lookup BEFORE checkpoint
    assert cur3.catalog_cached is False and cur3.fingerprint == fp1
    assert "Goa!" in _cities(cur3.catalog) and "Mumbai" in _cities(cur3.catalog)
    ro = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
    assert ro.execute("SELECT city FROM customers WHERE id = 1").fetchone()[0] == "Goa!"
    ro.close()

    writer.close()                                      # last connection -> checkpoint + WAL gone
    assert not (db.parent / (db.name + "-wal")).exists()
    fp2 = fingerprint(db)
    assert fp2 != fp1                                   # checkpoint transition changes state identity
    cur4 = mgr.connect(str(db))                         # lookup AFTER checkpoint
    assert cur4.catalog_cached is False
    assert _cities(cur4.catalog) == ["Pune", "Goa!", "Mumbai"]
    cur5 = mgr.connect(str(db))
    assert cur5.catalog_cached is True


def test_wal_creation_and_deletion_change_fingerprint(tmp_path):
    db = tmp_path / "dbs" / "wal_small.db"
    db.parent.mkdir(parents=True)
    con = sqlite3.connect(db)
    con.execute("PRAGMA journal_mode=WAL")
    con.execute("CREATE TABLE t (id INTEGER PRIMARY KEY, v TEXT)")
    con.commit()
    con.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    con.close()
    fp0 = fingerprint(db)
    assert not (db.parent / (db.name + "-wal")).exists()

    w = sqlite3.connect(db)
    w.execute("INSERT INTO t (v) VALUES ('a')")
    w.commit()
    assert (db.parent / (db.name + "-wal")).exists()
    fp1 = fingerprint(db)
    assert fp1 != fp0                                    # WAL creation detected

    w.close()
    assert not (db.parent / (db.name + "-wal")).exists()
    fp2 = fingerprint(db)
    assert fp2 != fp1                                    # WAL deletion / checkpoint detected

    assert fingerprint(db) == fp2                        # stable when unchanged


def test_small_database_update_and_unchanged_reuse(tmp_path):
    db = create_sample_db(tmp_path / "dbs" / "shop.db")
    settings = make_settings(tmp_path)
    mgr = ConnectionManager(settings)
    c1 = mgr.connect(str(db))
    fp1 = c1.fingerprint
    c2 = mgr.connect(str(db))
    assert c2.catalog_cached is True and c2.fingerprint == fp1
    con = sqlite3.connect(db)
    con.execute("INSERT INTO employees (name, dept_id, salary, is_active) "
                "VALUES ('Zoe', 3, 50000, 1)")
    con.commit()
    con.close()
    c3 = mgr.connect(str(db))
    assert c3.fingerprint != fp1 and c3.catalog_cached is False
    emp = [t for t in c3.catalog["tables"] if t["name"] == "employees"][0]
    assert emp["row_count"] == 6


def test_database_file_replacement_changes_fingerprint(tmp_path):
    dbs = tmp_path / "dbs"
    a = create_sample_db(dbs / "swap.db")
    fp_a = fingerprint(a)
    b = dbs / "other.db"
    con = sqlite3.connect(b)
    con.executescript("CREATE TABLE things (id INTEGER PRIMARY KEY, label TEXT);"
                      "INSERT INTO things (label) VALUES ('x');")
    con.commit()
    con.close()
    b.replace(a)                                         # replace the file at the same path
    fp_b = fingerprint(a)
    assert fp_b != fp_a
    settings = make_settings(tmp_path)
    mgr = ConnectionManager(settings)
    cur = mgr.connect(str(a))
    assert [t["name"] for t in cur.catalog["tables"]] == ["things"]


def test_middle_of_file_change_is_detected_even_for_large_files(tmp_path):
    p = tmp_path / "dbs" / "synthetic.db"
    p.parent.mkdir(parents=True)
    with open(p, "wb") as f:                              # sparse 70 MB file (> old 64 MB limit)
        f.truncate(70 * 1024 * 1024)
    with open(p, "r+b") as f:
        f.seek(35 * 1024 * 1024)
        f.write(b"AAAA")
    fp1 = fingerprint(p)
    with open(p, "r+b") as f:
        f.seek(35 * 1024 * 1024 + 1)                      # change one byte in the middle
        f.write(b"B")
    fp2 = fingerprint(p)
    assert fp2 != fp1                                     # full-content hashing, no sampling gap


def test_fingerprinting_does_not_modify_database_or_wal(tmp_path):
    db = create_sample_db(tmp_path / "dbs" / "shop.db")
    before_main = hashlib.sha256(db.read_bytes()).hexdigest()
    fp1 = fingerprint(db)
    assert hashlib.sha256(db.read_bytes()).hexdigest() == before_main
    # WAL present: fingerprinting must leave both files byte-identical
    w = sqlite3.connect(db)
    w.execute("PRAGMA journal_mode=WAL")
    w.execute("INSERT INTO departments (name) VALUES ('Ops')")
    w.commit()
    wal = db.parent / (db.name + "-wal")
    if wal.exists():
        before_wal = hashlib.sha256(wal.read_bytes()).hexdigest()
        fp_w1 = fingerprint(db)
        fp_w2 = fingerprint(db)
        assert fp_w1 == fp_w2
        assert hashlib.sha256(wal.read_bytes()).hexdigest() == before_wal
    w.close()
    assert hashlib.sha256(db.read_bytes()).hexdigest() != before_main  # the DB did change


def test_catalog_is_only_cached_under_a_stable_fingerprint(tmp_path, monkeypatch):
    db = create_sample_db(tmp_path / "dbs" / "shop.db")
    store = CatalogStore(tmp_path / "cache")
    seq = iter(["fpA", "fpB", "fpB"])   # before build A, after build B -> retry, then stable B
    calls = {"n": 0}

    def fake_fp(_path):
        calls["n"] += 1
        return next(seq, "fpB")

    monkeypatch.setattr(cs, "fingerprint", fake_fp)
    cat, fp, cached = store.get_or_build(db, "shop")
    assert fp == "fpB" and cached is False and calls["n"] >= 3
    assert store.get("fpB") is not None and store.get("fpA") is None


def test_fingerprint_contains_wal_marker_not_just_main_size(tmp_path):
    db = create_sample_db(tmp_path / "dbs" / "shop.db")
    fp = fingerprint(db)
    assert fp.endswith(f"-{db.stat().st_size}")
    assert "-wal" not in fp and len(fp.split("-")[0]) == 24
