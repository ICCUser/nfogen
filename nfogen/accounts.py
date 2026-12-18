"""Comptes administrateurs nommes (`NFOGEN_ACCOUNTS_FILE`), alternative a
l'unique `NFOGEN_API_TOKEN` partage.

Un seul role existe ("administrateur") : un compte nomme donne acces exactement
aux memes routes que le token. L'interet n'est pas une granularite de droits,
mais de pouvoir distinguer/revoquer un acces individuel sans toucher au
secret des autres.

Fichier JSON `{"identifiant": {"password": "<hash>", "totp_secret": ...,
"totp_last_step": ..., "recovery_codes": [...]}, ...}` -- jamais les mots de
passe en clair (PBKDF2-HMAC-SHA256). Relu a chaque authentification (pas de
cache). L'ancien format `{"identifiant": "<hash>"}` reste lisible et n'est
reecrit au nouveau format qu'a la premiere ecriture.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import os
import re
import secrets
import threading
import time
from datetime import datetime, timezone
from pathlib import Path

import pyotp
import segno

_USERNAME_RE = re.compile(r"^[A-Za-z0-9_-]+$")
_ALGO = "pbkdf2_sha256"
# Recommandation OWASP 2023 pour PBKDF2-HMAC-SHA256 (audit securite,
# 2026-09-09 -- l'ancienne valeur, 260_000, restait au-dessus du plancher
# historique mais sous l'etat de l'art courant). Le nombre d'iterations
# est stocke DANS chaque hash (voir hash_password()/verify_password()) :
# relever cette constante ne casse jamais les comptes deja crees, chacun
# continue a se verifier avec les iterations utilisees lors de sa
# creation.
_ITERATIONS = 600_000
_MIN_PASSWORD_LENGTH = 8

# Hash syntaxiquement valide mais qui ne correspond a aucun mot de passe reel :
# utilise par authenticate() pour un identifiant inconnu, afin de toujours
# executer un calcul PBKDF2 complet (cout constant, cf. authenticate()).
_ISSUER = "NFOGen.nfo"
_TOTP_INTERVAL = 30
_RECOVERY_ALPHABET = "ABCDEFGHJKMNPQRSTUVWXYZ23456789"
_RECOVERY_COUNT = 8

# Toute lecture-modification-ecriture du fichier passe sous ce verrou (sinon
# deux requetes concurrentes pourraient rejouer un meme code ou se perdre une
# ecriture).
_LOCK = threading.RLock()

_DUMMY_HASH = f"{_ALGO}${_ITERATIONS}${'a' * 32}${'0' * 64}"


class AccountsError(ValueError):
    """Erreur utilisateur (entree invalide) : a traduire en HTTP 400 cote API."""


def is_configured() -> bool:
    return bool(os.environ.get("NFOGEN_ACCOUNTS_FILE"))


def _path() -> Path:
    root = os.environ.get("NFOGEN_ACCOUNTS_FILE")
    if not root:
        raise AccountsError(
            "NFOGEN_ACCOUNTS_FILE n'est pas configuree : aucun compte administrateur ne peut etre gere."
        )
    return Path(root)


def _check_username(username: str) -> None:
    if not _USERNAME_RE.match(username or ""):
        raise AccountsError(
            f"Identifiant invalide : '{username}' (lettres/chiffres/'-'/'_' uniquement)."
        )


def hash_password(password: str) -> str:
    """`pbkdf2_sha256$<iterations>$<sel hex>$<hash hex>` -- sel aleatoire par mot de passe."""
    salt = secrets.token_hex(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), bytes.fromhex(salt), _ITERATIONS)
    return f"{_ALGO}${_ITERATIONS}${salt}${digest.hex()}"


def verify_password(password: str, hashed: str) -> bool:
    """Comparaison en temps constant (`hmac.compare_digest`)."""
    try:
        algo, iterations_s, salt, expected_hex = hashed.split("$")
        if algo != _ALGO:
            return False
        iterations = int(iterations_s)
    except (ValueError, AttributeError):
        return False
    digest = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), bytes.fromhex(salt), iterations)
    return hmac.compare_digest(digest.hex(), expected_hex)


def _normalize(entry) -> dict:
    """Ancien format (chaine = hash) -> dict ; jamais ecrit tel quel."""
    if isinstance(entry, str):
        return {"password": entry, "totp_secret": None, "totp_last_step": None, "recovery_codes": []}
    return {
        "password": entry.get("password", ""),
        "totp_secret": entry.get("totp_secret"),
        "totp_last_step": entry.get("totp_last_step"),
        "recovery_codes": list(entry.get("recovery_codes") or []),
    }


def _load() -> dict[str, dict]:
    path = _path()
    if not path.is_file():
        return {}
    raw = json.loads(path.read_text(encoding="utf-8"))
    return {name: _normalize(entry) for name, entry in raw.items()}


def _save(accounts: dict[str, dict]) -> None:
    """Ecriture atomique, fichier lisible par son seul proprietaire (0600) :
    les hachages ne doivent pas etre lisibles par les autres comptes locaux."""
    path = _path()
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        fh.write(json.dumps(accounts, indent=2, ensure_ascii=False))
    os.chmod(tmp, 0o600)
    os.replace(tmp, path)


def list_accounts() -> list[str]:
    """Identifiants existants, jamais les hachages."""
    return sorted(_load())


def list_accounts_info() -> list[dict]:
    return [
        {"username": name, "totp_enabled": bool(entry["totp_secret"])}
        for name, entry in sorted(_load().items())
    ]


def create_account(username: str, password: str) -> None:
    _check_username(username)
    if len(password) < _MIN_PASSWORD_LENGTH:
        raise AccountsError(
            f"Le mot de passe doit contenir au moins {_MIN_PASSWORD_LENGTH} caracteres."
        )
    with _LOCK:
        accounts = _load()
        if username in accounts:
            raise AccountsError(f"Le compte '{username}' existe deja.")
        accounts[username] = _normalize(hash_password(password))
        _save(accounts)


def delete_account(username: str) -> None:
    """Refuse de supprimer le dernier compte restant (verrouillage hors gestion)."""
    with _LOCK:
        accounts = _load()
        if username not in accounts:
            raise AccountsError(f"Compte inconnu : '{username}'.")
        if len(accounts) <= 1:
            raise AccountsError(
                "Impossible de supprimer le dernier compte administrateur restant."
            )
        del accounts[username]
        _save(accounts)


def authenticate(username: str, password: str) -> bool:
    """Compare toujours contre un hash (reel ou factice) meme si `username`
    n'existe pas : un retour anticipe sur compte inconnu creerait un ecart de
    temps de reponse mesurable, qui permettrait d'enumerer les comptes
    existants (cf. `_DUMMY_HASH`)."""
    if not is_configured():
        return False
    try:
        accounts = _load()
    except (json.JSONDecodeError, OSError):
        return False
    entry = accounts.get(username)
    hashed = entry["password"] if entry else _DUMMY_HASH
    return verify_password(password, hashed)


# --- second facteur ------------------------------------------------------------

def _get(accounts: dict[str, dict], username: str) -> dict:
    if username not in accounts:
        raise AccountsError(f"Compte inconnu : '{username}'.")
    return accounts[username]


def _hash_code(code: str) -> str:
    return hashlib.sha256(code.encode("utf-8")).hexdigest()


def _normalize_recovery(code: str) -> str:
    return re.sub(r"[\s-]", "", code or "").upper()


def _generate_recovery_codes() -> list[str]:
    codes = []
    for _ in range(_RECOVERY_COUNT):
        raw = "".join(secrets.choice(_RECOVERY_ALPHABET) for _ in range(10))
        codes.append(f"{raw[:5]}-{raw[5:]}")
    return codes


def _check_totp(secret: str, code: str, last_step: int | None) -> int | None:
    """Pas TOTP accepte (tolerance +-1) et strictement posterieur au dernier
    pas consomme (anti-rejeu), ou None."""
    code = re.sub(r"\s+", "", code or "")
    # hmac.compare_digest leve TypeError sur une chaine non ASCII : on refuse
    # tout ce qui n'est pas 6 chiffres ASCII avant de comparer.
    if not (code.isascii() and code.isdigit()):
        return None
    t = pyotp.TOTP(secret, interval=_TOTP_INTERVAL)
    now = time.time()
    base = t.timecode(datetime.fromtimestamp(now, timezone.utc))
    for offset in (-1, 0, 1):
        step = base + offset
        if hmac.compare_digest(t.at(now + offset * _TOTP_INTERVAL), code) and (
            last_step is None or step > last_step
        ):
            return step
    return None


def has_totp(username: str) -> bool:
    return bool(_get(_load(), username)["totp_secret"])


def new_totp_secret() -> str:
    return pyotp.random_base32()


def totp_provisioning(username: str, secret: str) -> tuple[str, str]:
    """`(otpauth_uri, qr_data_uri)` -- QR en SVG, genere cote serveur."""
    _get(_load(), username)
    uri = pyotp.TOTP(secret, interval=_TOTP_INTERVAL).provisioning_uri(
        name=username, issuer_name=_ISSUER
    )
    qr = segno.make(uri, error="m").svg_data_uri(scale=5, dark="#0e1512", light="#ffffff")
    return uri, qr


def enroll_totp(username: str, secret: str, code: str) -> list[str] | None:
    """Active le TOTP si `code` est valide pour `secret` ; renvoie les codes de
    secours en clair (seule fois ou ils sont visibles), sinon None sans ecrire."""
    with _LOCK:
        accounts = _load()
        entry = _get(accounts, username)
        step = _check_totp(secret, code, None)
        if step is None:
            return None
        codes = _generate_recovery_codes()
        entry["totp_secret"] = secret
        entry["totp_last_step"] = step
        entry["recovery_codes"] = [_hash_code(_normalize_recovery(c)) for c in codes]
        _save(accounts)
        return codes


def verify_second_factor(username: str, code: str, *, allow_recovery: bool = True) -> bool:
    """Valide un code TOTP ou (si autorise) un code de secours, et le consomme."""
    with _LOCK:
        try:
            accounts = _load()
        except (json.JSONDecodeError, OSError):
            return False
        entry = accounts.get(username)
        if not entry or not entry["totp_secret"] or not (code or "").strip():
            return False
        step = _check_totp(entry["totp_secret"], code, entry["totp_last_step"])
        if step is not None:
            entry["totp_last_step"] = step
            _save(accounts)
            return True
        if allow_recovery and code.isascii():
            digest = _hash_code(_normalize_recovery(code))
            for stored in entry["recovery_codes"]:
                if hmac.compare_digest(stored, digest):
                    entry["recovery_codes"] = [c for c in entry["recovery_codes"] if c != stored]
                    _save(accounts)
                    return True
        return False


def reset_totp(username: str) -> None:
    with _LOCK:
        accounts = _load()
        entry = _get(accounts, username)
        entry["totp_secret"] = None
        entry["totp_last_step"] = None
        entry["recovery_codes"] = []
        _save(accounts)


def regenerate_recovery_codes(username: str) -> list[str]:
    with _LOCK:
        accounts = _load()
        entry = _get(accounts, username)
        codes = _generate_recovery_codes()
        entry["recovery_codes"] = [_hash_code(_normalize_recovery(c)) for c in codes]
        _save(accounts)
        return codes
