"""Mise en seed d'un titre mis en scene (tache "stage_seed", file "stage_seed").

On seede le `.torrent` cree par nfogen a partir du fichier mis en scene,
jamais un torrent trouve par nom : ajout en pause a qBittorrent, pointe sur
le dossier de mise en scene, puis lancement seulement apres une
verification a 100 %. Sinon le torrent reste en pause et la raison est
gardee (staged_seed_store). La file "stage_seed" fait passer les titres un
par un (pas plusieurs gros fichiers verifies en meme temps), et un titre
deja en cours n'est jamais relance une seconde fois.
"""
from __future__ import annotations

import threading
import uuid
from pathlib import Path
from typing import Any, Optional

from . import gapscan_config_store, qbittorrent_check, staged_seed_store, task_manager, upload_history_store
from .qbittorrent_client import QBittorrentClient, QBittorrentError
from .staged_titles import StagedTitle

KIND = "stage_seed"
_MISMATCH_REASON = (
    "Vérification qBittorrent incomplète : le torrent reste en pause, à vérifier dans qBittorrent"
)
_TIMEOUT_REASON = "Vérification qBittorrent trop longue : à vérifier dans qBittorrent"

_lock = threading.Lock()
_running: dict[str, str] = {}  # empreinte -> id de la tache non terminee


class SeedUnavailable(Exception):
    """qBittorrent ou le dossier de mise en scene ne sont pas configures."""


def _qbittorrent() -> Optional[Any]:
    config = gapscan_config_store.effective_qbittorrent()
    return QBittorrentClient(*config) if config is not None else None


def _staging_dir() -> Optional[str]:
    return gapscan_config_store.effective_staging_dir()


def running_job(infohash: str) -> Optional[str]:
    with _lock:
        return _running.get(infohash)


def seed_one(title: StagedTitle, *, auto: bool) -> str:
    if title.infohash is None:
        raise ValueError(title.error or "Torrent illisible.")
    infohash = title.infohash
    with _lock:
        existing = _running.get(infohash)
        if existing is not None:
            return existing
    staging_dir = _staging_dir()
    qb = _qbittorrent()
    if qb is None or not staging_dir:
        if qb is not None:
            qb.close()
        raise SeedUnavailable("qBittorrent ou dossier de mise en scène non configuré.")

    def target(handle: task_manager.TaskHandle) -> None:
        try:
            _run(handle, qb, title, staging_dir, auto)
        finally:
            with _lock:
                if _running.get(infohash) == handle.id:
                    del _running[infohash]
            qb.close()

    with _lock:
        existing = _running.get(infohash)
        if existing is not None:
            qb.close()
            return existing
        task_id = uuid.uuid4().hex
        _running[infohash] = task_id
    try:
        task_manager.submit(KIND, title.release_name, target, queue=KIND, task_id=task_id)
    except Exception:
        with _lock:
            _running.pop(infohash, None)
        qb.close()
        raise
    return task_id


def _record_seeded(title: StagedTitle, auto: bool) -> None:
    staged_seed_store.record_seeded(title.infohash or "", auto=auto)
    key = upload_history_store.key_for_release_name(title.release_name)
    if key is not None:
        upload_history_store.record(key, kind="seeding", release_name=title.release_name, auto=auto)


def _run(
    handle: task_manager.TaskHandle, qb: Any, title: StagedTitle, staging_dir: str, auto: bool,
) -> None:
    infohash = title.infohash or ""
    try:
        existing = next((t for t in qb.list_torrents() if t.get("hash") == infohash), None)
        if existing is not None:
            # Deja dans le client (ajoute a la main, ou reste en pause apres
            # un echec) : on ne lance que s'il est complet.
            complete = existing.get("progress") == 1.0
            if complete and existing.get("state") not in qbittorrent_check.VERIFIED_MISMATCH_STATES:
                qb.resume(infohash)
                _record_seeded(title, auto)
                handle.done({"already_in_client": True})
            else:
                staged_seed_store.record_failure(infohash, _MISMATCH_REASON)
                handle.finish(task_manager.MISMATCH, {"warning": _MISMATCH_REASON})
            return
        torrent_bytes = Path(title.torrent_path).read_bytes()
        qb.add_torrent(
            torrent_bytes, staging_dir, filename=f"{title.release_name}.torrent", paused=True, tags="NFOGEN",
        )
        handle.progress("checking", None)
        outcome = qbittorrent_check.wait_for_check(qb, infohash, handle.cancel_event)
        if outcome == "complete":
            qb.resume(infohash)
            _record_seeded(title, auto)
            handle.done({"auto": auto})
        elif outcome == "mismatch":
            staged_seed_store.record_failure(infohash, _MISMATCH_REASON)
            handle.finish(task_manager.MISMATCH, {"warning": _MISMATCH_REASON})
        elif outcome == "cancelled":
            handle.cancelled()
        else:
            staged_seed_store.record_failure(infohash, _TIMEOUT_REASON)
            handle.fail(_TIMEOUT_REASON)
    except QBittorrentError as exc:
        staged_seed_store.record_failure(infohash, str(exc))
        handle.fail(str(exc))
    except Exception as exc:  # noqa: BLE001 -- toute erreur -> etat "error", jamais un thread muet
        reason = f"Mise en seed impossible ({type(exc).__name__})"
        staged_seed_store.record_failure(infohash, reason)
        handle.fail(reason)
