"""Tests de nfogen.seed_match_job_runner. Meme convention que
test_integrity_job_runner.py."""
from __future__ import annotations

import importlib
import threading
import time

import pytest

from nfogen import seed_match_job_runner, task_manager, tracker_pacer
from nfogen.qbittorrent_client import QBittorrentError
from nfogen.torznab_client import TorznabClient, TorznabError


@pytest.fixture(autouse=True)
def _reset_runner():
    importlib.reload(seed_match_job_runner)
    yield
    importlib.reload(seed_match_job_runner)


def _wait_until_terminal(job_id: str, timeout: float = 5.0) -> dict:
    deadline = time.monotonic() + timeout
    while True:
        status = seed_match_job_runner.status(job_id)
        if status is not None and status["state"] in ("done", "mismatch", "error", "cancelled"):
            return status
        if time.monotonic() > deadline:
            raise TimeoutError("la tâche de test ne s'est jamais terminée")
        time.sleep(0.01)


class _FakeTorf:
    infohash = "abc123"
    files = ()


def _fake_torf_read(path):
    return _FakeTorf()


class FakeTracker:
    def __init__(self, torrent_bytes=b"d8:announce..."):
        self._torrent_bytes = torrent_bytes

    def download(self, guid):
        return self._torrent_bytes


class FakeQBittorrent:
    def __init__(self, list_results):
        self._added = None
        self._resumed = None
        self._list_results = list_results

    def add_torrent(self, torrent_bytes, save_path, filename, **kwargs):
        self._added = {"torrent_bytes": torrent_bytes, "save_path": save_path, "kwargs": kwargs}

    def list_torrents(self):
        # Avant l'ajout, le torrent n'est pas encore dans le client.
        return self._list_results if self._added is not None else []

    def resume(self, torrent_hash):
        self._resumed = torrent_hash


def test_start_returns_job_id_immediately_and_reaches_done(monkeypatch):
    monkeypatch.setattr("nfogen.seed_match_job_runner.torf.Torrent.read", staticmethod(_fake_torf_read))
    monkeypatch.setattr("nfogen.seed_match_job_runner._POLL_INTERVAL_SECONDS", 0.01)
    tracker = FakeTracker()
    qb = FakeQBittorrent([{"hash": "abc123", "progress": 1.0, "state": "pausedUP"}])

    job_id = seed_match_job_runner.start(tracker, qb, "guid-1", [], "/staging", "Movie.2020-TEAM")
    status = _wait_until_terminal(job_id)

    assert status["state"] == "done"
    assert qb._added["kwargs"]["paused"] is True
    assert qb._added["kwargs"]["tags"] == "NFOGEN"
    assert qb._resumed == "abc123"


def test_start_reaches_mismatch_when_progress_incomplete(monkeypatch):
    monkeypatch.setattr("nfogen.seed_match_job_runner.torf.Torrent.read", staticmethod(_fake_torf_read))
    monkeypatch.setattr("nfogen.seed_match_job_runner._POLL_INTERVAL_SECONDS", 0.01)
    tracker = FakeTracker()
    qb = FakeQBittorrent([{"hash": "abc123", "progress": 0.5, "state": "pausedUP"}])

    job_id = seed_match_job_runner.start(tracker, qb, "guid-1", [], "/staging", "Movie.2020-TEAM")
    status = _wait_until_terminal(job_id)

    assert status["state"] == "mismatch"
    assert qb._resumed is None
    assert status["result"]["warning"]


def test_start_reaches_mismatch_on_missing_files(monkeypatch):
    monkeypatch.setattr("nfogen.seed_match_job_runner.torf.Torrent.read", staticmethod(_fake_torf_read))
    monkeypatch.setattr("nfogen.seed_match_job_runner._POLL_INTERVAL_SECONDS", 0.01)
    tracker = FakeTracker()
    qb = FakeQBittorrent([{"hash": "abc123", "progress": 0.0, "state": "missingFiles"}])

    job_id = seed_match_job_runner.start(tracker, qb, "guid-1", [], "/staging", "Movie.2020-TEAM")
    status = _wait_until_terminal(job_id)

    assert status["state"] == "mismatch"
    assert qb._resumed is None


