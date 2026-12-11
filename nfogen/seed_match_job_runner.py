"""Execution en tache de fond du telechargement + verification d'une
correspondance de seed (AUTOMATION.md) :
meme patron que integrity_job_runner.py (thread + job_id + polling,
etat en memoire uniquement).

Chaque job est une tache du registre task_manager (kind "seed_match", sans
file) : job_id = id de la tache, `mismatch` metier = etat `mismatch` du
registre. Choix pour l'annulation : le client Torznab recu a ete construit
sans `cancel_event` (api.py) ; `_run` lui affecte
`client.cancel_event = handle.cancel_event` avant tout usage, ce qui rend
interruptible une attente du regulateur du tracker (OperationCancelled).
"""
from __future__ import annotations

import tempfile
import threading
import time
import uuid
from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path
from typing import Any, Optional

import torf

from . import task_manager
from .cancellation import OperationCancelled
from .qbittorrent_client import QBittorrentClient, QBittorrentError
from .torznab_client import TorznabClient, TorznabError

_POLL_INTERVAL_SECONDS = 1.5
_CHECK_TIMEOUT_SECONDS = 300.0

# Etats qBittorrent consideres comme "verification terminee, fichier
# complet" -- NON VERIFIES CONTRE UNE INSTANCE REELLE (voir
# AUTOMATION.md, meme prudence que le N+1 Sonarr du 2026-09-09).
_VERIFIED_COMPLETE_STATES = {"pausedUP", "queuedUP", "checkedUP"}
_VERIFIED_MISMATCH_STATES = {"missingFiles", "error"}


class SeedMatchJobState(str, Enum):
    DOWNLOADING = "downloading"
    CHECKING = "checking"
    DONE = "done"
    MISMATCH = "mismatch"
    ERROR = "error"
    CANCELLED = "cancelled"


_TERMINAL_STATES = (
    SeedMatchJobState.DONE, SeedMatchJobState.MISMATCH,
    SeedMatchJobState.ERROR, SeedMatchJobState.CANCELLED,
)


@dataclass
class SeedMatchJobProgress:
    job_id: str
    state: SeedMatchJobState
    started_at: float = field(default_factory=time.time)
    finished_at: Optional[float] = None
    error: Optional[str] = None
    result: Optional[dict[str, Any]] = None


_lock = threading.Lock()
_jobs: dict[str, SeedMatchJobProgress] = {}


def start(
    tracker_client: TorznabClient, qbittorrent_client: QBittorrentClient,
    guid: str, local_dir: str, release_name: str,
) -> str:
    job_id = uuid.uuid4().hex
    job = SeedMatchJobProgress(job_id=job_id, state=SeedMatchJobState.DOWNLOADING)
    with _lock:
        _jobs[job_id] = job

    def target(handle: task_manager.TaskHandle) -> None:
        _run(handle, tracker_client, qbittorrent_client, guid, local_dir, release_name)

    try:
        task_manager.submit("seed_match", release_name, target, task_id=job_id)
    except Exception:
        with _lock:
            _jobs.pop(job_id, None)
        raise
    return job_id


def _set_state(job_id: str, state: SeedMatchJobState, **fields: Any) -> None:
    with _lock:
        job = _jobs.get(job_id)
        if job is None:
            return
        job.state = state
        for key, value in fields.items():
            setattr(job, key, value)


def _finish(
    handle: task_manager.TaskHandle, state: SeedMatchJobState, *,
    result: Optional[dict[str, Any]] = None, error: Optional[str] = None,
) -> None:
    """Fin du job : registre d'abord, puis etat metier (un lecteur qui voit
    l'etat metier terminal retrouve deja la tache terminee)."""
    if state is SeedMatchJobState.CANCELLED:
        handle.cancelled()
    elif state is SeedMatchJobState.ERROR:
        handle.fail(error or "Erreur.")
    elif state is SeedMatchJobState.MISMATCH:
        handle.finish(task_manager.MISMATCH, result)
    else:
        handle.done(result)
    _set_state(handle.id, state, finished_at=time.time(), result=result, error=error)


