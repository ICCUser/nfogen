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
    for stmt in (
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
    ).split(";"):
        if stmt.strip():
            conn.execute(stmt)


def _migration_2(conn: sqlite3.Connection) -> None:
    """Registre persistant des taches (nfogen/task_manager.py). Aucun
    parametre d'entree stocke : seulement ce qui est deja affiche."""
    for stmt in (
        """
        CREATE TABLE tasks (
            id TEXT PRIMARY KEY,
            kind TEXT NOT NULL,
            title TEXT NOT NULL,
            state TEXT NOT NULL,
            step TEXT,
            percent REAL,
            created_at REAL NOT NULL,
            started_at REAL,
            finished_at REAL,
            error TEXT,
            result TEXT
        );
        CREATE INDEX idx_tasks_state ON tasks(state);
        CREATE INDEX idx_tasks_created_at ON tasks(created_at);
        """
    ).split(";"):
        if stmt.strip():
            conn.execute(stmt)


def _migration_3(conn: sqlite3.Connection) -> None:
    """Cache des analyses MediaInfo (nfogen/mediainfo_cache.py) : une ligne
    par fichier, empreinte (nom, taille, date) + sortie brute + resume."""
    for stmt in (
        """
        CREATE TABLE mediainfo_cache (
            path TEXT PRIMARY KEY,
            file_name TEXT NOT NULL,
            size_bytes INTEGER NOT NULL,
            mtime_ns INTEGER NOT NULL,
            scan_mode TEXT,
            xml TEXT,
            text TEXT,
            video_width INTEGER,
            video_height INTEGER,
            video_format TEXT,
            video_bit_rate INTEGER,
            frame_rate REAL,
            hdr_format TEXT,
            audio_formats TEXT,
            audio_languages TEXT,
            subtitle_languages TEXT,
            duration_ms INTEGER,
            analyzed_at REAL,
            checked_at REAL,
            error TEXT,
            stale INTEGER NOT NULL DEFAULT 0
        );
        CREATE INDEX idx_mediainfo_cache_fingerprint
            ON mediainfo_cache(file_name, size_bytes, mtime_ns);
        CREATE INDEX idx_mediainfo_cache_checked_at ON mediainfo_cache(checked_at);
        """
    ).split(";"):
        if stmt.strip():
            conn.execute(stmt)


def _migration_4(conn: sqlite3.Connection) -> None:
    """Faits techniques par fichier (JSON) pour la conformite tracker
    (nfogen/conformity.py) ; NULL pour les analyses existantes, recalcule
    depuis le XML stocke par l'analyse de fond."""
    conn.execute("ALTER TABLE mediainfo_cache ADD COLUMN facts TEXT")


def _migration_5(conn: sqlite3.Connection) -> None:
    """Seed et etat C411 des titres mis en scene (nfogen/staged_seed_store.py)."""
    conn.execute(
        "CREATE TABLE staged_seed ("
        " infohash TEXT PRIMARY KEY, seeded_at REAL, auto INTEGER NOT NULL DEFAULT 0, reason TEXT,"
        " on_c411 INTEGER, c411_checked_at REAL)"
    )


MIGRATIONS: list[Callable[[sqlite3.Connection], None]] = [
    _migration_1, _migration_2, _migration_3, _migration_4, _migration_5,
]
SCHEMA_VERSION: int = len(MIGRATIONS)

# Etat global, protege par _lock (RLock : legacy_import peut rappeler connect()).
_lock = threading.RLock()
_local = threading.local()
_conns: list[tuple[threading.Thread, sqlite3.Connection]] = []
_generation = 0
_ready_generation = -1
_logged_generation = -1


def data_dir_path() -> Path:
    """Chemin du dossier de donnees, SANS le creer."""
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
    return path


def data_dir() -> Path:
    """Dossier de donnees (cree si absent)."""
    path = data_dir_path()
    path.mkdir(parents=True, exist_ok=True)
    return path


def db_path() -> Path:
    return data_dir() / "nfogen.db"


