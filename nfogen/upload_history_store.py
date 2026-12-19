"""Historique persistant des titres deja traites par nfogen (Confirmer
et/ou Envoyer a C411) -- AUTOMATION.md, sous-projet 8.

Stocke dans la base SQLite unique de nfogen (nfogen/db.py) : table
`upload_history` (une ligne par cle de titre, `data` = JSON `{kind: {...}}`,
`processed_at` = plus recent des horodatages de l'entree). Jamais bloquant :
si la base est inutilisable, `record()` est un no-op journalise et les
lectures renvoient False / None / [] -- jamais une erreur fatale pour le
reste de nfogen.

Grandit indefiniment pour l'instant (pas de purge/expiration -- volume
attendu faible, un enregistrement par Confirmer/Envoi reussi, pas par
scan ; voir la spec, "Non-objectifs").

`processed_key` est VOLONTAIREMENT distincte de `gapscan.movie_key`/
`series_key` (cles bibliotheque/mode incremental, basees sur imdb/tmdb/
titre/annee) : les points d'appel de ce module (`commit_job_runner.py`,
`upload_prep.py:send_to_tracker`) n'ont que `radarr_movie_id`/
`sonarr_series_id` sous la main, deja suffisants pour identifier un titre
de facon stable sans plomberie supplementaire (imdb_id/tmdb_id/title/year
ne sont pas transmis a ces deux endroits)."""
from __future__ import annotations

import json
import logging
import sqlite3
import time
from typing import Any, Optional

from . import db

logger = logging.getLogger("nfogen.upload_history_store")


def processed_key(
    media_type: str,
    radarr_movie_id: Optional[int],
    sonarr_series_id: Optional[int],
    season_number: Optional[int] = None,
) -> Optional[tuple]:
    """`None` si aucun identifiant Radarr/Sonarr utilisable -- jamais de
    cle devinee a partir d'autre chose (coherent avec "jamais deviner",
    voir la spec)."""
    if media_type == "movie" and radarr_movie_id is not None:
        return ("movie", radarr_movie_id)
    if media_type == "series" and sonarr_series_id is not None:
        return ("series", sonarr_series_id, season_number)
    return None


def key_str(key: tuple) -> str:
    """Serialisation JSON stable d'une cle -- reutilisee par
    gapscan_library.py pour serialiser la cle de SELECTION (movie_key/
    series_key, differente de processed_key) sur le fil HTTP."""
    return json.dumps(list(key))


def _processed_at(entry: dict[str, Any]) -> Optional[float]:
    # Valeurs non numeriques ignorees (ancien fichier JSON edite a la main) :
    # max() sur des types melanges leverait TypeError.
    timestamps = [
        v["at"] for v in entry.values()
        if isinstance(v, dict) and isinstance(v.get("at"), (int, float))
        and not isinstance(v.get("at"), bool)
    ]
    return max(timestamps) if timestamps else None


def _upsert(conn: sqlite3.Connection, key: str, entry: dict[str, Any]) -> None:
    conn.execute(
        "INSERT INTO upload_history(key, processed_at, data) VALUES(?, ?, ?) "
        "ON CONFLICT(key) DO UPDATE SET "
        "processed_at = excluded.processed_at, data = excluded.data",
        (key, _processed_at(entry), json.dumps(entry, ensure_ascii=False)),
    )


def _read_entry(conn: sqlite3.Connection, key: str) -> dict[str, Any]:
    row = conn.execute("SELECT data FROM upload_history WHERE key = ?", (key,)).fetchone()
    if row is None:
        return {}
    try:
        entry = json.loads(row[0])
    except (json.JSONDecodeError, TypeError, ValueError):
        return {}
    return entry if isinstance(entry, dict) else {}


def _import_entries(conn: sqlite3.Connection, data: dict[str, Any]) -> None:
    """Insere/fusionne les entrees de l'ancien fichier JSON
    (`{cle_str: {kind: {release_name, at, staged_path?}}}`) sur `conn`, SANS
    ouvrir ni committer de transaction (appele par l'import legacy, deja a
    l'interieur de db.connect()). Un kind deja en base n'est pas ecrase."""
    for key_string, imported in data.items():
        if not isinstance(imported, dict):
            continue
        entry = _read_entry(conn, key_string)
        for kind, value in imported.items():
            entry.setdefault(kind, value)
        _upsert(conn, key_string, entry)


