"""Cache persistant des analyses MediaInfo (table `mediainfo_cache`, base
SQLite unique de nfogen, voir nfogen/db.py).

Une ligne par fichier : empreinte sans lecture du contenu (nom, taille, date
de modification en ns), sortie MediaInfo brute (XML pour reconstruire l'objet
pymediainfo, texte pour le .nfo) et quelques champs resumes pour filtrer.

Une analyse n'est servie que si l'empreinte du fichier lu est identique ; a
defaut de ligne pour ce chemin, une ligne d'un AUTRE chemin de meme empreinte
convient (fichier mis en scene : lien physique ou copie avec copystat).

Base indisponible : toutes les fonctions deviennent des no-op (lecture vide),
nfogen fonctionne alors exactement comme sans cache.
"""
from __future__ import annotations

import contextlib
import json
import logging
import os
import sqlite3
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterable, Iterator, Optional

from . import db

logger = logging.getLogger("nfogen.mediainfo_cache")

_PAUSED_KEY = "mediainfo_scan_paused"
_REQUESTED_KEY = "mediainfo_scan_requested"
_BATCH = 500
_warned = False
_warn_lock = threading.Lock()

_foreground_lock = threading.Lock()
_foreground_count = 0


@dataclass(frozen=True)
class Fingerprint:
    file_name: str
    size_bytes: int
    mtime_ns: int


@dataclass(frozen=True)
class Entry:
    path: str
    fingerprint: Fingerprint
    scan_mode: str
    xml: str
    text: Optional[str]  # None : texte pas encore produit (voir set_text)
    analyzed_at: float
    error: Optional[str]
    stale: bool


def fingerprint_of(path: Path) -> Optional[Fingerprint]:
    """Un seul `os.stat()` ; `None` si le fichier est inaccessible."""
    try:
        st = os.stat(path)
    except OSError:
        return None
    return Fingerprint(Path(path).name, st.st_size, st.st_mtime_ns)


def _warn(exc: BaseException) -> None:
    global _warned
    with _warn_lock:
        if _warned:
            return
        _warned = True
    logger.warning("Cache MediaInfo indisponible (%s) : analyses non conservees", type(exc).__name__)


def _conn() -> Optional[sqlite3.Connection]:
    if not db.is_available():
        return None
    try:
        return db.connect()
    except Exception as exc:
        _warn(exc)
        return None


@contextlib.contextmanager
def _write() -> Iterator[Optional[sqlite3.Connection]]:
    conn = _conn()
    if conn is None:
        yield None
        return
    try:
        with conn:
            yield conn
    except sqlite3.Error as exc:
        _warn(exc)


def _same(row: sqlite3.Row, fp: Fingerprint) -> bool:
    return (row["file_name"], row["size_bytes"], row["mtime_ns"]) == (
        fp.file_name, fp.size_bytes, fp.mtime_ns,
    )


def _entry(row: sqlite3.Row) -> Entry:
    return Entry(
        path=row["path"],
        fingerprint=Fingerprint(row["file_name"], row["size_bytes"], row["mtime_ns"]),
        scan_mode=row["scan_mode"] or "quick",
        xml=row["xml"] or "",
        text=row["text"],
        analyzed_at=row["analyzed_at"] or 0.0,
        error=row["error"],
        stale=bool(row["stale"]),
    )


_COLS = "path, file_name, size_bytes, mtime_ns, scan_mode, xml, text, analyzed_at, error, stale"