def test_start_reaches_error_when_download_fails(monkeypatch):
    class FailingTracker:
        def download(self, guid):
            raise TorznabError("panne réseau")

    job_id = seed_match_job_runner.start(
        FailingTracker(), FakeQBittorrent([]), "guid-1", [], "/staging", "Movie.2020-TEAM",
    )
    status = _wait_until_terminal(job_id)
    assert status["state"] == "error"
    assert "panne réseau" in status["error"]


def test_start_reaches_error_when_qbittorrent_add_fails(monkeypatch):
    monkeypatch.setattr("nfogen.seed_match_job_runner.torf.Torrent.read", staticmethod(_fake_torf_read))

    class FailingQBittorrent(FakeQBittorrent):
        def add_torrent(self, torrent_bytes, save_path, filename, **kwargs):
            raise QBittorrentError("connexion échouée")

    job_id = seed_match_job_runner.start(
        FakeTracker(), FailingQBittorrent([]), "guid-1", [], "/staging", "Movie.2020-TEAM",
    )
    status = _wait_until_terminal(job_id)
    assert status["state"] == "error"
    assert "connexion échouée" in status["error"]


def test_start_reaches_error_on_verification_timeout(monkeypatch):
    monkeypatch.setattr("nfogen.seed_match_job_runner.torf.Torrent.read", staticmethod(_fake_torf_read))
    monkeypatch.setattr("nfogen.seed_match_job_runner._POLL_INTERVAL_SECONDS", 0.01)
    monkeypatch.setattr("nfogen.seed_match_job_runner._CHECK_TIMEOUT_SECONDS", 0.03)
    tracker = FakeTracker()
    # hash absent de list_torrents() -> jamais trouve, doit finir par un timeout
    qb = FakeQBittorrent([])

    job_id = seed_match_job_runner.start(tracker, qb, "guid-1", [], "/staging", "Movie.2020-TEAM")
    status = _wait_until_terminal(job_id, timeout=2.0)
    assert status["state"] == "error"
    assert "trop longue" in status["error"] or "qBittorrent" in status["error"]


def test_cancel_before_add_never_calls_add_torrent(monkeypatch):
    monkeypatch.setattr("nfogen.seed_match_job_runner.torf.Torrent.read", staticmethod(_fake_torf_read))
    started = threading.Event()
    added_called = threading.Event()

    class SlowTracker:
        def download(self, guid):
            started.set()
            time.sleep(0.2)
            return b"torrent-bytes"

    class TrackedQBittorrent(FakeQBittorrent):
        def add_torrent(self, *args, **kwargs):
            added_called.set()
            super().add_torrent(*args, **kwargs)

    job_id = seed_match_job_runner.start(
        SlowTracker(), TrackedQBittorrent([]), "guid-1", [], "/staging", "Movie.2020-TEAM",
    )
    assert started.wait(timeout=5)
    assert seed_match_job_runner.cancel(job_id) is True
    status = _wait_until_terminal(job_id)
    assert status["state"] == "cancelled"
    assert not added_called.is_set()


def test_status_of_unknown_job_is_none():
    assert seed_match_job_runner.status("does-not-exist") is None


def test_cancel_unknown_job_returns_false():
    assert seed_match_job_runner.cancel("does-not-exist") is False


# --------------------------------------------------------------------------- #
# Registre des taches (task_manager)
# --------------------------------------------------------------------------- #
def _wait_registry_terminal(task_id: str, timeout: float = 5.0) -> dict:
    deadline = time.monotonic() + timeout
    while True:
        snap = task_manager.get(task_id)
        if snap is not None and snap["state"] in task_manager.TERMINAL:
            return snap
        if time.monotonic() > deadline:
            raise TimeoutError("la tâche du registre ne s'est jamais terminée")
        time.sleep(0.01)

class _BoomThread:
    def __init__(self, *args, **kwargs):
        pass

    def start(self):
        raise RuntimeError("plus de threads")


def test_seed_match_mismatch_is_terminal_in_registry(monkeypatch):
    monkeypatch.setattr("nfogen.seed_match_job_runner.torf.Torrent.read", staticmethod(_fake_torf_read))
    monkeypatch.setattr("nfogen.seed_match_job_runner._POLL_INTERVAL_SECONDS", 0.01)
    qb = FakeQBittorrent([{"hash": "abc123", "progress": 0.5, "state": "pausedUP"}])

    job_id = seed_match_job_runner.start(FakeTracker(), qb, "guid-1", [], "/staging", "Movie.2020-TEAM")
    snap = _wait_registry_terminal(job_id)

    assert snap["id"] == job_id
    assert snap["kind"] == "seed_match"
    assert snap["title"] == "Movie.2020-TEAM"
    assert snap["state"] == task_manager.MISMATCH
    assert snap["result"]["warning"]
    assert seed_match_job_runner.status(job_id)["state"] == "mismatch"


