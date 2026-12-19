"""Tests de nfogen.commit_job_runner (execution en tache de fond de
commit_upload(), AUTOMATION.md sous-projet 4c). Contrairement a
gapscan_runner (un seul scan a la fois), plusieurs taches en parallele --
indexees par job_id. Double de test pour upload_prep.commit_upload (pas
d'I/O reelle ici -- deja couverte par test_upload_prep.py/test_file_staging.py/
test_torrent_builder.py)."""
from __future__ import annotations

import importlib
import threading
import time

import pytest

from nfogen import commit_job_runner, task_manager, upload_history_store
from nfogen.cancellation import OperationCancelled
from nfogen.upload_prep import CommitResult, ProposedFile


@pytest.fixture(autouse=True)
def _reset_runner():
    """Etat en memoire du module : repart de zero a chaque test (meme
    convention que test_gapscan_runner.py)."""
    importlib.reload(commit_job_runner)
    yield
    importlib.reload(commit_job_runner)


FILES = [ProposedFile(source_path="/x.mkv", staged_name="X.mkv")]


def _wait_until_terminal(job_id: str, timeout: float = 5.0) -> dict:
    deadline = time.monotonic() + timeout
    while True:
        status = commit_job_runner.status(job_id)
        if status is not None and status["state"] in ("done", "error", "cancelled"):
            return status
        if time.monotonic() > deadline:
            raise TimeoutError("la tâche de test ne s'est jamais terminée")
        time.sleep(0.01)


def _stub_resolve_staging_config(monkeypatch) -> None:
    monkeypatch.setattr(
        "nfogen.commit_job_runner.upload_prep.resolve_staging_config",
        lambda profile: ("/staging", "https://announce"),
    )


# --------------------------------------------------------------------------- #
# start() : verification synchrone AVANT de demarrer une tache
# --------------------------------------------------------------------------- #
def test_start_raises_synchronously_when_staging_not_configured(monkeypatch):
    monkeypatch.setattr(
        "nfogen.commit_job_runner.upload_prep.resolve_staging_config",
        lambda profile: (_ for _ in ()).throw(ValueError("Dossier de mise en scène non configuré.")),
    )
    with pytest.raises(ValueError, match="scène"):
        commit_job_runner.start("X", FILES)


def test_start_returns_a_job_id_immediately_without_waiting(monkeypatch):
    _stub_resolve_staging_config(monkeypatch)
    release_gate = threading.Event()

    def fake_commit_upload(release_name, files, profile, on_progress=None, cancel_event=None, **kwargs):
        release_gate.wait(timeout=5)
        return CommitResult(release_name=release_name, staged_path="p", torrent_path="t", nfo_path="n")

    monkeypatch.setattr("nfogen.commit_job_runner.upload_prep.commit_upload", fake_commit_upload)

    job_id = commit_job_runner.start("X", FILES)
    assert job_id  # renvoye sans attendre fake_commit_upload (bloque sur release_gate)
    assert commit_job_runner.status(job_id)["state"] == "staging"

    release_gate.set()
    status = _wait_until_terminal(job_id)
    assert status["state"] == "done"
    assert status["result"]["staged_path"] == "p"


# --------------------------------------------------------------------------- #
# Progression
# --------------------------------------------------------------------------- #
def test_on_progress_updates_job_state_and_percent(monkeypatch):
    _stub_resolve_staging_config(monkeypatch)
    reached_50 = threading.Event()
    release_gate = threading.Event()

    def fake_commit_upload(release_name, files, profile, on_progress=None, cancel_event=None, **kwargs):
        on_progress("staging", 50.0)
        reached_50.set()
        release_gate.wait(timeout=5)
        return CommitResult(release_name=release_name, staged_path="p", torrent_path="t", nfo_path="n")

    monkeypatch.setattr("nfogen.commit_job_runner.upload_prep.commit_upload", fake_commit_upload)

    job_id = commit_job_runner.start("X", FILES)
    assert reached_50.wait(timeout=5)
    status = commit_job_runner.status(job_id)
    assert status["state"] == "staging"
    assert status["percent"] == 50.0

    release_gate.set()
    final = _wait_until_terminal(job_id)
    assert final["state"] == "done"


