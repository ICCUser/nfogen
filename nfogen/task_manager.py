"""Registre persistant des taches de fond de nfogen (table `tasks`, voir
nfogen/db.py migration 2).

Chaque travail long (GapScan, synchro Bibliotheque, preparation d'upload,
Confirmer, verification d'integrite, seed_match) y est enregistre : etat
generique (`state`), sous-etape metier (`step`), progression, dates, message
d'erreur deja presente a l'utilisateur et resume JSON du resultat. Aucun
parametre d'entree n'est stocke ni journalise : seulement ce que l'appelant
fournit explicitement (titre, etape, resultat, message).

Files d'attente : `submit(..., queue="commit")` garantit au plus une tache
`running` par file ; les suivantes restent `queued` et demarrent dans
l'ordre d'arrivee quand le thread de la tache en cours se termine.

Jamais bloquant : toute erreur du registre ou de la base est journalisee une
fois puis avalee (une tache ne doit jamais echouer a cause du registre). Si
la base est inutilisable, tout reste en memoire pour la duree du processus.
"""
from __future__ import annotations

import contextlib
import json
import logging
import re
import sqlite3
import threading
import time
import uuid
from collections import deque
from typing import Any, Callable, Iterator, Optional

from . import db
from .cancellation import OperationCancelled

logger = logging.getLogger("nfogen.task_manager")

QUEUED = "queued"
RUNNING = "running"
DONE = "done"
ERROR = "error"
CANCELLED = "cancelled"
INTERRUPTED = "interrupted"
MISMATCH = "mismatch"
TERMINAL = frozenset({DONE, ERROR, CANCELLED, INTERRUPTED, MISMATCH})

RECOVER_MESSAGE = "Interrompue par un redémarrage de nfogen."

_PROGRESS_INTERVAL = 1.0  # secondes entre deux ecritures de progression
_PURGE_INTERVAL = 60.0  # purge automatique au plus une fois par minute
_RETENTION_SECONDS = 30 * 86400
_MAX_TERMINAL = 500
_MAX_LIBRARY_SYNC = 20
_DEFAULT_RECENT = 50
_MAX_RECENT = 200

_FIELDS = (
    "id", "kind", "title", "state", "step", "percent", "created_at",
    "started_at", "finished_at", "error", "result",
)
_TERMINAL_SQL = "('done', 'error', 'cancelled', 'interrupted', 'mismatch')"


class _Task:
    """Etat memoire d'une tache creee par ce processus."""

    __slots__ = (
        "id", "kind", "title", "state", "step", "percent", "created_at",
        "started_at", "finished_at", "error", "result", "queue", "target",
        "cancel_event", "generation", "last_write", "write_lock", "persisted",
        "transfer",
    )

    def __init__(self, task_id: str, kind: str, title: str, queue: Optional[str],
                 target: Optional[Callable[["TaskHandle"], None]], generation: int) -> None:
        self.id = task_id
        self.kind = kind
        self.title = title
        self.state = QUEUED
        self.step: Optional[str] = None
        self.percent: Optional[float] = None
        # Debit de copie en cours (transfer_rate.py) : memoire seulement,
        # jamais ecrit en base, vide des que la tache change d'etape ou finit.
        self.transfer: Optional[dict[str, Any]] = None
        self.created_at = time.time()
        self.started_at: Optional[float] = None
        self.finished_at: Optional[float] = None
        self.error: Optional[str] = None
        self.result: Any = None
        self.queue = queue
        self.target = target
        self.cancel_event = threading.Event()
        self.generation = generation
        self.last_write = 0.0
        # Serialise les ecritures d'une meme tache : l'instantane est pris
        # sous ce verrou, donc la derniere ecriture porte toujours l'etat le
        # plus recent (jamais une progression ecrasant un etat terminal).
        self.write_lock = threading.Lock()
        self.persisted = False

    def snapshot(self) -> dict[str, Any]:
        return {
            "id": self.id, "kind": self.kind, "title": self.title,
            "state": self.state, "step": self.step, "percent": self.percent,
            "created_at": self.created_at, "started_at": self.started_at,
            "finished_at": self.finished_at, "error": self.error,
            "result": _copy_result(self.result),
            "transfer": None if self.transfer is None else dict(self.transfer),
        }


