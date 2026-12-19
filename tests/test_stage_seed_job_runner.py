"""Job « Mise en seed » d'un titre mis en scene (nfogen/stage_seed_job_runner.py)."""
from __future__ import annotations

import importlib
import threading
import time

import pytest

from nfogen import stage_seed_job_runner, staged_seed_store, task_manager, upload_history_store
from nfogen.staged_titles import StagedTitle

_TERMINAL = (task_manager.DONE, task_manager.ERROR, task_manager.MISMATCH, task_manager.CANCELLED)


@pytest.fixture(autouse=True)
def _setup(monkeypatch, tmp_path):
    importlib.reload(stage_seed_job_runner)
    monkeypatch.setattr("nfogen.qbittorrent_check._POLL_INTERVAL_SECONDS", 0.01)
    monkeypatch.setattr(stage_seed_job_runner, "_staging_dir", lambda: str(tmp_path))
    yield


class FakeQB:
    def __init__(self, listings, *, gate: threading.Event | None = None):
        self._listings = list(listings)
        self.added: list[dict] = []
        self.resumed: list[str] = []
        self.closed = False
        self._gate = gate

    def add_torrent(self, torrent_bytes, save_path, filename, **kwargs):
        if self._gate is not None:
            self._gate.wait(5)
        self.added.append({"bytes": torrent_bytes, "save_path": save_path, "filename": filename, **kwargs})

    def list_torrents(self):
        return self._listings.pop(0) if len(self._listings) > 1 else self._listings[0]

    def resume(self, torrent_hash):
        self.resumed.append(torrent_hash)

    def close(self):
        self.closed = True


_NAME = "Film.2020.1080p.BluRay.x265-T"


def _title(tmp_path, infohash: str | None = "abc", name: str = _NAME) -> StagedTitle:
    path = tmp_path / f"{name}.torrent"
    path.write_bytes(b"d4:infod4:name1:aee")
    return StagedTitle(
        release_name=name, torrent_path=str(path), infohash=infohash, staged_at=1.0, error=None,
    )


def _use(monkeypatch, qb):
    monkeypatch.setattr(stage_seed_job_runner, "_qbittorrent", lambda: qb)


def _wait(job_id: str) -> dict:
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        task = task_manager.get(job_id)
        if task is not None and task["state"] in _TERMINAL:
            return task
        time.sleep(0.01)
    raise TimeoutError


def test_seed_one_complete_resumes_and_records(monkeypatch, tmp_path):
    qb = FakeQB([[], [{"hash": "abc", "state": "pausedUP", "progress": 1.0}]])
    _use(monkeypatch, qb)
    task = _wait(stage_seed_job_runner.seed_one(_title(tmp_path), auto=True))
    assert task["state"] == task_manager.DONE and task["kind"] == "stage_seed"
    assert qb.added[0]["paused"] is True and qb.added[0]["tags"] == "NFOGEN"
    assert qb.added[0]["save_path"] == str(tmp_path)
    assert qb.added[0]["filename"] == "Film.2020.1080p.BluRay.x265-T.torrent"
    assert qb.resumed == ["abc"]
    entry = staged_seed_store.get_all()["abc"]
    assert entry["seeded_at"] is not None and entry["auto"] is True


def test_seed_one_mismatch_stays_paused(monkeypatch, tmp_path):
    qb = FakeQB([[], [{"hash": "abc", "state": "missingFiles", "progress": 0.0}]])
    _use(monkeypatch, qb)
    task = _wait(stage_seed_job_runner.seed_one(_title(tmp_path), auto=False))
    assert task["state"] == task_manager.MISMATCH
    assert qb.resumed == []
    entry = staged_seed_store.get_all()["abc"]
    assert entry["seeded_at"] is None and "reste en pause" in entry["reason"]


def test_seed_one_incomplete_progress_is_mismatch(monkeypatch, tmp_path):
    qb = FakeQB([[], [{"hash": "abc", "state": "pausedUP", "progress": 0.98}]])
    _use(monkeypatch, qb)
    task = _wait(stage_seed_job_runner.seed_one(_title(tmp_path), auto=False))
    assert task["state"] == task_manager.MISMATCH
    assert qb.resumed == []


def test_seed_one_already_in_client_records_without_add(monkeypatch, tmp_path):
    qb = FakeQB([[{"hash": "abc", "state": "uploading", "progress": 1.0}]])
    _use(monkeypatch, qb)
    assert _wait(stage_seed_job_runner.seed_one(_title(tmp_path), auto=False))["state"] == task_manager.DONE
    assert qb.added == [] and staged_seed_store.get_all()["abc"]["seeded_at"] is not None


def test_seed_one_dedupes_running_job(monkeypatch, tmp_path):
    gate = threading.Event()
    qb = FakeQB([[], [{"hash": "abc", "state": "pausedUP", "progress": 1.0}]], gate=gate)
    _use(monkeypatch, qb)
    title = _title(tmp_path)
    first = stage_seed_job_runner.seed_one(title, auto=True)
    second = stage_seed_job_runner.seed_one(title, auto=False)
    gate.set()
    assert first == second
    _wait(first)
    assert len(qb.added) == 1


def test_seed_one_unreadable_title_raises(monkeypatch, tmp_path):
    _use(monkeypatch, FakeQB([[]]))
    with pytest.raises(ValueError):
        stage_seed_job_runner.seed_one(_title(tmp_path, infohash=None), auto=False)


def test_seed_one_unavailable_without_qbittorrent(monkeypatch, tmp_path):
    monkeypatch.setattr(stage_seed_job_runner, "_qbittorrent", lambda: None)
    with pytest.raises(stage_seed_job_runner.SeedUnavailable):
        stage_seed_job_runner.seed_one(_title(tmp_path), auto=False)


def test_seed_one_records_upload_history_when_known(monkeypatch, tmp_path):
    key = ("movie", 42)
    upload_history_store.record(key, kind="committed", release_name="Film.2020.1080p.BluRay.x265-T")
    qb = FakeQB([[], [{"hash": "abc", "state": "pausedUP", "progress": 1.0}]])
    _use(monkeypatch, qb)
    _wait(stage_seed_job_runner.seed_one(_title(tmp_path), auto=True))
    assert upload_history_store.seeding_entry_for("Film.2020.1080p.BluRay.x265-T")["auto"] is True


def test_seed_one_already_in_client_incomplete_is_mismatch(monkeypatch, tmp_path):
    qb = FakeQB([[{"hash": "abc", "state": "missingFiles", "progress": 0.4}]])
    _use(monkeypatch, qb)
    task = _wait(stage_seed_job_runner.seed_one(_title(tmp_path), auto=False))
    assert task["state"] == task_manager.MISMATCH
    assert qb.resumed == [] and staged_seed_store.get_all()["abc"]["seeded_at"] is None


def test_seed_one_already_in_client_paused_complete_resumes(monkeypatch, tmp_path):
    qb = FakeQB([[{"hash": "abc", "state": "pausedUP", "progress": 1.0}]])
    _use(monkeypatch, qb)
    assert _wait(stage_seed_job_runner.seed_one(_title(tmp_path), auto=False))["state"] == task_manager.DONE
    assert qb.resumed == ["abc"] and qb.added == []
