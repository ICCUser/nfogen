"""Base SQLite unique de nfogen (<NFOGEN_DATA_DIR>/nfogen.db).

Une connexion par thread (sqlite3 stdlib, pas d'ORM), PRAGMAs appliques a
l'ouverture, migrations + import legacy executes une seule fois par processus
sous verrou. Si la base est inutilisable, connect() leve DatabaseUnavailable
et is_available() renvoie False : les appelants degradent proprement.

Aucun secret n'est jamais journalise ici.
"""
from __future__ import annotations

import logging
import os
import sqlite3
import threading
from pathlib import Path
from typing import Callable, Optional

_log = logging.getLogger("nfogen.db")

_BUSY_TIMEOUT_MS = 5000


class DatabaseUnavailable(RuntimeError):
    """La base ne peut pas etre ouverte ou migree."""


def _migration_1(conn: sqlite3.Connection) -> None:
    conn.executescript(
        """
        CREATE TABLE meta (
            key TEXT PRIMARY KEY,
            value TEXT
        );
        CREATE TABLE app_config (
            key TEXT PRIMARY KEY,
            value TEXT
        );
        CREATE TABLE gapscan_results (
            id INTEGER PRIMARY KEY,
            key TEXT NOT NULL,
            media_type TEXT,
            status TEXT,
            title TEXT,
            year INTEGER,
            data TEXT NOT NULL
        );
        CREATE INDEX idx_gapscan_results_key ON gapscan_results(key);
        CREATE TABLE library_inventory (
            id INTEGER PRIMARY KEY,
            key TEXT NOT NULL,
            media_type TEXT,
            title TEXT,
            year INTEGER,
            data TEXT NOT NULL
        );
        CREATE INDEX idx_library_inventory_key ON library_inventory(key);
        CREATE TABLE upload_history (
            key TEXT PRIMARY KEY,
            processed_at REAL,
            data TEXT NOT NULL
        );
        """
    )


MIGRATIONS: list[Callable[[sqlite3.Connection], None]] = [_migration_1]
SCHEMA_VERSION: int = len(MIGRATIONS)

# Etat global, protege par _lock (RLock : legacy_import peut rappeler connect()).
_lock = threading.RLock()
_local = threading.local()
_conns: list[sqlite3.Connection] = []
_generation = 0
_ready_generation = -1
_logged_generation = -1


def data_dir() -> Path:
    """Dossier de donnees (cree si absent)."""
    env = os.environ.get("NFOGEN_DATA_DIR")
    if env:
        path = Path(env)
    elif os.name == "nt":
        base = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
        path = Path(base) / "nfogen"
    else:
        xdg = os.environ.get("XDG_DATA_HOME")
        base = xdg if xdg else str(Path.home() / ".local" / "share")
        path = Path(base) / "nfogen"
    path.mkdir(parents=True, exist_ok=True)
    return path


def db_path() -> Path:
    return data_dir() / "nfogen.db"


def _open() -> sqlite3.Connection:
    path = db_path()
    # Cree le fichier en 0600 avant le premier sqlite3.connect (le chmod
    # complete : umask). No-op tolere sous Windows.
    fd = os.open(str(path), os.O_CREAT | os.O_RDWR, 0o600)
    os.close(fd)
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass
    # check_same_thread=False uniquement pour que reset_for_tests() puisse
    # fermer les connexions des autres threads ; chaque thread garde la sienne.
    conn = sqlite3.connect(str(path), check_same_thread=False)
    try:
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute(f"PRAGMA busy_timeout={_BUSY_TIMEOUT_MS}")
        conn.execute("PRAGMA foreign_keys=ON")
        conn.execute("PRAGMA synchronous=NORMAL")
    except Exception:
        conn.close()
        raise
    return conn


def _migrate(conn: sqlite3.Connection) -> None:
    current = conn.execute("PRAGMA user_version").fetchone()[0]
    for n in range(current, len(MIGRATIONS)):
        with conn:
            MIGRATIONS[n](conn)
            conn.execute(f"PRAGMA user_version = {n + 1}")


def connect() -> sqlite3.Connection:
    """Connexion du thread courant (ouverte paresseusement)."""
    global _ready_generation
    cached = getattr(_local, "conn", None)
    if cached is not None and getattr(_local, "generation", -1) == _generation:
        return cached
    try:
        with _lock:
            gen = _generation
            conn = _open()
            _conns.append(conn)
            _local.conn = conn
            _local.generation = gen
            if _ready_generation != gen:
                try:
                    _migrate(conn)
                    from . import legacy_import  # import local : evite le cycle

                    legacy_import.run(conn)
                except Exception:
                    _discard(conn)
                    raise
                _ready_generation = gen
            return conn
    except DatabaseUnavailable:
        raise
    except (sqlite3.Error, OSError) as exc:
        raise DatabaseUnavailable(f"base SQLite indisponible: {exc}") from exc


def _discard(conn: sqlite3.Connection) -> None:
    _local.conn = None
    if conn in _conns:
        _conns.remove(conn)
    try:
        conn.close()
    except sqlite3.Error:
        pass


def is_available() -> bool:
    """Vrai si connect() reussit ; ne leve jamais ; echec journalise une fois
    par generation (reset_for_tests)."""
    global _logged_generation
    try:
        connect()
        return True
    except Exception as exc:
        with _lock:
            if _logged_generation != _generation:
                _logged_generation = _generation
                _log.warning("Base SQLite indisponible : %s", exc)
        return False


def get_meta(key: str) -> Optional[str]:
    row = connect().execute("SELECT value FROM meta WHERE key = ?", (key,)).fetchone()
    return row[0] if row else None


def set_meta(key: str, value: str, conn: Optional[sqlite3.Connection] = None) -> None:
    sql = (
        "INSERT INTO meta(key, value) VALUES(?, ?) "
        "ON CONFLICT(key) DO UPDATE SET value = excluded.value"
    )
    if conn is not None:
        conn.execute(sql, (key, value))  # transaction de l'appelant
        return
    c = connect()
    with c:
        c.execute(sql, (key, value))


def reset_for_tests() -> None:
    """Ferme toutes les connexions connues et oublie l'etat migre/disponible."""
    global _generation
    with _lock:
        _generation += 1
        for conn in _conns:
            try:
                conn.close()
            except sqlite3.Error:
                pass
        _conns.clear()
        _local.conn = None