def test_transfer_is_exposed_during_staging_only(monkeypatch):
    _stub_resolve_staging_config(monkeypatch)
    in_staging = threading.Event()
    gate = threading.Event()
    transfer = {"bytes_done": 5, "bytes_total": 10, "rate_bps": 2.0, "eta_seconds": 2.5}

    def fake_commit_upload(release_name, files, profile, on_progress=None, on_transfer=None,
                           cancel_event=None, **kwargs):
        on_transfer(transfer)
        on_progress("staging", 50.0)
        in_staging.set()
        gate.wait(timeout=5)
        on_progress("generating_nfo", 0.0)
        return CommitResult(release_name=release_name, staged_path="p", torrent_path="t", nfo_path="n")

    monkeypatch.setattr("nfogen.commit_job_runner.upload_prep.commit_upload", fake_commit_upload)

    job_id = commit_job_runner.start("X", FILES)
    assert in_staging.wait(timeout=5)
    assert commit_job_runner.status(job_id)["transfer"] == transfer
    assert task_manager.get(job_id)["transfer"] == transfer
    gate.set()
    final = _wait_until_terminal(job_id)
    assert final["state"] == "done"
    assert final["transfer"] is None


# --------------------------------------------------------------------------- #
# Annulation
# --------------------------------------------------------------------------- #
def test_cancel_sets_the_event_and_job_reaches_cancelled_state(monkeypatch):
    _stub_resolve_staging_config(monkeypatch)
    started = threading.Event()

    def fake_commit_upload(release_name, files, profile, on_progress=None, cancel_event=None, **kwargs):
        started.set()
        while not cancel_event.is_set():
            time.sleep(0.01)
        raise OperationCancelled("annulé")

    monkeypatch.setattr("nfogen.commit_job_runner.upload_prep.commit_upload", fake_commit_upload)

    job_id = commit_job_runner.start("X", FILES)
    assert started.wait(timeout=5)
    assert commit_job_runner.cancel(job_id) is True

    status = _wait_until_terminal(job_id)
    assert status["state"] == "cancelled"


def test_cancel_unknown_job_returns_false():
    assert commit_job_runner.cancel("does-not-exist") is False


def test_cancel_already_finished_job_returns_false(monkeypatch):
    _stub_resolve_staging_config(monkeypatch)

    def fake_commit_upload(release_name, files, profile, on_progress=None, cancel_event=None, **kwargs):
        return CommitResult(release_name=release_name, staged_path="p", torrent_path="t", nfo_path="n")

    monkeypatch.setattr("nfogen.commit_job_runner.upload_prep.commit_upload", fake_commit_upload)
    job_id = commit_job_runner.start("X", FILES)
    _wait_until_terminal(job_id)

    assert commit_job_runner.cancel(job_id) is False


# --------------------------------------------------------------------------- #
# Erreurs
# --------------------------------------------------------------------------- #
def test_error_during_commit_sets_error_state_with_message(monkeypatch):
    _stub_resolve_staging_config(monkeypatch)

    def fake_commit_upload(release_name, files, profile, on_progress=None, cancel_event=None, **kwargs):
        raise RuntimeError("NAS déconnecté")

    monkeypatch.setattr("nfogen.commit_job_runner.upload_prep.commit_upload", fake_commit_upload)
    job_id = commit_job_runner.start("X", FILES)

    status = _wait_until_terminal(job_id)
    assert status["state"] == "error"
    assert "NAS déconnecté" in status["error"]


# --------------------------------------------------------------------------- #
# Historique "deja traite" (AUTOMATION.md, sous-projet 8)
# --------------------------------------------------------------------------- #
def test_start_records_history_on_done(monkeypatch, tmp_path):
    _stub_resolve_staging_config(monkeypatch)

    def fake_commit_upload(release_name, files, profile, on_progress=None, cancel_event=None, **kwargs):
        return CommitResult(release_name=release_name, staged_path="p", torrent_path="t", nfo_path="n")

    monkeypatch.setattr("nfogen.commit_job_runner.upload_prep.commit_upload", fake_commit_upload)

    job_id = commit_job_runner.start("R", FILES, media_type="movie", radarr_movie_id=42)
    _wait_until_terminal(job_id)

    key = upload_history_store.processed_key("movie", 42, None)
    assert upload_history_store.is_processed(key)


