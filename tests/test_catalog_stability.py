"""Correction 2: a catalog built from an unverified/changing database snapshot
must never become active or cached; connect fails with a typed error and leaves
any previously active connection untouched.
"""

from __future__ import annotations

import itertools

import pytest
from fastapi.testclient import TestClient

from conftest import CSRF, FakeLLM, create_sample_db, make_settings
from nl2sql.api.app import create_app
from nl2sql.app import catalog_store as cs
from nl2sql.app.catalog_store import CatalogStore, CatalogUnstableError
from nl2sql.app.db_manager import CatalogUnstable, ConnectionManager


def _seq(monkeypatch, fps):
    it = iter(fps)
    monkeypatch.setattr(cs, "fingerprint", lambda path: next(it))


def _counting_store(settings):
    store = CatalogStore(settings.app_data_dir / "catalogs")
    calls = {"build": 0}
    real = store._build_snapshot

    def wrapped(db_path, db_id):
        calls["build"] += 1
        return real(db_path, db_id)

    store._build_snapshot = wrapped
    return store, calls


def test_stable_fingerprint_builds_caches_and_activates(tmp_path, monkeypatch):
    db = create_sample_db(tmp_path / "dbs" / "shop.db")
    settings = make_settings(tmp_path)
    store, calls = _counting_store(settings)
    _seq(monkeypatch, ["fp-A", "fp-A", "fp-A"])
    cat, fp, cached = store.get_or_build(db, "shop")
    assert fp == "fp-A" and cached is False and calls["build"] == 1
    assert cat["tables"]
    assert store.get("fp-A") is not None                  # cached only under the verified fp
    cat2, fp2, cached2 = store.get_or_build(db, "shop")
    assert fp2 == "fp-A" and cached2 is True and calls["build"] == 1


def test_one_fingerprint_change_retries_and_succeeds(tmp_path, monkeypatch):
    db = create_sample_db(tmp_path / "dbs" / "shop.db")
    settings = make_settings(tmp_path)
    store, calls = _counting_store(settings)
    _seq(monkeypatch, ["fp-A", "fp-B", "fp-B"])
    cat, fp, cached = store.get_or_build(db, "shop")
    assert fp == "fp-B" and cached is False and calls["build"] == 2
    assert store.get("fp-A") is None                      # stale fp never cached
    assert store.get("fp-B") is not None


def test_repeated_changes_respect_bounded_retries_and_cache_nothing(tmp_path, monkeypatch):
    db = create_sample_db(tmp_path / "dbs" / "shop.db")
    settings = make_settings(tmp_path)
    store, calls = _counting_store(settings)
    counter = itertools.count()
    monkeypatch.setattr(cs, "fingerprint", lambda path: f"fp-{next(counter)}")
    with pytest.raises(CatalogUnstableError):
        store.get_or_build(db, "shop", max_attempts=3)
    assert calls["build"] == 3                            # bounded: exactly max_attempts
    cache_dir = settings.app_data_dir / "catalogs"
    assert not cache_dir.exists() or list(cache_dir.glob("*.json")) == []


def test_unstable_catalog_is_rejected_every_time(tmp_path, monkeypatch):
    db = create_sample_db(tmp_path / "dbs" / "shop.db")
    settings = make_settings(tmp_path)
    store, calls = _counting_store(settings)
    counter = itertools.count()
    monkeypatch.setattr(cs, "fingerprint", lambda path: f"fp-{next(counter)}")
    for _ in range(2):
        with pytest.raises(CatalogUnstableError):
            store.get_or_build(db, "shop", max_attempts=2)
    assert calls["build"] == 4
    cache_dir = settings.app_data_dir / "catalogs"
    assert not cache_dir.exists() or list(cache_dir.glob("*.json")) == []


def test_connect_rejects_unstable_catalog_and_keeps_previous_connection(tmp_path, monkeypatch):
    db = create_sample_db(tmp_path / "dbs" / "shop.db")
    settings = make_settings(tmp_path)
    mgr = ConnectionManager(settings)
    cur1 = mgr.connect(str(db))
    fp1 = cur1.fingerprint
    cache_dir = settings.app_data_dir / "catalogs"
    cached_before = sorted(p.name for p in cache_dir.glob("*.json"))

    counter = itertools.count()
    monkeypatch.setattr(cs, "fingerprint", lambda path: f"unstable-{next(counter)}")
    with pytest.raises(CatalogUnstable) as ei:
        mgr.connect(str(db))
    assert ei.value.code == "catalog_unstable" and ei.value.status == 503
    assert mgr.current is cur1                            # previous state untouched
    assert mgr.status()["connected"] is True
    assert mgr.status()["database"]["fingerprint"] == fp1
    assert sorted(p.name for p in cache_dir.glob("*.json")) == cached_before


def test_api_unstable_catalog_returns_503_and_keeps_previous_database(tmp_path, monkeypatch):
    db = create_sample_db(tmp_path / "dbs" / "shop.db")
    settings = make_settings(tmp_path)
    client = TestClient(create_app(settings=settings, client=FakeLLM()))
    r = client.post("/api/database/connect", json={"path": str(db)}, headers=CSRF)
    assert r.status_code == 200
    fp1 = r.json()["database"]["fingerprint"]

    counter = itertools.count()
    monkeypatch.setattr(cs, "fingerprint", lambda path: f"unstable-{next(counter)}")
    r2 = client.post("/api/database/connect", json={"path": str(db)}, headers=CSRF)
    assert r2.status_code == 503
    body = r2.json()
    assert body["detail"]["code"] == "catalog_unstable"
    assert "Traceback" not in r2.text and str(settings.app_data_dir) not in r2.text

    st = client.get("/api/status").json()["database"]
    assert st["connected"] is True
    assert st["database"]["fingerprint"] == fp1
