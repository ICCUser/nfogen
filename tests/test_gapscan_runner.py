"""Tests de nfogen.gapscan_runner (execution en tache de fond de GapScan).

Clients doubles de test (pas de reseau reel) : seule l'orchestration
tache-de-fond/etat est visee ici -- `test_gapscan.py` couvre deja la
logique de scan elle-meme.
"""
from __future__ import annotations

import importlib
import threading
import time
from dataclasses import dataclass, field
from typing import Optional

import pytest

from nfogen import gapscan_runner, task_manager
from nfogen.gapscan import GapResult, GapStatus, ReleaseQuality
from nfogen.radarr_client import RadarrMovieFile
from nfogen.sonarr_client import SonarrSeasonFile
from nfogen.torznab_client import TorznabRelease


@pytest.fixture(autouse=True)
def _reset_runner():
    """Etat en memoire du module : repart de zero a chaque test (meme
    convention que `reload_api` dans test_api.py)."""
    importlib.reload(gapscan_runner)
    yield
    importlib.reload(gapscan_runner)


def _movie(title: str = "Matrix") -> RadarrMovieFile:
    return RadarrMovieFile(movie_id=1, title=title, year=1999, imdb_id="tt0133093", tmdb_id=603)


def _season(title: str = "Severance", season_number: int = 1) -> SonarrSeasonFile:
    return SonarrSeasonFile(
        series_id=1, title=title, year=2020, tvdb_id=1, imdb_id=None,
        season_number=season_number, episode_file_count=1,
    )


@dataclass
class FakeC411:
    movie_results: list[TorznabRelease] = field(default_factory=list)
    tv_results: list[TorznabRelease] = field(default_factory=list)
    closed: bool = False

    def search_movie(self, query=None, imdb_id=None, tmdb_id=None):
        return self.movie_results

    def search_tv(self, query=None, imdb_id=None, tmdb_id=None, season=None, ep=None):
        return self.tv_results

    def close(self):
        self.closed = True


@dataclass
class FakeRadarr:
    movies: list[RadarrMovieFile]
    closed: bool = False
    gate: Optional[threading.Event] = None  # si pose, bloque jusqu'au signal (test de concurrence)
    called: bool = False

    def list_movie_files(self):
        self.called = True
        if self.gate is not None:
            self.gate.wait(timeout=5)
        return self.movies

    def close(self):
        self.closed = True


@dataclass
class FakeSonarr:
    seasons: list[SonarrSeasonFile]
    closed: bool = False
    called: bool = False

    def list_season_files(self):
        self.called = True
        return self.seasons

    def close(self):
        self.closed = True


def test_start_relays_selection_to_run_gapscan(monkeypatch):
    """AUTOMATION.md, sous-projet 8 : `selection` doit etre achemine jusqu'a
    run_gapscan() -- sans ca, l'API pourrait decoder une selection sans
    jamais qu'elle filtre reellement les items."""
    captured: dict = {}

    def fake_run_gapscan(*args, **kwargs):
        captured.update(kwargs)
        return []

    monkeypatch.setattr(gapscan_runner, "run_gapscan", fake_run_gapscan)
    selection = {("movie", "tt001", 2020)}

    started = gapscan_runner.start(FakeC411(), radarr=FakeRadarr(movies=[_movie()]), selection=selection)
    assert started is True
    _wait_until_not_running()

    assert captured["selection"] == selection


