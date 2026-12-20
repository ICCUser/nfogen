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
import unicodedata
from pathlib import Path
from typing import Any, Optional

import torf

from . import (
    gapscan_config_store,
    gapscan_runner,
    mediainfo_cache,
    seed_match_job_runner,
    stage_seed_job_runner,
    staged_seed_store,
    staging_rules,
    tracker_pacer,
    tracker_profile,
    upload_history_store,
)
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


_hash_cache: tuple[float, set[str]] = (0.0, set())


def client_hashes_cached(max_age: float = 60.0) -> set[str]:
    """Empreintes presentes dans qBittorrent, relues au plus une fois par
    `max_age` secondes ; ensemble vide si le client est injoignable."""
    global _hash_cache
    now = time.monotonic()
    if _hash_cache[0] and now - _hash_cache[0] < max_age:
        return _hash_cache[1]
    hashes, error = _client_hashes()
    _hash_cache = (now, hashes if error is None else set())
    return _hash_cache[1]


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


def _result_for_history(release_name: str, results: list[Any]) -> Optional[Any]:
    key = upload_history_store.key_for_release_name(release_name)
    if not key:
        return None
    if key[0] == "movie" and len(key) >= 2:
        return next((r for r in results if r.media_type == "movie" and r.radarr_movie_id == key[1]), None)
    if key[0] == "series" and len(key) >= 3:
        return next(
            (r for r in results if r.media_type == "series" and r.sonarr_series_id == key[1]
             and r.season_number == key[2]),
            None,
        )
    return None


_YEAR = re.compile(r"^(19|20)\d{2}$")
_SEASON = re.compile(r"^S(\d{2})$", re.IGNORECASE)


def _norm(text: str) -> str:
    plain = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode("ascii")
    return re.sub(r"[^a-z0-9]", "", plain.lower())


def _result_by_name(release_name: str, results: list[Any]) -> Optional[Any]:
    """Titre retrouve par son nom de release (titre + annee pour un film,
    titre + saison pour une serie), quand l'historique ne le connait pas.
    Une seule correspondance exacte, sinon None (jamais un choix devine)."""
    tokens = release_name.split(".")
    title: list[str] = []
    year: Optional[int] = None
    season: Optional[int] = None
    for token in tokens:
        if _SEASON.match(token):
            season = int(token[1:])
            break
        if _YEAR.match(token) and title:
            year = int(token)
            continue
        if year is not None:
            break
        title.append(token)
    wanted = _norm(" ".join(title))
    if not wanted:
        return None
    if season is not None:
        found = [
            r for r in results
            if r.media_type == "series" and r.season_number == season and _norm(r.title) == wanted
        ]
    elif year is not None:
        found = [
            r for r in results if r.media_type == "movie" and r.year == year and _norm(r.title) == wanted
        ]
    else:
        return None
    return found[0] if len(found) == 1 else None


def _result_for_title(release_name: str, results: list[Any]) -> Optional[Any]:
    return _result_for_history(release_name, results) or _result_by_name(release_name, results)


def title_block(
    title: StagedTitle, results: Optional[list[Any]] = None, store: Optional[dict[str, Any]] = None,
) -> Optional[staging_rules.StagingBlock]:
    """Raison pour laquelle ce titre mis en scene ne peut pas partir sur
    C411, ou None. Un titre deja en ligne (notre propre upload) n'est jamais
    bloque. Aucune analyse MediaInfo ici : seulement les faits deja connus."""
    from .gapscan_library import result_key

    if title.infohash is None:
        return None
    store = staged_seed_store.get_all() if store is None else store
    if store.get(title.infohash, {}).get("on_c411"):
        return None
    results = [
        r for r in (gapscan_runner.results() if results is None else results)
        if r.media_type in ("movie", "series")
    ]
    if title.size:
        for result in results:
            for match in result.c411_matches:
                if match.size == title.size and (match.infohash or "").lower() != title.infohash:
                    return staging_rules.StagingBlock(
                        kind="on_tracker",
                        message=(
                            f"Déjà sur C411 (même fichier) sous {match.title} : "
                            "remplace notre torrent par celui de C411."
                        ),
                        c411_guid=match.guid, c411_name=match.title, result_key=result_key(result),
                    )
    result = _result_for_title(title.release_name, results)
    if result is None:
        return None
    facts = next((f for f in mediainfo_cache.facts_for_paths(result.local_paths).values() if f), None)
    return (
        staging_rules.slot_block(result.local_paths, facts, _PROFILE)
        or staging_rules.light_marker_block(title.release_name, facts, _PROFILE)
    )