def record(
    key: tuple, *, kind: str, release_name: str,
    at: Optional[float] = None, staged_path: Optional[str] = None, auto: Optional[bool] = None,
) -> None:
    """Ajoute/met a jour une entree -- kind: "committed" (Confirmer reussi),
    "sent" (Envoyer a C411 reussi) ou "seeding" (ajoute a un client de
    seed, voir AUTOMATION.md sous-projet 6). Idempotent par cle+kind : un
    nouvel appel sur la meme cle+kind met a jour l'horodatage plutot que
    d'accumuler des doublons. N'ECHOUE JAMAIS (try/except large) : un
    Confirmer/Envoi/Ajout par ailleurs reussi ne doit jamais etre bloque
    par un probleme d'ecriture de cet historique, purement informatif.

    `staged_path` (optionnel, sous-projet 6) : chemin de mise en scene --
    enregistre avec l'entree "committed", permet de retrouver le contenu
    DEJA en scene bien apres le Confirmer d'origine (la moderation C411
    n'est pas immediate), meme apres un redemarrage du serveur nfogen.
    Voir pending_seed_entries()."""
    try:
        value: dict[str, Any] = {"release_name": release_name, "at": at if at is not None else time.time()}
        if staged_path is not None:
            value["staged_path"] = staged_path
        if auto is not None:
            value["auto"] = auto  # "seeding" : seed automatique ou manuel (staged_seed)
        key_string = key_str(key)
        conn = db.connect()
        # Lecture + fusion + ecriture dans UNE transaction : pas de mise a
        # jour perdue entre threads.
        conn.execute("BEGIN IMMEDIATE")
        try:
            entry = _read_entry(conn, key_string)
            entry[kind] = value
            _upsert(conn, key_string, entry)
            conn.commit()
        except BaseException:
            if conn.in_transaction:
                conn.rollback()
            raise
    except Exception as exc:  # noqa: BLE001 -- jamais propager, voir docstring
        logger.warning("Ecriture de l'historique d'upload impossible (%s)", type(exc).__name__)


def is_processed(key: tuple) -> bool:
    try:
        row = db.connect().execute(
            "SELECT 1 FROM upload_history WHERE key = ? AND data <> '{}'", (key_str(key),)
        ).fetchone()
        return row is not None
    except (sqlite3.Error, db.DatabaseUnavailable):
        return False


def last_processed_at(key: tuple) -> Optional[float]:
    try:
        row = db.connect().execute(
            "SELECT processed_at FROM upload_history WHERE key = ?", (key_str(key),)
        ).fetchone()
        return row[0] if row else None
    except (sqlite3.Error, db.DatabaseUnavailable):
        return None


def pending_seed_entries() -> list[dict[str, Any]]:
    """Titres marques "sent" (Envoyer a C411 reussi) sans entree "seeding"
    correspondante -- utilise par GET /gapscan/seed-queue (AUTOMATION.md,
    sous-projet 6). Chaque entree : `key` (chaine opaque, a repasser telle
    quelle a l'ajout), `media_type` ("movie"/"series", deduit directement
    du premier element de la cle decodee), `release_name`, `staged_path`
    (depuis l'entree "committed" -- `None` si absente, ex. enregistree
    avant l'ajout de ce champ), `sent_at`."""
    try:
        rows = db.connect().execute("SELECT key, data FROM upload_history ORDER BY rowid").fetchall()
    except (sqlite3.Error, db.DatabaseUnavailable):
        return []
    pending: list[dict[str, Any]] = []
    for key_string, raw in rows:
        try:
            entry = json.loads(raw)
        except (json.JSONDecodeError, TypeError, ValueError):
            continue
        if not isinstance(entry, dict):
            continue
        sent = entry.get("sent")
        if sent is None or "seeding" in entry:
            continue
        try:
            decoded = json.loads(key_string)
        except (json.JSONDecodeError, TypeError, ValueError):
            continue
        committed = entry.get("committed") or {}
        pending.append(
            {
                "key": key_string,
                "media_type": decoded[0] if decoded else None,
                "release_name": sent.get("release_name"),
                "staged_path": committed.get("staged_path"),
                "sent_at": sent.get("at"),
            }
        )
    return pending


def _rows() -> list[tuple[str, dict[str, Any]]]:
    try:
        rows = db.connect().execute("SELECT key, data FROM upload_history ORDER BY rowid").fetchall()
    except (sqlite3.Error, db.DatabaseUnavailable):
        return []
    out: list[tuple[str, dict[str, Any]]] = []
    for key_string, raw in rows:
        try:
            entry = json.loads(raw)
        except (json.JSONDecodeError, TypeError, ValueError):
            continue
        if isinstance(entry, dict):
            out.append((key_string, entry))
    return out


def _matches(entry: dict[str, Any], release_name: str) -> bool:
    return any(isinstance(v, dict) and v.get("release_name") == release_name for v in entry.values())


def key_for_release_name(release_name: str) -> Optional[tuple]:
    """Cle de l'entree dont un evenement porte ce nom de release (titre mis
    en scene retrouve depuis son `.torrent`), ou `None`."""
    for key_string, entry in _rows():
        if _matches(entry, release_name):
            try:
                return tuple(json.loads(key_string))
            except (json.JSONDecodeError, TypeError, ValueError):
                return None
    return None


def seeding_entry_for(release_name: str) -> Optional[dict[str, Any]]:
    for _key, entry in _rows():
        if _matches(entry, release_name) and isinstance(entry.get("seeding"), dict):
            return entry["seeding"]
    return None