def test_start_relays_identifiers_to_commit_upload(monkeypatch, tmp_path):
    """Necessaire pour que commit_upload() puisse decider si un fichier de
    mise en scene deja present est un dechet regenerable ou un titre deja
    traite ('[Errno 17] File exists')."""
    _stub_resolve_staging_config(monkeypatch)
    captured: dict = {}

    def fake_commit_upload(release_name, files, profile, on_progress=None, cancel_event=None, **kwargs):
        captured.update(kwargs)
        return CommitResult(release_name=release_name, staged_path="p", torrent_path="t", nfo_path="n")

    monkeypatch.setattr("nfogen.commit_job_runner.upload_prep.commit_upload", fake_commit_upload)

    job_id = commit_job_runner.start(
        "R", FILES, media_type="series", sonarr_series_id=7, season_number=2,
    )
    _wait_until_terminal(job_id)

    assert captured["media_type"] == "series"
    assert captured["sonarr_series_id"] == 7
    assert captured["season_number"] == 2


def test_start_without_identifiers_does_not_record_history(monkeypatch, tmp_path):
    _stub_resolve_staging_config(monkeypatch)

    def fake_commit_upload(release_name, files, profile, on_progress=None, cancel_event=None, **kwargs):
        return CommitResult(release_name=release_name, staged_path="p", torrent_path="t", nfo_path="n")

    monkeypatch.setattr("nfogen.commit_job_runner.upload_prep.commit_upload", fake_commit_upload)

    job_id = commit_job_runner.start("R", FILES)  # aucun identifiant fourni
    _wait_until_terminal(job_id)

    assert not upload_history_store.is_processed(("movie", 42))


def test_start_records_staged_path_for_later_seed_queue_lookup(monkeypatch, tmp_path):
    """AUTOMATION.md, sous-projet 6 : le chemin de mise en scene doit
    survivre bien apres le Confirmer d'origine, pour la file d'attente
    'A mettre en seed' (la moderation C411 n'est pas immediate)."""
    _stub_resolve_staging_config(monkeypatch)

    def fake_commit_upload(release_name, files, profile, on_progress=None, cancel_event=None, **kwargs):
        return CommitResult(
            release_name=release_name, staged_path=str(tmp_path / "staging" / "R.mkv"),
            torrent_path="t", nfo_path="n",
        )

    monkeypatch.setattr("nfogen.commit_job_runner.upload_prep.commit_upload", fake_commit_upload)

    job_id = commit_job_runner.start("R", FILES, media_type="movie", radarr_movie_id=42)
    _wait_until_terminal(job_id)

    upload_history_store.record(
        upload_history_store.processed_key("movie", 42, None), kind="sent", release_name="R"
    )
    entries = upload_history_store.pending_seed_entries()
    assert entries[0]["staged_path"] == str(tmp_path / "staging" / "R.mkv")


# --------------------------------------------------------------------------- #
# Registre / liste
# --------------------------------------------------------------------------- #
def test_status_of_unknown_job_is_none():
    assert commit_job_runner.status("does-not-exist") is None


def test_list_jobs_includes_multiple_concurrent_and_finished_jobs(monkeypatch):
    _stub_resolve_staging_config(monkeypatch)

    def fake_commit_upload(release_name, files, profile, on_progress=None, cancel_event=None, **kwargs):
        return CommitResult(release_name=release_name, staged_path="p", torrent_path="t", nfo_path="n")

    monkeypatch.setattr("nfogen.commit_job_runner.upload_prep.commit_upload", fake_commit_upload)
    job_id_1 = commit_job_runner.start("A", FILES)
    job_id_2 = commit_job_runner.start("B", FILES)
    _wait_until_terminal(job_id_1)
    _wait_until_terminal(job_id_2)

    ids = {j["job_id"] for j in commit_job_runner.list_jobs()}
    assert {job_id_1, job_id_2} <= ids