def staged_overview() -> dict[str, Any]:
    """Aucun appel au tracker : etat local seulement."""
    titles = _titles()
    hashes, qb_error = _client_hashes()
    store = staged_seed_store.get_all()
    results = gapscan_runner.results()
    items = []
    for title in titles:
        entry = store.get(title.infohash or "", {})
        block = title_block(title, results, store)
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
            "block": (
                {"kind": block.kind, "message": block.message, "c411_name": block.c411_name}
                if block is not None else None
            ),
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
    """Titres bloques (voir title_block) exclus : ils ne partiront jamais."""
    hashes, _error = _client_hashes()
    results, store = gapscan_runner.results(), staged_seed_store.get_all()
    return [
        stage_seed_job_runner.seed_one(t, auto=False)
        for t in _titles()
        if t.infohash and t.infohash not in hashes and title_block(t, results, store) is None
    ]


def _inside(base: Path, target: Path) -> Path:
    resolved = target.resolve()
    if resolved != base and base not in resolved.parents:
        raise ValueError("Chemin hors du dossier de mise en scène.")
    return resolved


def remove_staged(infohash: str, keep: tuple[str, ...] | list[str] = ()) -> None:
    """Retire un titre mis en scene : torrent retire de qBittorrent (fichiers
    gardes), puis, dans le dossier de mise en scene SEULEMENT, son
    `.torrent`, son `.nfo` et les fichiers qu'il reference (liens ou copies ;
    la mediatheque n'est jamais touchee). `keep` : fichiers a conserver,
    utilises par un autre torrent (cross-seed sous le meme nom)."""
    title = find_title(infohash)
    if title is None:
        raise LookupError("Titre mis en scène inconnu.")
    staging_dir = gapscan_config_store.effective_staging_dir()
    if not staging_dir:
        raise ValueError("Dossier de mise en scène non configuré.")
    base = Path(staging_dir).resolve()
    targets = [_inside(base, Path(title.torrent_path)), _inside(base, base / f"{title.release_name}.nfo")]
    top: Optional[Path] = None
    try:
        torrent = torf.Torrent.read(title.torrent_path)
        for item in torrent.files:
            targets.append(_inside(base, base.joinpath(*item.parts)))
        if len(torrent.files) > 1:
            top = _inside(base, base / torrent.name)
    except (OSError, torf.TorfError):
        pass
    kept = {Path(p).resolve() for p in keep}

    qb = _qbittorrent()
    if qb is not None:
        try:
            if title.infohash in {str(t.get("hash") or "").lower() for t in qb.list_torrents()}:
                qb.delete(title.infohash)
        finally:
            qb.close()
    for target in targets:
        if target not in kept:
            target.unlink(missing_ok=True)
    if top is not None and top.is_dir() and not any(top.iterdir()):
        top.rmdir()
    staged_seed_store.forget(title.infohash or infohash)


def replace_with_c411(infohash: str) -> str:
    """Cross-seed du torrent C411 d'un doublon exact ; notre titre est retire
    une fois le torrent C411 verifie et lance."""
    from .gapscan_library import find_result_by_key

    title = find_title(infohash)
    if title is None:
        raise LookupError("Titre mis en scène inconnu.")
    results = gapscan_runner.results()
    block = title_block(title, results)
    if block is None or block.kind != "on_tracker" or not block.c411_guid:
        raise ValueError("Ce titre n'est pas un doublon d'une release C411.")
    result = find_result_by_key(block.result_key or "", results)
    if result is None or not result.local_paths:
        raise ValueError("Fichiers locaux introuvables pour ce titre.")
    staging_dir = gapscan_config_store.effective_staging_dir()
    qb, tracker = _qbittorrent(), _tracker()
    if not staging_dir or qb is None or tracker is None:
        raise ValueError("qBittorrent, clé du tracker ou dossier de mise en scène non configuré.")

    def cleanup(torrent: Any) -> None:
        # Le torrent C411 est le notre (upload pas encore vu en ligne) : rien
        # a retirer, ce serait retirer le seed qui vient d'etre verifie.
        if str(torrent.infohash).lower() == (title.infohash or ""):
            return
        keep = [str(Path(staging_dir).joinpath(*item.parts)) for item in torrent.files]
        remove_staged(title.infohash or infohash, keep=keep)

    return seed_match_job_runner.start(
        tracker, qb, block.c411_guid, list(result.local_paths), staging_dir, block.c411_name or "",
        on_done=cleanup,
    )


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
                results = gapscan_runner.results()
                for title in _titles():
                    if not title.infohash or title.infohash in hashes:
                        continue
                    if store.get(title.infohash, {}).get("reason"):
                        continue
                    if title_block(title, results, store) is not None:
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
