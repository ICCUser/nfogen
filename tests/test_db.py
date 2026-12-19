import logging
import os
import sqlite3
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
    assert conn.execute("PRAGMA synchronous").fetchone()[0] == 1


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


def test_failing_migration_is_atomic(monkeypatch):
    def bad(conn):
        conn.execute("CREATE TABLE zzz (x)")
        raise ValueError("boom")

    monkeypatch.setattr(db, "MIGRATIONS", [bad])
    with pytest.raises(db.DatabaseUnavailable):
        db.connect()
    raw = sqlite3.connect(str(db.db_path()))
    try:
        assert raw.execute("PRAGMA user_version").fetchone()[0] == 0
        assert raw.execute(
            "SELECT count(*) FROM sqlite_master WHERE name='zzz'"
        ).fetchone()[0] == 0
    finally:
        raw.close()


def test_legacy_import_error_is_swallowed_and_logged_once(monkeypatch, caplog):
    from nfogen import legacy_import

    calls = []

    def boom(conn):
        calls.append(1)
        raise ValueError("kaboom")

    monkeypatch.setattr(legacy_import, "run", boom)
    with caplog.at_level(logging.WARNING, logger="nfogen.db"):
        conn = db.connect()
        assert db.connect() is conn
        t = threading.Thread(target=db.connect)
        t.start()
        t.join()
    assert len(calls) == 1
    assert sum("kaboom" in r.getMessage() for r in caplog.records) == 1
    assert conn.execute("SELECT 1").fetchone()[0] == 1


def test_is_available_logs_once_per_generation(tmp_path, monkeypatch, caplog):
    f = tmp_path / "afile"
    f.write_text("x")
    monkeypatch.setenv("NFOGEN_DATA_DIR", str(f))
    db.reset_for_tests()
    with caplog.at_level(logging.WARNING, logger="nfogen.db"):
        assert db.is_available() is False
        assert db.is_available() is False
    assert len([r for r in caplog.records if r.name == "nfogen.db"]) == 1


def test_set_meta_with_conn_does_not_commit():
    conn = db.connect()
    db.set_meta("pending", "x", conn=conn)
    conn.rollback()
    assert db.get_meta("pending") is None


def test_reset_leaves_live_foreign_connections_open_then_prunes():
    box = []
    done = threading.Event()
    reconnect = threading.Event()
    reconnected = threading.Event()
    release = threading.Event()

    def worker():
        box.append(db.connect())
        done.set()
        reconnect.wait(5)
        box.append(db.connect())
        reconnected.set()
        release.wait(5)

    t = threading.Thread(target=worker)
    t.start()
    assert done.wait(5)
    old = box[0]
    try:
        db.reset_for_tests()
        # thread vivant : sa connexion n'est PAS fermee et reste suivie
        assert old.execute("SELECT 1").fetchone()[0] == 1
        assert any(c is old for _, c in db._conns)
        reconnect.set()
        assert reconnected.wait(5)
        new = box[1]
        assert new is not old
        assert new.execute("SELECT 1").fetchone()[0] == 1
    finally:
        release.set()
        t.join()
    t2 = threading.Thread(target=db.connect)
    t2.start()
    t2.join()
    with pytest.raises(sqlite3.ProgrammingError):
        old.execute("SELECT 1")
    assert all(c is not old for _, c in db._conns)


def test_dead_thread_connection_is_closed_and_untracked():
    box = []
    t = threading.Thread(target=lambda: box.append(db.connect()))
    t.start()
    t.join()
    dead = box[0]
    t2 = threading.Thread(target=db.connect)
    t2.start()
    t2.join()
    with pytest.raises(sqlite3.ProgrammingError):
        dead.execute("SELECT 1")
    assert all(c is not dead for _, c in db._conns)


def test_schema_version_2_adds_tasks_table_to_v1_db(monkeypatch):
    # Base en version 1 (processus precedent), puis migration vers la 2.
    all_migrations = db.MIGRATIONS
    monkeypatch.setattr(db, "MIGRATIONS", all_migrations[:1])
    conn = db.connect()
    assert conn.execute("PRAGMA user_version").fetchone()[0] == 1
    monkeypatch.setattr(db, "MIGRATIONS", all_migrations[:2])
    db.reset_for_tests()
    conn = db.connect()
    assert conn.execute("PRAGMA user_version").fetchone()[0] == 2
    cols = [r[1] for r in conn.execute("PRAGMA table_info(tasks)")]
    assert cols == [
        "id", "kind", "title", "state", "step", "percent", "created_at",
        "started_at", "finished_at", "error", "result",
    ]
    indexes = {r[1] for r in conn.execute("PRAGMA index_list(tasks)")}
    assert {"idx_tasks_state", "idx_tasks_created_at"} <= indexes


