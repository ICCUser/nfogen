"""Import unique des anciens fichiers JSON vers la base SQLite.

Avant la base SQLite, nfogen stockait quatre documents dans des fichiers JSON
designes par des variables d'environnement :

- NFOGEN_GAPSCAN_CONFIG_FILE    -> configuration GapScan (table app_config)
- NFOGEN_GAPSCAN_RESULTS_FILE   -> dernier scan GapScan (gapscan_results)
- NFOGEN_LIBRARY_INVENTORY_FILE -> inventaire Bibliotheque (library_inventory)
- NFOGEN_UPLOAD_HISTORY_FILE    -> historique d'upload (upload_history)

Ces variables ne sont plus lues QUE ici. run() est appele par db.connect()
une fois par processus, apres les migrations, sur la connexion en cours
d'initialisation (donc sans jamais rappeler db.connect()).

Pour chaque stockage, independamment des autres :
- marqueur meta["import.<nom>"] deja pose, ou donnees deja en base -> rien ;
- fichier absent -> rien ;
- sinon, dans UNE transaction : lecture, conversion, insertion, marqueur,
  COMMIT ; puis seulement renommage du fichier en `<fichier>.imported`
  (jamais supprime).
Un fichier illisible ou au mauvais format est laisse en place, sans
marqueur : une version corrigee sera importee au prochain demarrage. Un
renommage en echec apres import n'empeche rien : le marqueur interdit tout
double import.

Journalisation : nom du stockage et TYPE d'exception uniquement -- jamais le
contenu des fichiers ni le message de l'exception (la configuration contient
cles API et passkey du tracker).
"""
from __future__ import annotations

import json
import logging
import os
import sqlite3
import time
from pathlib import Path
from typing import Any, Callable

from . import db, gapscan_config_store, gapscan_results_store, library_inventory_store, upload_history_store

logger = logging.getLogger("nfogen.legacy_import")


class _BadShape(ValueError):
    """Le fichier est du JSON valide mais pas au format attendu."""


def _require_dict(payload: Any) -> dict[str, Any]:
    if not isinstance(payload, dict):
        raise _BadShape()
    return payload


def _require_list(payload: Any) -> list[Any]:
    if not isinstance(payload, list):
        raise _BadShape()
    return payload


def _import_config(conn: sqlite3.Connection, payload: Any) -> None:
    gapscan_config_store._put_document(conn, _require_dict(payload))


def _import_results(conn: sqlite3.Connection, payload: Any) -> None:
    payload = _require_dict(payload)
    results = [
        gapscan_results_store._result_from_dict(_require_dict(r))
        for r in _require_list(payload.get("results"))
    ]
    gapscan_results_store._insert_all(conn, results, float(payload["saved_at"]))


def _import_inventory(conn: sqlite3.Connection, payload: Any) -> None:
    payload = _require_dict(payload)
    items = [
        library_inventory_store._item_from_dict(_require_dict(i))
        for i in _require_list(payload.get("items"))
    ]
    library_inventory_store._insert_all(conn, items, float(payload["synced_at"]))


def _import_history(conn: sqlite3.Connection, payload: Any) -> None:
    upload_history_store._import_entries(conn, _require_dict(payload))


def _has_row(conn: sqlite3.Connection, sql: str, params: tuple = ()) -> bool:
    return conn.execute(sql, params).fetchone() is not None


def _meta_present(conn: sqlite3.Connection, key: str) -> bool:
    return _has_row(conn, "SELECT 1 FROM meta WHERE key = ?", (key,))


def _config_present(conn: sqlite3.Connection) -> bool:
    return _has_row(conn, "SELECT 1 FROM app_config WHERE key = ?", (gapscan_config_store._KEY,))


def _results_present(conn: sqlite3.Connection) -> bool:
    # Un scan sans resultat laisse la table vide mais pose saved_at : c'est
    # quand meme une donnee courante a ne pas ecraser.
    return _has_row(conn, "SELECT 1 FROM gapscan_results LIMIT 1") or _meta_present(
        conn, gapscan_results_store._SAVED_AT_KEY
    )


