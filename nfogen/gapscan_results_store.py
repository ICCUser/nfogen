"""Persistance du dernier scan GapScan termine.

Sans ceci, `gapscan_runner.py` ne conserve les resultats qu'en memoire
(comme `_SESSIONS`/`_LOGIN_ATTEMPTS` dans `api.py`) : un redemarrage du
processus -- notamment `scripts/update.sh`, qui redemarre le service --
faisait tout perdre, forcant a rescanner une bibliotheque entiere depuis
zero. Incident/note reel (2026-08-26) : "a chaque MAJ je vais
devoir refaire un scan ? ... je vais pas tout rescanner c'est pas fou".

Stocke dans la base SQLite unique de nfogen (nfogen/db.py) : table
`gapscan_results` (une ligne par resultat, ordre d'insertion conserve, cle
non unique) et horodatage dans `meta["gapscan_results.saved_at"]`. Jamais
bloquant : si la base est inutilisable, `save()` est un no-op journalise et
`load()` renvoie None (comportement historique, tout en memoire) -- jamais
une erreur fatale, ni pour le demarrage de nfogen ni pour un scan par
ailleurs reussi.
"""
from __future__ import annotations

import json
import logging
import sqlite3
import time
from dataclasses import asdict
from typing import Any, Optional

from . import db
from .gapscan import GapResult, GapStatus, _result_key
from .quality import ReleaseQuality
from .torznab_client import TorznabRelease
from .upload_history_store import key_str

logger = logging.getLogger("nfogen.gapscan_results_store")

_SAVED_AT_KEY = "gapscan_results.saved_at"


def is_configured() -> bool:
    return db.is_available()


def _insert_all(conn: sqlite3.Connection, results: list[GapResult], saved_at: float) -> None:
    """Remplace tous les resultats sur `conn`, SANS ouvrir ni committer de
    transaction (l'appelant s'en charge : save(), ou l'import legacy qui
    tourne deja a l'interieur de db.connect())."""
    rows = [
        (
            key_str(_result_key(r)), r.media_type, r.status.value, r.title, r.year,
            json.dumps(asdict(r), ensure_ascii=False),
        )
        for r in results
    ]
    conn.execute("DELETE FROM gapscan_results")
    conn.executemany(
        "INSERT INTO gapscan_results(key, media_type, status, title, year, data) "
        "VALUES(?, ?, ?, ?, ?, ?)",
        rows,
    )
    db.set_meta(_SAVED_AT_KEY, repr(float(saved_at)), conn=conn)


def save(results: list[GapResult]) -> None:
    """Remplace les resultats en base (une seule transaction). Ne leve
    jamais : un echec est journalise (sans contenu de ligne) et le contenu
    precedent reste intact -- la persistance est une commodite, jamais un
    motif d'echec d'un scan par ailleurs reussi."""
    try:
        conn = db.connect()
        conn.execute("BEGIN IMMEDIATE")
        try:
            _insert_all(conn, results, time.time())
            conn.commit()
        except BaseException:
            if conn.in_transaction:
                conn.rollback()
            raise
    except (sqlite3.Error, db.DatabaseUnavailable, TypeError, ValueError) as exc:
        logger.warning("Sauvegarde des resultats GapScan impossible (%s)", type(exc).__name__)


def _quality_from_dict(d: dict[str, Any]) -> ReleaseQuality:
    return ReleaseQuality(**d)


def _release_from_dict(d: dict[str, Any]) -> TorznabRelease:
    d = dict(d)
    d.pop("quality", None)  # champ derive (__post_init__ la recalcule depuis `title`)
    return TorznabRelease(**d)


def _result_from_dict(d: dict[str, Any]) -> GapResult:
    d = dict(d)
    d["status"] = GapStatus(d["status"])
    d["local_quality"] = _quality_from_dict(d["local_quality"])
    d["c411_matches"] = [_release_from_dict(m) for m in d.get("c411_matches", [])]
    return GapResult(**d)


def load() -> Optional[tuple[list[GapResult], float]]:
    """`(resultats, horodatage_sauvegarde)` du dernier scan persiste, ou
    `None` si jamais sauvegarde / base inutilisable / contenu illisible
    (best-effort, jamais d'exception : ne doit pas empecher nfogen de
    demarrer). Lecture dans une transaction unique : instantane coherent
    meme si une sauvegarde est en cours."""
    try:
        conn = db.connect()
        conn.execute("BEGIN")
        try:
            row = conn.execute(
                "SELECT value FROM meta WHERE key = ?", (_SAVED_AT_KEY,)
            ).fetchone()
            if row is None:
                return None
            rows = conn.execute("SELECT data FROM gapscan_results ORDER BY id").fetchall()
        finally:
            if conn.in_transaction:
                conn.rollback()
        results = [_result_from_dict(json.loads(r[0])) for r in rows]
        return results, float(row[0])
    except (sqlite3.Error, db.DatabaseUnavailable, json.JSONDecodeError,
            KeyError, TypeError, ValueError) as exc:
        logger.warning("Lecture des resultats GapScan impossible (%s)", type(exc).__name__)
        return None