def test_seed_match_done_is_done_in_registry(monkeypatch):
    monkeypatch.setattr("nfogen.seed_match_job_runner.torf.Torrent.read", staticmethod(_fake_torf_read))
    monkeypatch.setattr("nfogen.seed_match_job_runner._POLL_INTERVAL_SECONDS", 0.01)
    qb = FakeQBittorrent([{"hash": "abc123", "progress": 1.0, "state": "pausedUP"}])

    job_id = seed_match_job_runner.start(FakeTracker(), qb, "guid-1", [], "/staging", "Movie.2020-TEAM")
    snap = _wait_registry_terminal(job_id)

    assert snap["state"] == "done"
    assert snap["result"] == {"warning": None}


def test_seed_match_error_is_error_in_registry():
    class FailingTracker:
        def download(self, guid):
            raise TorznabError("panne réseau")

    job_id = seed_match_job_runner.start(
        FailingTracker(), FakeQBittorrent([]), "guid-1", [], "/staging", "Movie.2020-TEAM",
    )
    snap = _wait_registry_terminal(job_id)
    assert snap["state"] == "error"
    assert "panne réseau" in snap["error"]


def test_seed_match_cancel_during_pacer_wait_ends_cancelled():
    """Le client recoit l'Event de la tache : une attente du regulateur
    (tracker en pause) est interrompue par l'annulation du registre."""
    pacer = tracker_pacer.for_profile("c411-seedtest", 0.0)
    pacer.report("rate_limited", 3600.0)  # tracker en pause pour une heure

    class _Http:
        def get(self, *args, **kwargs):  # ne doit jamais etre atteint
            raise AssertionError("requete envoyee malgre la pause")

    client = TorznabClient("cle-test", http_client=_Http(), pacer=pacer)
    assert client.cancel_event is None

    job_id = seed_match_job_runner.start(
        client, FakeQBittorrent([]), "guid-1", [], "/staging", "Movie.2020-TEAM",
    )
    time.sleep(0.2)  # laisse la tache entrer dans l'attente du regulateur
    assert task_manager.cancel(job_id) is True
    started = time.monotonic()
    status = _wait_until_terminal(job_id, timeout=3.0)

    assert time.monotonic() - started < 1.5
    assert status["state"] == "cancelled"
    assert _wait_registry_terminal(job_id)["state"] == "cancelled"
    assert client.cancel_event is not None


def test_seed_match_registry_start_failure_is_mirrored(monkeypatch):
    monkeypatch.setattr(task_manager.threading, "Thread", _BoomThread)
    job_id = seed_match_job_runner.start(FakeTracker(), FakeQBittorrent([]), "g", [], "/s", "R")
    monkeypatch.undo()

    status = seed_match_job_runner.status(job_id)
    assert status["state"] == "error"
    assert seed_match_job_runner.cancel(job_id) is False


# --------------------------------------------------------------------------- #
# Cross-seed d'une release renommee : liens sous les noms du torrent C411
# --------------------------------------------------------------------------- #
def _real_torrent(tmp_path, name: str, files: dict[str, bytes]):
    import os

    import torf

    root = tmp_path / "build" / name
    if len(files) == 1 and next(iter(files)) == name:
        root.parent.mkdir(parents=True, exist_ok=True)
        root.write_bytes(files[name])
    else:
        for rel, data in files.items():
            (root / rel).parent.mkdir(parents=True, exist_ok=True)
            (root / rel).write_bytes(data)
    t = torf.Torrent(path=os.fspath(root), trackers=["http://t/a"], private=True)
    t.generate()
    return t


