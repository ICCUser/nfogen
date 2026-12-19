"""Execution en tache de fond de upload_prep.preview_upload() -- meme
patron que integrity_job_runner.py/commit_job_runner.py (plusieurs taches
en parallele, job_id par appel a start(), etat en memoire uniquement).

"J'ai le film Bernie qui est ultra long
apres avoir cliqué sur préparer l'upload [...] juste Calcul de l'apercu
effectivement je me suis fait avoir sur la fonctionnalite que j'ai decide
de mettre en place" -- un fichier sans debit/frame rate video deja
embarques dans son conteneur force upload_prep.extract.extract_video_metadata
a faire une analyse MediaInfo COMPLETE (potentiellement tres longue sur un
gros fichier ou un montage NAS distant), jusqu'ici bloquant tout le
formulaire "Preparer l'upload" sans le moindre retour visuel. Desormais
une tache de fond, avec une vraie progression par fichier ET un message
qui explique POURQUOI c'est long (au lieu d'un simple "Calcul de
l'apercu…" muet).
"""
from __future__ import annotations

import threading
import time
import uuid
from dataclasses import dataclass, field
from enum import Enum
from pathlib import PurePath
from typing import Any, Optional

from . import task_manager, upload_prep
from .cancellation import OperationCancelled


class UploadPreviewJobState(str, Enum):
    ANALYZING = "analyzing"
    DONE = "done"
    ERROR = "error"
    CANCELLED = "cancelled"


_TERMINAL_STATES = (UploadPreviewJobState.DONE, UploadPreviewJobState.ERROR, UploadPreviewJobState.CANCELLED)


@dataclass
class UploadPreviewJobProgress:
    job_id: str
    state: UploadPreviewJobState
    processed: int = 0
    total: int = 0
    started_at: float = field(default_factory=time.time)
    finished_at: Optional[float] = None
    error: Optional[str] = None
    result: Optional[list[dict[str, Any]]] = None


_lock = threading.Lock()
_jobs: dict[str, UploadPreviewJobProgress] = {}


def start(
    local_paths: list[str], profile: str = "c411", title_override: Optional[str] = None,
    season_pack: Optional[upload_prep.SeasonPackRequest] = None,
    tmdb_id: Optional[int] = None, media_type: Optional[str] = None,
    fallback_title: Optional[str] = None,
    radarr_movie_id: Optional[int] = None, sonarr_series_id: Optional[int] = None,
) -> str:
    """Cree la tache et la lance immediatement -- la validation des chemins
    (voir upload_prep._validate_known_source_paths) reste faite DANS
    preview_upload(), donc encore a l'interieur du thread de fond ; une
    erreur de validation devient un etat "error" du job, jamais une
    exception synchrone ici (coherent avec les autres job runners).

    `job_id` = id de la tache du registre task_manager (kind
    "upload_preview", sans file d'attente : plusieurs previsualisations en
    parallele). L'Event d'annulation est celui de la tache : le registre
    (POST /tasks/{id}/cancel) et `cancel()` ci-dessous levent le meme."""
    job_id = uuid.uuid4().hex
    job = UploadPreviewJobProgress(job_id=job_id, state=UploadPreviewJobState.ANALYZING)
    with _lock:
        _jobs[job_id] = job

    def target(handle: task_manager.TaskHandle) -> None:
        _run(
            handle, local_paths, profile, title_override, season_pack,
            tmdb_id, media_type, fallback_title, radarr_movie_id, sonarr_series_id,
        )

    title = title_override or fallback_title or _folder_name(local_paths)
    try:
        task_manager.submit("upload_preview", title, target, task_id=job_id)
    except Exception:
        with _lock:
            _jobs.pop(job_id, None)
        raise
    return job_id


def _folder_name(local_paths: list[str]) -> str:
    """Nom lisible pour le registre quand l'appelant n'en fournit pas :
    dernier segment du premier chemin."""
    if not local_paths:
        return "Aperçu de l'upload"
    return PurePath(local_paths[0].replace("\\", "/")).name or local_paths[0]


