"""Tableau de bord d'administration (GET /dashboard).

Agrege en une reponse : etat des services, statistiques des 7 derniers
jours, stockage, taches en cours et dernieres erreurs.

Regles :
- jamais de requete vers C411 : son etat vient du regulateur (tracker_pacer),
  le tracker est limite et partage avec GapScan et l'envoi ;
- jamais une cle, un mot de passe, une passkey ou une URL dans la reponse
  ou les journaux : les erreurs reseau deviennent une courte phrase ;
- les verifications reseau sont faites en parallele (5 s max chacune) et
  gardees 60 s en cache : un rafraichissement de page n'interroge pas les
  services a chaque fois.
"""
from __future__ import annotations

import json
import logging
import os
import shutil
import sqlite3
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta
from typing import Any, Callable, Optional

import httpx

from . import (
    arr_webhook,
    db,
    gapscan_config_store,
    gapscan_results_store,
    library_inventory_store,
    mediainfo_cache,
    slots,
    task_manager,
    tmdb_client,
    tracker_pacer,
    tracker_profile,
)

logger = logging.getLogger("nfogen.dashboard")


def _staged_to_seed() -> int:
    """Titres mis en scene "A seeder" (voir staged_seed_service) ; 0 si
    l'etat est illisible -- le tableau de bord ne plante jamais."""
    try:
        from . import staged_seed_service

        return sum(1 for i in staged_seed_service.staged_overview()["items"] if i["state"] == "to_seed")
    except Exception as exc:  # noqa: BLE001
        logger.warning("Comptage des titres a seeder impossible (%s)", type(exc).__name__)
        return 0

CHECK_TIMEOUT_SECONDS = 5.0
CACHE_SECONDS = 60.0
DAY_SECONDS = 86400
_MISSING_STATUSES = frozenset({"absent", "quality_gap", "language_gap"})
# Verdicts de slot qui laissent une place a prendre (voir slots.py).
_UPLOAD_VERDICTS = frozenset({"slot_free", "beats_occupant", "coexist"})
_TMDB_CONFIGURATION_URL = "https://api.themoviedb.org/3/configuration"

OK = "ok"
DEGRADED = "degraded"
ERROR = "error"
UNCONFIGURED = "unconfigured"

STARTED_AT = time.time()

# Fabrique du client HTTP des verifications (remplacee dans les tests).
_client_factory: Callable[..., httpx.Client] = httpx.Client

_cache_lock = threading.Lock()
_cache: Optional[tuple[float, list[dict[str, Any]]]] = None


def version() -> str:
    from . import __version__
    return __version__


# --------------------------------------------------------------------------- #
# Services
# --------------------------------------------------------------------------- #
def _fmt_int(n: int) -> str:
    return f"{n:,}".replace(",", "\u00a0")  # espace insecable


def describe_error(exc: BaseException) -> str:
    """Phrase courte, sans URL ni cle, pour une erreur de verification."""
    if isinstance(exc, httpx.TimeoutException):
        return "Délai dépassé"
    if isinstance(exc, httpx.HTTPStatusError):
        code = exc.response.status_code
        if code == 401:
            return "Clé refusée (HTTP 401)"
        if code == 403:
            return "Accès refusé (HTTP 403)"
        return f"Erreur HTTP {code}"
    if isinstance(exc, (httpx.ConnectError, httpx.NetworkError)):
        return "Injoignable"
    logger.warning("Verification de service en echec inattendu (%s)", type(exc).__name__)
    return "Erreur inattendue"


def _library_counts() -> Optional[dict[str, int]]:
    loaded = library_inventory_store.load()
    if loaded is None:
        return None
    items, _synced_at = loaded
    movies = sum(1 for i in items if i.media_type == "movie")
    # Une ligne par saison cote series : on compte les series distinctes.
    series = len({(i.tvdb_id, i.imdb_id, i.title) for i in items if i.media_type == "series"})
    return {"movie": movies, "series": series}


