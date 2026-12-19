"""Configuration GapScan (URLs + cles Sonarr/Radarr + identifiants de
tracker namespaces par profil, voir AUTOMATION.md sous-projet 4b),
modifiable a chaud via `PUT /gapscan/config`.

Contrairement a `NFOGEN_API_TOKEN` (qui protege nfogen lui-meme, et n'a
volontairement aucune route d'ecriture), ces identifiants sont des
credentials SORTANTS vers des services tiers -- rien n'empeche l'admin de
vouloir les changer sans redemarrer le service, d'ou ce stockage
persistant : un document JSON unique dans la base SQLite de nfogen
(`app_config`, cle `"gapscan"`, voir nfogen/db.py). Jamais les secrets
renvoyes en clair par une lecture API. Relu a chaque appel (pas de cache).

Repli sur les variables d'environnement historiques
(`NFOGEN_C411_API_KEY`, etc., voir `.env.example`) si rien n'est enregistre
ou si le document ne contient pas le champ demande -- utile pour un
deploiement non interactif (docker-compose, `.env` seul, jamais de `PUT`).
Une valeur enregistree est toujours prioritaire sur l'equivalent en
variable d'environnement.
"""
from __future__ import annotations

import json
import os
import sqlite3
from typing import Any, Optional

from . import db

_DEFAULT_C411_BASE_URL = "https://c411.org"
_KEY = "gapscan"


class GapscanConfigStoreError(ValueError):
    """Erreur utilisateur (base indisponible) -- a traduire en HTTP 400."""


def is_configured() -> bool:
    return db.is_available()


def _parse(raw: Any) -> dict[str, Any]:
    try:
        doc = json.loads(raw)
    except (json.JSONDecodeError, TypeError, ValueError):
        return {}
    return doc if isinstance(doc, dict) else {}


def _read_document(conn: sqlite3.Connection) -> dict[str, Any]:
    row = conn.execute("SELECT value FROM app_config WHERE key = ?", (_KEY,)).fetchone()
    return _parse(row[0]) if row else {}


def _put_document(conn: sqlite3.Connection, doc: dict[str, Any]) -> None:
    """Upsert du document sur la connexion donnee -- sans transaction ni
    commit (c'est a l'appelant de les gerer ; utilise aussi par l'import
    legacy depuis l'initialisation de la base)."""
    conn.execute(
        "INSERT INTO app_config(key, value) VALUES(?, ?) "
        "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
        (_KEY, json.dumps(doc, indent=2, ensure_ascii=False)),
    )


def _load() -> dict[str, Any]:
    """Document enregistre, ou `{}` (absent, illisible, base indisponible) --
    ne leve jamais."""
    try:
        return _read_document(db.connect())
    except (db.DatabaseUnavailable, sqlite3.Error):
        return {}


def write(
    *,
    profile: str = "c411",
    tracker_api_key: Optional[str] = None,
    tracker_base_url: Optional[str] = None,
    tracker_announce_url: Optional[str] = None,
    tracker_backup_announce_url: Optional[str] = None,
    sonarr_url: Optional[str] = None,
    sonarr_api_key: Optional[str] = None,
    radarr_url: Optional[str] = None,
    radarr_api_key: Optional[str] = None,
    sonarr_path_mappings: Optional[dict[str, str]] = None,
    radarr_path_mappings: Optional[dict[str, str]] = None,
    staging_dir: Optional[str] = None,
    qbittorrent_url: Optional[str] = None,
    qbittorrent_username: Optional[str] = None,
    qbittorrent_password: Optional[str] = None,
    qbittorrent_verify_ssl: Optional[bool] = None,
    tmdb_api_key: Optional[str] = None,
    auto_seed: Optional[bool] = None,
) -> None:
    """Met a jour uniquement les champs fournis (`None` = inchange) -- jamais
    une reecriture complete. `profile` : les identifiants de TRACKER
    (`tracker_*`) sont namespaces par profil (`trackers.<profile>.*`) --
    Sonarr/Radarr/staging_dir restent globaux (une seule bibliotheque
    media, independante du tracker cible). Voir AUTOMATION.md, sous-projet
    4b."""
    top_level_updates = {
        "sonarr_url": sonarr_url,
        "sonarr_api_key": sonarr_api_key,
        "radarr_url": radarr_url,
        "radarr_api_key": radarr_api_key,
        "sonarr_path_mappings": sonarr_path_mappings,
        "radarr_path_mappings": radarr_path_mappings,
        "staging_dir": staging_dir,
        "qbittorrent_url": qbittorrent_url,
        "qbittorrent_username": qbittorrent_username,
        "qbittorrent_password": qbittorrent_password,
        "qbittorrent_verify_ssl": qbittorrent_verify_ssl,
        "tmdb_api_key": tmdb_api_key,
        "auto_seed": auto_seed,
    }
    tracker_updates = {
        "api_key": tracker_api_key,
        "base_url": tracker_base_url,
        "announce_url": tracker_announce_url,
        "backup_announce_url": tracker_backup_announce_url,
    }
    # Lecture-fusion-ecriture dans UNE transaction IMMEDIATE : deux ecritures
    # concurrentes ne se perdent pas mutuellement.
    try:
        conn = db.connect()
    except db.DatabaseUnavailable as exc:
        raise GapscanConfigStoreError(
            "Base de donnees indisponible : impossible d'enregistrer la configuration "
            "GapScan (les variables d'environnement NFOGEN_C411_API_KEY/"
            "NFOGEN_SONARR_*/NFOGEN_RADARR_* restent utilisables en lecture seule)."
        ) from exc
    try:
        if conn.in_transaction:
            conn.rollback()
        conn.execute("BEGIN IMMEDIATE")
        try:
            data = _read_document(conn)
            _apply_updates(data, top_level_updates, tracker_updates, profile)
            _put_document(conn, data)
            conn.commit()
        except BaseException:
            if conn.in_transaction:
                conn.rollback()
            raise
    except sqlite3.Error as exc:
        raise GapscanConfigStoreError(
            "Impossible d'enregistrer la configuration GapScan dans la base de donnees."
        ) from exc


