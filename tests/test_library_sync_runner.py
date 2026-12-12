"""Tests de nfogen.library_sync_runner (synchronisation en tache de fond
de l'inventaire Bibliotheque)."""
from __future__ import annotations

import threading
import time

import pytest

from nfogen import library_inventory_store, library_sync_runner, task_manager
from nfogen.gapscan_library import LibraryItem
from nfogen.quality import ReleaseQuality
from nfogen.radarr_client import RadarrError, RadarrMovieFile


class _FakeRadarr:
    def __init__(self, *args, **kwargs):
        self.closed = False

    def list_movie_files(self):
        return [RadarrMovieFile(movie_id=1, title="Matrix", year=1999, imdb_id="tt0133093", tmdb_id=603)]

    def close(self):
        self.closed = True


class _FailingRadarr(_FakeRadarr):
    def list_movie_files(self):
        raise RadarrError("Radarr injoignable")


class _GatedRadarr(_FakeRadarr):
    gate: threading.Event = threading.Event()

    def list_movie_files(self):
        self.gate.wait(timeout=5)
        return super().list_movie_files()


@pytest.fixture(autouse=True)
def _reset_state(monkeypatch):
    """Isole chaque test : pas d'instance Sonarr/Radarr configuree par
    defaut, etat de synchro remis a zero."""
    monkeypatch.delenv("NFOGEN_RADARR_URL", raising=False)
    monkeypatch.delenv("NFOGEN_SONARR_URL", raising=False)
    library_sync_runner._state.last_attempt_at = None
    library_sync_runner._state.last_attempt_error = None
    yield
    library_sync_runner.stop()


def test_sync_now_returns_none_and_sets_error_without_any_config():
    result = library_sync_runner.sync_now()
    assert result is None
    assert library_sync_runner.last_attempt().last_attempt_error is not None


def test_sync_now_returns_items_and_saves_on_success(monkeypatch, tmp_path):
    monkeypatch.setenv("NFOGEN_RADARR_URL", "http://radarr.local")
    monkeypatch.setenv("NFOGEN_RADARR_API_KEY", "y")
    monkeypatch.setattr(library_sync_runner, "RadarrClient", _FakeRadarr)

    result = library_sync_runner.sync_now()

    assert result is not None
    assert len(result) == 1
    assert result[0].title == "Matrix"
    assert library_sync_runner.last_attempt().last_attempt_error is None
    loaded = library_inventory_store.load()
    assert loaded is not None
    assert loaded[0] == result


def test_sync_now_does_not_overwrite_existing_cache_on_failure(monkeypatch, tmp_path):
    existing_item = LibraryItem(
        media_type="movie", title="Deja-la", year=2000, season_number=None,
        imdb_id=None, tvdb_id=None, tmdb_id=None, genres=[], added_at=None,
        local_quality=ReleaseQuality(raw="x"),
        radarr_movie_id=1, sonarr_series_id=None, already_processed=False,
        last_processed_at=None, key="k",
    )
    library_inventory_store.save([existing_item], synced_at=1700000000.0)

    monkeypatch.setenv("NFOGEN_RADARR_URL", "http://radarr.local")
    monkeypatch.setenv("NFOGEN_RADARR_API_KEY", "y")
    monkeypatch.setattr(library_sync_runner, "RadarrClient", _FailingRadarr)

    result = library_sync_runner.sync_now()

    assert result is None
    assert "Radarr injoignable" in library_sync_runner.last_attempt().last_attempt_error
    loaded = library_inventory_store.load()
    assert loaded is not None
    assert loaded[0] == [existing_item]  # copie precedente intacte, non ecrasee


def test_sync_now_lock_prevents_concurrent_runs(monkeypatch):
    monkeypatch.setenv("NFOGEN_RADARR_URL", "http://radarr.local")
    monkeypatch.setenv("NFOGEN_RADARR_API_KEY", "y")
    monkeypatch.setattr(library_sync_runner, "RadarrClient", _GatedRadarr)
    _GatedRadarr.gate = threading.Event()

    results: list = []
    t = threading.Thread(target=lambda: results.append(library_sync_runner.sync_now()))
    t.start()
    time.sleep(0.1)  # laisse le thread entrer dans list_movie_files() et bloquer sur le gate

    second_result = library_sync_runner.sync_now()
    assert second_result is None  # verrou deja pris, jamais bloquant
    assert library_sync_runner.last_attempt().last_attempt_error == "Synchronisation déjà en cours."

    _GatedRadarr.gate.set()
    t.join(timeout=5)
    assert results[0] is not None  # le premier appel, lui, a bien fini par reussir