def _check_arr(url: str, api_key: str) -> None:
    with _client_factory(timeout=CHECK_TIMEOUT_SECONDS) as client:
        response = client.get(
            f"{url.rstrip('/')}/api/v3/system/status", headers={"X-Api-Key": api_key}
        )
        response.raise_for_status()


def _check_qbittorrent(url: str, username: str, password: str, verify_ssl: bool) -> str:
    base = url.rstrip("/")
    with _client_factory(timeout=CHECK_TIMEOUT_SECONDS, verify=verify_ssl) as client:
        login = client.post(f"{base}/api/v2/auth/login",
                            data={"username": username, "password": password})
        login.raise_for_status()
        if login.text.strip() != "Ok.":
            raise _Refused()
        response = client.get(f"{base}/api/v2/app/version")
        response.raise_for_status()
        return response.text.strip()


def _check_tmdb(api_key: str) -> None:
    with _client_factory(timeout=CHECK_TIMEOUT_SECONDS) as client:
        params, headers = tmdb_client.auth_for(api_key)
        response = client.get(_TMDB_CONFIGURATION_URL, params=params, headers=headers)
        response.raise_for_status()


class _Refused(Exception):
    """Identifiants refuses par qBittorrent (reponse 200 "Fails.")."""


def _service(sid: str, label: str, state: str, detail: str,
             checked_at: Optional[float]) -> dict[str, Any]:
    return {"id": sid, "label": label, "state": state, "detail": detail, "checked_at": checked_at}


def _run_check(sid: str, label: str, check: Callable[[], str]) -> dict[str, Any]:
    try:
        detail = check()
        return _service(sid, label, OK, detail, time.time())
    except _Refused:
        return _service(sid, label, ERROR, "Identifiants refusés", time.time())
    except Exception as exc:  # noqa: BLE001 -- jamais d'exception vers la page
        return _service(sid, label, ERROR, describe_error(exc), time.time())


def _network_services() -> list[dict[str, Any]]:
    counts = _library_counts()
    jobs: list[tuple[str, str, Optional[Callable[[], str]]]] = []

    radarr = gapscan_config_store.effective_radarr()
    if radarr:
        def check_radarr(cfg: tuple[str, str] = radarr) -> str:
            _check_arr(*cfg)
            return f"OK · {_fmt_int(counts['movie'])} films" if counts else "OK"
        jobs.append(("radarr", "Radarr", check_radarr))
    else:
        jobs.append(("radarr", "Radarr", None))

    sonarr = gapscan_config_store.effective_sonarr()
    if sonarr:
        def check_sonarr(cfg: tuple[str, str] = sonarr) -> str:
            _check_arr(*cfg)
            return f"OK · {_fmt_int(counts['series'])} séries" if counts else "OK"
        jobs.append(("sonarr", "Sonarr", check_sonarr))
    else:
        jobs.append(("sonarr", "Sonarr", None))

    qbit = gapscan_config_store.effective_qbittorrent()
    if qbit:
        def check_qbit(cfg: tuple[str, str, str, bool] = qbit) -> str:
            ver = _check_qbittorrent(*cfg)
            return f"OK · {ver}" if ver else "OK"
        jobs.append(("qbittorrent", "qBittorrent", check_qbit))
    else:
        jobs.append(("qbittorrent", "qBittorrent", None))

    tmdb = gapscan_config_store.effective_tmdb_api_key()
    if tmdb:
        def check_tmdb(key: str = tmdb) -> str:
            _check_tmdb(key)
            return "OK"
        jobs.append(("tmdb", "TMDB", check_tmdb))
    else:
        jobs.append(("tmdb", "TMDB", None))

    results: dict[str, dict[str, Any]] = {}
    runnable = [(sid, label, fn) for sid, label, fn in jobs if fn is not None]
    if runnable:
        with ThreadPoolExecutor(max_workers=len(runnable)) as pool:
            futures = {sid: pool.submit(_run_check, sid, label, fn) for sid, label, fn in runnable}
            for sid, fut in futures.items():
                results[sid] = fut.result()
    for sid, label, fn in jobs:
        if fn is None:
            results[sid] = _service(sid, label, UNCONFIGURED, "Non configuré", None)
    return [results[sid] for sid, _label, _fn in jobs]


