"""Execution en tache de fond de video_integrity.verify_staged_media()
(AUTOMATION.md, sous-projet 7 -- verification approfondie) : meme patron
que commit_job_runner.py (job_id par appel a start() = id de la tache du
registre task_manager, file "integrity" : une verification a la fois, les
suivantes restent `queued` ; etat du runner en memoire uniquement -- une tache
en cours lors d'un redemarrage n'est pas reprise, mais le registre la
conserve en base avec le statut `interrupted`).
"""
from __future__ import annotations

import os
import threading
import time
import uuid
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Optional

from . import task_manager, upload_prep, video_integrity
from .cancellation import OperationCancelled


class IntegrityJobState(str, Enum):
    QUEUED = "queued"
    VERIFYING = "verifying"
    DONE = "done"
    ERROR = "error"
    CANCELLED = "cancelled"


_TERMINAL_STATES = (IntegrityJobState.DONE, IntegrityJobState.ERROR, IntegrityJobState.CANCELLED)


@dataclass
class IntegrityJobProgress:
    """`started_at` = date de creation par le runner (le registre garde le
    vrai demarrage)."""

    job_id: str
    state: IntegrityJobState
    percent: float = 0.0
    started_at: float = field(default_factory=time.time)
    finished_at: Optional[float] = None
    error: Optional[str] = None
    result: Optional[dict[str, Any]] = None


_lock = threading.Lock()
_jobs: dict[str, IntegrityJobProgress] = {}


def start(staged_path: str) -> str:
    """Leve RuntimeError IMMEDIATEMENT (avant meme de creer une tache) si
    ffmpeg/ffprobe sont absents du serveur -- jamais de tache qui echoue
    silencieusement plus tard pour cette seule raison. Leve ValueError si
    `staged_path` sort du dossier de mise en scene configure (voir
    upload_prep.validate_staged_path, audit securite 2026-09-09) --
    empeche un `staged_path` arbitraire de faire decoder n'importe quel
    fichier du serveur par ffmpeg."""
    # Le chemin VERIFIE (renvoye) est celui decode par ffmpeg, jamais l'entree.
    staged_path = upload_prep.validate_staged_path(staged_path)
    if not video_integrity.has_ffmpeg():
        raise RuntimeError("ffmpeg/ffprobe requis pour la vérification — non trouvés sur le serveur nfogen.")

    job_id = uuid.uuid4().hex
    job = IntegrityJobProgress(job_id=job_id, state=IntegrityJobState.QUEUED)
    with _lock:
        _jobs[job_id] = job

    def target(handle: task_manager.TaskHandle) -> None:
        _run(handle, staged_path)

    try:
        task_manager.submit(
            "integrity", os.path.basename(staged_path) or staged_path, target,
            queue="integrity", task_id=job_id,
        )
    except Exception:
        with _lock:
            _jobs.pop(job_id, None)
        raise
    # Voir commit_job_runner.start() : etat metier visible des le retour.
    snapshot = task_manager.get(job_id)
    if snapshot is not None and snapshot["state"] == task_manager.RUNNING:
        _mark_started(job_id)
    return job_id


def _mark_started(job_id: str) -> None:
    """`QUEUED` -> `VERIFYING`, quand le registre demarre la tache."""
    with _lock:
        job = _jobs.get(job_id)
        if job is not None and job.state is IntegrityJobState.QUEUED:
            job.state = IntegrityJobState.VERIFYING


def _run(handle: task_manager.TaskHandle, staged_path: str) -> None:
    job_id = handle.id
    _mark_started(job_id)

    def on_progress(percent: float) -> None:
        with _lock:
            job = _jobs.get(job_id)
            if job is not None:
                job.percent = percent
        handle.progress(IntegrityJobState.VERIFYING.value, percent)

    try:
        report = video_integrity.verify_staged_media(
            staged_path, on_progress=on_progress, cancel_event=handle.cancel_event,
        )
        with _lock:
            job = _jobs[job_id]
            job.state = IntegrityJobState.DONE
            job.percent = 100.0
            job.result = {"passed": report.passed, "errors": report.errors, "warnings": report.warnings}
            job.finished_at = time.time()
        handle.done({
            "passed": report.passed, "errors_count": len(report.errors),
            "warnings_count": len(report.warnings),
        })
    except OperationCancelled:
        with _lock:
            job = _jobs[job_id]
            job.state = IntegrityJobState.CANCELLED
            job.finished_at = time.time()
        handle.cancelled()
    except Exception as exc:  # noqa: BLE001 -- toute erreur -> etat "error", jamais un thread qui meurt en silence
        with _lock:
            job = _jobs[job_id]
            job.state = IntegrityJobState.ERROR
            job.error = str(exc)
            job.finished_at = time.time()
        handle.fail(str(exc))


def _serialize(job: IntegrityJobProgress) -> dict[str, Any]:
    return {
        "job_id": job.job_id, "state": job.state.value, "percent": job.percent,
        "started_at": job.started_at, "finished_at": job.finished_at,
        "error": job.error, "result": job.result,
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
            job.state = IntegrityJobState.CANCELLED
        else:
            job.state = IntegrityJobState.ERROR
            job.error = snapshot["error"]
        job.finished_at = snapshot["finished_at"] or time.time()


def status(job_id: str) -> Optional[dict[str, Any]]:
    _sync_with_registry(job_id)
    with _lock:
        job = _jobs.get(job_id)
        return _serialize(job) if job is not None else None


def cancel(job_id: str) -> bool:
    """`True` si l'annulation a ete declenchee (une tache encore `queued`
    passe immediatement a `cancelled`). `False` si `job_id` inconnu OU deja
    dans un etat terminal."""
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
            if job.state is IntegrityJobState.QUEUED:
                job.state = IntegrityJobState.CANCELLED
                job.finished_at = time.time()
    return True
