"""Execution en tache de fond de commit_upload() (AUTOMATION.md, sous-projet
4c) : un job_id par appel a start() (= id de la tache du registre
task_manager, file "commit" : une mise en scene a la fois, les suivantes
restent `queued` jusqu'a leur tour). Etat du runner en memoire uniquement
(pas de persistance disque du runner : une tache en cours lors d'un
redemarrage du serveur n'est pas reprise, mais le registre task_manager la
conserve en base avec le statut `interrupted`).
"""
from __future__ import annotations

import logging
import threading
import time
import uuid
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Optional

from . import staged_seed_service, task_manager, upload_history_store, upload_prep
from .cancellation import OperationCancelled

logger = logging.getLogger("nfogen.commit_job_runner")


class JobState(str, Enum):
    QUEUED = "queued"
    STAGING = "staging"
    GENERATING_NFO = "generating_nfo"
    BUILDING_TORRENT = "building_torrent"
    DONE = "done"
    ERROR = "error"
    CANCELLED = "cancelled"


_TERMINAL_STATES = (JobState.DONE, JobState.ERROR, JobState.CANCELLED)


@dataclass
class JobProgress:
    """`started_at` = date de creation par le runner (le registre garde le
    vrai demarrage)."""

    job_id: str
    release_name: str
    state: JobState
    percent: float = 0.0
    started_at: float = field(default_factory=time.time)
    finished_at: Optional[float] = None
    error: Optional[str] = None
    result: Optional[dict[str, Any]] = None
    # Octets copies / debit / temps restant pendant `staging` (transfer_rate.py).
    transfer: Optional[dict[str, Any]] = None


_lock = threading.Lock()
_jobs: dict[str, JobProgress] = {}


def start(
    release_name: str,
    files: list[upload_prep.ProposedFile],
    profile: str = "c411",
    media_type: str = "movie",
    radarr_movie_id: Optional[int] = None,
    sonarr_series_id: Optional[int] = None,
    season_number: Optional[int] = None,
) -> str:
    """Verifie d'abord la configuration (rapide, voir
    upload_prep.resolve_staging_config -- leve ValueError/RuntimeError
    IMMEDIATEMENT si mal configure, avant meme de creer une tache), puis
    demarre la mise en scene + generation en tache de fond et renvoie le
    `job_id` SANS ATTENDRE la fin.

    `media_type`/`radarr_movie_id`/`sonarr_series_id`/`season_number`
    (AUTOMATION.md, sous-projet 8, tous optionnels) : identifient le titre
    pour l'historique "deja traite" (voir upload_history_store.py) --
    absents, aucune entree d'historique n'est enregistree pour cette
    tache (degrade proprement, jamais bloquant)."""
    upload_prep.resolve_staging_config(profile)

    job_id = uuid.uuid4().hex
    job = JobProgress(job_id=job_id, release_name=release_name, state=JobState.QUEUED)
    with _lock:
        _jobs[job_id] = job

    def target(handle: task_manager.TaskHandle) -> None:
        _run(
            handle, release_name, files, profile,
            media_type, radarr_movie_id, sonarr_series_id, season_number,
        )

    try:
        task_manager.submit(
            "commit", release_name, target, queue="commit", task_id=job_id,
        )
    except Exception:
        with _lock:
            _jobs.pop(job_id, None)
        raise
    # Le registre marque la tache `running` avant de rendre la main quand la
    # file est libre : l'etat metier correspondant est visible tout de suite,
    # sans attendre que le thread ait demarre.
    snapshot = task_manager.get(job_id)
    if snapshot is not None and snapshot["state"] == task_manager.RUNNING:
        _mark_started(job_id)
    return job_id


def _mark_started(job_id: str) -> None:
    """`QUEUED` -> premier etat metier, quand le registre demarre la tache."""
    with _lock:
        job = _jobs.get(job_id)
        if job is not None and job.state is JobState.QUEUED:
            job.state = JobState.STAGING