def _cached_network_services() -> list[dict[str, Any]]:
    global _cache
    with _cache_lock:  # une seule verification a la fois ; les autres attendent
        now = time.monotonic()
        if _cache is not None and now - _cache[0] < CACHE_SECONDS:
            return [dict(s) for s in _cache[1]]
        services = _network_services()
        _cache = (time.monotonic(), services)
        return [dict(s) for s in services]


def _c411_service() -> dict[str, Any]:
    if gapscan_config_store.effective_tracker("c411") is None:
        return _service("c411", "C411", UNCONFIGURED, "Non configuré", None)
    try:
        base = tracker_profile.effective_min_request_interval("c411")
        st = tracker_pacer.for_profile("c411", base).status()
    except Exception as exc:  # noqa: BLE001
        logger.warning("Etat du regulateur C411 illisible (%s)", type(exc).__name__)
        return _service("c411", "C411", OK, "Configuré", None)
    interval = st.get("current_interval") or 0.0
    shown = f"{round(interval, 1):g}".replace(".", ",")
    cadence = f"1 requête / {shown} s" if interval else "sans limite"
    paused_until = st.get("paused_until")
    if paused_until and paused_until > time.time():
        hhmm = datetime.fromtimestamp(paused_until).strftime("%H:%M")
        return _service("c411", "C411", DEGRADED, f"En pause jusqu'à {hhmm} (limite atteinte)", time.time())
    if interval > (st.get("base_interval") or 0.0) + 1e-9:
        return _service("c411", "C411", DEGRADED, f"Ralenti : {cadence}", time.time())
    return _service("c411", "C411", OK, cadence, time.time())


def services() -> list[dict[str, Any]]:
    """Radarr, Sonarr, qBittorrent, C411, TMDB -- dans cet ordre."""
    net = _cached_network_services()
    by_id = {s["id"]: s for s in net}
    return [by_id["radarr"], by_id["sonarr"], by_id["qbittorrent"], _c411_service(), by_id["tmdb"]]


# --------------------------------------------------------------------------- #
# Statistiques
# --------------------------------------------------------------------------- #
def _history_times() -> dict[str, list[float]]:
    """Horodatages `at` de chaque kind de l'historique d'upload."""
    times: dict[str, list[float]] = {"sent": [], "committed": []}
    try:
        rows = db.connect().execute("SELECT data FROM upload_history").fetchall()
    except (sqlite3.Error, db.DatabaseUnavailable):
        return times
    for (raw,) in rows:
        try:
            entry = json.loads(raw)
        except (json.JSONDecodeError, TypeError, ValueError):
            continue
        if not isinstance(entry, dict):
            continue
        for kind in times:
            value = entry.get(kind)
            if isinstance(value, dict) and isinstance(value.get("at"), (int, float)):
                times[kind].append(float(value["at"]))
    return times


def _per_day(timestamps: list[float], today: date, days: int = 14) -> list[dict[str, Any]]:
    first = today - timedelta(days=days - 1)
    counts = {first + timedelta(days=i): 0 for i in range(days)}
    for ts in timestamps:
        d = datetime.fromtimestamp(ts).date()
        if d in counts:
            counts[d] += 1
    return [{"date": d.isoformat(), "count": c} for d, c in counts.items()]


def _commit_success(since: float) -> dict[str, int]:
    done = failed = 0
    try:
        rows = db.connect().execute(
            "SELECT state FROM tasks WHERE kind = 'commit' AND finished_at >= ? "
            "AND state IN ('done', 'error')", (since,)
        ).fetchall()
    except (sqlite3.Error, db.DatabaseUnavailable):
        return {"done": 0, "failed": 0}
    for (state,) in rows:
        if state == "done":
            done += 1
        else:
            failed += 1
    return {"done": done, "failed": failed}


