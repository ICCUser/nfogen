"""Execution en tache de fond d'un scan GapScan (`nfogen/gapscan.py`).

Etat de travail en memoire (comme `_SESSIONS`/`_LOGIN_ATTEMPTS` dans
`api.py`), double d'une copie en base : un seul scan a la fois, resultats
du dernier scan termine conserves jusqu'au prochain.

Persiste dans la base SQLite de nfogen (`gapscan_results_store.py`) : sans
ca, un redemarrage du processus (ex. `scripts/update.sh`) faisait tout
perdre, forcant a rescanner une bibliotheque entiere depuis zero -- retour
utilisateur, 2026-08-26.
Recharge au chargement du module (equivalent d'un demarrage de processus).

Les clients (C411/Radarr/Sonarr) sont fournis DEJA CONSTRUITS par
l'appelant (`api.py`, a partir des variables d'environnement) : ce module
ne connait ni les URLs ni les cles, seulement comment orchestrer un scan
en tache de fond et exposer sa progression.
"""
from __future__ import annotations

import threading
import time
import uuid
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Optional

from . import gapscan_results_store, task_manager
from .gapscan import GapResult, GapStatus, genre_of, run_gapscan, sort_by_priority
from .radarr_client import RadarrClient
from .sonarr_client import SonarrClient
from .torznab_client import TorznabClient


class ScanState(str, Enum):
    IDLE = "idle"
    RUNNING = "running"
    DONE = "done"
    ERROR = "error"


@dataclass
class _Progress:
    state: ScanState = ScanState.IDLE
    total: int = 0
    processed: int = 0
    started_at: Optional[float] = None
    finished_at: Optional[float] = None
    error: Optional[str] = None
    # Journal en direct des derniers titres reellement interroges sur le
    # tracker (voir ce que le scan est en
    # train de faire, pas seulement un compteur) -- NE SE VIDE PAS a la
    # fin du scan (seul un nouveau scan ou clear_log() le reinitialise),
    # borne a _MAX_LOG_ENTRIES pour rester en memoire raisonnable sur une
    # tres grosse bibliotheque.
    log: list[dict[str, Any]] = field(default_factory=list)
    # Id de la tache du registre task_manager du dernier scan lance (None
    # tant qu'aucun scan n'a tourne dans ce processus).
    task_id: Optional[str] = None


_MAX_LOG_ENTRIES = 200

_lock = threading.Lock()
_progress = _Progress()
_results: list[GapResult] = []


def _restore_persisted() -> None:
    """Recharge le dernier scan persiste (voir gapscan_results_store.py) au
    chargement du module -- sans ca, /gapscan/results renverrait une liste
    vide juste apres un redemarrage/une mise a jour, meme si un scan complet
    a deja ete fait. No-op si la base est inutilisable ou si rien n'a
    jamais ete sauvegarde."""
    global _results
    loaded = gapscan_results_store.load()
    if loaded is None:
        return
    restored, saved_at = loaded
    with _lock:
        _results = restored
        _progress.state = ScanState.DONE
        _progress.total = len(restored)
        _progress.processed = len(restored)
        _progress.finished_at = saved_at


_restore_persisted()


def status() -> dict[str, Any]:
    with _lock:
        p = _progress
        return {
            "state": p.state.value,
            "total": p.total,
            "processed": p.processed,
            "started_at": p.started_at,
            "finished_at": p.finished_at,
            "error": p.error,
            "log": list(p.log),
            "task_id": p.task_id,
        }


def clear_log() -> None:
    """Vide le journal en direct SANS toucher au reste de l'etat (statut,
    resultats...) -- bouton "Vider les logs" cote frontend (retour
    utilisateur, 2026-09-06)."""
    with _lock:
        _progress.log = []


