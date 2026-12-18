"""Cles API nommees (`NFOGEN_API_KEYS_FILE`), utilisables en Bearer a la place
du jeton unique `NFOGEN_API_TOKEN`.

Fichier JSON `{"keys": {"<id>": {"name", "prefix", "hash", "created_at",
"created_by", "last_used_at"}}}` : seul le SHA-256 de la cle est stocke, jamais
la cle en clair (elle n'est montree qu'une fois, a la creation). Le fichier est
relu a chaque verification : une cle retiree a la main est refusee aussitot.

Hypothese un seul processus : le verrou (`_LOCK`) et le cache `_LAST_FLUSH`
sont en memoire et ne coordonnent pas plusieurs processus.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import os
import secrets
import threading
import time
from datetime import datetime, timezone
from pathlib import Path

_PREFIX = "nfogen_"
_PREFIX_LEN = 12
_MAX_NAME = 64
_MAX_KEYS = 50
_FLUSH_INTERVAL = 600.0

# Horloge remplacable par les tests.
_clock = time.time

# Toute lecture-modification-ecriture du fichier passe sous ce verrou.
_LOCK = threading.RLock()

# id -> instant (secondes, _clock) de la derniere ecriture de last_used_at.
_LAST_FLUSH: dict[str, float] = {}


class ApiKeysError(ValueError):
    """Erreur utilisateur (entree invalide) : a traduire en HTTP 400 cote API."""


def _resolve_path() -> Path | None:
    explicit = os.environ.get("NFOGEN_API_KEYS_FILE")
    if explicit:
        return Path(explicit)
    accounts = os.environ.get("NFOGEN_ACCOUNTS_FILE")
    if accounts:
        return Path(accounts).parent / "api_keys.json"
    return None


def is_configured() -> bool:
    return _resolve_path() is not None


def _path() -> Path:
    path = _resolve_path()
    if path is None:
        raise ApiKeysError(
            "NFOGEN_API_KEYS_FILE n'est pas configurée : aucune clé API ne peut être gérée."
        )
    return path


def _load() -> dict[str, dict]:
    path = _path()
    if not path.is_file():
        return {}
    raw = json.loads(path.read_text(encoding="utf-8"))
    keys = raw.get("keys") if isinstance(raw, dict) else None
    return keys if isinstance(keys, dict) else {}


def _save(keys: dict[str, dict]) -> None:
    """Ecriture atomique, fichier lisible par son seul proprietaire (0600)."""
    path = _path()
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        fh.write(json.dumps({"keys": keys}, indent=2, ensure_ascii=False))
    os.chmod(tmp, 0o600)
    os.replace(tmp, path)


def _now_iso() -> str:
    return datetime.fromtimestamp(_clock(), timezone.utc).isoformat(timespec="seconds")


def _hash(secret: str) -> str:
    return hashlib.sha256(secret.encode("utf-8")).hexdigest()


def _info(key_id: str, entry: dict) -> dict:
    return {
        "id": key_id,
        "name": entry.get("name", ""),
        "prefix": entry.get("prefix", ""),
        "created_at": entry.get("created_at"),
        "created_by": entry.get("created_by"),
        "last_used_at": entry.get("last_used_at"),
    }


def create_key(name: str, created_by: str) -> tuple[dict, str]:
    """Renvoie `(info, cle en clair)` ; la cle en clair n'est jamais stockee."""
    name = (name or "").strip()
    if not name:
        raise ApiKeysError("Le nom de la clé est obligatoire.")
    if len(name) > _MAX_NAME:
        raise ApiKeysError(f"Le nom de la clé ne peut pas dépasser {_MAX_NAME} caractères.")
    with _LOCK:
        keys = _load()
        if len(keys) >= _MAX_KEYS:
            raise ApiKeysError(f"Limite atteinte : {_MAX_KEYS} clés API au maximum.")
        if any(e.get("name", "").casefold() == name.casefold() for e in keys.values()):
            raise ApiKeysError(f"Une clé nommée '{name}' existe déjà.")
        secret = _PREFIX + secrets.token_urlsafe(32)
        key_id = secrets.token_hex(4)
        while key_id in keys:
            key_id = secrets.token_hex(4)
        keys[key_id] = {
            "name": name,
            "prefix": secret[:_PREFIX_LEN],
            "hash": _hash(secret),
            "created_at": _now_iso(),
            "created_by": created_by,
            "last_used_at": None,
        }
        _save(keys)
        return _info(key_id, keys[key_id]), secret


def list_keys() -> list[dict]:
    with _LOCK:
        keys = _load()
    infos = [_info(k, e) for k, e in keys.items()]
    return sorted(infos, key=lambda i: (i["created_at"] or "", i["id"]))


def revoke_key(key_id: str) -> dict:
    with _LOCK:
        keys = _load()
        if key_id not in keys:
            raise KeyError(key_id)
        entry = keys.pop(key_id)
        _save(keys)
        _LAST_FLUSH.pop(key_id, None)
        return _info(key_id, entry)


def revoke_keys_created_by(username: str) -> int:
    """Revoque les cles creees par `username` (casse respectee) ; renvoie leur nombre."""
    with _LOCK:
        keys = _load()
        doomed = [k for k, e in keys.items() if e.get("created_by") == username]
        if not doomed:
            return 0
        for k in doomed:
            del keys[k]
            _LAST_FLUSH.pop(k, None)
        _save(keys)
        return len(doomed)


def verify_key(secret: str) -> str | None:
    """Id de la cle correspondante, ou None. Fichier relu a chaque appel."""
    if not secret or not secret.isascii() or not secret.startswith(_PREFIX):
        return None
    if not is_configured():
        return None
    try:
        with _LOCK:
            keys = _load()
    except (json.JSONDecodeError, OSError):
        return None
    digest = _hash(secret)
    found = None
    for key_id, entry in keys.items():
        # pas de sortie anticipee : temps independant de la position
        if hmac.compare_digest(str(entry.get("hash", "")), digest):
            found = key_id
    return found


def mark_used(key_id: str) -> None:
    """Met a jour last_used_at, au plus une ecriture disque par cle toutes les 600 s.
    N'ecrit rien si la cle n'existe plus (jamais de resurrection)."""
    now = _clock()
    with _LOCK:
        last = _LAST_FLUSH.get(key_id)
        if last is not None and now - last < _FLUSH_INTERVAL:
            return
        keys = _load()
        entry = keys.get(key_id)
        if entry is None:
            _LAST_FLUSH.pop(key_id, None)
            return
        entry["last_used_at"] = _now_iso()
        _save(keys)
        _LAST_FLUSH[key_id] = now