def _apply_updates(
    data: dict[str, Any],
    top_level_updates: dict[str, Any],
    tracker_updates: dict[str, Optional[str]],
    profile: str,
) -> None:
    for key, value in top_level_updates.items():
        if value is not None:
            data[key] = value
    if any(value is not None for value in tracker_updates.values()):
        trackers = data.setdefault("trackers", {})
        bucket = trackers.setdefault(profile, {})
        for key, value in tracker_updates.items():
            if value is not None:
                bucket[key] = value


def _resolve(file_key: str, env_key: str) -> Optional[str]:
    stored = _load().get(file_key)
    if stored:
        return stored
    return os.environ.get(env_key) or None


def effective_tracker(profile: str = "c411") -> Optional[tuple[str, str]]:
    """`(cle, base_url)` pour CE profil, ou `None` si aucune cle configuree
    (fichier namespace, fichier legacy, ou environnement -- dans cet ordre
    de priorite). Le repli sur les champs plats `c411_*` et les variables
    d'environnement `NFOGEN_C411_*` ne s'applique QU'au profil `c411` --
    c'est le seul qui existait avant le namespacage par profil
    (retrocompat sans script de migration, AUTOMATION.md sous-projet 4b) ;
    un futur second profil n'a par definition rien a migrer."""
    data = _load()
    bucket = (data.get("trackers") or {}).get(profile, {})
    api_key = bucket.get("api_key")
    base_url = bucket.get("base_url")
    if profile == "c411":
        api_key = api_key or data.get("c411_api_key")
        base_url = base_url or data.get("c411_base_url")
        api_key = api_key or os.environ.get("NFOGEN_C411_API_KEY")
        base_url = base_url or os.environ.get("NFOGEN_C411_BASE_URL")
    if not api_key:
        return None
    if not base_url and profile == "c411":
        base_url = _DEFAULT_C411_BASE_URL
    if not base_url:
        return None
    return api_key, base_url


def effective_tracker_announce_url(profile: str = "c411") -> Optional[str]:
    """URL d'annonce privee complete (passkey inclus) pour CE profil --
    aussi sensible qu'une cle API, jamais renvoyee en clair par `status()`.
    `None` si non configuree. Pas de repli sur une variable d'environnement
    (jamais eu, meme avant le namespacage)."""
    data = _load()
    bucket = (data.get("trackers") or {}).get(profile, {})
    url = bucket.get("announce_url")
    if not url and profile == "c411":
        url = data.get("c411_announce_url")
    return url or None


def effective_tracker_backup_announce_url(profile: str = "c411") -> Optional[str]:
    """URL d'annonce de SECOURS pour CE profil (page d'aide "Integrations
    API" C411, 2026-09-13 : meme passkey que l'adresse principale, mais sur
    un domaine distinct -- `tk.c411.tw` -- pour que le client bascule seul
    si l'adresse principale devient injoignable). Aussi sensible que
    `tracker_announce_url` (passkey inclus), jamais renvoyee en clair par
    `status()`. `None` si non configuree -- champ entierement nouveau, donc
    aucun repli legacy a gerer (contrairement a `effective_tracker_announce_url`
    et son repli sur `c411_announce_url`)."""
    data = _load()
    bucket = (data.get("trackers") or {}).get(profile, {})
    return bucket.get("backup_announce_url") or None


def effective_sonarr() -> Optional[tuple[str, str]]:
    """`(url, cle)`, ou `None` si l'un des deux manque."""
    url = _resolve("sonarr_url", "NFOGEN_SONARR_URL")
    api_key = _resolve("sonarr_api_key", "NFOGEN_SONARR_API_KEY")
    return (url, api_key) if url and api_key else None