def test_start_carries_previous_results_for_selection_even_without_incremental(monkeypatch):
    """Bug reel signale par l'utilisateur (2026-09-09) : le bouton "Verifier
    sur le tracker" (selection manuelle) appelle toujours `start(...,
    incremental=False, selection=...)` cote frontend -- sans ce carry-over,
    `run_gapscan` n'a aucun `previous_results` pour reprendre les items HORS
    selection, qui disparaissent alors purement et simplement de
    `gapscan_runner.results()` jusqu'au prochain scan complet."""
    captured: dict = {}

    def fake_run_gapscan(*args, **kwargs):
        captured.update(kwargs)
        return []

    monkeypatch.setattr(gapscan_runner, "run_gapscan", fake_run_gapscan)
    untouched = GapResult(
        media_type="movie", title="Autre film", year=2010, season_number=None,
        imdb_id="tt999", tmdb_id="999", tvdb_id=None, status=GapStatus.COVERED,
        local_quality=ReleaseQuality(raw=""),
    )
    gapscan_runner._results = [untouched]
    selection = {("movie", "tt001", 2020)}

    started = gapscan_runner.start(
        FakeC411(), radarr=FakeRadarr(movies=[_movie()]), incremental=False, selection=selection,
    )
    assert started is True
    _wait_until_not_running()

    assert captured["previous_results"] == [untouched]


def _wait_until_not_running(timeout: float = 5.0) -> None:
    deadline = time.monotonic() + timeout
    while gapscan_runner.status()["state"] == "running":
        if time.monotonic() > deadline:
            raise TimeoutError("le scan de test ne s'est jamais termine")
        time.sleep(0.01)


# --------------------------------------------------------------------------- #
# Etat initial / cycle de vie normal
# --------------------------------------------------------------------------- #
def test_initial_state_is_idle():
    status = gapscan_runner.status()
    assert status["state"] == "idle"
    assert status["total"] == 0
    assert gapscan_runner.results() == []


def test_start_runs_scan_and_reports_done_with_results():
    c411 = FakeC411(movie_results=[])
    radarr = FakeRadarr(movies=[_movie()])

    started = gapscan_runner.start(c411, radarr=radarr)
    assert started is True
    _wait_until_not_running()

    status = gapscan_runner.status()
    assert status["state"] == "done"
    assert status["total"] == 1
    assert status["processed"] == 1
    assert status["started_at"] is not None
    assert status["finished_at"] is not None

    results = gapscan_runner.results()
    assert len(results) == 1
    assert results[0].media_type == "movie"


def test_start_populates_the_log_with_each_scanned_title():
    """voir en direct ce que le scan est
    en train de faire, pas seulement un compteur."""
    c411 = FakeC411(movie_results=[])
    radarr = FakeRadarr(movies=[_movie()])

    gapscan_runner.start(c411, radarr=radarr)
    _wait_until_not_running()

    log = gapscan_runner.status()["log"]
    assert len(log) == 1
    assert log[0]["title"] == "Matrix"
    assert log[0]["media_type"] == "movie"
    assert log[0]["status"] == "absent"  # FakeC411 ne renvoie jamais de match


def test_log_persists_after_the_scan_completes():
    """Le journal ne doit PAS se vider tout seul a la fin du scan -- seul
    un nouveau scan (start()) ou un vidage explicite (clear_log()) le
    reinitialise ("je souhaite pouvoir
    lire les logs, que ca se reset pas a la fin")."""
    c411 = FakeC411(movie_results=[])
    radarr = FakeRadarr(movies=[_movie()])

    gapscan_runner.start(c411, radarr=radarr)
    _wait_until_not_running()

    assert gapscan_runner.status()["state"] == "done"
    assert len(gapscan_runner.status()["log"]) == 1


def test_start_resets_the_log_from_the_previous_scan():
    c411_1 = FakeC411(movie_results=[])
    radarr_1 = FakeRadarr(movies=[_movie(title="Matrix")])
    gapscan_runner.start(c411_1, radarr=radarr_1)
    _wait_until_not_running()
    assert len(gapscan_runner.status()["log"]) == 1

    c411_2 = FakeC411(movie_results=[])
    radarr_2 = FakeRadarr(movies=[_movie(title="Inception"), _movie(title="Interstellar")])
    gapscan_runner.start(c411_2, radarr=radarr_2)
    _wait_until_not_running()

    log = gapscan_runner.status()["log"]
    assert len(log) == 2
    assert {entry["title"] for entry in log} == {"Inception", "Interstellar"}


