"""Seed et etat C411 des titres mis en scene, par empreinte (nfogen/staged_seed_store.py)."""
from __future__ import annotations

from nfogen import staged_seed_store as store


def test_store_seeded_clears_reason():
    store.record_failure("abc", "Vérification incomplète")
    assert store.get_all()["abc"]["reason"] == "Vérification incomplète"
    store.record_seeded("abc", auto=True, at=100.0)
    entry = store.get_all()["abc"]
    assert entry["reason"] is None and entry["seeded_at"] == 100.0 and entry["auto"] is True


def test_store_online_is_sticky():
    store.record_c411("abc", True, at=10.0)
    store.record_c411("abc", False, at=20.0)
    entry = store.get_all()["abc"]
    assert entry["on_c411"] is True and entry["c411_checked_at"] == 10.0


def test_store_offline_records_check_time():
    store.record_c411("def", False, at=30.0)
    entry = store.get_all()["def"]
    assert entry["on_c411"] is False and entry["c411_checked_at"] == 30.0
    assert entry["seeded_at"] is None and entry["auto"] is False


def test_store_never_raises_when_db_broken(tmp_path, monkeypatch):
    from nfogen import db

    blocker = tmp_path / "blocker"
    blocker.write_text("x")
    monkeypatch.setenv("NFOGEN_DATA_DIR", str(blocker))
    db.reset_for_tests()
    store.record_seeded("abc", auto=False)
    store.record_failure("abc", "x")
    store.record_c411("abc", True)
    assert store.get_all() == {}