# Etat global, protege par _lock.
_lock = threading.RLock()
_tasks: dict[str, _Task] = {}
_queues: dict[str, deque] = {}
_busy: dict[str, str] = {}  # file -> id de la tache running qui tient le creneau
_generation = 0
_warned: set[str] = set()  # categories d'avertissement deja journalisees
_last_purge = 0.0

# Categories d'avertissement unique, chacune avec son message exact.
_WARN_STORAGE = "storage"
_WARN_RESULT = "result"
_WARN_INTERNAL = "internal"
_WARN_SUFFIX = {
    _WARN_STORAGE: "registre des taches en memoire seule.",
    _WARN_RESULT: "resultat non enregistre en base.",
    _WARN_INTERNAL: "erreur ignoree, la tache continue.",
}

# Masquage des secrets dans les messages d'erreur stockes ou renvoyes.
_SECRET_NAMES = r"access_token|x-api-key|api-key|api_key|apikey|passkey|password|token|key"
# `nom=valeur` (URL, texte) ; `nom: valeur` seulement pour les en-tetes en
# `-key` (X-Api-Key). La valeur s'arrete aux separateurs et ponctuations
# fermantes : `(key=ZZ)` -> `(key=***)`.
_SECRET_PARAM_RE = re.compile(
    rf"(?<![\w-])({_SECRET_NAMES})(\s*=\s*|(?<=-key)\s*:\s*)"
    r"[^&;#,\s\"'<>()\[\]{}]+",
    re.IGNORECASE,
)
# JSON / repr Python : `"apikey": "valeur"`.
_SECRET_JSON_RE = re.compile(
    rf"([\"'])({_SECRET_NAMES})\1(\s*:\s*)([\"'])[^\"'\\]*\4",
    re.IGNORECASE,
)
_SECRET_PATH_RE = re.compile(r"(/(?:announce|rss)/)[^/?#\s\"'<>]+", re.IGNORECASE)
_USERINFO_RE = re.compile(r"(https?://)[^/?#@\s\"'<>]+@", re.IGNORECASE)


def _redact(text: str) -> str:
    """Masque cles d'API, passkeys, jetons et identifiants d'URL."""
    text = _SECRET_JSON_RE.sub(r"\1\2\1\3\4***\4", text)
    text = _SECRET_PARAM_RE.sub(r"\1\2***", text)
    text = _SECRET_PATH_RE.sub(r"\1***", text)
    return _USERINFO_RE.sub(r"\1***@", text)


def _redact_optional(text: Optional[str]) -> Optional[str]:
    if text is None:
        return None
    try:
        return _redact(str(text))
    except Exception:
        return "Erreur (message masque)."


def _copy_result(result: Any) -> Any:
    if isinstance(result, dict):
        return dict(result)
    return result


def _warn_once(category: str, message: str, exc: BaseException) -> None:
    """Un seul warning par categorie (les suivants en debug) : un probleme
    d'une categorie ne masque jamais celui d'une autre."""
    with _lock:
        first = category not in _warned
        _warned.add(category)
    if not first:
        logger.debug("%s (%s)", message, type(exc).__name__)
        return
    logger.warning("%s (%s) : %s", message, type(exc).__name__, _WARN_SUFFIX[category])


def _conn() -> Optional[sqlite3.Connection]:
    """Connexion du thread courant, ou None (base inutilisable, un seul
    avertissement journalise)."""
    try:
        return db.connect()
    except Exception as exc:
        _warn_once(_WARN_STORAGE, "Base SQLite indisponible pour le registre des taches", exc)
        return None