def lookup(path: str, fp: Fingerprint) -> Optional[Entry]:
    """Analyse valide pour ce fichier, ou `None`. Une ligne du chemin dont
    l'empreinte differe est marquee perimee (`stale`) au passage."""
    conn = _conn()
    if conn is None:
        return None
    try:
        row = conn.execute(f"SELECT {_COLS} FROM mediainfo_cache WHERE path = ?", (path,)).fetchone()
        if row is not None:
            if _same(row, fp):
                if row["error"] is None and row["xml"]:
                    return _entry(row)
            elif not row["stale"]:
                with conn:
                    conn.execute("UPDATE mediainfo_cache SET stale = 1 WHERE path = ?", (path,))
        other = conn.execute(
            f"SELECT {_COLS} FROM mediainfo_cache WHERE file_name = ? AND size_bytes = ? "
            "AND mtime_ns = ? AND error IS NULL AND xml IS NOT NULL AND path != ? LIMIT 1",
            (fp.file_name, fp.size_bytes, fp.mtime_ns, path),
        ).fetchone()
        return _entry(other) if other is not None else None
    except sqlite3.Error as exc:
        _warn(exc)
        return None


def _json(value: Any) -> Optional[str]:
    return None if value is None else json.dumps(value, ensure_ascii=False)


def store(
    path: str, fp: Fingerprint, *, scan_mode: str, xml: str, text: Optional[str], summary: dict,
    facts: Optional[dict] = None,
) -> None:
    now = time.time()
    with _write() as conn:
        if conn is None:
            return
        conn.execute(
            """
            INSERT INTO mediainfo_cache(path, file_name, size_bytes, mtime_ns, scan_mode, xml, text,
                video_width, video_height, video_format, video_bit_rate, frame_rate, hdr_format,
                audio_formats, audio_languages, subtitle_languages, duration_ms,
                analyzed_at, checked_at, facts, error, stale)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, NULL, 0)
            ON CONFLICT(path) DO UPDATE SET
                file_name = excluded.file_name, size_bytes = excluded.size_bytes,
                mtime_ns = excluded.mtime_ns, scan_mode = excluded.scan_mode,
                xml = excluded.xml, text = excluded.text,
                video_width = excluded.video_width, video_height = excluded.video_height,
                video_format = excluded.video_format, video_bit_rate = excluded.video_bit_rate,
                frame_rate = excluded.frame_rate, hdr_format = excluded.hdr_format,
                audio_formats = excluded.audio_formats, audio_languages = excluded.audio_languages,
                subtitle_languages = excluded.subtitle_languages, duration_ms = excluded.duration_ms,
                analyzed_at = excluded.analyzed_at, checked_at = excluded.checked_at,
                facts = excluded.facts, error = NULL, stale = 0
            """,
            (
                path, fp.file_name, fp.size_bytes, fp.mtime_ns, scan_mode, xml, text,
                summary.get("video_width"), summary.get("video_height"), summary.get("video_format"),
                summary.get("video_bit_rate"), summary.get("frame_rate"), summary.get("hdr_format"),
                _json(summary.get("audio_formats")), _json(summary.get("audio_languages")),
                _json(summary.get("subtitle_languages")), summary.get("duration_ms"),
                now, now, _json(facts),
            ),
        )


def facts_for_paths(paths: Iterable[str]) -> dict[str, Optional[dict]]:
    """Faits techniques des analyses valides (ni en erreur ni perimees) ;
    `None` si l'analyse n'a pas encore ses faits. Un chemin absent du
    resultat n'a pas d'analyse utilisable."""
    conn = _conn()
    if conn is None:
        return {}
    wanted = list(dict.fromkeys(paths))
    out: dict[str, Optional[dict]] = {}
    try:
        for i in range(0, len(wanted), _BATCH):
            chunk = wanted[i : i + _BATCH]
            marks = ",".join("?" * len(chunk))
            for path, facts in conn.execute(
                f"SELECT path, facts FROM mediainfo_cache WHERE path IN ({marks}) "
                "AND error IS NULL AND stale = 0",
                chunk,
            ):
                try:
                    out[path] = json.loads(facts) if facts else None
                except ValueError:
                    out[path] = None
    except sqlite3.Error as exc:
        _warn(exc)
        return {}
    return out


