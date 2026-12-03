import os
import stat
import threading

import pytest

from nfogen import db


def test_fresh_db_reaches_schema_version():
    conn = db.connect()
    assert conn.execute("PRAGMA user_version").fetchone()[0] == db.SCHEMA_VERSION
    names = {
        r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")
    }
    assert {
        "meta", "app_config", "gapscan_results", "library_inventory", "upload_history",
    } <= names


def test_migrations_are_idempotent():
    db.connect()
    db.reset_for_tests()
    conn = db.connect()
    assert conn.execute("PRAGMA user_version").fetchone()[0] == db.SCHEMA_VERSION


def test_pragmas_applied():
    conn = db.connect()
    assert conn.execute("PRAGMA journal_mode").fetchone()[0].lower() == "wal"
    assert conn.execute("PRAGMA busy_timeout").fetchone()[0] == 5000
    assert conn.execute("PRAGMA foreign_keys").fetchone()[0] == 1


def test_one_connection_per_thread():
    main = db.connect()
    assert db.connect() is main
    seen = []
    t = threading.Thread(target=lambda: seen.append(db.connect()))
    t.start()
    t.join()
    assert seen and seen[0] is not main


@pytest.mark.skipif(os.name == "nt", reason="chmod no-op sous Windows")
def test_db_file_is_0600():
    db.connect()
    assert stat.S_IMODE(db.db_path().stat().st_mode) == 0o600


def test_default_data_dir_when_env_unset(tmp_path, monkeypatch):
    monkeypatch.delenv("NFOGEN_DATA_DIR", raising=False)
    if os.name == "nt":
        monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    else:
        monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path))
    assert db.data_dir() == tmp_path / "nfogen"


def test_unusable_db_degrades(tmp_path, monkeypatch):
    f = tmp_path / "not-a-dir"
    f.write_text("x")
    monkeypatch.setenv("NFOGEN_DATA_DIR", str(f))
    db.reset_for_tests()
    assert db.is_available() is False
    with pytest.raises(db.DatabaseUnavailable):
        db.connect()


def test_meta_round_trip():
    db.set_meta("k", "v")
    assert db.get_meta("k") == "v"
    assert db.get_meta("absent") is None


def test_collection_never_uses_real_data_dir(tmp_path):
    assert str(db.data_dir()).startswith(str(tmp_path))