# --------------------------------------------------------------------------- #
# File d'attente "commit" du registre des taches (une mise en scene a la fois)
# --------------------------------------------------------------------------- #
def _wait_for_state(job_id: str, state: str, timeout: float = 5.0) -> dict:
    deadline = time.monotonic() + timeout
    while True:
        status = commit_job_runner.status(job_id)
        if status is not None and status["state"] == state:
            return status
        if time.monotonic() > deadline:
            raise TimeoutError(f"la tâche n'a jamais atteint l'état {state}")
        time.sleep(0.01)


def test_second_commit_is_queued_until_first_finishes(monkeypatch):
    _stub_resolve_staging_config(monkeypatch)
    first_started = threading.Event()
    gate = threading.Event()
    calls: list[str] = []

    def fake_commit_upload(release_name, files, profile, on_progress=None, cancel_event=None, **kwargs):
        calls.append(release_name)
        if release_name == "A":
            first_started.set()
            gate.wait(timeout=5)
        return CommitResult(release_name=release_name, staged_path="p", torrent_path="t", nfo_path="n")

    monkeypatch.setattr("nfogen.commit_job_runner.upload_prep.commit_upload", fake_commit_upload)

    id1 = commit_job_runner.start("A", FILES)
    assert first_started.wait(timeout=5)
    id2 = commit_job_runner.start("B", FILES)
    assert commit_job_runner.status(id1)["state"] == "staging"
    assert commit_job_runner.status(id2)["state"] == "queued"
    assert calls == ["A"]

    gate.set()
    assert _wait_until_terminal(id1)["state"] == "done"
    assert _wait_until_terminal(id2)["state"] == "done"
    assert calls == ["A", "B"]


def test_queued_commit_passes_through_staging_state(monkeypatch):
    _stub_resolve_staging_config(monkeypatch)
    first_started = threading.Event()
    gate1 = threading.Event()
    gate2 = threading.Event()

    def fake_commit_upload(release_name, files, profile, on_progress=None, cancel_event=None, **kwargs):
        if release_name == "A":
            first_started.set()
            gate1.wait(timeout=5)
        else:
            gate2.wait(timeout=5)
        return CommitResult(release_name=release_name, staged_path="p", torrent_path="t", nfo_path="n")

    monkeypatch.setattr("nfogen.commit_job_runner.upload_prep.commit_upload", fake_commit_upload)

    id1 = commit_job_runner.start("A", FILES)
    assert first_started.wait(timeout=5)
    id2 = commit_job_runner.start("B", FILES)
    assert commit_job_runner.status(id2)["state"] == "queued"

    gate1.set()
    _wait_for_state(id2, "staging")
    gate2.set()
    assert _wait_until_terminal(id2)["state"] == "done"
    assert _wait_until_terminal(id1)["state"] == "done"


def test_cancel_queued_commit_never_runs(monkeypatch):
    _stub_resolve_staging_config(monkeypatch)
    first_started = threading.Event()
    gate = threading.Event()
    calls: list[str] = []

    def fake_commit_upload(release_name, files, profile, on_progress=None, cancel_event=None, **kwargs):
        calls.append(release_name)
        first_started.set()
        gate.wait(timeout=5)
        return CommitResult(release_name=release_name, staged_path="p", torrent_path="t", nfo_path="n")

    monkeypatch.setattr("nfogen.commit_job_runner.upload_prep.commit_upload", fake_commit_upload)

    id1 = commit_job_runner.start("A", FILES)
    assert first_started.wait(timeout=5)
    id2 = commit_job_runner.start("B", FILES)
    assert commit_job_runner.status(id2)["state"] == "queued"

    assert commit_job_runner.cancel(id2) is True
    status2 = commit_job_runner.status(id2)
    assert status2["state"] == "cancelled"
    assert status2["finished_at"] is not None

    gate.set()
    assert _wait_until_terminal(id1)["state"] == "done"
    time.sleep(0.1)
    assert calls == ["A"]
    assert commit_job_runner.status(id2)["state"] == "cancelled"