def paths_missing_facts(limit: int) -> list[str]:
    """Analyses valides sans faits (creees avant leur introduction)."""
    conn = _conn()
    if conn is None:
        return []
    try:
        rows = conn.execute(
            "SELECT path FROM mediainfo_cache WHERE facts IS NULL AND error IS NULL "
            "AND xml IS NOT NULL LIMIT ?",
            (limit,),
        ).fetchall()
    except sqlite3.Error as exc:
        _warn(exc)
        return []
    return [r[0] for r in rows]


def stored_xml(path: str) -> Optional[str]:
    conn = _conn()
    if conn is None:
        return None
    try:
        row = conn.execute("SELECT xml FROM mediainfo_cache WHERE path = ?", (path,)).fetchone()
    except sqlite3.Error as exc:
        _warn(exc)
        return None
    return row[0] if row else None


def set_facts(path: str, facts: dict) -> None:
    with _write() as conn:
        if conn is None:
            return
        conn.execute("UPDATE mediainfo_cache SET facts = ? WHERE path = ?", (_json(facts), path))


def set_text(path: str, text: str) -> None:
    """Complete une analyse existante avec sa sortie texte (produite plus
    tard, a la premiere demande du .nfo)."""
    with _write() as conn:
        if conn is None:
            return
        conn.execute("UPDATE mediainfo_cache SET text = ? WHERE path = ?", (text, path))


def mark_error(path: str, fp: Optional[Fingerprint], message: str) -> None:
    """Enregistre un echec d'analyse (message court, sans chemin complet)."""
    now = time.time()
    name = fp.file_name if fp else Path(path).name
    size = fp.size_bytes if fp else -1
    mtime = fp.mtime_ns if fp else -1
    with _write() as conn:
        if conn is None:
            return
        conn.execute(
            """
            INSERT INTO mediainfo_cache(path, file_name, size_bytes, mtime_ns, analyzed_at,
                checked_at, error, stale)
            VALUES (?, ?, ?, ?, ?, ?, ?, 0)
            ON CONFLICT(path) DO UPDATE SET
                file_name = excluded.file_name, size_bytes = excluded.size_bytes,
                mtime_ns = excluded.mtime_ns, analyzed_at = excluded.analyzed_at,
                checked_at = excluded.checked_at, error = excluded.error, stale = 0
            """,
            (path, name, size, mtime, now, now, message[:300]),
        )


def mark_checked(path: str, *, stale: bool) -> None:
    with _write() as conn:
        if conn is None:
            return
        conn.execute(
            "UPDATE mediainfo_cache SET checked_at = ?, stale = CASE WHEN ? THEN 1 ELSE stale END "
            "WHERE path = ?",
            (time.time(), 1 if stale else 0, path),
        )


def states_for_paths(paths: Iterable[str]) -> dict[str, str]:
    """`analyzed` | `stale` | `error` par chemin connu ; un chemin absent du
    resultat n'a encore jamais ete analyse (`pending`)."""
    conn = _conn()
    if conn is None:
        return {}
    wanted = list(dict.fromkeys(paths))
    out: dict[str, str] = {}
    try:
        for i in range(0, len(wanted), _BATCH):
            chunk = wanted[i : i + _BATCH]
            marks = ",".join("?" * len(chunk))
            for path, error, stale in conn.execute(
                f"SELECT path, error, stale FROM mediainfo_cache WHERE path IN ({marks})", chunk
            ):
                out[path] = "error" if error is not None else ("stale" if stale else "analyzed")
    except sqlite3.Error as exc:
        _warn(exc)
        return {}
    return out


def prune(keep_paths: set[str]) -> int:
    """Supprime les lignes dont le chemin n'est plus attendu ; renvoie le nombre."""
    conn = _conn()
    if conn is None:
        return 0
    try:
        existing = [r[0] for r in conn.execute("SELECT path FROM mediainfo_cache")]
        gone = [p for p in existing if p not in keep_paths]
        with conn:
            for i in range(0, len(gone), _BATCH):
                chunk = gone[i : i + _BATCH]
                conn.execute(
                    f"DELETE FROM mediainfo_cache WHERE path IN ({','.join('?' * len(chunk))})", chunk
                )
        return len(gone)
    except sqlite3.Error as exc:
        _warn(exc)
        return 0