def _open() -> sqlite3.Connection:
    path = db_path()
    # Cree le fichier en 0600 avant le premier sqlite3.connect (le chmod
    # complete : umask). No-op tolere sous Windows. JAMAIS d'ouverture d'un
    # fichier deja existant : sous Linux, fermer un descripteur sur
    # nfogen.db supprime tous les verrous fcntl que SQLite tient sur ce
    # fichier dans le processus. Un autre processus qui ouvre puis ferme la
    # base se croirait alors seul et supprimerait le journal WAL, et le
    # service perdrait l'acces a sa base ("disk I/O error").
    if not path.exists():
        try:
            fd = os.open(str(path), os.O_CREAT | os.O_EXCL | os.O_RDWR, 0o600)
            os.close(fd)
        except FileExistsError:
            pass
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass
    # check_same_thread=False uniquement pour que _prune_dead_threads() puisse
    # fermer la connexion d'un thread termine depuis un autre thread ; chaque
    # thread vivant n'utilise que la sienne.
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
    """Chaque migration est atomique : BEGIN explicite, user_version dans la
    meme transaction, ROLLBACK sur toute erreur (executescript() committerait
    en cours de route, d'ou des execute() individuels)."""
    current = conn.execute("PRAGMA user_version").fetchone()[0]
    for n in range(current, len(MIGRATIONS)):
        conn.execute("BEGIN")
        try:
            MIGRATIONS[n](conn)
            conn.execute(f"PRAGMA user_version = {n + 1}")
            conn.execute("COMMIT")
        except BaseException:
            if conn.in_transaction:
                conn.rollback()
            raise


def _prune_dead_threads() -> None:
    """Ferme et oublie les connexions des threads termines (appele sous _lock)."""
    for entry in list(_conns):
        thread, conn = entry
        if not thread.is_alive():
            _conns.remove(entry)
            try:
                conn.close()
            except sqlite3.Error:
                pass


def connect() -> sqlite3.Connection:
    """Connexion du thread courant (ouverte paresseusement)."""
    global _ready_generation
    cached = getattr(_local, "conn", None)
    if cached is not None and getattr(_local, "generation", -1) == _generation:
        return cached
    try:
        with _lock:
            gen = _generation
            _prune_dead_threads()
            conn = _open()
            _conns.append((threading.current_thread(), conn))
            _local.conn = conn
            _local.generation = gen
            if _ready_generation != gen:
                try:
                    _migrate(conn)
                except BaseException:
                    _discard(conn)
                    raise
                try:
                    from . import legacy_import  # import local : evite le cycle

                    legacy_import.run(conn)
                except Exception as exc:
                    # Jamais bloquant : message seul, aucun contenu de ligne.
                    if conn.in_transaction:
                        conn.rollback()
                    _log.warning(
                        "Import legacy en echec (%s): %s", type(exc).__name__, exc
                    )
                _ready_generation = gen
            return conn
    except DatabaseUnavailable:
        raise
    except Exception as exc:
        raise DatabaseUnavailable(f"base SQLite indisponible: {exc}") from exc


def _discard(conn: sqlite3.Connection) -> None:
    _local.conn = None
    for entry in list(_conns):
        if entry[1] is conn:
            _conns.remove(entry)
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
    """Oublie l'etat migre/disponible. Ferme seulement les connexions du
    thread appelant et des threads termines : une connexion d'un thread
    encore vivant peut etre en pleine instruction (la fermer ailleurs est un
    use-after-close SQLite). Elle reste suivie dans _conns ; ce thread, voyant
    la generation changer, rouvrira une connexion neuve au prochain connect(),
    et _prune_dead_threads() fermera l'ancienne une fois le thread termine."""
    global _generation
    with _lock:
        _generation += 1
        me = threading.current_thread()
        for entry in list(_conns):
            thread, conn = entry
            if thread is me or not thread.is_alive():
                _conns.remove(entry)
                try:
                    conn.close()
                except sqlite3.Error:
                    pass
        _local.conn = None
