"""Messages « Connexions -> Webhook » de Radarr/Sonarr.

Un import, un renommage, un ajout ou une suppression arme une synchro
Bibliotheque regroupee : elle part apres `_QUIET_SECONDS` sans nouveau
message, au plus tard `_MAX_DELAY_SECONDS` apres le premier message en
attente. Une saison importee episode par episode donne donc une seule
synchro. Les fichiers importes passent ensuite en tete de l'analyse
MediaInfo de fond (sans forcer : un fichier deja analyse n'est pas refait).

Aucune requete vers le tracker n'est faite ici. Le contenu des messages
n'est jamais journalise (seulement la source, le type et un nombre de
chemins).
"""
from __future__ import annotations

import json
import logging
import posixpath
import threading
import time
from typing import Any, Optional

from . import db, gapscan_config_store, library_sync_runner, mediainfo_scan_runner
from .path_mapping import resolve_path

logger = logging.getLogger(__name__)

SOURCES = ("radarr", "sonarr")
SYNC_EVENTS = frozenset({
    "Download", "ImportComplete", "Rename",
    "MovieAdded", "SeriesAdd",
    "MovieFileDelete", "EpisodeFileDelete", "MovieDelete", "SeriesDelete",
})
_TEST_EVENT = "Test"
_META_KEY = "webhook_last_{}"

_QUIET_SECONDS = 10.0
_MAX_DELAY_SECONDS = 60.0

# Injectables (tests).
_sync = library_sync_runner.sync_now
_prioritize = mediainfo_scan_runner.prioritize

_lock = threading.Lock()
_first_at: Optional[float] = None
_last_at: Optional[float] = None
_paths: dict[str, None] = {}
_wake = threading.Event()
_stop = threading.Event()
_thread: Optional[threading.Thread] = None


def _mappings(source: str) -> dict[str, str]:
    if source == "radarr":
        return gapscan_config_store.effective_radarr_path_mappings()
    return gapscan_config_store.effective_sonarr_path_mappings()


def _dict(value: Any) -> dict:
    return value if isinstance(value, dict) else {}


def _str(value: Any) -> Optional[str]:
    return value if isinstance(value, str) and value else None


def file_paths(payload: dict) -> list[str]:
    """Chemins (cote Radarr/Sonarr) des fichiers cites par le message.
    Tolere les champs absents, `null` ou d'un type inattendu."""
    found: list[str] = []
    files = [payload.get("movieFile"), payload.get("episodeFile")]
    many = payload.get("episodeFiles")
    if isinstance(many, list):
        files.extend(many)
    folder = (
        _str(_dict(payload.get("movie")).get("folderPath"))
        or _str(_dict(payload.get("series")).get("path"))
    )
    for f in files:
        f = _dict(f)
        path = _str(f.get("path"))
        if path is None and folder and _str(f.get("relativePath")):
            path = posixpath.join(folder, f["relativePath"])
        if path is not None:
            found.append(path)
    return list(dict.fromkeys(found))


def _record(source: str, event: str, now: float) -> None:
    try:
        db.set_meta(_META_KEY.format(source), json.dumps({"at": now, "event": event}))
    except Exception as exc:  # noqa: BLE001 -- jamais bloquant pour la reception
        logger.warning("arr_webhook: dernier message non enregistre (%s)", type(exc).__name__)


def receive(source: str, payload: Any, *, now: Optional[float] = None) -> str:
    """Traite un message. Renvoie "test", "queued" ou "ignored". Ne leve
    que pour une source inconnue (erreur de programmation)."""
    if source not in SOURCES:
        raise ValueError(f"source inconnue : {source}")
    now = time.time() if now is None else now
    if not isinstance(payload, dict) or not _str(payload.get("eventType")):
        return "ignored"
    event = payload["eventType"]
    if event == _TEST_EVENT:
        _record(source, event, now)
        logger.info("arr_webhook: message de test recu de %s", source)
        return "test"
    if event not in SYNC_EVENTS:
        return "ignored"
    _record(source, event, now)
    mappings = _mappings(source)
    paths = [resolve_path(p, mappings) for p in file_paths(payload)]
    with _lock:
        global _first_at, _last_at
        if _first_at is None:
            _first_at = now
        _last_at = now
        _paths.update(dict.fromkeys(paths))
    logger.info("arr_webhook: %s %s (%d fichier(s)), synchro programmee", source, event, len(paths))
    _wake.set()
    return "queued"


def last_received() -> dict[str, Optional[dict]]:
    """Dernier message recu par source : {"at": float, "event": str} ou None."""
    out: dict[str, Optional[dict]] = {}
    for source in SOURCES:
        value = None
        try:
            raw = db.get_meta(_META_KEY.format(source))
            if raw:
                parsed = json.loads(raw)
                if isinstance(parsed, dict):
                    value = {"at": float(parsed["at"]), "event": str(parsed["event"])}
        except Exception:  # noqa: BLE001 -- base indisponible ou valeur abimee
            value = None
        out[source] = value
    return out


def _take_due(now: float) -> Optional[list[str]]:
    global _first_at, _last_at
    with _lock:
        if _first_at is None or _last_at is None:
            return None
        if now - _last_at < _QUIET_SECONDS and now - _first_at < _MAX_DELAY_SECONDS:
            return None
        paths = list(_paths)
        _first_at = _last_at = None
        _paths.clear()
        return paths


def step(now: Optional[float] = None) -> str:
    """Une iteration : "idle", "waiting", "synced" ou "failed"."""
    now = time.time() if now is None else now
    with _lock:
        pending = _first_at is not None
    if not pending:
        return "idle"
    paths = _take_due(now)
    if paths is None:
        return "waiting"
    # L'attente est videe AVANT la synchro : un message recu pendant
    # qu'elle tourne arme la suivante au lieu d'etre perdu.
    items = _sync(wait=True)
    if items is None:
        logger.warning("arr_webhook: synchro declenchee echouee, %d fichier(s) non priorise(s)", len(paths))
        return "failed"
    if paths:
        try:
            _prioritize(paths)
        except Exception as exc:  # noqa: BLE001
            logger.warning("arr_webhook: priorite d'analyse non appliquee (%s)", type(exc).__name__)
    return "synced"


def _loop() -> None:
    while not _stop.is_set():
        try:
            step()
        except Exception as exc:  # noqa: BLE001 -- le thread ne doit jamais mourir
            logger.warning("arr_webhook: iteration en echec (%s)", type(exc).__name__)
        _wake.wait(1.0)
        _wake.clear()


def start() -> None:
    global _thread
    if _thread is not None and _thread.is_alive():
        return
    _stop.clear()
    _thread = threading.Thread(target=_loop, daemon=True, name="arr-webhook")
    _thread.start()


def stop() -> None:
    _stop.set()
    _wake.set()
    if _thread is not None:
        _thread.join(timeout=5)


def reset_for_tests() -> None:
    """Etat memoire seulement (la base de test est remise a zero ailleurs)."""
    global _first_at, _last_at, _thread
    stop()
    _thread = None
    with _lock:
        _first_at = _last_at = None
        _paths.clear()
    _wake.clear()
    _stop.clear()