def test_clear_log_empties_the_log_without_touching_other_state():
    c411 = FakeC411(movie_results=[])
    radarr = FakeRadarr(movies=[_movie()])
    gapscan_runner.start(c411, radarr=radarr)
    _wait_until_not_running()

    gapscan_runner.clear_log()

    status = gapscan_runner.status()
    assert status["log"] == []
    assert status["state"] == "done"
    assert status["total"] == 1


def test_start_closes_clients_after_completion():
    c411 = FakeC411()
    radarr = FakeRadarr(movies=[_movie()])

    gapscan_runner.start(c411, radarr=radarr)
    _wait_until_not_running()

    assert c411.closed is True
    assert radarr.closed is True


def test_persists_to_db_before_the_state_becomes_visible_as_done(monkeypatch):
    """Course reelle trouvee en CI (2026-08-27) : si l'ecriture en base du
    persist se produit APRES le passage a l'etat 'done', un lecteur externe
    (ex. un redemarrage reel juste apres la fin d'un scan, ou -- comme en
    CI -- un `importlib.reload` en test) peut observer 'done' sans que les
    resultats soient encore en base : resultats perdus au redemarrage suivant malgre
    un scan reussi. save() doit toujours avoir termine AVANT que l'etat
    devienne visible comme 'done'."""
    importlib.reload(gapscan_runner)

    order: list[str] = []
    real_save = gapscan_runner.gapscan_results_store.save

    def spy_save(results):
        assert gapscan_runner.status()["state"] != "done"  # pas encore visible comme termine
        order.append("save")
        real_save(results)

    monkeypatch.setattr(gapscan_runner.gapscan_results_store, "save", spy_save)

    c411 = FakeC411(movie_results=[])
    radarr = FakeRadarr(movies=[_movie()])
    gapscan_runner.start(c411, radarr=radarr)
    _wait_until_not_running()

    assert order == ["save"]


def test_results_filterable_by_status():
    c411 = FakeC411(movie_results=[])  # aucun match -> ABSENT pour tous
    radarr = FakeRadarr(movies=[_movie("A"), _movie("B")])

    gapscan_runner.start(c411, radarr=radarr)
    _wait_until_not_running()

    assert len(gapscan_runner.results(status_filter="absent")) == 2
    assert gapscan_runner.results(status_filter="covered") == []


# --------------------------------------------------------------------------- #
# Un seul scan a la fois
# --------------------------------------------------------------------------- #
def test_start_refuses_a_second_scan_while_one_is_running():
    gate = threading.Event()
    c411 = FakeC411()
    radarr = FakeRadarr(movies=[_movie()], gate=gate)

    first = gapscan_runner.start(c411, radarr=radarr)
    assert first is True
    assert gapscan_runner.status()["state"] == "running"

    second = gapscan_runner.start(FakeC411(), radarr=FakeRadarr(movies=[_movie()]))
    assert second is False  # refuse : un scan est deja en cours

    gate.set()  # laisse le premier scan se terminer, sinon le thread reste accroche
    _wait_until_not_running()


# --------------------------------------------------------------------------- #
# Erreurs (client injoignable, etc.)
# --------------------------------------------------------------------------- #
def test_scan_error_is_reported_in_status_not_raised():
    class BrokenRadarr:
        def list_movie_files(self):
            raise RuntimeError("Radarr injoignable")

        def close(self):
            pass

    gapscan_runner.start(FakeC411(), radarr=BrokenRadarr())
    _wait_until_not_running()

    status = gapscan_runner.status()
    assert status["state"] == "error"
    assert "Radarr injoignable" in status["error"]