def _run(
    handle: task_manager.TaskHandle,
    release_name: str,
    files: list[upload_prep.ProposedFile],
    profile: str,
    media_type: str,
    radarr_movie_id: Optional[int],
    sonarr_series_id: Optional[int],
    season_number: Optional[int],
) -> None:
    job_id = handle.id
    _mark_started(job_id)

    last_transfer: dict[str, Any] = {}

    def on_transfer(transfer: dict[str, Any]) -> None:
        last_transfer["value"] = transfer

    def on_progress(step: str, percent: float) -> None:
        transfer = last_transfer.pop("value", None) if step == "staging" else None
        with _lock:
            job = _jobs.get(job_id)
            if job is not None:
                job.state = JobState(step)
                job.percent = percent
                job.transfer = transfer
        handle.progress(step, percent, transfer=transfer)

    try:
        result = upload_prep.commit_upload(
            release_name, files, profile, on_progress=on_progress,
            on_transfer=on_transfer, cancel_event=handle.cancel_event,
            media_type=media_type, radarr_movie_id=radarr_movie_id,
            sonarr_series_id=sonarr_series_id, season_number=season_number,
        )
        # Enregistre l'historique AVANT de faire passer la tache a DONE :
        # un appelant qui observe DONE (via status(), voir _wait_until_terminal
        # des tests) doit deja pouvoir retrouver cette entree -- jamais une
        # course ou DONE est visible avant que record() ait ete appele.
        key = upload_history_store.processed_key(
            media_type, radarr_movie_id, sonarr_series_id, season_number
        )
        if key is not None:
            upload_history_store.record(
                key, kind="committed", release_name=release_name, staged_path=result.staged_path
            )
        try:
            staged_seed_service.seed_after_commit(result.torrent_path)
        except Exception as exc:  # noqa: BLE001 -- le seed automatique ne fait jamais echouer la mise en scene
            logger.warning("Seed automatique apres mise en scene en echec (%s)", type(exc).__name__)
        summary = {
            "release_name": result.release_name, "staged_path": result.staged_path,
            "torrent_path": result.torrent_path, "nfo_path": result.nfo_path,
        }
        with _lock:
            job = _jobs[job_id]
            job.state = JobState.DONE
            job.percent = 100.0
            job.result = dict(summary)
            job.finished_at = time.time()
            job.transfer = None
        handle.done(summary)
    except OperationCancelled:
        with _lock:
            job = _jobs[job_id]
            job.state = JobState.CANCELLED
            job.finished_at = time.time()
            job.transfer = None
        handle.cancelled()
    except Exception as exc:  # noqa: BLE001 -- toute erreur -> etat "error", jamais un thread qui meurt en silence
        with _lock:
            job = _jobs[job_id]
            job.state = JobState.ERROR
            job.error = str(exc)
            job.finished_at = time.time()
            job.transfer = None
        handle.fail(str(exc))


def _serialize(job: JobProgress) -> dict[str, Any]:
    return {
        "job_id": job.job_id, "release_name": job.release_name, "state": job.state.value,
        "percent": job.percent, "started_at": job.started_at, "finished_at": job.finished_at,
        "error": job.error, "result": job.result,
        "transfer": None if job.transfer is None else dict(job.transfer),
    }


def _sync_with_registry(job_id: str) -> None:
    """Reflete une fin decidee par le registre sans que la cible ait tourne
    (annulation directe d'une tache `queued`, demarrage en echec) : sinon
    l'etat du runner resterait fige. Sans effet si l'etat est deja terminal."""
    with _lock:
        job = _jobs.get(job_id)
        if job is None or job.state in _TERMINAL_STATES:
            return
    snapshot = task_manager.get(job_id)
    if snapshot is None or snapshot["state"] not in (
        task_manager.CANCELLED, task_manager.ERROR,
        task_manager.INTERRUPTED, task_manager.MISMATCH,
    ):
        return
    with _lock:
        if job.state in _TERMINAL_STATES:
            return
        if snapshot["state"] == task_manager.CANCELLED:
            job.state = JobState.CANCELLED
        else:
            job.state = JobState.ERROR
            job.error = snapshot["error"]
        job.finished_at = snapshot["finished_at"] or time.time()


def status(job_id: str) -> Optional[dict[str, Any]]:
    _sync_with_registry(job_id)
    with _lock:
        job = _jobs.get(job_id)
        return _serialize(job) if job is not None else None


def list_jobs() -> list[dict[str, Any]]:
    with _lock:
        ids = list(_jobs)
    for job_id in ids:
        _sync_with_registry(job_id)
    with _lock:
        return [_serialize(job) for job in _jobs.values()]


def cancel(job_id: str) -> bool:
    """`True` si l'annulation a ete declenchee (la tache s'arretera
    "bientot", pas instantanement ; une tache encore `queued` passe
    immediatement a `cancelled` et ne demarre jamais). `False` si `job_id`
    inconnu OU deja dans un etat terminal -- annuler une tache deja finie
    n'a pas de sens."""
    _sync_with_registry(job_id)
    with _lock:
        job = _jobs.get(job_id)
        if job is None or job.state in _TERMINAL_STATES:
            return False
    if not task_manager.cancel(job_id):
        return False
    snapshot = task_manager.get(job_id)
    if snapshot is not None and snapshot["state"] == task_manager.CANCELLED:
        with _lock:
            if job.state is JobState.QUEUED:
                job.state = JobState.CANCELLED
                job.finished_at = time.time()
                job.transfer = None
    return True