def test_link_torrent_files_single_file_renamed(tmp_path):
    import os

    local = tmp_path / "media" / "Local.Name.mkv"
    local.parent.mkdir()
    local.write_bytes(b"abcdef")
    staging = tmp_path / "staging"
    staging.mkdir()
    torrent = _real_torrent(tmp_path, "C411.Name.mkv", {"C411.Name.mkv": b"abcdef"})

    seed_match_job_runner.link_torrent_files(torrent, [str(local)], str(staging))

    target = staging / "C411.Name.mkv"
    assert target.exists() and os.path.samefile(target, local)


def test_link_torrent_files_season_folder(tmp_path):
    media = tmp_path / "media"
    media.mkdir()
    (media / "a.mkv").write_bytes(b"1" * 5)
    (media / "b.mkv").write_bytes(b"2" * 7)
    staging = tmp_path / "staging"
    staging.mkdir()
    torrent = _real_torrent(tmp_path, "Show.S01", {"E01.mkv": b"1" * 5, "E02.mkv": b"2" * 7})

    seed_match_job_runner.link_torrent_files(
        torrent, [str(media / "a.mkv"), str(media / "b.mkv")], str(staging),
    )

    assert (staging / "Show.S01" / "E01.mkv").read_bytes() == b"1" * 5
    assert (staging / "Show.S01" / "E02.mkv").read_bytes() == b"2" * 7


def test_link_torrent_files_ambiguous_sizes_raise(tmp_path):
    media = tmp_path / "media"
    media.mkdir()
    (media / "a.mkv").write_bytes(b"1" * 5)
    (media / "b.mkv").write_bytes(b"2" * 5)
    staging = tmp_path / "staging"
    staging.mkdir()
    torrent = _real_torrent(tmp_path, "Show.S01", {"E01.mkv": b"1" * 5, "E02.mkv": b"2" * 5})

    with pytest.raises(seed_match_job_runner.SeedMatchError):
        seed_match_job_runner.link_torrent_files(
            torrent, [str(media / "a.mkv"), str(media / "b.mkv")], str(staging),
        )
    assert list(staging.iterdir()) == []


def test_run_skips_add_when_already_in_client(monkeypatch):
    monkeypatch.setattr("nfogen.seed_match_job_runner.torf.Torrent.read", staticmethod(_fake_torf_read))
    monkeypatch.setattr("nfogen.seed_match_job_runner._POLL_INTERVAL_SECONDS", 0.01)

    class PresentQBittorrent(FakeQBittorrent):
        def list_torrents(self):
            return self._list_results

    qb = PresentQBittorrent([{"hash": "abc123", "progress": 1.0, "state": "stalledUP"}])
    calls = []
    job_id = seed_match_job_runner.start(
        FakeTracker(), qb, "guid-1", [], "/staging", "Movie.2020-TEAM",
        on_done=lambda torrent: calls.append(torrent.infohash),
    )
    status = _wait_until_terminal(job_id)
    assert status["state"] == "done"
    assert qb._added is None
    assert calls == ["abc123"]


def test_run_calls_on_done_after_check(monkeypatch):
    monkeypatch.setattr("nfogen.seed_match_job_runner.torf.Torrent.read", staticmethod(_fake_torf_read))
    monkeypatch.setattr("nfogen.seed_match_job_runner._POLL_INTERVAL_SECONDS", 0.01)
    qb = FakeQBittorrent([{"hash": "abc123", "progress": 1.0, "state": "pausedUP"}])
    calls = []
    job_id = seed_match_job_runner.start(
        FakeTracker(), qb, "guid-1", [], "/staging", "Movie.2020-TEAM",
        on_done=lambda torrent: calls.append(torrent.infohash),
    )
    status = _wait_until_terminal(job_id)
    assert status["state"] == "done"
    assert qb._added["save_path"] == "/staging"
    assert calls == ["abc123"]


def test_run_on_done_failure_keeps_done(monkeypatch):
    monkeypatch.setattr("nfogen.seed_match_job_runner.torf.Torrent.read", staticmethod(_fake_torf_read))
    monkeypatch.setattr("nfogen.seed_match_job_runner._POLL_INTERVAL_SECONDS", 0.01)
    qb = FakeQBittorrent([{"hash": "abc123", "progress": 1.0, "state": "pausedUP"}])

    def boom(torrent):
        raise OSError("nettoyage impossible")

    job_id = seed_match_job_runner.start(FakeTracker(), qb, "guid-1", [], "/staging", "M", on_done=boom)
    assert _wait_until_terminal(job_id)["state"] == "done"
