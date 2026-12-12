"""Analyse MediaInfo de la bibliotheque en tache de fond.

Un seul fichier a la fois, dans un thread demon. Deux files :
- prioritaire : fichiers demandes par l'action « Analyser » (analyse forcee),
  gardes en base jusqu'a leur analyse pour survivre a un redemarrage ;
- bibliotheque : fichiers jamais analyses ou perimes, remplie apres chaque
  synchro Bibliotheque reussie (`on_library_synced`), plus recents d'abord.

Avant chaque fichier, l'analyse attend si une tache sensible tourne (apercu,
envoi, verification d'integrite, correspondance seed), si une analyse de
premier plan est en cours, ou si la pause manuelle est active (memorisee en
base). Une analyse deja commencee n'est jamais interrompue.

File vide : verification lente des fichiers deja analyses (un `stat()` par
seconde au plus, seulement ceux verifies il y a plus de 24 h) pour reperer un
fichier remplace sous le meme nom.

Le travail visible dans « Taches » est un lot « Analyse MediaInfo », ouvert
quand la file se remplit et termine quand elle se vide.
"""
from __future__ import annotations

import contextlib
import logging
import threading
import time
from collections import deque
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Optional

from . import library_inventory_store, mediainfo_cache, task_manager
from .gapscan_library import LibraryItem

logger = logging.getLogger("nfogen.mediainfo_scan_runner")

PAUSE_KINDS = frozenset({"upload_preview", "commit", "integrity", "seed_match"})
_BUSY_WAIT_SECONDS = 2.0
_MANUAL_WAIT_SECONDS = 30.0
_IDLE_WAIT_SECONDS = 60.0
_REVALIDATE_INTERVAL_SECONDS = 1.0
_REVALIDATE_AFTER_SECONDS = 24 * 3600.0

# Injectable en tests ; None = extract.analyze_file (resolu a l'appel).
_analyze: Optional[Callable[..., Any]] = None


@dataclass(frozen=True)
class ExpectedFile:
    path: str
    item_key: str
    added_at: Optional[float]


_lock = threading.Lock()
_priority: deque[str] = deque()
_backlog: deque[str] = deque()
_current: Optional[str] = None
_done_in_batch = 0
_batch_total = 0
_batch: Optional[contextlib.ExitStack] = None
_batch_handle: Optional[task_manager.TaskHandle] = None
_wake = threading.Event()
_stop = threading.Event()
_thread: Optional[threading.Thread] = None


def files_from_library(items: list[LibraryItem]) -> list[ExpectedFile]:
    """Fichiers attendus d'apres l'inventaire Radarr/Sonarr : chemins
    calcules a la synchro (`file_paths`), a defaut ceux du dernier scan
    tracker s'ils sont resolus. Une autre source (Lidarr) produira aussi des
    `ExpectedFile`."""
    return [
        ExpectedFile(path, item.key, item.added_at)
        for item in items
        for path in item_paths(item)
    ]


def item_paths(item: LibraryItem) -> list[str]:
    if item.file_paths:
        return list(item.file_paths)
    return list(item.local_paths) if item.path_resolved else []


def on_library_synced(items: list[LibraryItem]) -> None:
    """Apres une synchro Bibliotheque reussie : oublie les fichiers qui ne
    sont plus attendus, puis met en file ceux sans analyse (ou perimes),
    plus recents d'abord. Un fichier en erreur n'est pas retente ici."""
    files = files_from_library(items)
    mediainfo_cache.prune({f.path for f in files})
    states = mediainfo_cache.states_for_paths(f.path for f in files)
    todo = [f for f in files if states.get(f.path) in (None, "stale")]
    todo.sort(key=lambda f: (f.added_at is None, -(f.added_at or 0.0)))
    with _lock:
        prioritized = set(_priority)
        fresh = [f.path for f in todo if f.path not in prioritized]
        _backlog.clear()
        _backlog.extend(dict.fromkeys(fresh))
        _refresh_total_locked()
    _wake.set()


def request(keys: list[str]) -> int:
    """Place en tete de file (analyse forcee) les fichiers des items de
    l'inventaire courant dont la cle est dans `keys`. Renvoie leur nombre."""
    loaded = library_inventory_store.load()
    if loaded is None:
        return 0
    wanted = set(keys)
    paths = [f.path for f in files_from_library([i for i in loaded[0] if i.key in wanted])]
    paths = list(dict.fromkeys(paths))
    with _lock:
        for path in paths:
            with contextlib.suppress(ValueError):
                _backlog.remove(path)
            with contextlib.suppress(ValueError):
                _priority.remove(path)
        _priority.extendleft(reversed(paths))
        _forced.update(paths)
        _refresh_total_locked()
    _save_requests()
    _wake.set()
    return len(paths)