def test_schema_version_3_adds_mediainfo_cache_to_v2_db(monkeypatch):
    all_migrations = db.MIGRATIONS
    monkeypatch.setattr(db, "MIGRATIONS", all_migrations[:2])
    conn = db.connect()
    assert conn.execute("PRAGMA user_version").fetchone()[0] == 2
    monkeypatch.setattr(db, "MIGRATIONS", all_migrations[:3])
    db.reset_for_tests()
    conn = db.connect()
    assert conn.execute("PRAGMA user_version").fetchone()[0] == 3
    cols = {r[1] for r in conn.execute("PRAGMA table_info(mediainfo_cache)")}
    assert {"path", "file_name", "size_bytes", "mtime_ns", "xml", "text", "stale", "error"} <= cols
    indexes = {r[1] for r in conn.execute("PRAGMA index_list(mediainfo_cache)")}
    assert "idx_mediainfo_cache_fingerprint" in indexes


def test_new_connection_never_reopens_existing_db_file(monkeypatch):
    """Ouvrir puis fermer un descripteur sur nfogen.db supprimerait, sous
    Linux, tous les verrous fcntl que SQLite tient deja sur ce fichier dans
    ce processus : un autre processus qui ouvre puis ferme la base se
    croirait alors seul, supprimerait le journal WAL, et le service
    perdrait l'acces a sa base ("disk I/O error")."""
    db.connect()  # premiere connexion : cree le fichier
    path = str(db.db_path())
    opened: list[str] = []
    real_open = os.open
    monkeypatch.setattr(os, "open", lambda p, *a, **k: (opened.append(str(p)), real_open(p, *a, **k))[1])

    t = threading.Thread(target=db.connect)  # nouveau thread = nouvelle connexion
    t.start()
    t.join(timeout=5)

    assert path not in opened


@pytest.mark.skipif(os.name != "posix", reason="verrous fcntl : comportement propre a Linux")
def test_other_process_closing_keeps_wal(tmp_path):
    import subprocess
    import sys

    conn = db.connect()
    conn.execute("CREATE TABLE IF NOT EXISTS t (x)")
    conn.execute("INSERT INTO t VALUES (1)")
    conn.commit()
    t = threading.Thread(target=db.connect)  # declenche un _open() supplementaire
    t.start()
    t.join(timeout=5)
    wal = str(db.db_path()) + "-wal"
    code = (
        f"import sqlite3; c = sqlite3.connect({str(db.db_path())!r}); "
        "c.execute('select count(*) from t').fetchone(); c.close()"
    )
    subprocess.run([sys.executable, "-c", code], check=True)
    assert os.path.exists(wal)
    assert conn.execute("SELECT count(*) FROM t").fetchone()[0] == 1


def test_schema_version_4_adds_facts_column(monkeypatch):
    assert db.SCHEMA_VERSION >= 4
    all_migrations = db.MIGRATIONS
    monkeypatch.setattr(db, "MIGRATIONS", all_migrations[:3])
    conn = db.connect()
    conn.execute(
        "INSERT INTO mediainfo_cache(path, file_name, size_bytes, mtime_ns, scan_mode, xml,"
        " analyzed_at, checked_at) VALUES ('/a.mkv', 'a.mkv', 1, 1, 'quick', '<x/>', 0, 0)"
    )
    conn.commit()
    monkeypatch.setattr(db, "MIGRATIONS", all_migrations)
    db.reset_for_tests()
    conn = db.connect()
    assert conn.execute("PRAGMA user_version").fetchone()[0] == db.SCHEMA_VERSION
    cols = {r[1] for r in conn.execute("PRAGMA table_info(mediainfo_cache)")}
    assert "facts" in cols
    assert conn.execute("SELECT facts FROM mediainfo_cache").fetchone()[0] is None  # ligne existante gardee