def test_thread_start_failure_is_reported_and_frees_the_single_scan_guard(monkeypatch):
    """task_manager._start marque la tache ERROR sans lever : le runner doit
    refleter l'erreur, fermer les clients et accepter un nouveau scan."""

    def boom(self):
        raise RuntimeError("plus de threads")

    monkeypatch.setattr(task_manager.threading.Thread, "start", boom)
    c411 = FakeC411()
    radarr = FakeRadarr(movies=[_movie()])
    sonarr = FakeSonarr(seasons=[_season()])

    gapscan_runner.start(c411, radarr=radarr, sonarr=sonarr)

    status = gapscan_runner.status()
    assert status["state"] == "error"
    assert status["error"]
    assert status["finished_at"] is not None
    assert task_manager.get(status["task_id"])["state"] == "error"
    assert c411.closed and radarr.closed and sonarr.closed
    assert radarr.called is False  # le scan n'a jamais tourne

    monkeypatch.undo()
    second = gapscan_runner.start(FakeC411(), radarr=FakeRadarr(movies=[_movie()]))
    assert second is True
    _wait_until_not_running()
    assert gapscan_runner.status()["state"] == "done"


# --------------------------------------------------------------------------- #
# Persistance en base (survit a un redemarrage du processus) + mode
# incremental -- "a chaque MAJ je vais
# devoir refaire un scan ? ... je vais pas tout rescanner c'est pas fou".
# --------------------------------------------------------------------------- #
def test_results_are_lost_on_reload_when_db_unusable(tmp_path, monkeypatch):
    """Base inutilisable : retombe sur le comportement historique (tout en
    memoire), rien ne survit a un 'redemarrage' (reload)."""
    from nfogen import db

    blocker = tmp_path / "regular-file"
    blocker.write_text("x", encoding="utf-8")
    monkeypatch.setenv("NFOGEN_DATA_DIR", str(blocker))
    db.reset_for_tests()
    importlib.reload(gapscan_runner)

    c411 = FakeC411(movie_results=[])
    radarr = FakeRadarr(movies=[_movie()])
    gapscan_runner.start(c411, radarr=radarr)
    _wait_until_not_running()
    assert len(gapscan_runner.results()) == 1

    importlib.reload(gapscan_runner)

    assert gapscan_runner.results() == []
    assert gapscan_runner.status()["state"] == "idle"


def test_runner_restores_after_restart():
    from nfogen import db, gapscan_results_store

    r = GapResult(
        media_type="movie", title="Matrix", year=1999, season_number=None,
        imdb_id="tt0133093", tmdb_id="603", tvdb_id=None,
        status=GapStatus.ABSENT, local_quality=ReleaseQuality(raw="x"),
    )
    gapscan_results_store.save([r])
    db.reset_for_tests()
    gapscan_runner._restore_persisted()

    assert gapscan_runner.results() == [r]
    assert gapscan_runner.status()["state"] == "done"


def test_results_persist_across_a_process_restart():
    c411 = FakeC411(movie_results=[])
    radarr = FakeRadarr(movies=[_movie()])
    gapscan_runner.start(c411, radarr=radarr)
    _wait_until_not_running()
    assert len(gapscan_runner.results()) == 1

    importlib.reload(gapscan_runner)  # simule un redemarrage du processus (ex. update.sh)

    results = gapscan_runner.results()
    assert len(results) == 1
    assert results[0].media_type == "movie"
    status = gapscan_runner.status()
    assert status["state"] == "done"  # pas "idle" : un scan est bien deja disponible
    assert status["finished_at"] is not None


def test_start_with_incremental_reuses_covered_results_from_last_scan():
    """Un titre COVERED au dernier scan, dont la qualite locale n'a pas
    change, n'est pas reinterroge sur C411 -- coeur du correctif."""
    movie = RadarrMovieFile(
        movie_id=1, title="Matrix", year=1999, imdb_id="tt0133093", tmdb_id=603,
    )
    c411_first = FakeC411(
        movie_results=[
            TorznabRelease(title="Matrix", guid="g", link="https://c411.org/x", imdb_id="tt0133093")
        ]
    )
    gapscan_runner.start(c411_first, radarr=FakeRadarr(movies=[movie]))
    _wait_until_not_running()
    assert gapscan_runner.results()[0].status.value == "covered"

    # Si reinterroge a tort, ce second client renverrait ABSENT (revelateur).
    c411_second = FakeC411(movie_results=[])
    gapscan_runner.start(c411_second, radarr=FakeRadarr(movies=[movie]), incremental=True)
    _wait_until_not_running()

    assert gapscan_runner.results()[0].status.value == "covered"


