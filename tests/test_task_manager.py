"""Tests du registre persistant des taches (nfogen.task_manager)."""
import logging
import sqlite3
import threading
import time

import pytest

from nfogen import db, task_manager
from nfogen.cancellation import OperationCancelled

WAIT = 5.0


def _wait_state(task_id, states, timeout=WAIT):
    if isinstance(states, str):
        states = {states}
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        task = task_manager.get(task_id)
        if task is not None and task["state"] in states:
            return task
        time.sleep(0.01)
    task = task_manager.get(task_id)
    pytest.fail(f"tache {task_id} : etat {task and task['state']} au lieu de {states}")


def _db_row(task_id):
    row = db.connect().execute("SELECT * FROM tasks WHERE id = ?", (task_id,)).fetchone()
    return dict(row) if row is not None else None


def _wait_db_state(task_id, state, timeout=WAIT):
    """L'etat memoire change avant l'ecriture SQLite : attendre la ligne."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        row = _db_row(task_id)
        if row is not None and row["state"] == state:
            return row
        time.sleep(0.01)
    pytest.fail(f"tache {task_id} : etat {state} jamais ecrit en base")


def _insert_raw(conn, task_id, kind, state, created_at, finished_at=None):
    conn.execute(
        "INSERT INTO tasks(id, kind, title, state, created_at, finished_at) "
        "VALUES(?, ?, ?, ?, ?, ?)",
        (task_id, kind, "t", state, created_at, finished_at),
    )


def test_submit_runs_and_marks_done_with_result():
    def target(handle):
        handle.progress("staging", 50.0)
        handle.done({"release_name": "R", "nb": 2})

    task_id = task_manager.submit("commit", "Release R", target)
    task = _wait_state(task_id, "done")
    assert task["kind"] == "commit"
    assert task["title"] == "Release R"
    assert task["result"] == {"release_name": "R", "nb": 2}
    assert task["step"] == "staging"
    assert task["percent"] == 50.0
    assert task["started_at"] is not None and task["finished_at"] is not None
    assert set(task) == {
        "id", "kind", "title", "state", "step", "percent", "created_at",
        "started_at", "finished_at", "error", "result", "transfer",
    }
    _wait_db_state(task_id, "done")


def test_return_without_finishing_marks_done():
    task_id = task_manager.submit("gapscan", "Scan", lambda h: None)
    task = _wait_state(task_id, "done")
    assert task["result"] is None


def test_exception_marks_error_with_message():
    def target(handle):
        raise ValueError("disque plein")

    task_id = task_manager.submit("commit", "R", target)
    task = _wait_state(task_id, "error")
    assert task["error"] == "disque plein"


def test_operation_cancelled_marks_cancelled():
    started = threading.Event()

    def target(handle):
        started.set()
        assert handle.cancel_event.wait(WAIT)
        raise OperationCancelled("annule")

    task_id = task_manager.submit("commit", "R", target)
    assert started.wait(WAIT)
    assert task_manager.cancel(task_id) is True
    _wait_state(task_id, "cancelled")
    assert task_manager.cancel(task_id) is False
    assert task_manager.cancel("inconnue") is False


def test_finish_mismatch_is_terminal():
    def target(handle):
        handle.finish(task_manager.MISMATCH, {"match": False})
        handle.done({"ignored": True})
        handle.fail("ignore aussi")

    task_id = task_manager.submit("seed_match", "R", target)
    task = _wait_state(task_id, "mismatch")
    time.sleep(0.05)
    task = task_manager.get(task_id)
    assert task["state"] == "mismatch"
    assert task["result"] == {"match": False}
    assert task["error"] is None
    assert task_manager.MISMATCH in task_manager.TERMINAL


def test_queue_runs_one_at_a_time_fifo():
    gates = [threading.Event() for _ in range(3)]
    order = []

    def make(i):
        def target(handle):
            order.append(i)
            assert gates[i].wait(WAIT)
        return target

    ids = [task_manager.submit("commit", f"R{i}", make(i), queue="commit") for i in range(3)]
    try:
        _wait_state(ids[0], "running")
        assert task_manager.get(ids[1])["state"] == "queued"
        assert task_manager.get(ids[2])["state"] == "queued"
        listing = task_manager.list_tasks()
        assert [t["id"] for t in listing["active"]] == [ids[0]]
        assert [t["id"] for t in listing["queued"]] == ids[1:]

        gates[0].set()
        _wait_state(ids[0], "done")
        _wait_state(ids[1], "running")
        assert task_manager.get(ids[2])["state"] == "queued"
        gates[1].set()
        _wait_state(ids[2], "running")
        gates[2].set()
        _wait_state(ids[2], "done")
        assert order == [0, 1, 2]
    finally:
        for g in gates:
            g.set()


def test_other_queue_and_no_queue_run_immediately():
    gate = threading.Event()
    try:
        a = task_manager.submit("commit", "A", lambda h: gate.wait(WAIT), queue="commit")
        b = task_manager.submit("integrity", "B", lambda h: gate.wait(WAIT), queue="integrity")
        c = task_manager.submit("upload_preview", "C", lambda h: gate.wait(WAIT))
        for task_id in (a, b, c):
            _wait_state(task_id, "running")
    finally:
        gate.set()


def test_cancel_queued_never_runs():
    gate = threading.Event()
    called = []
    try:
        first = task_manager.submit("commit", "A", lambda h: gate.wait(WAIT), queue="commit")
        second = task_manager.submit(
            "commit", "B", lambda h: called.append(1), queue="commit"
        )
        third = task_manager.submit("commit", "C", lambda h: None, queue="commit")
        _wait_state(first, "running")
        assert task_manager.cancel(second) is True
        assert task_manager.get(second)["state"] == "cancelled"
        _wait_db_state(second, "cancelled")
    finally:
        gate.set()
    _wait_state(third, "done")
    assert called == []
    assert task_manager.get(second)["state"] == "cancelled"


def test_concurrent_finishes_start_each_queued_task_once():
    runs = {}
    lock = threading.Lock()
    gates = {}

    def make(name):
        def target(handle):
            with lock:
                runs[name] = runs.get(name, 0) + 1
            gates[name].wait(WAIT)
        return target

    ids = []
    for q in ("q1", "q2"):
        for i in range(3):
            name = f"{q}-{i}"
            gates[name] = threading.Event()
            ids.append(task_manager.submit("commit", name, make(name), queue=q))
    for g in gates.values():
        g.set()
    for task_id in ids:
        _wait_state(task_id, "done")
    assert runs == {name: 1 for name in gates}


def test_progress_is_throttled_but_latest_visible():
    conn = db.connect()
    with task_manager.track("library_sync", "Synchro") as handle:
        updates = []
        conn.set_trace_callback(
            lambda sql: updates.append(sql)
            if sql.lstrip().upper().startswith("UPDATE TASKS") else None
        )
        try:
            start = time.monotonic()
            for i in range(1, 51):
                handle.progress("syncing", float(i))
            assert time.monotonic() - start < 1.0
        finally:
            conn.set_trace_callback(None)
        assert len(updates) <= 2
        assert task_manager.get(handle.id)["percent"] == 50.0
        assert task_manager.get(handle.id)["step"] == "syncing"
        assert _db_row(handle.id)["percent"] != 50.0
    # la transition terminale vide la derniere progression
    assert _db_row(handle.id)["percent"] == 50.0


def test_recover_marks_running_and_queued_interrupted():
    conn = db.connect()
    conn.execute("BEGIN IMMEDIATE")
    _insert_raw(conn, "old-run", "commit", "running", time.time() - 10)
    _insert_raw(conn, "old-queue", "integrity", "queued", time.time() - 5)
    _insert_raw(conn, "old-done", "commit", "done", time.time() - 5, time.time() - 4)
    conn.execute("COMMIT")
    assert task_manager.recover() == 2
    for task_id in ("old-run", "old-queue"):
        task = task_manager.get(task_id)
        assert task["state"] == "interrupted"
        assert task["error"] == "Interrompue par un redémarrage de nfogen."
        assert task["finished_at"] is not None
    assert task_manager.get("old-done")["state"] == "done"
    assert task_manager.recover() == 0


def test_tasks_survive_reset():
    task_id = task_manager.submit("commit", "R", lambda h: h.done({"a": 1}))
    _wait_db_state(task_id, "done")
    task_manager.reset_for_tests()
    task = task_manager.get(task_id)
    assert task["state"] == "done"
    assert task["result"] == {"a": 1}
    assert [t["id"] for t in task_manager.list_tasks()["recent"]] == [task_id]


def test_list_tasks_recent_order_and_bound():
    conn = db.connect()
    conn.execute("BEGIN IMMEDIATE")
    now = time.time()
    for i in range(250):
        _insert_raw(conn, f"t{i:03d}", "commit", "done", now - 1000, now - 1000 + i)
    conn.execute("COMMIT")
    listing = task_manager.list_tasks()
    assert len(listing["recent"]) == 50
    assert listing["recent"][0]["id"] == "t249"
    assert listing["active"] == [] and listing["queued"] == []
    assert len(task_manager.list_tasks(recent=1000)["recent"]) == 200


def test_purge_keeps_recent_errors_and_caps_library_sync():
    conn = db.connect()
    now = time.time()
    conn.execute("BEGIN IMMEDIATE")
    for i in range(30):
        _insert_raw(conn, f"sync{i:02d}", "library_sync", "done", now - 5000, now - 5000 + i)
    _insert_raw(conn, "running-sync", "library_sync", "running", now - 6000)
    conn.execute("COMMIT")
    task_manager.purge()
    ids = {r[0] for r in conn.execute("SELECT id FROM tasks")}
    assert ids == {f"sync{i:02d}" for i in range(10, 30)} | {"running-sync"}

    conn.execute("BEGIN IMMEDIATE")
    conn.execute("DELETE FROM tasks")
    for i in range(600):
        _insert_raw(conn, f"done{i:03d}", "commit", "done", now - 4000, now - 4000 + i)
    for i in range(5):
        # erreurs les plus recentes : protegees, et hors du plafond de 500
        _insert_raw(conn, f"err{i}", "commit", "error", now - 10, now - 10 + i)
    _insert_raw(conn, "old", "commit", "done", now - 32 * 86400, now - 31 * 86400)
    _insert_raw(conn, "running", "commit", "running", now - 32 * 86400)
    conn.execute("COMMIT")

    task_manager.purge()

    ids = {r[0] for r in conn.execute("SELECT id FROM tasks")}
    dones = sorted(i for i in ids if i.startswith("done"))
    assert dones == [f"done{i:03d}" for i in range(100, 600)]
    assert {f"err{i}" for i in range(5)} <= ids
    assert "old" not in ids
    assert "running" in ids


def test_purge_removes_old_errors():
    conn = db.connect()
    now = time.time()
    conn.execute("BEGIN IMMEDIATE")
    _insert_raw(conn, "olderr", "commit", "error", now - 40 * 86400, now - 40 * 86400)
    conn.execute("COMMIT")
    task_manager.purge()
    assert _db_row("olderr") is None


def test_unusable_db_falls_back_to_memory(tmp_path, monkeypatch, caplog):
    f = tmp_path / "not-a-dir"
    f.write_text("x")
    monkeypatch.setenv("NFOGEN_DATA_DIR", str(f))
    db.reset_for_tests()
    with caplog.at_level(logging.WARNING, logger="nfogen.task_manager"):
        a = task_manager.submit("commit", "A", lambda h: h.done({"x": 1}))
        b = task_manager.submit("commit", "B", lambda h: h.progress("s", 1.0))
        assert _wait_state(a, "done")["result"] == {"x": 1}
        _wait_state(b, "done")
        listing = task_manager.list_tasks()
        assert {t["id"] for t in listing["recent"]} == {a, b}
        assert task_manager.recover() == 0
        task_manager.purge()
    warnings = [
        r for r in caplog.records
        if r.name == "nfogen.task_manager" and r.levelno >= logging.WARNING
    ]
    assert len(warnings) == 1


def test_track_context_records_done_and_error():
    with task_manager.track("library_sync", "Synchro") as handle:
        assert task_manager.get(handle.id)["state"] == "running"
        assert isinstance(handle.cancel_event, threading.Event)
    assert task_manager.get(handle.id)["state"] == "done"

    with pytest.raises(RuntimeError, match="radarr injoignable"):
        with task_manager.track("library_sync", "Synchro", task_id="fixed-id") as h2:
            raise RuntimeError("radarr injoignable")
    assert h2.id == "fixed-id"
    task = task_manager.get("fixed-id")
    assert task["state"] == "error"
    assert task["error"] == "radarr injoignable"

    with pytest.raises(OperationCancelled):
        with task_manager.track("gapscan", "Scan") as h3:
            raise OperationCancelled("stop")
    assert task_manager.get(h3.id)["state"] == "cancelled"

    with task_manager.track("gapscan", "Scan") as h4:
        h4.done({"titres": 3})
    assert task_manager.get(h4.id)["result"] == {"titres": 3}


def test_handle_never_raises_when_db_breaks(monkeypatch):
    def boom(*a, **k):
        raise sqlite3.OperationalError("disk I/O error")

    with task_manager.track("gapscan", "Scan") as handle:
        monkeypatch.setattr(task_manager, "_write_row", boom)
        handle.progress("x", 1.0)
        handle.done({"ok": True})
    assert task_manager.get(handle.id)["state"] == "done"


_SECRET_MESSAGE = (
    "echec https://h/api?apikey=SECRET1&t=movie puis https://t/announce/SECRET2 "
    "et https://u:SECRET3@h/ fin"
)


def _assert_redacted(text):
    for secret in ("SECRET1", "SECRET2", "SECRET3"):
        assert secret not in text
    assert "apikey=***&t=movie" in text
    assert "https://t/announce/***" in text
    assert "https://***@h/" in text
    assert text.startswith("echec ") and text.endswith(" fin")


def _assert_task_redacted(task_id):
    _assert_redacted(task_manager.get(task_id)["error"])
    _assert_redacted(_wait_db_state(task_id, "error")["error"])
    recent = task_manager.list_tasks()["recent"]
    _assert_redacted(next(t for t in recent if t["id"] == task_id)["error"])


def test_error_text_is_redacted():
    def target(handle):
        raise RuntimeError(_SECRET_MESSAGE)

    task_id = task_manager.submit("commit", "R", target)
    _wait_state(task_id, "error")
    _assert_task_redacted(task_id)


def test_fail_and_finish_error_text_is_redacted():
    a = task_manager.submit("commit", "R", lambda h: h.fail(_SECRET_MESSAGE))
    b = task_manager.submit(
        "commit", "R", lambda h: h.finish("error", error=_SECRET_MESSAGE)
    )
    for task_id in (a, b):
        _wait_state(task_id, "error")
        _assert_task_redacted(task_id)
    with pytest.raises(RuntimeError):
        with task_manager.track("gapscan", "Scan") as h:
            raise RuntimeError(_SECRET_MESSAGE)
    _assert_task_redacted(h.id)


def test_redact_params_and_paths():
    redact = task_manager._redact
    assert redact("x?api_key=a&token=b;password=c&Key=d&PassKey=e&q=1") == (
        "x?api_key=***&token=***;password=***&Key=***&PassKey=***&q=1"
    )
    assert redact("http://h/rss/abc/feed") == "http://h/rss/***/feed"
    assert redact("monkey=banane") == "monkey=banane"
    assert redact("rien a cacher") == "rien a cacher"


def test_redact_more_secret_shapes():
    redact = task_manager._redact
    assert redact("u?access_token=AT1&x=2") == "u?access_token=***&x=2"
    assert redact("X-Api-Key=HK1 suite") == "X-Api-Key=*** suite"
    assert redact("headers x-api-key: HK2, autre") == "headers x-api-key: ***, autre"
    assert redact("Authorization header X-API-KEY:HK3") == "Authorization header X-API-KEY:***"
    assert redact('{"apikey": "JK1", "n": 1}') == '{"apikey": "***", "n": 1}'
    assert redact("{'Password': 'JK2'}") == "{'Password': '***'}"
    assert redact('{"token":"JK3"}') == '{"token":"***"}'
    assert redact("(key=ZZ)") == "(key=***)"
    assert redact("[passkey=ZZ2]") == "[passkey=***]"
    assert redact("monkey=3") == "monkey=3"
    assert redact("keyboard layout") == "keyboard layout"
    assert redact("tokenizer=v2") == "tokenizer=v2"
    assert redact("my_api_keys: 4") == "my_api_keys: 4"
    for secret in ("AT1", "HK1", "HK2", "HK3", "JK1", "JK2", "JK3", "ZZ"):
        assert secret not in redact(
            f"u?access_token={secret} X-Api-Key={secret} x-api-key: {secret} "
            f'{{"apikey": "{secret}"}} (key={secret})'
        )


def test_serialization_warning_does_not_hide_db_outage(tmp_path, monkeypatch, caplog):
    with caplog.at_level(logging.WARNING, logger="nfogen.task_manager"):
        a = task_manager.submit("commit", "A", lambda h: h.done({"obj": object()}))
        _wait_state(a, "done")
        b = task_manager.submit("commit", "B", lambda h: h.done({"obj": object()}))
        _wait_state(b, "done")
        f = tmp_path / "not-a-dir"
        f.write_text("x")
        monkeypatch.setenv("NFOGEN_DATA_DIR", str(f))
        db.reset_for_tests()
        c = task_manager.submit("commit", "C", lambda h: None)
        d = task_manager.submit("commit", "D", lambda h: None)
        _wait_state(c, "done")
        _wait_state(d, "done")
    warnings = [
        r.getMessage() for r in caplog.records
        if r.name == "nfogen.task_manager" and r.levelno >= logging.WARNING
    ]
    assert len(warnings) == 2
    assert sum("serialisable" in m for m in warnings) == 1
    assert sum("memoire seule" in m for m in warnings) == 1


def test_transfer_is_memory_only_and_cleared_at_the_end():
    transfer = {"bytes_done": 5, "bytes_total": 10, "rate_bps": 2.0, "eta_seconds": 2.5}
    with task_manager.track("commit", "Copie") as handle:
        handle.progress("staging", 50.0, transfer=transfer)
        assert task_manager.get(handle.id)["transfer"] == transfer
        listed = task_manager.list_tasks()["active"]
        assert [t["transfer"] for t in listed if t["id"] == handle.id] == [transfer]
        handle.progress("generating_nfo", 0.0)
        assert task_manager.get(handle.id)["transfer"] is None
        handle.progress("staging", 60.0, transfer=transfer)
    assert "transfer" not in _db_row(handle.id).keys()
    assert task_manager.get(handle.id)["transfer"] is None