_forced: set[str] = set()
_current_forced = False


def _save_requests() -> None:
    """Garde en base les demandes « Analyser » pas encore terminees (celle
    en cours comprise) : un redemarrage ne les perd pas."""
    with _lock:
        pending = [_current] if _current and _current_forced else []
        pending += [p for p in _priority if p in _forced and p not in pending]
    mediainfo_cache.set_requested_paths(pending)


def restore_requests() -> None:
    """Remet en tete de file les demandes « Analyser » gardees en base."""
    paths = mediainfo_cache.requested_paths()
    if not paths:
        return
    with _lock:
        for path in paths:
            with contextlib.suppress(ValueError):
                _backlog.remove(path)
        _priority.extendleft(reversed([p for p in paths if p not in _priority]))
        _forced.update(paths)
        _refresh_total_locked()
    _wake.set()


def prioritize(paths: list[str]) -> int:
    """Place en tete de file, sans forcer, ceux des `paths` qui attendent
    dans la file de fond (sans analyse ou perimes). Les autres (deja
    analyses, hors bibliotheque) sont ignores. Renvoie leur nombre."""
    with _lock:
        moved = [p for p in dict.fromkeys(paths) if p in _backlog]
        for path in moved:
            _backlog.remove(path)
        _priority.extendleft(reversed(moved))
        _refresh_total_locked()
    if moved:
        _wake.set()
    return len(moved)


def _refresh_total_locked() -> None:
    global _batch_total
    _batch_total = _done_in_batch + len(_priority) + len(_backlog) + (1 if _current else 0)


def pause_reason() -> Optional[str]:
    if mediainfo_cache.is_paused():
        return "manual"
    if mediainfo_cache.foreground_active():
        return "busy"
    try:
        active = task_manager.list_tasks(recent=0)["active"]
    except Exception:
        active = []
    if any(t.get("kind") in PAUSE_KINDS for t in active):
        return "busy"
    return None


def set_paused(value: bool) -> None:
    mediainfo_cache.set_paused(value)
    _wake.set()


def status() -> dict[str, Any]:
    reason = pause_reason()
    with _lock:
        queued = len(_priority) + len(_backlog)
        current = Path(_current).name if _current else None
        pending = queued > 0 or current is not None
        if reason == "manual" or (reason and pending):
            state = "paused"
        elif pending:
            state = "running"
        else:
            state = "idle"
        return {
            "state": state,
            "pause_reason": reason if state == "paused" else None,
            "current": current,
            "queued": queued,
            "done_in_batch": _done_in_batch,
            "batch_total": _batch_total,
        }


def _pop() -> Optional[tuple[str, bool]]:
    global _current, _current_forced
    with _lock:
        if _priority:
            path = _priority.popleft()
        elif _backlog:
            path = _backlog.popleft()
        else:
            return None
        force = path in _forced
        _forced.discard(path)
        _current = path
        _current_forced = force
        return path, force


def _open_batch() -> None:
    global _batch, _batch_handle
    if _batch is None:
        _batch = contextlib.ExitStack()
        _batch_handle = _batch.enter_context(task_manager.track("mediainfo_scan", "Analyse MediaInfo"))


def _close_batch() -> None:
    global _batch, _batch_handle, _done_in_batch, _batch_total
    if _batch is not None:
        if _batch_handle is not None:
            _batch_handle.done({"files": _done_in_batch})
        _batch.close()
    _batch = None
    _batch_handle = None
    with _lock:
        _done_in_batch = 0
        _batch_total = 0


def _progress(step: str) -> None:
    if _batch_handle is None:
        return
    with _lock:
        total = _batch_total
        done = _done_in_batch
    percent = (done / total * 100.0) if total else None
    _batch_handle.progress(step, percent)