def _gapscan_missing() -> tuple[Optional[int], Optional[float]]:
    loaded = gapscan_results_store.load()
    if loaded is None:
        return None, None
    results, saved_at = loaded
    rules = slots.rules_for("c411")
    video = [r for r in results if rules is not None and r.media_type in ("movie", "series")]
    other = [r for r in results if r not in video]
    missing = sum(1 for r in other if getattr(r.status, "value", r.status) in _MISSING_STATUSES)
    facts = mediainfo_cache.facts_for_paths(p for r in video for p in r.local_paths)
    for r in video:
        if getattr(r.status, "value", r.status) == "error":
            continue
        item_facts = next((facts[p] for p in r.local_paths if facts.get(p)), None)
        quality = slots.local_quality(r.local_quality, r.local_paths)
        verdict = slots.verdict_for(quality, item_facts, r.c411_matches, rules)
        missing += verdict.status in _UPLOAD_VERDICTS
    return missing, saved_at


def stats(now: Optional[float] = None) -> dict[str, Any]:
    now = time.time() if now is None else now
    week_ago = now - 7 * DAY_SECONDS
    two_weeks_ago = now - 14 * DAY_SECONDS
    times = _history_times()
    sent = times["sent"]
    missing, saved_at = _gapscan_missing()
    return {
        "sent_7d": sum(1 for t in sent if week_ago <= t <= now),
        "sent_prev_7d": sum(1 for t in sent if two_weeks_ago <= t < week_ago),
        "committed_7d": sum(1 for t in times["committed"] if week_ago <= t <= now),
        "commit_success_7d": _commit_success(week_ago),
        "gapscan_missing": missing,
        "gapscan_saved_at": saved_at,
        "seed_queue": _staged_to_seed(),
        "sent_per_day": _per_day(sent, datetime.fromtimestamp(now).date()),
    }


# --------------------------------------------------------------------------- #
# Stockage, taches, erreurs
# --------------------------------------------------------------------------- #
def storage() -> dict[str, Any]:
    staging = gapscan_config_store.effective_staging_dir()
    free = total = None
    exists = False
    if staging and os.path.isdir(staging):
        exists = True
        try:
            usage = shutil.disk_usage(staging)
            free, total = usage.free, usage.total
        except OSError as exc:
            logger.warning("Espace disque du staging illisible (%s)", type(exc).__name__)
    db_bytes: Optional[int] = None
    try:
        path = db.db_path()
        if path.exists():
            db_bytes = path.stat().st_size
            wal = path.with_name(path.name + "-wal")
            if wal.exists():
                db_bytes += wal.stat().st_size
    except Exception as exc:  # noqa: BLE001
        logger.warning("Taille de la base illisible (%s)", type(exc).__name__)
    return {
        "staging_dir_configured": bool(staging), "staging_dir_exists": exists,
        "staging_free": free, "staging_total": total, "db_bytes": db_bytes,
    }


def tasks_and_errors() -> tuple[dict[str, int], list[dict[str, Any]]]:
    data = task_manager.list_tasks(recent=200)
    errors = [
        {k: t[k] for k in ("id", "kind", "title", "state", "finished_at", "error")}
        for t in data["recent"] if t["state"] in (task_manager.ERROR, task_manager.MISMATCH)
    ]
    errors.sort(key=lambda t: t["finished_at"] or 0.0, reverse=True)
    return {"running": len(data["active"]), "queued": len(data["queued"])}, errors[:5]


def build() -> dict[str, Any]:
    tasks, errors = tasks_and_errors()
    return {
        "version": version(),
        "started_at": STARTED_AT,
        "generated_at": time.time(),
        "services": services(),
        "stats": stats(),
        "storage": storage(),
        "tasks": tasks,
        "recent_errors": errors,
        "webhooks": arr_webhook.last_received(),
    }


def reset_for_tests() -> None:
    global _cache, _client_factory
    with _cache_lock:
        _cache = None
    _client_factory = httpx.Client
