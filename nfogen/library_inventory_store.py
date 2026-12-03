"""Persistance de l'inventaire de base Bibliotheque (titre/annee/qualite/
taille/added_at, PAS le statut C411 -- voir gapscan_results_store.py pour
celui-ci, deliberement separe : voir
docs/superpowers/specs/2026-09-12-library-inventory-cache-design.md).

Stocke dans la base SQLite unique de nfogen (nfogen/db.py) : table
`library_inventory` (une ligne par element, ordre d'insertion conserve) et
horodatage de la derniere synchro dans `meta["library_inventory.synced_at"]`.
Jamais bloquant : la persistance est une commodite, jamais un motif d'echec
pour le reste de nfogen. Si la base est inutilisable, `save()` est un no-op
journalise et `load()` renvoie None (voir nfogen/api.py:GET /gapscan/library,
qui retombe alors sur un appel live).

Alimente par library_sync_runner.py (jamais ecrit ailleurs) ; lu par
GET /gapscan/library (nfogen/api.py) pour un affichage instantane, sans
appel Radarr/Sonarr en fonctionnement normal.
"""

from __future__ import annotations

import json
import logging
import sqlite3
from dataclasses import asdict
from typing import Any, Optional

from . import db
from .gapscan_library import LibraryItem
from .quality import ReleaseQuality

logger = logging.getLogger("nfogen.library_inventory_store")

_SYNCED_AT_KEY = "library_inventory.synced_at"


def is_configured() -> bool:
    return db.is_available()


def _insert_all(conn: sqlite3.Connection, items: list[LibraryItem], synced_at: float) -> None:
    """Remplace tout l'inventaire sur `conn`, SANS ouvrir ni committer de
    transaction (l'appelant s'en charge : save(), ou l'import legacy qui
    tourne deja a l'interieur de db.connect())."""
    conn.execute("DELETE FROM library_inventory")
    conn.executemany(
        "INSERT INTO library_inventory(key, media_type, title, year, data) "
        "VALUES(?, ?, ?, ?, ?)",
        [
            (i.key, i.media_type, i.title, i.year, json.dumps(asdict(i), ensure_ascii=False))
            for i in items
        ],
    )
    db.set_meta(_SYNCED_AT_KEY, repr(float(synced_at)), conn=conn)


def save(items: list[LibraryItem], synced_at: float) -> None:
    """Remplace l'inventaire en base (une seule transaction). Ne leve jamais :
    un echec est journalise (sans contenu de ligne) et le contenu precedent
    reste intact."""
    try:
        conn = db.connect()
        conn.execute("BEGIN IMMEDIATE")
        try:
            _insert_all(conn, items, synced_at)
            conn.commit()
        except BaseException:
            if conn.in_transaction:
                conn.rollback()
            raise
    except (sqlite3.Error, db.DatabaseUnavailable, TypeError, ValueError) as exc:
        logger.warning("Sauvegarde de l'inventaire impossible (%s)", type(exc).__name__)


def _quality_from_dict(d: dict[str, Any]) -> ReleaseQuality:
    return ReleaseQuality(**d)


def _item_from_dict(d: dict[str, Any]) -> LibraryItem:
    d = dict(d)
    d["local_quality"] = _quality_from_dict(d["local_quality"])
    return LibraryItem(**d)


def load() -> Optional[tuple[list[LibraryItem], float]]:
    """`(items, synced_at)` de la derniere synchro reussie, ou `None` si
    jamais synchronise / base inutilisable / contenu illisible (best-effort,
    jamais d'exception). Lecture dans une transaction unique : instantane
    coherent meme si une sauvegarde est en cours."""
    try:
        conn = db.connect()
        conn.execute("BEGIN")
        try:
            row = conn.execute(
                "SELECT value FROM meta WHERE key = ?", (_SYNCED_AT_KEY,)
            ).fetchone()
            if row is None:
                return None
            rows = conn.execute(
                "SELECT data FROM library_inventory ORDER BY id"
            ).fetchall()
        finally:
            if conn.in_transaction:
                conn.rollback()
        items = [_item_from_dict(json.loads(r[0])) for r in rows]
        return items, float(row[0])
    except (sqlite3.Error, db.DatabaseUnavailable, json.JSONDecodeError,
            KeyError, TypeError, ValueError) as exc:
        logger.warning("Lecture de l'inventaire impossible (%s)", type(exc).__name__)
        return None