def test_start_syncs_immediately_then_periodically(monkeypatch):
    calls = []
    monkeypatch.setattr(library_sync_runner, "sync_now", lambda: calls.append(1) or None)

    library_sync_runner.start(interval_seconds=0.02)
    time.sleep(0.09)
    library_sync_runner.stop()

    assert len(calls) >= 2  # au moins l'appel immediat + un cycle periodique


def test_start_is_idempotent_while_already_running(monkeypatch):
    calls = []
    monkeypatch.setattr(library_sync_runner, "sync_now", lambda: calls.append(1) or None)

    library_sync_runner.start(interval_seconds=10)
    library_sync_runner.start(interval_seconds=10)  # ne relance pas un deuxieme thread
    time.sleep(0.05)
    library_sync_runner.stop()

    assert len(calls) == 1


# --------------------------------------------------------------------------- #
# Registre des taches (task_manager)
# --------------------------------------------------------------------------- #
def _sync_tasks() -> list[dict]:
    listing = task_manager.list_tasks()
    return [t for bucket in listing.values() for t in bucket if t["kind"] == "library_sync"]


def test_library_sync_records_task_on_success_and_error(monkeypatch):
    monkeypatch.setenv("NFOGEN_RADARR_URL", "http://radarr.local")
    monkeypatch.setenv("NFOGEN_RADARR_API_KEY", "y")

    monkeypatch.setattr(library_sync_runner, "RadarrClient", _FakeRadarr)
    assert library_sync_runner.sync_now() is not None
    tasks = _sync_tasks()
    assert len(tasks) == 1
    assert tasks[0]["title"] == "Synchro Bibliothèque"
    assert tasks[0]["state"] == "done"
    assert tasks[0]["result"] == {"items": 1}

    monkeypatch.setattr(library_sync_runner, "RadarrClient", _FailingRadarr)
    assert library_sync_runner.sync_now() is None
    errors = [t for t in _sync_tasks() if t["state"] == "error"]
    assert len(errors) == 1
    assert errors[0]["error"] == "Radarr injoignable"
    assert library_sync_runner.last_attempt().last_attempt_error == "Radarr injoignable"


def test_library_sync_already_running_creates_no_task(monkeypatch):
    monkeypatch.setenv("NFOGEN_RADARR_URL", "http://radarr.local")
    monkeypatch.setenv("NFOGEN_RADARR_API_KEY", "y")
    monkeypatch.setattr(library_sync_runner, "RadarrClient", _GatedRadarr)
    _GatedRadarr.gate = threading.Event()

    t = threading.Thread(target=library_sync_runner.sync_now)
    t.start()
    time.sleep(0.1)
    assert len(_sync_tasks()) == 1  # la synchro en cours est bien visible

    assert library_sync_runner.sync_now() is None
    assert len(_sync_tasks()) == 1  # la refusee n'a rien cree

    _GatedRadarr.gate.set()
    t.join(timeout=5)


def test_library_sync_without_instance_creates_no_task():
    assert library_sync_runner.sync_now() is None
    assert _sync_tasks() == []


def test_sync_now_wait_runs_after_current_sync(monkeypatch):
    monkeypatch.setenv("NFOGEN_RADARR_URL", "http://radarr.local")
    monkeypatch.setenv("NFOGEN_RADARR_API_KEY", "y")
    monkeypatch.setattr(library_sync_runner, "RadarrClient", _GatedRadarr)
    _GatedRadarr.gate = threading.Event()

    first: list = []
    t = threading.Thread(target=lambda: first.append(library_sync_runner.sync_now()))
    t.start()
    time.sleep(0.1)  # premiere synchro bloquee dans list_movie_files()
    threading.Timer(0.2, _GatedRadarr.gate.set).start()

    second = library_sync_runner.sync_now(wait=True)  # attend la fin de la premiere
    t.join(timeout=5)
    assert first[0] is not None
    assert second is not None  # la synchro demandee a bien eu lieu ensuite