def results(
    status_filter: Optional[str] = None,
    media_type_filter: Optional[str] = None,
    genre_filter: Optional[str] = None,
    profile: str = "c411",
) -> list[GapResult]:
    """Resultats du dernier scan termine. `status_filter` : une valeur de
    `GapStatus` (ex. "absent"). `media_type_filter` : "movie" ou "series".
    `genre_filter` : "anime" ou "documentaire", evalue contre les
    categories Torznab DU PROFIL `profile` (voir `gapscan.genre_of` /
    `tracker_profile.torznab_categories`) -- un titre sans match C411 ne
    correspond jamais a un genre_filter."""
    with _lock:
        items = list(_results)
    if status_filter is not None:
        items = [r for r in items if r.status.value == status_filter]
    if media_type_filter is not None:
        items = [r for r in items if r.media_type == media_type_filter]
    if genre_filter is not None:
        items = [r for r in items if genre_of(r, profile) == genre_filter]
    return items


def _run(
    handle: task_manager.TaskHandle,
    c411: TorznabClient,
    radarr: Optional[RadarrClient],
    sonarr: Optional[SonarrClient],
    previous_results: Optional[list[GapResult]],
    only: Optional[str],
    max_age_seconds: Optional[float],
    sonarr_path_mappings: Optional[dict[str, str]],
    radarr_path_mappings: Optional[dict[str, str]],
    selection: Optional[set[tuple]],
) -> None:
    global _results
    try:
        def on_progress(done: int, total: int) -> None:
            with _lock:
                _progress.processed = done
                _progress.total = total
            handle.progress("scan", (done / total * 100.0) if total else None)

        def on_item(result: GapResult) -> None:
            with _lock:
                _progress.log.append(
                    {
                        "title": result.title, "year": result.year, "media_type": result.media_type,
                        "season_number": result.season_number, "status": result.status.value,
                    }
                )
                if len(_progress.log) > _MAX_LOG_ENTRIES:
                    _progress.log = _progress.log[-_MAX_LOG_ENTRIES:]

        collected = run_gapscan(
            c411, radarr=radarr, sonarr=sonarr, on_progress=on_progress, on_item=on_item,
            previous_results=previous_results, only=only, max_age_seconds=max_age_seconds,
            sonarr_path_mappings=sonarr_path_mappings, radarr_path_mappings=radarr_path_mappings,
            selection=selection,
        )
        sorted_results = sort_by_priority(collected)
        # Persiste AVANT de signaler "termine" : incident CI reel
        # (2026-08-27) -- si l'ecriture disque survenait apres le passage a
        # DONE, un lecteur externe (redemarrage reel, ou reload en test)
        # pouvait observer DONE sans que le fichier existe encore.
        gapscan_results_store.save(sorted_results)
        # Registre d'abord, puis etat du runner (voir commit_job_runner).
        with _lock:
            summary = {
                "processed": _progress.processed, "total": _progress.total,
                "missing": sum(1 for r in sorted_results if r.status is GapStatus.ABSENT),
                "errors": sum(1 for r in sorted_results if r.status is GapStatus.ERROR),
            }
        handle.done(summary)
        with _lock:
            _results = sorted_results
            _progress.state = ScanState.DONE
            _progress.finished_at = time.time()
    except Exception as exc:  # noqa: BLE001 -- toute erreur client -> statut "error", jamais une exception non geree dans le thread
        handle.fail(str(exc))
        with _lock:
            _progress.state = ScanState.ERROR
            _progress.error = str(exc)
            _progress.finished_at = time.time()
    finally:
        _close_clients(c411, radarr, sonarr)


def _close_clients(
    c411: TorznabClient, radarr: Optional[RadarrClient], sonarr: Optional[SonarrClient]
) -> None:
    c411.close()
    if radarr is not None:
        radarr.close()
    if sonarr is not None:
        sonarr.close()


def _mark_start_failed() -> None:
    with _lock:
        _progress.state = ScanState.ERROR
        _progress.error = "Impossible de démarrer le scan."
        _progress.finished_at = time.time()