def paths_needing_check(limit: int, *, checked_before: Optional[float] = None) -> list[str]:
    """Chemins analyses du plus anciennement verifie au plus recent ;
    `checked_before` : seulement ceux verifies avant cet instant."""
    conn = _conn()
    if conn is None:
        return []
    cutoff = float("inf") if checked_before is None else checked_before
    try:
        rows = conn.execute(
            "SELECT path FROM mediainfo_cache WHERE error IS NULL AND stale = 0 "
            "AND COALESCE(checked_at, 0) < ? ORDER BY COALESCE(checked_at, 0) ASC LIMIT ?",
            (cutoff, limit),
        ).fetchall()
    except sqlite3.Error as exc:
        _warn(exc)
        return []
    return [r[0] for r in rows]


def stored_fingerprint(path: str) -> Optional[Fingerprint]:
    conn = _conn()
    if conn is None:
        return None
    try:
        row = conn.execute(
            "SELECT file_name, size_bytes, mtime_ns FROM mediainfo_cache WHERE path = ?", (path,)
        ).fetchone()
    except sqlite3.Error as exc:
        _warn(exc)
        return None
    return Fingerprint(row[0], row[1], row[2]) if row is not None else None


def adopt(source_path: str, path: str) -> bool:
    """Copie l'analyse de `source_path` sous `path` (meme fichier vu sous un
    autre chemin). Faux si `source_path` n'a pas d'analyse valide."""
    cols = (
        "file_name, size_bytes, mtime_ns, scan_mode, xml, text, video_width, video_height, "
        "video_format, video_bit_rate, frame_rate, hdr_format, audio_formats, audio_languages, "
        "subtitle_languages, duration_ms, analyzed_at, checked_at, facts, error, stale"
    )
    with _write() as conn:
        if conn is None:
            return False
        cur = conn.execute(
            f"INSERT OR REPLACE INTO mediainfo_cache(path, {cols}) SELECT ?, {cols} "
            "FROM mediainfo_cache WHERE path = ? AND error IS NULL AND xml IS NOT NULL",
            (path, source_path),
        )
        return cur.rowcount > 0
    return False


def is_paused() -> bool:
    if _conn() is None:
        return False
    try:
        return db.get_meta(_PAUSED_KEY) == "1"
    except Exception as exc:
        _warn(exc)
        return False


def set_paused(value: bool) -> None:
    if _conn() is None:
        return
    try:
        db.set_meta(_PAUSED_KEY, "1" if value else "0")
    except Exception as exc:
        _warn(exc)


def requested_paths() -> list[str]:
    """Fichiers demandes par « Analyser » et pas encore analyses."""
    if _conn() is None:
        return []
    try:
        value = json.loads(db.get_meta(_REQUESTED_KEY) or "[]")
    except Exception as exc:
        _warn(exc)
        return []
    return [p for p in value if isinstance(p, str)] if isinstance(value, list) else []


def set_requested_paths(paths: list[str]) -> None:
    if _conn() is None:
        return
    try:
        db.set_meta(_REQUESTED_KEY, json.dumps(paths))
    except Exception as exc:
        _warn(exc)


@contextlib.contextmanager
def foreground() -> Iterator[None]:
    """Marque une analyse de premier plan en cours (l'analyse de fond attend)."""
    global _foreground_count
    with _foreground_lock:
        _foreground_count += 1
    try:
        yield
    finally:
        with _foreground_lock:
            _foreground_count -= 1


def foreground_active() -> bool:
    with _foreground_lock:
        return _foreground_count > 0


def reset_for_tests() -> None:
    global _warned, _foreground_count
    _warned = False
    with _foreground_lock:
        _foreground_count = 0
