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

import logging
import os
import tempfile
import threading
import time
import uuid
from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path
from typing import Any, Callable, Optional

import torf

from . import file_staging, qbittorrent_check, task_manager
from .cancellation import OperationCancelled
from .qbittorrent_client import QBittorrentClient, QBittorrentError
from .torznab_client import TorznabClient, TorznabError

logger = logging.getLogger("nfogen.seed_match_job_runner")

_POLL_INTERVAL_SECONDS = 1.5
_CHECK_TIMEOUT_SECONDS = 300.0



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


class SeedMatchError(Exception):
    """Fichiers locaux impossibles a associer a ceux du torrent C411."""


def link_torrent_files(
    torrent: Any, local_paths: list[str], staging_dir: str,
    size_of: Callable[[str], int] = os.path.getsize,
) -> None:
    """Rend les fichiers locaux visibles sous les noms exacts du torrent C411,
    dans le dossier de mise en scene (lien physique, copie en dernier
    recours) : qBittorrent les y verifie sans que la mediatheque soit
    renommee. Association par taille exacte, un fichier local par fichier du
    torrent ; un doute (aucun candidat, plusieurs, ou un fichier local
    reclame deux fois) arrete tout avant la moindre ecriture."""
    sizes = {path: size_of(path) for path in local_paths}
    plan: list[tuple[str, str]] = []
    used: set[str] = set()
    for item in torrent.files:
        candidates = [p for p, size in sizes.items() if size == item.size]
        if len(candidates) != 1 or candidates[0] in used:
            raise SeedMatchError("Impossible d'associer les fichiers du torrent C411 aux fichiers locaux.")
        used.add(candidates[0])
        plan.append((candidates[0], os.path.join(staging_dir, *item.parts)))
    for source, target in plan:
        file_staging.stage_file(source, target, manifest_dir=staging_dir)


_lock = threading.Lock()
_jobs: dict[str, SeedMatchJobProgress] = {}


def start(
    tracker_client: TorznabClient, qbittorrent_client: QBittorrentClient,
    guid: str, local_paths: list[str], staging_dir: str, release_name: str,
    on_done: Optional[Callable[[Any], None]] = None,
) -> str:
    job_id = uuid.uuid4().hex
    job = SeedMatchJobProgress(job_id=job_id, state=SeedMatchJobState.DOWNLOADING)
    with _lock:
        _jobs[job_id] = job

    def target(handle: task_manager.TaskHandle) -> None:
        _run(
            handle, tracker_client, qbittorrent_client, guid, local_paths, staging_dir, release_name,
            on_done,
        )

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
    qbittorrent_client: QBittorrentClient, guid: str, local_paths: list[str], staging_dir: str,
    release_name: str, on_done: Optional[Callable[[Any], None]] = None,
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
        try:
            torrent = torf.Torrent.read(tmp_path)
        finally:
            Path(tmp_path).unlink(missing_ok=True)
        infohash = torrent.infohash

        present = {str(t.get("hash", "")).lower() for t in qbittorrent_client.list_torrents()}
        if infohash.lower() not in present:
            link_torrent_files(torrent, local_paths, staging_dir)
            qbittorrent_client.add_torrent(
                torrent_bytes, staging_dir, filename=f"{release_name}.torrent", paused=True, tags="NFOGEN",
            )
        _set_state(job_id, SeedMatchJobState.CHECKING)
        handle.progress("checking", None)

        outcome = qbittorrent_check.wait_for_check(
            qbittorrent_client, infohash, cancel_event,
            timeout=_CHECK_TIMEOUT_SECONDS, poll=_POLL_INTERVAL_SECONDS,
        )
        if outcome == "cancelled":
            _finish(handle, SeedMatchJobState.CANCELLED)
        elif outcome == "complete":
            qbittorrent_client.resume(infohash)
            _finish(handle, SeedMatchJobState.DONE, result={"warning": None})
            if on_done is not None:
                try:
                    on_done(torrent)
                except Exception:  # noqa: BLE001 -- le seed est fait, seul le nettoyage a echoue
                    logger.exception("Nettoyage après cross-seed impossible")
        elif outcome == "mismatch":
            _finish(
                handle, SeedMatchJobState.MISMATCH,
                result={
                    "warning": "Le fichier téléchargé ne correspond pas exactement — "
                    "resté en pause dans qBittorrent, à vérifier/supprimer manuellement.",
                },
            )
        else:
            _finish(
                handle, SeedMatchJobState.ERROR,
                error="Vérification qBittorrent trop longue — vérifie manuellement dans son interface.",
            )
    except OperationCancelled:
        _finish(handle, SeedMatchJobState.CANCELLED)
    except (TorznabError, QBittorrentError, SeedMatchError) as exc:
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