def start(
    c411: TorznabClient,
    radarr: Optional[RadarrClient] = None,
    sonarr: Optional[SonarrClient] = None,
    incremental: bool = False,
    only: Optional[str] = None,
    max_age_seconds: Optional[float] = None,
    sonarr_path_mappings: Optional[dict[str, str]] = None,
    radarr_path_mappings: Optional[dict[str, str]] = None,
    selection: Optional[set[tuple]] = None,
) -> bool:
    """Lance un scan en tache de fond avec des clients deja construits.
    `False` si un scan est deja en cours (un seul a la fois) -- les clients
    fournis restent alors a la charge de l'appelant (jamais fermes par ce
    module dans ce cas).

    `incremental` : reutilise les resultats du dernier scan (memoire ou
    persistes, voir _restore_persisted) pour les titres deja COVERED et
    dont la qualite locale n'a pas change -- evite de tout rescanner a
    chaque fois. `False` par defaut : scan
    complet, comportement historique. `max_age_seconds` : au-dela de cet
    age, un COVERED est reverifie meme en mode incremental (retour
    utilisateur, 2026-08-27 : C411 retire/ajoute des torrents assez
    souvent) -- ignore si `incremental` est faux.

    `only` ("movies"/"series"/None) : ne scanne qu'une des deux
    bibliotheques -- pour repartir la charge sur plusieurs sessions.

    `selection` (AUTOMATION.md, sous-projet 8) : relaye tel quel a
    run_gapscan() -- restreint les items reellement interroges sur C411 a
    ceux dont la cle (gapscan.movie_key/series_key) est dans cet ensemble.
    A priorite sur `only` si les deux sont fournis.

    `sonarr_path_mappings`/`radarr_path_mappings` : voir AUTOMATION.md,
    sous-projet 1.

    Le scan est une tache du registre task_manager (kind "gapscan", sans
    file : le refus « un seul scan a la fois » reste porte par ce module) ;
    son id est expose par `status()["task_id"]`."""
    with _lock:
        if _progress.state == ScanState.RUNNING:
            return False
        # `selection` : les items NON selectionnes doivent TOUJOURS etre
        # repris tels quels depuis le dernier scan connu (voir run_gapscan),
        # jamais disparaitre des resultats -- independant de `incremental`,
        # qui ne controle que la reutilisation (sans reinterroger C411) des
        # items REELLEMENT scannes cette passe. Bug reel signale par
        # l'utilisateur (2026-09-09) : un scan cible (`selection`, toujours
        # lance avec `incremental=False` cote frontend) effacait tout le
        # reste de la bibliotheque de `_results` jusqu'au prochain scan
        # complet.
        previous_results = list(_results) if (incremental or selection is not None) else None
        _progress.state = ScanState.RUNNING
        _progress.started_at = time.time()
        _progress.finished_at = None
        _progress.error = None
        _progress.total = 0
        _progress.processed = 0
        _progress.log = []
        task_id = uuid.uuid4().hex
        _progress.task_id = task_id

    ran = threading.Event()

    def target(handle: task_manager.TaskHandle) -> None:
        ran.set()
        _run(
            handle, c411, radarr, sonarr, previous_results, only, max_age_seconds,
            sonarr_path_mappings, radarr_path_mappings, selection,
        )

    if selection is not None:
        scope = "sélection"
    elif only == "movies":
        scope = "films"
    elif only == "series":
        scope = "séries"
    else:
        scope = "complet"
    try:
        task_manager.submit("gapscan", f"Scan {scope}", target, task_id=task_id)
    except Exception:
        _mark_start_failed()
        _close_clients(c411, radarr, sonarr)
        raise
    # task_manager._start ne leve pas si le thread ne demarre pas : il marque
    # la tache ERROR. Sans ce miroir, _progress resterait RUNNING pour
    # toujours (plus aucun scan possible) et les clients jamais fermes.
    task = task_manager.get(task_id)
    if not ran.is_set() and task is not None and task["state"] in task_manager.TERMINAL:
        _mark_start_failed()
        _close_clients(c411, radarr, sonarr)
    return True