@contextlib.contextmanager
def _transaction(conn: sqlite3.Connection) -> Iterator[sqlite3.Connection]:
    if conn.in_transaction:
        conn.rollback()
    conn.execute("BEGIN IMMEDIATE")
    try:
        yield conn
        conn.execute("COMMIT")
    except BaseException:
        if conn.in_transaction:
            conn.rollback()
        raise


def _encode_result(result: Any) -> Optional[str]:
    if result is None:
        return None
    try:
        return json.dumps(result, ensure_ascii=False)
    except (TypeError, ValueError) as exc:
        _warn_once(_WARN_RESULT, "Resultat de tache non serialisable", exc)
        return None


def _decode_result(text: Optional[str]) -> Any:
    if text is None:
        return None
    try:
        return json.loads(text)
    except (TypeError, ValueError):
        return None


def _row_to_dict(row: sqlite3.Row) -> dict[str, Any]:
    data = {name: row[name] for name in _FIELDS}
    data["result"] = _decode_result(data["result"])
    data["error"] = _redact_optional(data["error"])
    data["transfer"] = None  # jamais persiste
    return data


def _write_row(conn: sqlite3.Connection, snap: dict[str, Any]) -> None:
    values = (
        snap["kind"], snap["title"], snap["state"], snap["step"], snap["percent"],
        snap["created_at"], snap["started_at"], snap["finished_at"], snap["error"],
        _encode_result(snap["result"]),
    )
    with _transaction(conn):
        cur = conn.execute(
            "UPDATE tasks SET kind = ?, title = ?, state = ?, step = ?, percent = ?, "
            "created_at = ?, started_at = ?, finished_at = ?, error = ?, result = ? "
            "WHERE id = ?",
            values + (snap["id"],),
        )
        if cur.rowcount == 0:
            conn.execute(
                "INSERT INTO tasks(kind, title, state, step, percent, created_at, "
                "started_at, finished_at, error, result, id) "
                "VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                values + (snap["id"],),
            )


def _persist(task: _Task) -> None:
    """Ecrit l'etat le plus recent de la tache. Ne leve jamais."""
    with task.write_lock:
        with _lock:
            if task.generation != _generation:
                return  # tache d'avant reset_for_tests : ne plus rien ecrire
            snap = task.snapshot()
            task.last_write = time.monotonic()
        ok = False
        conn = _conn()
        if conn is not None:
            try:
                _write_row(conn, snap)
                ok = True
            except Exception as exc:
                _warn_once(_WARN_STORAGE, "Ecriture du registre des taches en echec", exc)
        with _lock:
            task.persisted = ok


class TaskHandle:
    """Poignee remise au travail : progression, fin, signal d'annulation."""

    def __init__(self, task: _Task) -> None:
        self._task = task
        self.id: str = task.id
        self.cancel_event: threading.Event = task.cancel_event

    def progress(self, step: Optional[str], percent: Optional[float],
                 transfer: Optional[dict[str, Any]] = None) -> None:
        try:
            task = self._task
            with _lock:
                if task.state in TERMINAL:
                    return
                task.step = step
                task.percent = None if percent is None else float(percent)
                task.transfer = None if transfer is None else dict(transfer)
                due = time.monotonic() - task.last_write >= _PROGRESS_INTERVAL
                if due:
                    task.last_write = time.monotonic()
            if due:
                _persist(task)
        except Exception as exc:
            _warn_once(_WARN_INTERNAL, "Progression de tache non enregistree", exc)

    def done(self, result: Optional[dict] = None) -> None:
        _finish(self._task, DONE, result=result)

    def fail(self, message: str) -> None:
        _finish(self._task, ERROR, error=message)

    def cancelled(self) -> None:
        _finish(self._task, CANCELLED)

    def finish(self, state: str, result: Optional[dict] = None,
               error: Optional[str] = None) -> None:
        if state not in TERMINAL:
            logger.debug("Etat final inconnu ignore pour la tache %s : %s", self.id, state)
            return
        _finish(self._task, state, result=result, error=error)