def _inventory_present(conn: sqlite3.Connection) -> bool:
    return _has_row(conn, "SELECT 1 FROM library_inventory LIMIT 1") or _meta_present(
        conn, library_inventory_store._SYNCED_AT_KEY
    )


def _history_present(conn: sqlite3.Connection) -> bool:
    return _has_row(conn, "SELECT 1 FROM upload_history LIMIT 1")


# (nom du stockage = suffixe du marqueur, variable historique,
#  "donnees deja en base ?", import sur la connexion)
_STORES: list[tuple[
    str, str,
    Callable[[sqlite3.Connection], bool],
    Callable[[sqlite3.Connection, Any], None],
]] = [
    ("gapscan_config", "NFOGEN_GAPSCAN_CONFIG_FILE", _config_present, _import_config),
    ("gapscan_results", "NFOGEN_GAPSCAN_RESULTS_FILE", _results_present, _import_results),
    ("library_inventory", "NFOGEN_LIBRARY_INVENTORY_FILE", _inventory_present, _import_inventory),
    ("upload_history", "NFOGEN_UPLOAD_HISTORY_FILE", _history_present, _import_history),
]


def _rename_without_overwrite(path: Path) -> None:
    """Renomme `path` en `<nom>.imported` (puis `.imported.1`, `.2`, ...) sans
    jamais ecraser une sauvegarde existante. `os.link` echoue si la cible
    existe ; repli sur verification + rename ou le lien n'est pas supporte."""
    n = 0
    while True:
        suffix = ".imported" if n == 0 else f".imported.{n}"
        target = path.with_name(path.name + suffix)
        n += 1
        try:
            os.link(path, target)
        except FileExistsError:
            continue
        except (OSError, NotImplementedError, AttributeError):
            if target.exists():
                continue
            path.rename(target)
            return
        os.unlink(path)
        return


def _import_one(
    conn: sqlite3.Connection,
    name: str,
    env_var: str,
    present: Callable[[sqlite3.Connection], bool],
    do_import: Callable[[sqlite3.Connection, Any], None],
) -> None:
    raw_path = os.environ.get(env_var)
    if not raw_path:
        return
    path = Path(raw_path)
    if not path.is_file():
        return

    marker = f"import.{name}"
    if conn.in_transaction:
        conn.rollback()
    conn.execute("BEGIN IMMEDIATE")
    try:
        if _meta_present(conn, marker) or present(conn):
            conn.rollback()
            logger.info(
                "Import legacy %s : fichier laisse en place, la base contient "
                "deja des donnees pour ce stockage",
                name,
            )
            return
        payload = json.loads(path.read_text(encoding="utf-8"))
        do_import(conn, payload)
        db.set_meta(marker, repr(time.time()), conn=conn)
        conn.commit()
    except BaseException:
        if conn.in_transaction:
            conn.rollback()
        raise

    try:
        _rename_without_overwrite(path)
    except OSError as exc:
        logger.warning(
            "Import legacy %s : donnees importees, renommage du fichier impossible (%s)",
            name, type(exc).__name__,
        )
    else:
        logger.info("Import legacy %s : termine, fichier renomme en .imported", name)


def run(conn: sqlite3.Connection) -> None:
    """Importe chaque ancien fichier JSON encore present. Ne leve jamais :
    l'echec d'un stockage est journalise (type d'exception seul) et
    n'empeche pas l'import des suivants."""
    for name, env_var, present, do_import in _STORES:
        try:
            _import_one(conn, name, env_var, present, do_import)
        except Exception as exc:  # noqa: BLE001 -- jamais bloquant, voir docstring
            try:
                if conn.in_transaction:
                    conn.rollback()
            except sqlite3.Error:
                pass
            logger.warning(
                "Import legacy %s ignore : fichier illisible ou import en echec (%s)",
                name, type(exc).__name__,
            )