def test_commit_task_visible_in_registry_with_summary(monkeypatch):
    from nfogen import task_manager

    _stub_resolve_staging_config(monkeypatch)

    def fake_commit_upload(release_name, files, profile, on_progress=None, cancel_event=None, **kwargs):
        on_progress("generating_nfo", 40.0)
        return CommitResult(release_name=release_name, staged_path="p", torrent_path="t", nfo_path="n")

    monkeypatch.setattr("nfogen.commit_job_runner.upload_prep.commit_upload", fake_commit_upload)

    job_id = commit_job_runner.start("Rel", FILES)
    _wait_until_terminal(job_id)
    deadline = time.monotonic() + 5
    while task_manager.get(job_id)["state"] != "done":
        assert time.monotonic() < deadline
        time.sleep(0.01)

    task = task_manager.get(job_id)
    assert task["kind"] == "commit"
    assert task["title"] == "Rel"
    assert task["state"] == "done"
    assert set(task["result"]) == {"release_name", "staged_path", "torrent_path", "nfo_path"}


def test_registry_cancel_event_is_the_one_given_to_commit_upload(monkeypatch):
    _stub_resolve_staging_config(monkeypatch)
    started = threading.Event()
    seen: dict = {}

    def fake_commit_upload(release_name, files, profile, on_progress=None, cancel_event=None, **kwargs):
        seen["event"] = cancel_event
        started.set()
        while not cancel_event.is_set():
            time.sleep(0.01)
        raise OperationCancelled("annulé")

    monkeypatch.setattr("nfogen.commit_job_runner.upload_prep.commit_upload", fake_commit_upload)

    job_id = commit_job_runner.start("X", FILES)
    assert started.wait(timeout=5)
    from nfogen import task_manager

    assert commit_job_runner.cancel(job_id) is True
    assert seen["event"].is_set()
    assert _wait_until_terminal(job_id)["state"] == "cancelled"
    deadline = time.monotonic() + 5
    while task_manager.get(job_id)["state"] != "cancelled":
        assert time.monotonic() < deadline
        time.sleep(0.01)


def test_queued_commit_cancelled_through_registry_is_mirrored(monkeypatch):
    from nfogen import task_manager

    _stub_resolve_staging_config(monkeypatch)
    first_started = threading.Event()
    gate = threading.Event()

    def fake_commit_upload(release_name, files, profile, on_progress=None, cancel_event=None, **kwargs):
        first_started.set()
        gate.wait(timeout=5)
        return CommitResult(release_name=release_name, staged_path="p", torrent_path="t", nfo_path="n")

    monkeypatch.setattr("nfogen.commit_job_runner.upload_prep.commit_upload", fake_commit_upload)

    id1 = commit_job_runner.start("A", FILES)
    assert first_started.wait(timeout=5)
    id2 = commit_job_runner.start("B", FILES)
    assert commit_job_runner.status(id2)["state"] == "queued"

    assert task_manager.cancel(id2) is True  # directement, sans passer par le runner
    status2 = commit_job_runner.status(id2)
    assert status2["state"] == "cancelled"
    assert status2["finished_at"] is not None
    assert commit_job_runner.cancel(id2) is False
    assert {j["job_id"]: j["state"] for j in commit_job_runner.list_jobs()}[id2] == "cancelled"

    gate.set()
    _wait_until_terminal(id1)


def test_commit_success_survives_auto_seed_failure(monkeypatch):
    _stub_resolve_staging_config(monkeypatch)
    calls = []

    def fake_commit_upload(release_name, files, profile, on_progress=None, cancel_event=None, **kwargs):
        return CommitResult(
            release_name=release_name, staged_path="p", torrent_path="/st/X.torrent", nfo_path="n",
        )

    def boom(torrent_path):
        calls.append(torrent_path)
        raise RuntimeError("qBittorrent injoignable")

    monkeypatch.setattr("nfogen.commit_job_runner.upload_prep.commit_upload", fake_commit_upload)
    monkeypatch.setattr("nfogen.commit_job_runner.staged_seed_service.seed_after_commit", boom)
    status = _wait_until_terminal(commit_job_runner.start("X", FILES))
    assert status["state"] == "done" and calls == ["/st/X.torrent"]