def test_start_with_only_movies_skips_sonarr_entirely():
    """`only=` : permet de scanner Radarr et
    Sonarr separement, meme quand les deux sont configures."""
    radarr = FakeRadarr(movies=[_movie()])
    sonarr = FakeSonarr(seasons=[])

    gapscan_runner.start(FakeC411(), radarr=radarr, sonarr=sonarr, only="movies")
    _wait_until_not_running()

    assert radarr.called is True
    assert sonarr.called is False
    assert sonarr.closed is True  # ferme quand meme, meme si jamais interroge


def test_start_with_only_series_skips_radarr_entirely():
    radarr = FakeRadarr(movies=[_movie()])
    sonarr = FakeSonarr(seasons=[])

    gapscan_runner.start(FakeC411(), radarr=radarr, sonarr=sonarr, only="series")
    _wait_until_not_running()

    assert radarr.called is False
    assert sonarr.called is True


def test_start_without_incremental_rescans_everything():
    """Vaut confirmation que `incremental` est bien un opt-in explicite (le
    scan complet, par defaut, reste le comportement historique)."""
    movie = RadarrMovieFile(
        movie_id=1, title="Matrix", year=1999, imdb_id="tt0133093", tmdb_id=603,
    )
    c411_first = FakeC411(
        movie_results=[
            TorznabRelease(title="Matrix", guid="g", link="https://c411.org/x", imdb_id="tt0133093")
        ]
    )
    gapscan_runner.start(c411_first, radarr=FakeRadarr(movies=[movie]))
    _wait_until_not_running()
    assert gapscan_runner.results()[0].status.value == "covered"

    c411_second = FakeC411(movie_results=[])
    gapscan_runner.start(c411_second, radarr=FakeRadarr(movies=[movie]))  # incremental=False (defaut)
    _wait_until_not_running()

    assert gapscan_runner.results()[0].status.value == "absent"


def test_start_with_incremental_and_max_age_reverifies_a_stale_covered_result():
    """`max_age_seconds` (C411 retire et
    ajoute des torrents assez souvent) atteint via start() -- bout en bout."""
    movie = RadarrMovieFile(
        movie_id=1, title="Matrix", year=1999, imdb_id="tt0133093", tmdb_id=603,
    )
    c411_first = FakeC411(
        movie_results=[
            TorznabRelease(title="Matrix", guid="g", link="https://c411.org/x", imdb_id="tt0133093")
        ]
    )
    gapscan_runner.start(c411_first, radarr=FakeRadarr(movies=[movie]))
    _wait_until_not_running()
    assert gapscan_runner.results()[0].status.value == "covered"

    c411_second = FakeC411(movie_results=[])
    gapscan_runner.start(
        c411_second, radarr=FakeRadarr(movies=[movie]), incremental=True, max_age_seconds=0.0
    )
    _wait_until_not_running()

    assert gapscan_runner.results()[0].status.value == "absent"  # reverifie, plus repris tel quel


def test_start_passes_path_mappings_through(tmp_path):
    f = tmp_path / "Matrix.mkv"
    f.write_text("x")
    movie = RadarrMovieFile(
        movie_id=1, title="Matrix", year=1999, imdb_id="tt0133093", tmdb_id=603,
        remote_path="/remote/Matrix.mkv",
    )
    c411 = FakeC411(movie_results=[])

    gapscan_runner.start(
        c411, radarr=FakeRadarr(movies=[movie]),
        radarr_path_mappings={"/remote": str(tmp_path)},
    )
    _wait_until_not_running()

    assert gapscan_runner.results()[0].path_resolved is True