def _analyze_one(path: str, force: bool) -> None:
    global _current, _done_in_batch
    name = Path(path).name
    try:
        fp = mediainfo_cache.fingerprint_of(Path(path))
        if fp is None:
            logger.info("Analyse MediaInfo ignoree (fichier inaccessible) : %s", name)
            return
        if not force:
            states = mediainfo_cache.states_for_paths([path])
            if states.get(path) not in (None, "stale"):
                return
            other = mediainfo_cache.lookup(path, fp)
            if other is not None:
                if other.path != path:
                    mediainfo_cache.adopt(other.path, path)
                return
        _progress(name)
        analyze = _analyze
        if analyze is None:
            from . import extract

            analyze = extract.analyze_file
        # Sans le texte du .nfo : il demanderait une deuxieme lecture complete
        # du fichier (souvent sur un partage reseau). Il est produit a la
        # preparation d'un upload (extract_video_text), puis garde.
        entry = analyze(Path(path), force=force, background=True, need_text=False)
        if entry is not None and entry.path != path:
            mediainfo_cache.adopt(entry.path, path)
    except Exception as exc:
        logger.warning("Analyse MediaInfo en echec (%s) : %s", type(exc).__name__, name)
    finally:
        with _lock:
            was_forced = _current_forced
            _current = None
            _done_in_batch += 1
        if was_forced:
            _save_requests()


def _revalidate_one() -> bool:
    cutoff = time.time() - _REVALIDATE_AFTER_SECONDS
    paths = mediainfo_cache.paths_needing_check(1, checked_before=cutoff)
    if not paths:
        return False
    path = paths[0]
    current = mediainfo_cache.fingerprint_of(Path(path))
    stored = mediainfo_cache.stored_fingerprint(path)
    stale = current is not None and stored is not None and current != stored
    mediainfo_cache.mark_checked(path, stale=stale)
    if stale:
        with _lock:
            if path not in _priority and path not in _backlog:
                _backlog.append(path)
                _refresh_total_locked()
    return True


_FACTS_BATCH = 200


def _backfill_facts() -> bool:
    """Complete les faits techniques des analyses anterieures a leur
    introduction, depuis le XML stocke (jamais de lecture du fichier)."""
    from . import extract

    paths = mediainfo_cache.paths_missing_facts(_FACTS_BATCH)
    for path in paths:
        xml = mediainfo_cache.stored_xml(path)
        if not xml:
            continue
        try:
            facts = extract.facts_from_xml(xml, path)
        except Exception as exc:  # analyse stockee illisible : on la marque, sans boucler
            logger.warning("Faits MediaInfo non recalcules (%s)", type(exc).__name__)
            facts = {}
        mediainfo_cache.set_facts(path, facts)
    return bool(paths)


def step() -> str:
    """Une decision du runner, sans attente : `paused`, `analyzed`,
    `revalidated` ou `idle`."""
    if pause_reason() is not None:
        with _lock:
            pending = bool(_priority or _backlog)
        if pending:
            _open_batch()
            _progress("En pause")
        return "paused"
    item = _pop()
    if item is None:
        _close_batch()
        if _backfill_facts():
            return "facts"
        return "revalidated" if _revalidate_one() else "idle"
    _open_batch()
    _analyze_one(*item)
    return "analyzed"


def _wait_after(outcome: str) -> Optional[float]:
    """Attente apres une decision de `step()` ; None = enchainer aussitot
    (analyse, ou rattrapage des faits depuis le XML stocke)."""
    if outcome in ("analyzed", "facts"):
        return None
    if outcome == "revalidated":
        return _REVALIDATE_INTERVAL_SECONDS
    if outcome == "paused":
        return _MANUAL_WAIT_SECONDS if mediainfo_cache.is_paused() else _BUSY_WAIT_SECONDS
    return _IDLE_WAIT_SECONDS


def _loop() -> None:
    while not _stop.is_set():
        try:
            outcome = step()
        except Exception as exc:  # jamais fatal pour le thread
            logger.warning("Analyse MediaInfo de fond : erreur inattendue (%s)", type(exc).__name__)
            outcome = "idle"
        wait = _wait_after(outcome)
        if wait is None:
            continue
        if outcome == "revalidated":
            _stop.wait(wait)
            continue
        _wake.wait(wait)
        _wake.clear()


def start() -> None:
    """Lance le thread (idempotent)."""
    global _thread
    if _thread is not None and _thread.is_alive():
        return
    _stop.clear()
    restore_requests()
    _thread = threading.Thread(target=_loop, daemon=True, name="mediainfo-scan")
    _thread.start()


def stop() -> None:
    _stop.set()
    _wake.set()
    if _thread is not None:
        _thread.join(timeout=5)


def reset_for_tests() -> None:
    global _current, _thread
    stop()
    _thread = None
    with _lock:
        _priority.clear()
        _backlog.clear()
        _forced.clear()
        _current = None
    _close_batch()
    _wake.clear()
    _stop.clear()