def _run(
    handle: task_manager.TaskHandle, local_paths: list[str], profile: str,
    title_override: Optional[str], season_pack: Optional[upload_prep.SeasonPackRequest],
    tmdb_id: Optional[int] = None, media_type: Optional[str] = None,
    fallback_title: Optional[str] = None,
    radarr_movie_id: Optional[int] = None, sonarr_series_id: Optional[int] = None,
) -> None:
    job_id = handle.id

    def on_progress(processed: int, total: int) -> None:
        with _lock:
            job = _jobs.get(job_id)
            if job is not None:
                job.processed = processed
                job.total = total
        handle.progress("analyzing", (processed / total * 100.0) if total else None)

    try:
        proposals = upload_prep.preview_upload(
            local_paths, profile=profile, title_override=title_override, season_pack=season_pack,
            on_progress=on_progress, cancel_event=handle.cancel_event,
            tmdb_id=tmdb_id, media_type=media_type, fallback_title=fallback_title,
            radarr_movie_id=radarr_movie_id, sonarr_series_id=sonarr_series_id,
        )
        serialized = [_serialize_proposal(p) for p in proposals]
        # Registre d'abord : un lecteur qui voit l'etat metier terminal
        # retrouve deja la tache terminee.
        handle.done({"proposals_count": len(serialized)})
        with _lock:
            job = _jobs[job_id]
            job.state = UploadPreviewJobState.DONE
            job.result = serialized
            job.finished_at = time.time()
    except OperationCancelled:
        handle.cancelled()
        with _lock:
            job = _jobs[job_id]
            job.state = UploadPreviewJobState.CANCELLED
            job.finished_at = time.time()
    except Exception as exc:  # noqa: BLE001 -- toute erreur -> etat "error", jamais un thread qui meurt en silence
        handle.fail(str(exc))
        with _lock:
            job = _jobs[job_id]
            job.state = UploadPreviewJobState.ERROR
            job.error = str(exc)
            job.finished_at = time.time()


def _serialize_proposal(proposal: upload_prep.GroupProposal) -> dict[str, Any]:
    return {
        "release_name": proposal.release_name,
        "files": [{"source_path": f.source_path, "staged_name": f.staged_name} for f in proposal.files],
        "warnings": proposal.warnings,
        "blocked": proposal.blocked,
    }


def _serialize(job: UploadPreviewJobProgress) -> dict[str, Any]:
    return {
        "job_id": job.job_id, "state": job.state.value,
        "processed": job.processed, "total": job.total,
        "started_at": job.started_at, "finished_at": job.finished_at,
        "error": job.error, "result": job.result,
    }


def _sync_with_registry(job_id: str) -> None:
    """Reflete une fin decidee par le registre sans que la cible ait tourne
    (demarrage en echec) : sinon le job resterait `analyzing` pour toujours.
    Sans effet si l'etat est deja terminal."""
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
            job.state = UploadPreviewJobState.CANCELLED
        else:
            job.state = UploadPreviewJobState.ERROR
            job.error = snapshot["error"]
        job.finished_at = snapshot["finished_at"] or time.time()


def status(job_id: str) -> Optional[dict[str, Any]]:
    _sync_with_registry(job_id)
    with _lock:
        job = _jobs.get(job_id)
        return _serialize(job) if job is not None else None


def cancel(job_id: str) -> bool:
    """`True` si l'annulation a ete declenchee. `False` si `job_id`
    inconnu OU deja dans un etat terminal. Prend effet ENTRE deux
    fichiers seulement -- jamais au milieu de l'extraction d'un fichier
    en cours (voir upload_prep.preview_upload)."""
    _sync_with_registry(job_id)
    with _lock:
        job = _jobs.get(job_id)
        if job is None or job.state in _TERMINAL_STATES:
            return False
    return task_manager.cancel(job_id)