def test_results_filterable_by_media_type():
    c411 = FakeC411(movie_results=[], tv_results=[])
    radarr = FakeRadarr(movies=[_movie("A")])
    sonarr = FakeSonarr(seasons=[_season("B")])

    gapscan_runner.start(c411, radarr=radarr, sonarr=sonarr)
    _wait_until_not_running()

    movies = gapscan_runner.results(media_type_filter="movie")
    assert len(movies) == 1 and movies[0].title == "A"
    series = gapscan_runner.results(media_type_filter="series")
    assert len(series) == 1 and series[0].title == "B"


def test_results_filterable_by_genre():
    anime_release = TorznabRelease(title="A", guid="A", link="https://c411.org/x", category="2060")
    c411 = FakeC411(movie_results=[anime_release])
    radarr = FakeRadarr(movies=[_movie("A")])

    gapscan_runner.start(c411, radarr=radarr)
    _wait_until_not_running()

    assert len(gapscan_runner.results(genre_filter="anime")) == 1
    assert gapscan_runner.results(genre_filter="documentaire") == []


def test_results_genre_filter_uses_the_given_profile(monkeypatch):
    from nfogen import tracker_profile

    monkeypatch.setattr(
        tracker_profile, "torznab_categories",
        lambda profile: {"anime": ["9999"]} if profile == "other" else {},
    )
    release = TorznabRelease(title="A", guid="A", link="https://c411.org/x", category="9999")
    c411 = FakeC411(movie_results=[release])
    radarr = FakeRadarr(movies=[_movie("A")])

    gapscan_runner.start(c411, radarr=radarr)
    _wait_until_not_running()

    assert len(gapscan_runner.results(genre_filter="anime", profile="other")) == 1
    assert gapscan_runner.results(genre_filter="anime", profile="c411") == []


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


def test_gapscan_status_has_task_id_and_registry_summary():
    assert gapscan_runner.status()["task_id"] is None

    gate = threading.Event()
    c411 = FakeC411(movie_results=[])
    radarr = FakeRadarr(movies=[_movie()], gate=gate)
    assert gapscan_runner.start(c411, radarr=radarr, only="movies") is True

    task_id = gapscan_runner.status()["task_id"]
    assert task_id
    running = task_manager.get(task_id)
    assert running["kind"] == "gapscan"
    assert running["title"] == "Scan films"
    assert running["state"] == "running"

    gate.set()
    _wait_until_not_running()
    snap = _wait_registry_terminal(task_id)

    assert snap["state"] == "done"
    assert snap["result"] == {"processed": 1, "total": 1, "missing": 1, "errors": 0}
    assert gapscan_runner.status()["task_id"] == task_id


def test_gapscan_titles_follow_the_scan_scope():
    cases = [
        ({"only": "series"}, "Scan séries"),
        ({"selection": {("movie", "x")}}, "Scan sélection"),
        ({}, "Scan complet"),
    ]
    for kwargs, title in cases:
        gate = threading.Event()
        gapscan_runner.start(FakeC411(), radarr=FakeRadarr(movies=[], gate=gate), **kwargs)
        assert task_manager.get(gapscan_runner.status()["task_id"])["title"] == title
        gate.set()
        _wait_until_not_running()


def test_gapscan_error_is_error_in_registry():
    class BrokenRadarr:
        def list_movie_files(self):
            raise RuntimeError("Radarr injoignable")

        def close(self):
            pass

    gapscan_runner.start(FakeC411(), radarr=BrokenRadarr())
    _wait_until_not_running()
    snap = _wait_registry_terminal(gapscan_runner.status()["task_id"])
    assert snap["state"] == "error"
    assert "Radarr injoignable" in snap["error"]


def test_gapscan_refused_second_scan_creates_no_task():
    gate = threading.Event()
    gapscan_runner.start(FakeC411(), radarr=FakeRadarr(movies=[_movie()], gate=gate))
    before = len(task_manager.list_tasks()["active"])
    assert gapscan_runner.start(FakeC411(), radarr=FakeRadarr(movies=[])) is False
    assert len(task_manager.list_tasks()["active"]) == before
    gate.set()
    _wait_until_not_running()