def _finish(task: _Task, state: str, *, result: Any = None, error: Optional[str] = None,
            implicit: bool = False) -> bool:
    """Transition terminale, une seule fois par tache. Ne leve jamais."""
    try:
        with _lock:
            if task.state in TERMINAL:
                if not implicit:
                    logger.debug("Tache %s deja terminee (%s), fin %s ignoree",
                                 task.id, task.state, state)
                return False
            task.state = state
            task.result = _copy_result(result)
            task.error = _redact_optional(error)
            task.finished_at = time.time()
            task.target = None
            task.transfer = None
        _persist(task)
        with _lock:
            if task.persisted and _tasks.get(task.id) is task:
                del _tasks[task.id]  # relu depuis SQLite desormais
        _maybe_purge()
        return True
    except Exception as exc:
        _warn_once(_WARN_INTERNAL, "Fin de tache non enregistree", exc)
        return False


def _run(task: _Task, target: Callable[[TaskHandle], None]) -> None:
    handle = TaskHandle(task)
    try:
        try:
            target(handle)
        except OperationCancelled:
            _finish(task, CANCELLED, implicit=True)
        except BaseException as exc:
            logger.warning("Tache %s (%s) en echec : %s", task.id, task.kind,
                           type(exc).__name__)
            _finish(task, ERROR, error=str(exc) or type(exc).__name__, implicit=True)
        else:
            _finish(task, DONE, implicit=True)
    finally:
        _release(task)


def _start(task: _Task) -> None:
    """Lance le thread d'une tache deja marquee running (hors _lock)."""
    target = task.target
    try:
        if target is None:
            raise RuntimeError("tache sans cible")
        thread = threading.Thread(
            target=_run, args=(task, target), name=f"nfogen-task-{task.kind}", daemon=True
        )
        thread.start()
    except Exception as exc:
        _finish(task, ERROR, error="Impossible de demarrer la tache.", implicit=True)
        logger.warning("Tache %s non demarree : %s", task.id, type(exc).__name__)
        _release(task)


def _release(task: _Task) -> None:
    """Libere le creneau de file de `task` et demarre la suivante (FIFO).
    Seul le thread qui tient le creneau l'appelle : demarrage unique."""
    if task.queue is None:
        return
    nxt: Optional[_Task] = None
    with _lock:
        if _busy.get(task.queue) != task.id or task.generation != _generation:
            return
        del _busy[task.queue]
        pending = _queues.get(task.queue)
        while pending:
            candidate = _tasks.get(pending.popleft())
            if candidate is not None and candidate.state == QUEUED:
                nxt = candidate
                break
        if nxt is not None:
            _busy[task.queue] = nxt.id
            nxt.state = RUNNING
            nxt.started_at = time.time()
        elif pending is not None and not pending:
            del _queues[task.queue]
    if nxt is not None:
        _persist(nxt)
        _start(nxt)


def _new_task(kind: str, title: str, queue: Optional[str],
              target: Optional[Callable[[TaskHandle], None]],
              task_id: Optional[str]) -> _Task:
    task_id = task_id or uuid.uuid4().hex
    if task_id in _tasks:
        raise ValueError(f"tache deja active : {task_id}")
    task = _Task(task_id, kind, title, queue, target, _generation)
    _tasks[task_id] = task
    return task


def submit(kind: str, title: str, target: Callable[[TaskHandle], None], *,
           queue: Optional[str] = None, task_id: Optional[str] = None) -> str:
    """Cree la tache et execute `target(handle)` dans un thread demon ;
    `queued` si le creneau de sa file est occupe. Renvoie son id."""
    with _lock:
        task = _new_task(kind, title, queue, target, task_id)
        if queue is not None and queue in _busy:
            _queues.setdefault(queue, deque()).append(task.id)
            start = False
        else:
            if queue is not None:
                _busy[queue] = task.id
            task.state = RUNNING
            task.started_at = time.time()
            start = True
    _persist(task)
    if start:
        _start(task)
    return task.id


