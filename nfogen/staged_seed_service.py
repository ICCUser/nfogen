"""Titres mis en scene : etat (a seeder / en seed), verification "en ligne
sur C411", seed automatique apres une mise en scene et passe de rattrapage.

- L'etat vient du dossier de mise en scene (staged_titles) et de
  qBittorrent : en seed = empreinte presente dans le client.
- "En ligne sur C411" : une release Torznab de meme empreinte exacte. Seuls
  les titres en seed sont verifies, au plus toutes les 30 minutes (ou a la
  demande), a travers le regulateur du tracker. "En ligne" est definitif.
- Le seed automatique (reglage `auto_seed`, desactive par defaut) ne
  retente jamais un titre en echec : il reste visible avec sa raison.
"""
from __future__ import annotations

import logging
import re
import threading
import time
from pathlib import Path
from typing import Any, Optional

from . import gapscan_config_store, stage_seed_job_runner, staged_seed_store, tracker_pacer, tracker_profile
from .qbittorrent_client import QBittorrentClient, QBittorrentError
from .staged_titles import StagedTitle, list_staged
from .torznab_client import TorznabClient

logger = logging.getLogger("nfogen.staged_seed_service")

RECHECK_INTERVAL_SECONDS = 1800.0
_SERIES = re.compile(r"(?<![A-Za-z0-9])S\d{2}", re.IGNORECASE)
_PROFILE = "c411"


def _titles() -> list[StagedTitle]:
    staging_dir = gapscan_config_store.effective_staging_dir()
    return list_staged(staging_dir) if staging_dir else []


def _qbittorrent() -> Optional[Any]:
    config = gapscan_config_store.effective_qbittorrent()
    return QBittorrentClient(*config) if config is not None else None


def _tracker() -> Optional[Any]:
    config = gapscan_config_store.effective_tracker(_PROFILE)
    if config is None:
        return None
    key, base_url = config
    return TorznabClient(
        key, base_url=base_url.rstrip("/") + "/api",
        pacer=tracker_pacer.for_profile(_PROFILE, tracker_profile.effective_min_request_interval(_PROFILE)),
    )


_RUNNING_COMPLETE_STATES = {"stalledUP", "uploading", "forcedUP", "queuedUP"}


def _client_torrents() -> tuple[dict[str, dict[str, Any]], Optional[str]]:
    qb = _qbittorrent()
    if qb is None:
        return {}, "qBittorrent non configuré."
    try:
        return {str(t.get("hash") or "").lower(): t for t in qb.list_torrents()}, None
    except QBittorrentError as exc:
        return {}, str(exc)
    finally:
        qb.close()


def _client_hashes() -> tuple[set[str], Optional[str]]:
    torrents, error = _client_torrents()
    return set(torrents), error


def heal_failed() -> int:
    """Leve la raison d'echec d'un titre dont le torrent tourne, complet, dans
    qBittorrent (lance a la main, ou echec a tort) : il passe "en seed"."""
    torrents, error = _client_torrents()
    if error is not None:
        return 0
    healed = 0
    for infohash, entry in staged_seed_store.get_all().items():
        torrent = torrents.get(infohash)
        if not entry.get("reason") or torrent is None:
            continue
        if torrent.get("progress") == 1.0 and torrent.get("state") in _RUNNING_COMPLETE_STATES:
            staged_seed_store.record_seeded(infohash, auto=bool(entry.get("auto")))
            healed += 1
    return healed


def staged_overview() -> dict[str, Any]:
    """Aucun appel au tracker : etat local seulement."""
    titles = _titles()
    hashes, qb_error = _client_hashes()
    store = staged_seed_store.get_all()
    items = []
    for title in titles:
        entry = store.get(title.infohash or "", {})
        items.append({
            "release_name": title.release_name,
            "infohash": title.infohash,
            "error": title.error,
            # Un echec de verification laisse le torrent en pause dans le
            # client : il reste "a seeder" tant que la raison n'est pas levee.
            "state": "seeding" if title.infohash in hashes and not entry.get("reason") else "to_seed",
            "on_c411": entry.get("on_c411"),
            "reason": entry.get("reason"),
            "staged_at": title.staged_at,
            "seeded_at": entry.get("seeded_at"),
            "auto": bool(entry.get("auto")),
            "job_id": stage_seed_job_runner.running_job(title.infohash) if title.infohash else None,
        })
    return {"items": items, "qbittorrent_error": qb_error}


def find_title(infohash: str) -> Optional[StagedTitle]:
    return next((t for t in _titles() if t.infohash == infohash.lower()), None)


def recheck_c411(*, force: bool) -> int:
    titles = _titles()
    hashes, _error = _client_hashes()
    store = staged_seed_store.get_all()
    now = time.time()
    due = []
    for title in titles:
        if not title.infohash or title.infohash not in hashes:
            continue
        entry = store.get(title.infohash, {})
        if entry.get("on_c411") is True:
            continue
        checked = entry.get("c411_checked_at")
        if not force and checked is not None and now - checked < RECHECK_INTERVAL_SECONDS:
            continue
        due.append(title)
    if not due:
        return 0
    tracker = _tracker()
    if tracker is None:
        return 0
    checked_count = 0
    try:
        for title in due:
            search = tracker.search_tv if _SERIES.search(title.release_name) else tracker.search_movie
            releases = search(query=title.release_name)
            online = any((r.infohash or "").lower() == title.infohash for r in releases)
            staged_seed_store.record_c411(title.infohash or "", online, at=now)
            checked_count += 1
    finally:
        tracker.close()
    return checked_count


def seed_all() -> list[str]:
    hashes, _error = _client_hashes()
    return [
        stage_seed_job_runner.seed_one(t, auto=False)
        for t in _titles() if t.infohash and t.infohash not in hashes
    ]


def catch_up() -> int:
    """Rattrapage : seed automatique des titres "a seeder" jamais en echec,
    puis verification C411. Ne leve jamais d'exception."""
    started = 0
    try:
        heal_failed()
        if gapscan_config_store.effective_auto_seed():
            hashes, error = _client_hashes()
            if error is None:
                store = staged_seed_store.get_all()
                for title in _titles():
                    if not title.infohash or title.infohash in hashes:
                        continue
                    if store.get(title.infohash, {}).get("reason"):
                        continue
                    stage_seed_job_runner.seed_one(title, auto=True)
                    started += 1
        recheck_c411(force=False)
    except Exception as exc:  # noqa: BLE001 -- passe de fond, jamais fatale
        logger.warning("Rattrapage du seed en echec (%s)", type(exc).__name__)
    return started


def seed_after_commit(torrent_path: str) -> None:
    """Seed automatique d'un titre qui vient d'etre mis en scene."""
    if not gapscan_config_store.effective_auto_seed():
        return
    name = Path(torrent_path).name  # un seul dossier de mise en scene
    title = next((t for t in _titles() if Path(t.torrent_path).name == name), None)
    if title is not None and title.infohash:
        stage_seed_job_runner.seed_one(title, auto=True)


_scheduler: Optional[threading.Thread] = None


def start_scheduler(interval: float = RECHECK_INTERVAL_SECONDS) -> None:
    global _scheduler
    if _scheduler is not None and _scheduler.is_alive():
        return

    def loop() -> None:
        while True:
            catch_up()
            time.sleep(interval)

    _scheduler = threading.Thread(target=loop, name="staged-seed", daemon=True)
    _scheduler.start()