def effective_radarr() -> Optional[tuple[str, str]]:
    url = _resolve("radarr_url", "NFOGEN_RADARR_URL")
    api_key = _resolve("radarr_api_key", "NFOGEN_RADARR_API_KEY")
    return (url, api_key) if url and api_key else None


def effective_sonarr_path_mappings() -> dict[str, str]:
    """Table de mapping {prefixe distant: prefixe local} pour Sonarr --
    vide par defaut (deploiement a chemins identiques). Pas de repli sur
    une variable d'environnement : uniquement configurable via le fichier
    (pas de cas d'usage non interactif identifie pour l'instant, contrairement
    aux cles/URLs)."""
    return _load().get("sonarr_path_mappings") or {}


def effective_radarr_path_mappings() -> dict[str, str]:
    return _load().get("radarr_path_mappings") or {}


def effective_staging_dir() -> Optional[str]:
    """Dossier ou nfogen met en scene les fichiers avant creation d'un
    .torrent -- pas un secret. Valeur enregistree, sinon `<dossier de
    donnees>/staging` (cree au besoin ; un echec de creation n'empeche pas
    de renvoyer le chemin). `None` seulement si le dossier de donnees
    lui-meme est inutilisable."""
    stored = _load().get("staging_dir")
    if stored:
        return stored
    try:
        default = db.data_dir() / "staging"
    except OSError:
        return None
    try:
        default.mkdir(parents=True, exist_ok=True)
    except OSError:
        pass
    return str(default)


def effective_qbittorrent() -> Optional[tuple[str, str, str, bool]]:
    """`(url, utilisateur, mot de passe, verifier_ssl)`, ou `None` si url/
    utilisateur/mot de passe manque. Configuration globale (pas namespacee
    par profil de tracker -- un seul client de seed, voir AUTOMATION.md,
    sous-projet 6). `verifier_ssl` : `True` (verification active) par
    defaut, certificat auto-signe
    frequent sur un WebUI qBittorrent en HTTPS local."""
    url = _resolve("qbittorrent_url", "NFOGEN_QBITTORRENT_URL")
    username = _resolve("qbittorrent_username", "NFOGEN_QBITTORRENT_USERNAME")
    password = _resolve("qbittorrent_password", "NFOGEN_QBITTORRENT_PASSWORD")
    if not (url and username and password):
        return None
    stored_verify_ssl = _load().get("qbittorrent_verify_ssl")
    if stored_verify_ssl is not None:
        verify_ssl = bool(stored_verify_ssl)
    else:
        env_verify_ssl = os.environ.get("NFOGEN_QBITTORRENT_VERIFY_SSL")
        verify_ssl = env_verify_ssl is None or env_verify_ssl.strip().lower() not in ("0", "false", "no")
    return (url, username, password, verify_ssl)


def effective_auto_seed() -> bool:
    """Seed automatique des titres mis en scene (desactive par defaut)."""
    return _load().get("auto_seed") is True


def effective_tmdb_api_key() -> Optional[str]:
    """Cle API TMDB (v3, parametre de requete `api_key`) -- GLOBALE, pas
    namespacee par profil de tracker (voir tmdb_client.py). `None` si non
    configuree : l'enrichissement TMDB du template reste best-effort."""
    return _resolve("tmdb_api_key", "NFOGEN_TMDB_API_KEY")


def status(profile: str = "c411") -> dict[str, Any]:
    """Etat effectif pour CE profil (valeur enregistree prioritaire, sinon variables
    d'environnement pour `c411`) -- jamais les cles/secrets eux-memes.
    Sonarr/Radarr/mappings/staging_dir sont globaux, pas filtres par
    `profile`."""
    tracker = effective_tracker(profile)
    sonarr = effective_sonarr()
    radarr = effective_radarr()
    qbittorrent = effective_qbittorrent()
    return {
        "profile": profile,
        "tracker_configured": tracker is not None,
        "tracker_base_url": tracker[1] if tracker else None,
        "sonarr_configured": sonarr is not None,
        "sonarr_url": sonarr[0] if sonarr else None,
        "radarr_configured": radarr is not None,
        "radarr_url": radarr[0] if radarr else None,
        "sonarr_path_mappings": effective_sonarr_path_mappings(),
        "radarr_path_mappings": effective_radarr_path_mappings(),
        "tracker_announce_url_configured": effective_tracker_announce_url(profile) is not None,
        "tracker_backup_announce_url_configured": effective_tracker_backup_announce_url(profile) is not None,
        "staging_dir": effective_staging_dir(),
        "qbittorrent_configured": qbittorrent is not None,
        "qbittorrent_url": qbittorrent[0] if qbittorrent else None,
        "qbittorrent_verify_ssl": qbittorrent[3] if qbittorrent else True,
        "tmdb_configured": effective_tmdb_api_key() is not None,
        "auto_seed": effective_auto_seed(),
    }