@contextlib.contextmanager
def track(kind: str, title: str, *, task_id: Optional[str] = None) -> Iterator[TaskHandle]:
    """Enregistre un travail synchrone du thread courant ; memes regles de
    fin que submit(), l'exception est relancee apres enregistrement."""
    with _lock:
        task = _new_task(kind, title, None, None, task_id)
        task.state = RUNNING
        task.started_at = task.created_at
    _persist(task)
    handle = TaskHandle(task)
    try:
        yield handle
    except OperationCancelled:
        _finish(task, CANCELLED, implicit=True)
        raise
    except BaseException as exc:
        _finish(task, ERROR, error=str(exc) or type(exc).__name__, implicit=True)
        raise
    else:
        _finish(task, DONE, implicit=True)


def get(task_id: str) -> Optional[dict[str, Any]]:
    with _lock:
        task = _tasks.get(task_id)
        if task is not None:
            return task.snapshot()
    conn = _conn()
    if conn is None:
        return None
    try:
        row = conn.execute(
            f"SELECT {', '.join(_FIELDS)} FROM tasks WHERE id = ?", (task_id,)
        ).fetchone()
    except sqlite3.Error as exc:
        _warn_once(_WARN_STORAGE, "Lecture du registre des taches en echec", exc)
        return None
    return _row_to_dict(row) if row is not None else None


def _sort_key_finished(task: dict[str, Any]) -> float:
    return task["finished_at"] or task["created_at"] or 0.0


def list_tasks(recent: int = _DEFAULT_RECENT) -> dict[str, list[dict[str, Any]]]:
    """`{"active": [...], "queued": [...], "recent": [...]}` ; `recent` =
    taches terminees les plus recentes d'abord (borne a 200)."""
    try:
        recent = max(0, min(int(recent), _MAX_RECENT))
    except (TypeError, ValueError):
        recent = _DEFAULT_RECENT
    merged: dict[str, dict[str, Any]] = {}
    conn = _conn()
    if conn is not None:
        cols = ", ".join(_FIELDS)
        try:
            rows = conn.execute(
                f"SELECT {cols} FROM tasks WHERE state NOT IN {_TERMINAL_SQL}"
            ).fetchall()
            rows += conn.execute(
                f"SELECT {cols} FROM tasks WHERE state IN {_TERMINAL_SQL} "
                "ORDER BY COALESCE(finished_at, created_at) DESC LIMIT ?",
                (recent,),
            ).fetchall()
            for row in rows:
                merged[row["id"]] = _row_to_dict(row)
        except sqlite3.Error as exc:
            _warn_once(_WARN_STORAGE, "Lecture du registre des taches en echec", exc)
    with _lock:
        for task in _tasks.values():
            merged[task.id] = task.snapshot()  # la memoire fait foi
    active = sorted((t for t in merged.values() if t["state"] == RUNNING),
                    key=lambda t: t["started_at"] or t["created_at"])
    queued = sorted((t for t in merged.values() if t["state"] == QUEUED),
                    key=lambda t: t["created_at"])
    done = sorted((t for t in merged.values() if t["state"] in TERMINAL),
                  key=_sort_key_finished, reverse=True)
    return {"active": active, "queued": queued, "recent": done[:recent]}


def cancel(task_id: str) -> bool:
    """`queued` => `cancelled` sans jamais demarrer ; `running` => leve
    l'Event d'annulation ; terminale ou inconnue => False."""
    with _lock:
        task = _tasks.get(task_id)
        if task is None or task.state in TERMINAL:
            return False
        if task.state == RUNNING:
            task.cancel_event.set()
            return True
        pending = _queues.get(task.queue) if task.queue is not None else None
        if pending is not None:
            try:
                pending.remove(task_id)
            except ValueError:
                pass
        task.cancel_event.set()
    return _finish(task, CANCELLED)


