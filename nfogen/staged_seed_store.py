"""Seed et etat C411 des titres mis en scene, par empreinte du torrent.

Table `staged_seed` de la base SQLite unique (nfogen/db.py). Jamais
bloquant : une base inutilisable rend les ecritures sans effet (journalise,
type d'erreur seulement) et `get_all()` vide. "En ligne sur C411" est
definitif : un resultat "pas en ligne" ne l'ecrase jamais.
"""
from __future__ import annotations

import logging
import time
from typing import Any, Optional

from . import db

logger = logging.getLogger("nfogen.staged_seed_store")


def _write(sql: str, params: tuple[Any, ...]) -> None:
    try:
        conn = db.connect()
        with conn:
            conn.execute("INSERT OR IGNORE INTO staged_seed(infohash) VALUES (?)", (params[-1],))
            conn.execute(sql, params)
    except Exception as exc:  # noqa: BLE001 -- jamais propager, voir docstring
        logger.warning("Ecriture de l'etat de seed impossible (%s)", type(exc).__name__)


def record_seeded(infohash: str, *, auto: bool, at: Optional[float] = None) -> None:
    _write(
        "UPDATE staged_seed SET seeded_at = ?, auto = ?, reason = NULL WHERE infohash = ?",
        (at if at is not None else time.time(), int(auto), infohash),
    )


def record_failure(infohash: str, reason: str) -> None:
    _write("UPDATE staged_seed SET reason = ? WHERE infohash = ?", (reason, infohash))


def record_c411(infohash: str, online: bool, at: Optional[float] = None) -> None:
    _write(
        "UPDATE staged_seed SET on_c411 = ?, c411_checked_at = ? "
        "WHERE infohash = ? AND (on_c411 IS NULL OR on_c411 = 0)",
        (int(online), at if at is not None else time.time(), infohash),
    )


def forget(infohash: str) -> None:
    try:
        conn = db.connect()
        with conn:
            conn.execute("DELETE FROM staged_seed WHERE infohash = ?", (infohash,))
    except Exception as exc:  # noqa: BLE001 -- jamais propager, voir docstring
        logger.warning("Suppression de l'etat de seed impossible (%s)", type(exc).__name__)


def get_all() -> dict[str, dict[str, Any]]:
    try:
        rows = db.connect().execute(
            "SELECT infohash, seeded_at, auto, reason, on_c411, c411_checked_at FROM staged_seed"
        ).fetchall()
    except Exception as exc:  # noqa: BLE001 -- lecture best-effort
        logger.warning("Lecture de l'etat de seed impossible (%s)", type(exc).__name__)
        return {}
    return {
        r[0]: {
            "seeded_at": r[1], "auto": bool(r[2]), "reason": r[3],
            "on_c411": None if r[4] is None else bool(r[4]), "c411_checked_at": r[5],
        }
        for r in rows
    }