def _run(
    handle: task_manager.TaskHandle, tracker_client: TorznabClient,
    qbittorrent_client: QBittorrentClient, guid: str, local_dir: str, release_name: str,
) -> None:
    job_id = handle.id
    cancel_event = handle.cancel_event
    # Rend interruptible l'attente du regulateur du tracker (voir docstring).
    tracker_client.cancel_event = cancel_event
    try:
        torrent_bytes = tracker_client.download(guid)
        if cancel_event.is_set():
            _finish(handle, SeedMatchJobState.CANCELLED)
            return

        with tempfile.NamedTemporaryFile(suffix=".torrent", delete=False) as tmp:
            tmp.write(torrent_bytes)
            tmp_path = tmp.name
        infohash = torf.Torrent.read(tmp_path).infohash
        Path(tmp_path).unlink(missing_ok=True)

        qbittorrent_client.add_torrent(
            torrent_bytes, local_dir, filename=f"{release_name}.torrent", paused=True, tags="NFOGEN",
        )
        _set_state(job_id, SeedMatchJobState.CHECKING)
        handle.progress("checking", None)

        deadline = time.monotonic() + _CHECK_TIMEOUT_SECONDS
        while time.monotonic() < deadline:
            if cancel_event.is_set():
                _finish(handle, SeedMatchJobState.CANCELLED)
                return
            entry = next(
                (t for t in qbittorrent_client.list_torrents() if t.get("hash") == infohash), None,
            )
            if entry is not None:
                state = entry.get("state")
                progress = entry.get("progress", 0.0)
                if state in _VERIFIED_COMPLETE_STATES and progress == 1.0:
                    qbittorrent_client.resume(infohash)
                    _finish(handle, SeedMatchJobState.DONE, result={"warning": None})
                    return
                incomplete = state in _VERIFIED_COMPLETE_STATES and progress < 1.0
                if state in _VERIFIED_MISMATCH_STATES or incomplete:
                    _finish(
                        handle, SeedMatchJobState.MISMATCH,
                        result={
                            "warning": "Le fichier téléchargé ne correspond pas exactement — "
                            "resté en pause dans qBittorrent, à vérifier/supprimer manuellement.",
                        },
                    )
                    return
            time.sleep(_POLL_INTERVAL_SECONDS)

        _finish(
            handle, SeedMatchJobState.ERROR,
            error="Vérification qBittorrent trop longue — vérifie manuellement dans son interface.",
        )
    except OperationCancelled:
        _finish(handle, SeedMatchJobState.CANCELLED)
    except (TorznabError, QBittorrentError) as exc:
        _finish(handle, SeedMatchJobState.ERROR, error=str(exc))
    except Exception as exc:  # noqa: BLE001 -- toute erreur -> etat "error", jamais un thread qui meurt en silence
        _finish(handle, SeedMatchJobState.ERROR, error=str(exc))


def _serialize(job: SeedMatchJobProgress) -> dict[str, Any]:
    return {
        "job_id": job.job_id, "state": job.state.value,
        "started_at": job.started_at, "finished_at": job.finished_at,
        "error": job.error, "result": job.result,
    }


def _sync_with_registry(job_id: str) -> None:
    """Reflete une fin decidee par le registre sans que la cible ait tourne
    (demarrage en echec) : sinon le job resterait non terminal pour
    toujours. Sans effet si l'etat est deja terminal."""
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
            job.state = SeedMatchJobState.CANCELLED
        elif snapshot["state"] == task_manager.MISMATCH:
            job.state = SeedMatchJobState.MISMATCH
            job.result = snapshot["result"]
        else:
            job.state = SeedMatchJobState.ERROR
            job.error = snapshot["error"]
        job.finished_at = snapshot["finished_at"] or time.time()


def status(job_id: str) -> Optional[dict[str, Any]]:
    _sync_with_registry(job_id)
    with _lock:
        job = _jobs.get(job_id)
        return _serialize(job) if job is not None else None


def cancel(job_id: str) -> bool:
    _sync_with_registry(job_id)
    with _lock:
        job = _jobs.get(job_id)
        if job is None or job.state in _TERMINAL_STATES:
            return False
    return task_manager.cancel(job_id)