def recover() -> int:
    """Au demarrage : toute tache `queued`/`running` heritee d'un ancien
    processus passe a `interrupted`. Renvoie leur nombre, puis purge."""
    count = 0
    conn = _conn()
    if conn is not None:
        with _lock:
            mine = list(_tasks)
        try:
            with _transaction(conn):
                sql = ("UPDATE tasks SET state = ?, error = ?, finished_at = ? "
                       "WHERE state IN (?, ?)")
                params: list[Any] = [INTERRUPTED, RECOVER_MESSAGE, time.time(),
                                     QUEUED, RUNNING]
                if mine:
                    sql += f" AND id NOT IN ({', '.join('?' for _ in mine)})"
                    params += mine
                count = conn.execute(sql, params).rowcount
        except sqlite3.Error as exc:
            _warn_once(_WARN_STORAGE, "Reprise du registre des taches en echec", exc)
            count = 0
    purge()
    return count


def _maybe_purge() -> None:
    with _lock:
        now = time.monotonic()
        if _last_purge and now - _last_purge < _PURGE_INTERVAL:
            return
    purge()


def purge() -> None:
    """library_sync : 20 dernieres terminees ; puis terminees de plus de 30
    jours ; puis, au-dela des 500 plus recentes, les terminees autres que
    `error`/`interrupted` (celles-ci restent 30 jours). Ne leve jamais."""
    global _last_purge
    with _lock:
        _last_purge = time.monotonic()
    cutoff = time.time() - _RETENTION_SECONDS
    _purge_memory(cutoff)
    conn = _conn()
    if conn is None:
        return
    ts = "COALESCE(finished_at, created_at)"
    try:
        with _transaction(conn):
            conn.execute(
                f"DELETE FROM tasks WHERE kind = 'library_sync' AND state IN {_TERMINAL_SQL} "
                f"AND id NOT IN (SELECT id FROM tasks WHERE kind = 'library_sync' "
                f"AND state IN {_TERMINAL_SQL} ORDER BY {ts} DESC LIMIT ?)",
                (_MAX_LIBRARY_SYNC,),
            )
            conn.execute(
                f"DELETE FROM tasks WHERE state IN {_TERMINAL_SQL} AND {ts} < ?",
                (cutoff,),
            )
            conn.execute(
                f"DELETE FROM tasks WHERE state IN {_TERMINAL_SQL} "
                "AND state NOT IN ('error', 'interrupted') "
                f"AND id NOT IN (SELECT id FROM tasks WHERE state IN {_TERMINAL_SQL} "
                f"AND state NOT IN ('error', 'interrupted') ORDER BY {ts} DESC LIMIT ?)",
                (_MAX_TERMINAL,),
            )
    except sqlite3.Error as exc:
        _warn_once(_WARN_STORAGE, "Purge du registre des taches en echec", exc)


def _purge_memory(cutoff: float) -> None:
    """Memes regles pour les taches terminees gardees en memoire (base
    inutilisable)."""
    with _lock:
        finished = sorted(
            (t for t in _tasks.values() if t.state in TERMINAL),
            key=lambda t: t.finished_at or t.created_at, reverse=True,
        )
        drop: set[str] = set()
        syncs = [t for t in finished if t.kind == "library_sync"]
        drop.update(t.id for t in syncs[_MAX_LIBRARY_SYNC:])
        drop.update(t.id for t in finished if (t.finished_at or t.created_at) < cutoff)
        capped = [t for t in finished if t.id not in drop
                  and t.state not in (ERROR, INTERRUPTED)]
        drop.update(t.id for t in capped[_MAX_TERMINAL:])
        for task_id in drop:
            del _tasks[task_id]


def reset_for_tests() -> None:
    """Oublie l'etat memoire (files, poignees, limitation) SANS toucher a la
    base. Les threads encore vivants ne sont ni joints ni tues ; leurs
    ecritures ulterieures sont ignorees (generation perimee)."""
    global _generation, _last_purge
    with _lock:
        _generation += 1
        _tasks.clear()
        _queues.clear()
        _busy.clear()
        _warned.clear()
        _last_purge = 0.0
