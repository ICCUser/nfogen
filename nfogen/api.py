"""Service HTTP (FastAPI) pour la generation automatisee de NFO.

Lancer : nfogen serve (ou directement : uvicorn nfogen.api:app --host 0.0.0.0 --port 8000)

Variables d'environnement (toutes optionnelles ; details dans README.md) :
    NFOGEN_API_TOKEN                      token partage, Bearer seulement (appels automatiques)
    NFOGEN_ACCOUNTS_FILE                  comptes nommes (connexion web : mot de passe + TOTP)
    NFOGEN_API_KEYS_FILE                  cles API nommees (Bearer ; defaut : api_keys.json a cote des comptes)
    NFOGEN_REQUIRE_AUTH_FOR_GENERATE       "1" pour proteger aussi /generate*
    NFOGEN_CORS_ORIGINS                   origines cross-origin autorisees
    NFOGEN_MAX_UPLOAD_MB                  plafond de taille d'upload
    NFOGEN_GENERATE_RATE_LIMIT_PER_MINUTE plafond de requetes/min par IP sur /generate*
    NFOGEN_PROFILES_DIR                   dossier de profils utilisateur
    NFOGEN_FRONTEND_DIST                  sert aussi le frontend build
    NFOGEN_LOG_LEVEL                      niveau de logging (defaut INFO)
    NFOGEN_SESSION_IDLE_TIMEOUT_MINUTES   expiration de session par inactivite (defaut 1440)
    NFOGEN_SESSION_MAX_LIFETIME_HOURS     duree de vie absolue d'une session (defaut 168)
    NFOGEN_COOKIE_SECURE / NFOGEN_COOKIE_SAMESITE

Routes :
    GET  /health
    GET  /profiles
    POST /generate, /generate/json, /propose-name         (proteges par require_token_for_generate)
    GET  /auth/status ; POST /logout
    POST /login (mot de passe) -> /login/totp, ou /login/totp/setup + /login/totp/confirm (enrolement)
    GET/POST /accounts ; DELETE /accounts/{username} ; POST /accounts/{username}/reset-totp
    POST /account/recovery-codes                          (/accounts* et /account/* : session web seule)
    GET/POST /api-keys ; POST /api-keys/{id}/revoke       (session web seule, TOTP frais pour creer/revoquer)
    GET/PUT/DELETE /profiles/store/{name} ; /export ; /import
"""
from __future__ import annotations

import base64
import binascii
import csv
import hmac
import io
import json
import logging
import os
import secrets
import tempfile
import threading
import time
from dataclasses import asdict, replace
from pathlib import Path
from typing import Any, Literal, NamedTuple, Optional

from fastapi import Cookie, Depends, FastAPI, File, Form, Header, HTTPException, Query, Request, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, PlainTextResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from . import __version__, accounts, api_keys, conformity, db, engine, profile_store, slots, task_manager, tracker_pacer
from .accounts import AccountsError
from .api_keys import ApiKeysError
from .profile_store import ProfileStoreError
from .quality import parse_release_name
from .tracker_pacer import TrackerBusy

# GapScan : extra optionnel (pip install nfogen[gapscan]), pas une
# dependance dure de l'API -- une install nfogen[api] seule (sans httpx)
# doit continuer a demarrer normalement, /gapscan/* renvoie alors 501.
try:
    from . import (
        arr_webhook,
        commit_job_runner,
        dashboard,
        gapscan,
        gapscan_config_store,
        gapscan_library,
        gapscan_runner,
        integrity_job_runner,
        library_inventory_store,
        library_sync_runner,
        mediainfo_cache,
        mediainfo_scan_runner,
        on_tracker,
        seed_match_job_runner,
        stage_seed_job_runner,
        staged_seed_service,
        tracker_profile,
        upload_history_store,
        upload_prep,
        upload_preview_job_runner,
    )
    from .qbittorrent_client import QBittorrentClient, QBittorrentError
    from .radarr_client import RadarrClient, RadarrError
    from .sonarr_client import SonarrClient, SonarrError
    from .torznab_client import TorznabClient, TorznabError

    _GAPSCAN_AVAILABLE = True
except ImportError:
    _GAPSCAN_AVAILABLE = False

logger = logging.getLogger("nfogen.api")

_LOG_LEVEL = os.environ.get("NFOGEN_LOG_LEVEL", "INFO").upper()
if not logging.getLogger().handlers:
    logging.basicConfig(
        level=getattr(logging, _LOG_LEVEL, logging.INFO),
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
logging.getLogger("nfogen").setLevel(getattr(logging, _LOG_LEVEL, logging.INFO))
# httpx journalise chaque requete en INFO avec l'URL complete, donc les cles
# passees en parametre (?apikey= Torznab/C411, ?api_key= TMDB) : jamais en
# dessous de WARNING, quel que soit NFOGEN_LOG_LEVEL.
for _noisy in ("httpx", "httpcore"):
    logging.getLogger(_noisy).setLevel(logging.WARNING)

_API_TOKEN = os.environ.get("NFOGEN_API_TOKEN")
# Secret dedie au webhook Radarr/Sonarr (mot de passe HTTP Basic). N'ouvre
# QUE /webhooks/* ; vide ou absent : webhook desactive (503).
_WEBHOOK_SECRET = os.environ.get("NFOGEN_WEBHOOK_SECRET") or None
_WEBHOOK_MAX_BYTES = 1024 * 1024
_CORS_ORIGINS = [o.strip() for o in os.environ.get("NFOGEN_CORS_ORIGINS", "").split(",") if o.strip()]
_max_upload_mb = os.environ.get("NFOGEN_MAX_UPLOAD_MB")
_MAX_UPLOAD_BYTES = int(_max_upload_mb) * 1024 * 1024 if _max_upload_mb else None
_UPLOAD_CHUNK_BYTES = 4 * 1024 * 1024
_REQUIRE_AUTH_FOR_GENERATE = os.environ.get("NFOGEN_REQUIRE_AUTH_FOR_GENERATE", "0") == "1"
_generate_rate_limit = os.environ.get("NFOGEN_GENERATE_RATE_LIMIT_PER_MINUTE")
_GENERATE_RATE_LIMIT_PER_MINUTE = int(_generate_rate_limit) if _generate_rate_limit else None
_GENERATE_RATE_WINDOW_SECONDS = 60.0
_TRUST_PROXY_HEADERS = os.environ.get("NFOGEN_TRUST_PROXY_HEADERS", "0") == "1"
# Cache local de l'inventaire Bibliotheque (voir library_sync_runner.py,
# GAPSCAN.md) : intervalle de synchro en tache de fond, defaut 15 min.
_LIBRARY_SYNC_INTERVAL_SECONDS = float(os.environ.get("NFOGEN_LIBRARY_SYNC_INTERVAL_SECONDS", "900"))


class _Session(NamedTuple):
    """`identity` : compte nomme (toute session web passe par mot de passe + TOTP)."""

    identity: str
    created_at: float
    last_seen: float


_SESSIONS: dict[str, _Session] = {}
_SESSION_COOKIE_NAME = "nfogen_session"
_SESSION_IDLE_TIMEOUT_SECONDS = float(os.environ.get("NFOGEN_SESSION_IDLE_TIMEOUT_MINUTES", "1440")) * 60
_SESSION_MAX_LIFETIME_SECONDS = float(os.environ.get("NFOGEN_SESSION_MAX_LIFETIME_HOURS", "168")) * 3600


def _session_expired(session: _Session, now: float) -> bool:
    return (
        now - session.last_seen > _SESSION_IDLE_TIMEOUT_SECONDS
        or now - session.created_at > _SESSION_MAX_LIFETIME_SECONDS
    )


def _session_identity(session_cookie: Optional[str]) -> Optional[str]:
    """Compte de la session si elle existe et n'a pas expire (rafraichit son
    activite), sinon None."""
    if session_cookie is None:
        return None
    session = _SESSIONS.get(session_cookie)
    if session is None:
        return None
    now = time.monotonic()
    if _session_expired(session, now):
        del _SESSIONS[session_cookie]
        return None
    _SESSIONS[session_cookie] = session._replace(last_seen=now)
    return session.identity


def _touch_session(session_cookie: Optional[str]) -> bool:
    """Vrai si la session existe et n'a pas expire ; rafraichit son activite."""
    return _session_identity(session_cookie) is not None


def _revoke_sessions(username: str) -> None:
    for session_id, session in list(_SESSIONS.items()):
        if session.identity == username:
            del _SESSIONS[session_id]


class _Challenge(NamedTuple):
    """Etape intermediaire de connexion : mot de passe verifie, second facteur
    attendu. `step` : "totp" (compte enrole) ou "totp_setup" (enrolement) ;
    `pending_secret` : secret TOTP propose a l'enrolement, pas encore ecrit."""

    username: str
    step: str
    created_at: float
    pending_secret: Optional[str]


_CHALLENGES: dict[str, _Challenge] = {}
_CHALLENGE_TTL_SECONDS = 300
# Serialise les etapes TOTP : verification + ouverture de session + retrait du
# challenge doivent etre atomiques (usage unique, pas de double enrolement).
_CHALLENGES_LOCK = threading.Lock()


def _challenge_expired(challenge: _Challenge, now: float) -> bool:
    return now - challenge.created_at > _CHALLENGE_TTL_SECONDS


def _drop_challenges(username: str) -> None:
    for challenge_id, challenge in list(_CHALLENGES.items()):
        if challenge.username == username:
            _CHALLENGES.pop(challenge_id, None)


class _LoginAttempts(NamedTuple):
    failures: int
    locked_until: float
    last_attempt: float


_LOGIN_ATTEMPTS: dict[str, _LoginAttempts] = {}
_MAX_LOGIN_ATTEMPTS = 5
_LOGIN_LOCKOUT_SECONDS = 30.0
_LOGIN_ATTEMPTS_TTL_SECONDS = 3600.0

_GENERATE_REQUEST_LOG: dict[str, list[float]] = {}

_SWEEP_INTERVAL_SECONDS = 300.0
_last_sweep = 0.0


def _sweep_stale_entries() -> None:
    """Purge sessions/challenges/tentatives/IP expirees, au plus une fois toutes les 5 min."""
    global _last_sweep
    now = time.monotonic()
    if now - _last_sweep < _SWEEP_INTERVAL_SECONDS:
        return
    _last_sweep = now
    for session_id, session in list(_SESSIONS.items()):
        if _session_expired(session, now):
            del _SESSIONS[session_id]
    # Sous le verrou : ne pas retirer un challenge qu'une verification TOTP en
    # cours tient (le code serait consomme sans qu'aucune session soit posee).
    with _CHALLENGES_LOCK:
        for challenge_id, challenge in list(_CHALLENGES.items()):
            if _challenge_expired(challenge, now):
                _CHALLENGES.pop(challenge_id, None)
    for key, attempt in list(_LOGIN_ATTEMPTS.items()):
        if now - attempt.last_attempt > _LOGIN_ATTEMPTS_TTL_SECONDS:
            del _LOGIN_ATTEMPTS[key]
    for ip, timestamps in list(_GENERATE_REQUEST_LOG.items()):
        fresh = [t for t in timestamps if now - t <= _GENERATE_RATE_WINDOW_SECONDS]
        if fresh:
            _GENERATE_REQUEST_LOG[ip] = fresh
        else:
            del _GENERATE_REQUEST_LOG[ip]


_COOKIE_SECURE = os.environ.get("NFOGEN_COOKIE_SECURE", "0") == "1"
_COOKIE_SAMESITE = os.environ.get("NFOGEN_COOKIE_SAMESITE", "lax")


def _admin_auth_configured() -> bool:
    return _API_TOKEN is not None or accounts.is_configured()


def _accounts_exist() -> bool:
    """Au moins un compte nomme existe (sans en divulguer les noms)."""
    if not accounts.is_configured():
        return False
    try:
        return bool(accounts.list_accounts())
    except AccountsError:
        return False


def _accounts_bootstrap_available() -> bool:
    """Vrai si le tout premier compte peut etre cree sans authentification."""
    if _API_TOKEN is not None or not accounts.is_configured():
        return False
    try:
        return not accounts.list_accounts()
    except AccountsError:
        return False


_store_protected = _admin_auth_configured()
_generate_protected = _store_protected and _REQUIRE_AUTH_FOR_GENERATE
# Chemin seul (jamais le contenu), sans creer le dossier a l'import.
_db_path_label = str(db.data_dir_path() / "nfogen.db")
print(
    f"[nfogen] base={_db_path_label} | "
    f"NFOGEN_API_TOKEN={'definie' if _API_TOKEN is not None else 'absente'} | "
    f"NFOGEN_ACCOUNTS_FILE={'definie' if accounts.is_configured() else 'absente'} | "
    f"cles API={'actives' if api_keys.is_configured() else 'inactives'} | "
    f"NFOGEN_REQUIRE_AUTH_FOR_GENERATE={_REQUIRE_AUTH_FOR_GENERATE} -> "
    f"generation : {'protegee' if _generate_protected else 'ouverte a tous'} | "
    f"gestion de profils : {'protegee' if _store_protected else 'ouverte a tous'}",
    flush=True,
)

app = FastAPI(
    title="nfogen",
    version=__version__,
    description="Generation de fichiers NFO basee sur des profils.",
)

if _CORS_ORIGINS:
    app.add_middleware(
        CORSMiddleware,
        allow_origins=_CORS_ORIGINS,
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )


@app.middleware("http")
async def _limit_upload_size(request: Request, call_next):
    """Rejette les requetes dont le Content-Length declare depasse le plafond."""
    if _MAX_UPLOAD_BYTES is not None:
        content_length = request.headers.get("content-length")
        if content_length and int(content_length) > _MAX_UPLOAD_BYTES:
            return PlainTextResponse(
                f"Corps de requete trop volumineux (max {_MAX_UPLOAD_BYTES // (1024 * 1024)} Mo).",
                status_code=413,
            )
    return await call_next(request)


def require_token(
    authorization: Optional[str] = Header(default=None),
    session_cookie: Optional[str] = Cookie(default=None, alias=_SESSION_COOKIE_NAME),
) -> None:
    """Protege une route via `Authorization: Bearer <token ou cle API nommee>`
    ou cookie de session."""
    _sweep_stale_entries()
    if not _admin_auth_configured():
        return
    if authorization is not None:
        prefix = "Bearer "
        if authorization.startswith(prefix):
            provided = authorization[len(prefix) :]
            if _API_TOKEN is not None and hmac.compare_digest(
                provided.encode("utf-8"), _API_TOKEN.encode("utf-8")
            ):
                return
            if api_keys.is_configured():
                key_id = api_keys.verify_key(provided)
                if key_id is not None:
                    try:
                        api_keys.mark_used(key_id)
                    except Exception:
                        # last_used_at est informatif : ne jamais refuser une cle valide
                        logger.warning("Cle API %s : last_used_at non mis a jour", key_id, exc_info=True)
                    return
    if _touch_session(session_cookie):
        return
    raise HTTPException(status_code=401, detail="Authentification invalide ou manquante.")


def require_session(
    session_cookie: Optional[str] = Cookie(default=None, alias=_SESSION_COOKIE_NAME),
) -> str:
    """Session web seule (le token Bearer ne suffit pas) ; renvoie le compte.
    Reserve a la gestion des comptes : une session est passee par le TOTP."""
    _sweep_stale_entries()
    identity = _session_identity(session_cookie)
    if identity is None:
        raise HTTPException(status_code=401, detail="Session web requise : connectez-vous avec un compte.")
    return identity


def require_token_for_generate(
    authorization: Optional[str] = Header(default=None),
    session_cookie: Optional[str] = Cookie(default=None, alias=_SESSION_COOKIE_NAME),
) -> None:
    """Protege /generate*, seulement si NFOGEN_REQUIRE_AUTH_FOR_GENERATE=1."""
    if not _REQUIRE_AUTH_FOR_GENERATE:
        return
    require_token(authorization=authorization, session_cookie=session_cookie)


def _client_ip(request: Request) -> str:
    """IP consideree comme celle du client, pour le rate-limit de /generate*
    et les journaux. Par defaut, l'IP TCP directe -- suffisant tant
    que nfogen encaisse les connexions directement. Derriere un reverse
    proxy (Caddy ajoute par scripts/install.sh via NFOGEN_DOMAIN/
    NFOGEN_LOCAL_TLS), cette IP directe est TOUJOURS celle du proxy : sans
    NFOGEN_TRUST_PROXY_HEADERS=1, tous les clients partageraient un seul
    quota. Active, on lit X-Forwarded-For et on ne retient QUE la valeur la
    plus a droite -- celle ajoutee par notre reverse proxy immediat, jamais
    falsifiable par le client (qui peut pre-remplir l'en-tete lui-meme avant
    que le proxy n'y ajoute sa propre valeur). Ne PAS activer sans reverse
    proxy devant l'API : n'importe quel client pourrait alors usurper l'IP
    de son choix via cet en-tete."""
    direct_ip = request.client.host if request.client is not None else "unknown"
    if not _TRUST_PROXY_HEADERS:
        return direct_ip
    forwarded = request.headers.get("x-forwarded-for")
    if not forwarded:
        return direct_ip
    return forwarded.rsplit(",", 1)[-1].strip() or direct_ip


def rate_limit_generate(request: Request) -> None:
    """Plafonne les requetes/minute par IP sur /generate*, si active."""
    if _GENERATE_RATE_LIMIT_PER_MINUTE is None:
        return
    _sweep_stale_entries()
    client_ip = _client_ip(request)
    now = time.monotonic()
    timestamps = _GENERATE_REQUEST_LOG.setdefault(client_ip, [])
    cutoff = now - _GENERATE_RATE_WINDOW_SECONDS
    while timestamps and timestamps[0] < cutoff:
        timestamps.pop(0)
    if len(timestamps) >= _GENERATE_RATE_LIMIT_PER_MINUTE:
        retry_after = max(1, int(_GENERATE_RATE_WINDOW_SECONDS - (now - timestamps[0])) + 1)
        raise HTTPException(
            status_code=429,
            detail=f"Trop de requetes de generation depuis cette adresse (max "
            f"{_GENERATE_RATE_LIMIT_PER_MINUTE}/min).",
            headers={"Retry-After": str(retry_after)},
        )
    timestamps.append(now)


def _login_throttle_key(username: str) -> str:
    """Verrou par identifiant (protege un compte cible, quelle que soit l'IP
    d'origine) ; partage par le mot de passe et le second facteur."""
    return f"user:{username}"


def _check_not_locked(key: str) -> None:
    attempt = _LOGIN_ATTEMPTS.get(key, _LoginAttempts(0, 0.0, 0.0))
    if attempt.locked_until > time.monotonic():
        raise HTTPException(status_code=429, detail="Trop de tentatives, reessayez plus tard.")


def _record_login_failure(key: str) -> None:
    attempt = _LOGIN_ATTEMPTS.get(key, _LoginAttempts(0, 0.0, 0.0))
    count = attempt.failures + 1
    now = time.monotonic()
    locked_until = now + _LOGIN_LOCKOUT_SECONDS if count >= _MAX_LOGIN_ATTEMPTS else 0.0
    _LOGIN_ATTEMPTS[key] = _LoginAttempts(count, locked_until, now)


def _record_login_success(key: str) -> None:
    _LOGIN_ATTEMPTS.pop(key, None)


def _open_session(response: Response, identity: str) -> None:
    """Pose le cookie de session httpOnly -- uniquement apres le second facteur."""
    session_id = secrets.token_urlsafe(32)
    now = time.monotonic()
    _SESSIONS[session_id] = _Session(identity=identity, created_at=now, last_seen=now)
    response.set_cookie(
        _SESSION_COOKIE_NAME,
        session_id,
        httponly=True,
        secure=_COOKIE_SECURE,
        samesite=_COOKIE_SAMESITE,
        path="/",
    )


_CHALLENGE_EXPIRED_DETAIL = "Étape de connexion expirée, recommencez."
_BAD_CODE_DETAIL = "Code de vérification invalide."


def _get_challenge(challenge_id: str, step: str) -> _Challenge:
    """Challenge valable pour cette etape, sinon 401 (inconnu, expire, ou
    emis pour l'autre etape : un challenge `totp` ne sert jamais a enroler)."""
    challenge = _CHALLENGES.get(challenge_id)
    if challenge is not None and _challenge_expired(challenge, time.monotonic()):
        _CHALLENGES.pop(challenge_id, None)
        challenge = None
    if challenge is None or challenge.step != step:
        raise HTTPException(status_code=401, detail=_CHALLENGE_EXPIRED_DETAIL)
    return challenge


def _refuse_if_enrolled(challenge_id: str, username: str) -> None:
    """Enrolement refuse si le compte a deja un TOTP (enrole entre-temps) :
    sinon le mot de passe seul suffirait a remplacer le second facteur."""
    if _run_accounts(accounts.has_totp, username):
        _CHALLENGES.pop(challenge_id, None)
        raise HTTPException(status_code=409, detail="Ce compte a deja un TOTP : reconnectez-vous.")


class LoginRequest(BaseModel):
    username: Optional[str] = None
    password: Optional[str] = None
    # Accepte seulement pour refuser explicitement l'ancienne connexion par token.
    token: Optional[str] = None


@app.post("/login")
def login(req: LoginRequest) -> dict[str, str]:
    """Etape 1 : verifie le mot de passe. N'ouvre PAS de session : renvoie un
    challenge pour l'etape TOTP (ou l'enrolement si le compte n'en a pas)."""
    _sweep_stale_entries()
    if req.token is not None:
        raise HTTPException(
            status_code=400, detail="La connexion web par token API n'existe plus : utilisez un compte."
        )
    if not req.username:
        raise HTTPException(status_code=400, detail="Fournir 'username' et 'password'.")
    key = _login_throttle_key(req.username)
    _check_not_locked(key)
    if not accounts.is_configured():
        raise HTTPException(
            status_code=400, detail="Comptes nommes non configures (NFOGEN_ACCOUNTS_FILE absente)."
        )
    if not accounts.authenticate(req.username, req.password or ""):
        _record_login_failure(key)
        raise HTTPException(status_code=401, detail="Identifiant ou mot de passe invalide.")
    # Pas de remise a zero du verrou ici : seule une session ouverte (second
    # facteur valide) l'efface, sinon le mot de passe permettrait d'enchainer
    # les essais de code TOTP sans fin.
    step = "totp" if _run_accounts(accounts.has_totp, req.username) else "totp_setup"
    challenge_id = secrets.token_urlsafe(32)
    _CHALLENGES[challenge_id] = _Challenge(
        username=req.username, step=step, created_at=time.monotonic(), pending_secret=None
    )
    return {"step": step, "challenge": challenge_id}


class TotpLoginRequest(BaseModel):
    challenge: str
    code: str = ""


class TotpSetupRequest(BaseModel):
    challenge: str


@app.post("/login/totp")
def login_totp(req: TotpLoginRequest, response: Response) -> dict[str, str]:
    """Etape 2 : code TOTP (ou code de secours) -> session."""
    _sweep_stale_entries()
    with _CHALLENGES_LOCK:
        challenge = _get_challenge(req.challenge, "totp")
        key = _login_throttle_key(challenge.username)
        _check_not_locked(key)
        if not accounts.verify_second_factor(challenge.username, req.code):
            _record_login_failure(key)
            raise HTTPException(status_code=401, detail=_BAD_CODE_DETAIL)
        _CHALLENGES.pop(req.challenge, None)
        _record_login_success(key)
        _open_session(response, challenge.username)
    return {"status": "ok"}


@app.post("/login/totp/setup")
def login_totp_setup(req: TotpSetupRequest) -> dict[str, str]:
    """Enrolement : propose un secret (garde dans le challenge, rien n'est
    ecrit avant la confirmation) ; rappeler renvoie le meme secret."""
    _sweep_stale_entries()
    with _CHALLENGES_LOCK:
        challenge = _get_challenge(req.challenge, "totp_setup")
        _refuse_if_enrolled(req.challenge, challenge.username)
        secret = challenge.pending_secret
        if secret is None:
            secret = accounts.new_totp_secret()
            _CHALLENGES[req.challenge] = challenge._replace(pending_secret=secret)
        otpauth_uri, qr_data_uri = _run_accounts(accounts.totp_provisioning, challenge.username, secret)
    return {"secret": secret, "otpauth_uri": otpauth_uri, "qr_data_uri": qr_data_uri}


@app.post("/login/totp/confirm")
def login_totp_confirm(req: TotpLoginRequest, response: Response) -> dict[str, list[str]]:
    """Enrolement : premier code valide -> TOTP ecrit, codes de secours
    (seule fois ou ils existent en clair), session."""
    _sweep_stale_entries()
    with _CHALLENGES_LOCK:
        challenge = _get_challenge(req.challenge, "totp_setup")
        _refuse_if_enrolled(req.challenge, challenge.username)
        if challenge.pending_secret is None:
            raise HTTPException(status_code=400, detail="Appelez d'abord /login/totp/setup.")
        key = _login_throttle_key(challenge.username)
        _check_not_locked(key)
        codes = _run_accounts(accounts.enroll_totp, challenge.username, challenge.pending_secret, req.code)
        if codes is None:
            _record_login_failure(key)
            raise HTTPException(status_code=401, detail=_BAD_CODE_DETAIL)
        _CHALLENGES.pop(req.challenge, None)
        _record_login_success(key)
        _open_session(response, challenge.username)
    return {"recovery_codes": codes}


@app.post("/logout")
def logout(
    response: Response,
    session_cookie: Optional[str] = Cookie(default=None, alias=_SESSION_COOKIE_NAME),
) -> dict[str, str]:
    if session_cookie is not None:
        _SESSIONS.pop(session_cookie, None)
    response.delete_cookie(_SESSION_COOKIE_NAME, path="/")
    return {"status": "ok"}


@app.get("/auth/status")
def auth_status(
    session_cookie: Optional[str] = Cookie(default=None, alias=_SESSION_COOKIE_NAME),
) -> dict[str, Any]:
    """Etat d'authentification (jamais de secret) : utilise par le frontend."""
    auth_required = _admin_auth_configured()
    username = _session_identity(session_cookie)
    return {
        "auth_required": auth_required,
        "authenticated": not auth_required or username is not None,
        "username": username,
        "accounts_login_enabled": accounts.is_configured(),
        "accounts_bootstrap_available": _accounts_bootstrap_available(),
        "accounts_exist": _accounts_exist(),
    }


def _run_accounts(fn: Any, *args: Any, **kwargs: Any) -> Any:
    try:
        return fn(*args, **kwargs)
    except AccountsError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        logger.exception("Erreur inattendue pendant la gestion d'un compte")
        raise HTTPException(status_code=500, detail="Erreur interne du serveur.") from exc


@app.get("/accounts")
def list_accounts_route(_identity: str = Depends(require_session)) -> list[dict[str, Any]]:
    return _run_accounts(accounts.list_accounts_info)


class AccountCreateRequest(BaseModel):
    username: str
    password: str


# Verrou anti-course sur l'amorcage du premier compte (deux POST /accounts
# concurrents ne doivent pas pouvoir tous deux passer le controle "aucun
# compte n'existe encore").
_ACCOUNTS_BOOTSTRAP_LOCK = threading.Lock()


@app.post("/accounts")
def create_account_route(
    req: AccountCreateRequest,
    session_cookie: Optional[str] = Cookie(default=None, alias=_SESSION_COOKIE_NAME),
) -> dict[str, str]:
    """Cree un compte (TOTP a enroler a sa premiere connexion) ; ouvert sans
    session uniquement pour le tout premier, et n'ouvre jamais de session."""
    with _ACCOUNTS_BOOTSTRAP_LOCK:
        bootstrap = _API_TOKEN is None and not _run_accounts(accounts.list_accounts)
        if not bootstrap:
            require_session(session_cookie=session_cookie)
        _run_accounts(accounts.create_account, req.username, req.password)
    return {"status": "ok"}


@app.delete("/accounts/{username}")
def delete_account_route(username: str, _identity: str = Depends(require_session)) -> dict[str, str]:
    """Supprime un compte et revoque immediatement ses sessions actives."""
    _run_accounts(accounts.delete_account, username)
    _revoke_sessions(username)
    with _CHALLENGES_LOCK:
        _drop_challenges(username)
    n = _run_api_keys(api_keys.revoke_keys_created_by, username)
    if n:
        logger.info("Compte %s supprimé : %d clé(s) API révoquée(s)", username, n)
    return {"status": "ok"}


class FreshCodeRequest(BaseModel):
    code: str = ""


def _require_fresh_totp(identity: str, code: str) -> None:
    """Action sensible : code TOTP courant du compte connecte (pas de code de
    secours), meme anti-rejeu et meme verrou que la connexion ; sinon 403."""
    key = _login_throttle_key(identity)
    _check_not_locked(key)
    if not accounts.verify_second_factor(identity, code, allow_recovery=False):
        _record_login_failure(key)
        raise HTTPException(status_code=403, detail=_BAD_CODE_DETAIL)
    _record_login_success(key)


@app.post("/accounts/{username}/reset-totp")
def reset_totp_route(
    username: str, req: FreshCodeRequest, identity: str = Depends(require_session)
) -> dict[str, str]:
    """Efface le TOTP et les codes de secours d'un compte, revoque ses
    sessions : il re-enrolera a sa prochaine connexion."""
    _require_fresh_totp(identity, req.code)
    _run_accounts(accounts.reset_totp, username)
    _revoke_sessions(username)
    with _CHALLENGES_LOCK:
        _drop_challenges(username)
    return {"status": "ok"}


@app.post("/account/recovery-codes")
def regenerate_recovery_codes_route(
    req: FreshCodeRequest, identity: str = Depends(require_session)
) -> dict[str, list[str]]:
    """Nouveaux codes de secours du compte connecte (les anciens sont invalides)."""
    _require_fresh_totp(identity, req.code)
    return {"recovery_codes": _run_accounts(accounts.regenerate_recovery_codes, identity)}


def _run_api_keys(fn: Any, *args: Any, **kwargs: Any) -> Any:
    try:
        return fn(*args, **kwargs)
    except ApiKeysError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except KeyError as exc:
        raise HTTPException(status_code=404, detail="Clé API introuvable.") from exc
    except Exception as exc:
        logger.exception("Erreur inattendue pendant la gestion des cles API")
        raise HTTPException(status_code=500, detail="Erreur interne du serveur.") from exc


@app.get("/api-keys")
def list_api_keys_route(_identity: str = Depends(require_session)) -> dict[str, Any]:
    configured = api_keys.is_configured()
    return {
        "configured": configured,
        "keys": _run_api_keys(api_keys.list_keys) if configured else [],
        "env_token": _API_TOKEN is not None,
    }


class ApiKeyCreateRequest(BaseModel):
    name: str = ""
    code: str = ""


@app.post("/api-keys")
def create_api_key_route(
    req: ApiKeyCreateRequest, identity: str = Depends(require_session)
) -> dict[str, Any]:
    """Cree une cle API nommee ; le secret n'est renvoye qu'ici, une seule fois."""
    _require_fresh_totp(identity, req.code)
    info, secret = _run_api_keys(api_keys.create_key, req.name, identity)
    logger.info("Cle API creee : %s (id %s) par %s", info["name"], info["id"], identity)
    return {"key": info, "secret": secret}


@app.post("/api-keys/{key_id}/revoke")
def revoke_api_key_route(
    key_id: str, req: FreshCodeRequest, identity: str = Depends(require_session)
) -> dict[str, str]:
    _require_fresh_totp(identity, req.code)
    info = _run_api_keys(api_keys.revoke_key, key_id)
    logger.info("Cle API revoquee : %s (id %s) par %s", info["name"], info["id"], identity)
    return {"status": "ok"}


def _run_propose(**kwargs: Any) -> Any:
    try:
        return engine.propose_release_name(**kwargs)
    except (ValueError, KeyError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        logger.exception("Erreur inattendue pendant la proposition de nom")
        raise HTTPException(status_code=500, detail="Erreur interne du serveur.") from exc


def _run_generate(**kwargs: Any) -> str:
    try:
        return engine.generate(**kwargs)
    except (ValueError, KeyError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        logger.exception("Erreur inattendue pendant la generation du NFO")
        raise HTTPException(status_code=500, detail="Erreur interne du serveur.") from exc


def _run_store(fn: Any, *args: Any, **kwargs: Any) -> Any:
    try:
        return fn(*args, **kwargs)
    except ProfileStoreError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        logger.exception("Erreur inattendue pendant la gestion d'un profil")
        raise HTTPException(status_code=500, detail="Erreur interne du serveur.") from exc


@app.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok"}


@app.get("/profiles")
def profiles() -> dict[str, list[str]]:
    return engine.list_available()


class JsonRequest(BaseModel):
    category: str
    profile: str = "c411"
    data: dict[str, Any] = {}
    options: dict[str, Any] = {}


def _header_safe(value: str) -> str:
    """Retire caracteres de controle/guillemets/antislash avant usage dans un en-tete HTTP."""
    return "".join(c for c in value if ord(c) >= 0x20 and c != "\x7f" and c not in '"\\')


def _filename(category: str, data: dict, declared_by_profile: str | None) -> str:
    if declared_by_profile:
        name = declared_by_profile
    else:
        base = data.get("title") or data.get("album") or category
        safe = "".join(c if c.isalnum() or c in "-._ " else "_" for c in str(base)).strip()
        name = f"{safe or category}.nfo"
    return _header_safe(name)


@app.post("/generate/json", dependencies=[Depends(require_token_for_generate), Depends(rate_limit_generate)])
def generate_json(req: JsonRequest, download: bool = Query(False)) -> Any:
    warnings: list[str] = []
    filename: list[str] = []
    nfo = _run_generate(
        category=req.category,
        profile=req.profile,
        data=req.data,
        options=req.options,
        warnings=warnings,
        filename=filename,
    )
    headers = {}
    if warnings:
        headers["X-Nfogen-Warnings"] = " | ".join(warnings)
    if download:
        name = _filename(req.category, req.data, filename[0] if filename else None)
        headers["Content-Disposition"] = f'attachment; filename="{name}"'
    return PlainTextResponse(nfo, headers=headers)


class NameProposalRequest(BaseModel):
    category: str
    profile: str = "c411"
    filenames: list[str] = []
    title_hints: Optional[list[Optional[str]]] = None


@app.post("/propose-name", dependencies=[Depends(require_token_for_generate), Depends(rate_limit_generate)])
def propose_name(req: NameProposalRequest) -> dict[str, Any]:
    proposal = _run_propose(
        category=req.category,
        profile=req.profile,
        filenames=req.filenames,
        title_hints=req.title_hints,
    )
    return {"name": proposal.name, "fields": proposal.fields, "warnings": proposal.warnings}


@app.post("/generate", dependencies=[Depends(require_token_for_generate), Depends(rate_limit_generate)])
async def generate_upload(
    category: Optional[str] = Form(None),
    profile: str = Form("c411"),
    data: str = Form("{}"),
    options: str = Form("{}"),
    files: list[UploadFile] = File(default_factory=list),
    download: bool = Query(False),
) -> Any:
    try:
        extra = json.loads(data or "{}")
        opts = json.loads(options or "{}")
    except json.JSONDecodeError as exc:
        raise HTTPException(status_code=400, detail=f"JSON invalide : {exc}") from exc

    with tempfile.TemporaryDirectory() as tmp:
        tmp_path = Path(tmp)
        saved: list[Path] = []
        total_written = 0
        for index, up in enumerate(files):
            # Path("..").name == ".." (pas ""), donc un fichier uploade nomme
            # ".." ecrirait dans le parent du dossier temporaire sans ce garde-fou.
            candidate_name = Path(up.filename or "").name
            if not candidate_name or candidate_name in (".", ".."):
                candidate_name = f"upload_{index}.bin"
            dest = tmp_path / candidate_name
            with dest.open("wb") as out:
                while chunk := await up.read(_UPLOAD_CHUNK_BYTES):
                    total_written += len(chunk)
                    if _MAX_UPLOAD_BYTES is not None and total_written > _MAX_UPLOAD_BYTES:
                        raise HTTPException(
                            status_code=413,
                            detail=f"Corps de requete trop volumineux "
                            f"(max {_MAX_UPLOAD_BYTES // (1024 * 1024)} Mo).",
                        )
                    out.write(chunk)
            saved.append(dest)

        source = None if not saved else (saved[0] if len(saved) == 1 else tmp_path)

        warnings: list[str] = []
        filename: list[str] = []
        nfo = _run_generate(
            category=category,
            profile=profile,
            source=source,
            data=extra,
            options=opts,
            warnings=warnings,
            filename=filename,
        )

    headers = {}
    if warnings:
        headers["X-Nfogen-Warnings"] = " | ".join(warnings)
    if download:
        name = _filename(category or "release", extra, filename[0] if filename else None)
        headers["Content-Disposition"] = f'attachment; filename="{name}"'
    return PlainTextResponse(nfo, headers=headers)


class ProfileWriteRequest(BaseModel):
    rules: dict[str, Any] = {}
    templates: dict[str, str] = {}


@app.get("/profiles/store", dependencies=[Depends(require_token)])
def list_managed_profiles() -> list[str]:
    return _run_store(profile_store.list_profiles)


@app.get("/profiles/store/{name}", dependencies=[Depends(require_token)])
def read_managed_profile(name: str) -> dict[str, Any]:
    return _run_store(profile_store.read_profile, name)


@app.put("/profiles/store/{name}", dependencies=[Depends(require_token)])
def write_managed_profile(name: str, req: ProfileWriteRequest) -> dict[str, str]:
    _run_store(profile_store.write_profile, name, rules=req.rules, templates=req.templates)
    return {"status": "ok", "name": name}


@app.delete("/profiles/store/{name}", dependencies=[Depends(require_token)])
def delete_managed_profile(name: str) -> dict[str, str]:
    _run_store(profile_store.delete_profile, name)
    return {"status": "ok", "name": name}


@app.get("/profiles/store/{name}/export", dependencies=[Depends(require_token)])
def export_managed_profile(name: str) -> Response:
    content = _run_store(profile_store.export_profile_zip, name)
    return Response(
        content,
        media_type="application/zip",
        headers={"Content-Disposition": f'attachment; filename="{name}.zip"'},
    )


@app.post("/profiles/store/{name}/import", dependencies=[Depends(require_token)])
async def import_managed_profile(name: str, file: UploadFile = File(...)) -> dict[str, str]:
    chunks: list[bytes] = []
    total = 0
    while chunk := await file.read(_UPLOAD_CHUNK_BYTES):
        total += len(chunk)
        if _MAX_UPLOAD_BYTES is not None and total > _MAX_UPLOAD_BYTES:
            raise HTTPException(
                status_code=413,
                detail=f"Archive trop volumineuse (max {_MAX_UPLOAD_BYTES // (1024 * 1024)} Mo).",
            )
        chunks.append(chunk)
    content = b"".join(chunks)
    _run_store(profile_store.import_profile_zip, name, content)
    return {"status": "ok", "name": name}


# --------------------------------------------------------------------------- #
# GapScan (voir GAPSCAN.md) : compare la bibliotheque locale (Sonarr/Radarr)
# au catalogue C411 pour identifier des candidats a l'upload. Protege comme
# /profiles/store* (meme modele -- require_token). Configuration
# (URLs + cles Sonarr/Radarr/C411) geree par gapscan_config_store.py :
# document enregistre dans la base SQLite (modifiable a chaud via
# PUT /gapscan/config), repli sur les variables d'environnement historiques
# sinon. Contrairement a NFOGEN_API_TOKEN (jamais de PUT, boot-time
# uniquement), ce sont des identifiants SORTANTS vers des services tiers :
# l'admin doit pouvoir les changer sans redemarrer nfogen. Un seul scan a
# la fois (gapscan_runner.py), execute en tache de fond (peut prendre
# plusieurs minutes sur une grosse bibliotheque).
# --------------------------------------------------------------------------- #
def _require_gapscan_available() -> None:
    if not _GAPSCAN_AVAILABLE:
        raise HTTPException(
            status_code=501,
            detail="GapScan necessite l'extra optionnel : pip install nfogen[gapscan]",
        )


@app.on_event("startup")
def _recover_interrupted_tasks() -> None:
    """Reprise du registre des taches : celles restees `queued`/`running`
    d'un ancien processus passent a `interrupted`. S'execute avant la synchro
    Bibliotheque (declaree apres) et ne doit jamais empecher le demarrage."""
    try:
        task_manager.recover()
    except Exception as exc:
        # Type seul : le message pourrait contenir un chemin ou un secret.
        logger.warning(
            "Reprise des taches interrompues en echec (%s), demarrage poursuivi.",
            type(exc).__name__,
        )


@app.on_event("startup")
def _start_library_sync() -> None:
    """Demarre la synchro en tache de fond de l'inventaire Bibliotheque
    UNIQUEMENT si la base SQLite est utilisable -- sinon rien ne change :
    GET /gapscan/library continue de fonctionner en direct, exactement
    comme avant (voir library_inventory_store.py, "jamais
    bloquant"). Verifie empiriquement (2026-09-12) : TestClient(app) SANS
    `with` -- le patron utilise par toute la suite de tests existante --
    ne declenche PAS cet evenement, donc cet ajout n'affecte aucun test
    qui ne l'invoque pas explicitement."""
    if _GAPSCAN_AVAILABLE and library_inventory_store.is_configured():
        library_sync_runner.start(_LIBRARY_SYNC_INTERVAL_SECONDS)
        mediainfo_scan_runner.start()
        arr_webhook.start()
        staged_seed_service.start_scheduler()


# --------------------------------------------------------------------------- #
# Registre des taches de fond (voir task_manager.py)
# --------------------------------------------------------------------------- #
_NON_CANCELLABLE_TASK_KINDS = frozenset({"gapscan", "library_sync", "mediainfo_scan"})
_RUNNER_STATUS_RECONCILE = {
    "commit": "commit_job_runner",
    "integrity": "integrity_job_runner",
    "upload_preview": "upload_preview_job_runner",
    "seed_match": "seed_match_job_runner",
}


def _task_payload(task: dict[str, Any]) -> dict[str, Any]:
    payload = dict(task)
    payload["cancellable"] = (
        task["state"] in (task_manager.QUEUED, task_manager.RUNNING)
        and task["kind"] not in _NON_CANCELLABLE_TASK_KINDS
    )
    return payload


@app.get("/tasks", dependencies=[Depends(require_token)])
def list_tasks_route(recent: int = Query(50, ge=1, le=200)) -> dict[str, Any]:
    data = task_manager.list_tasks(recent=recent)
    return {
        "active": [_task_payload(t) for t in data["active"]],
        "queued": [_task_payload(t) for t in data["queued"]],
        "recent": [_task_payload(t) for t in data["recent"]],
        "pacers": tracker_pacer.all_status(),
    }


@app.get("/dashboard", dependencies=[Depends(require_token)])
def dashboard_route() -> dict[str, Any]:
    """Tableau de bord d'administration (voir nfogen/dashboard.py)."""
    _require_gapscan_available()
    return dashboard.build()


@app.post("/tasks/{task_id}/cancel", dependencies=[Depends(require_token)])
def cancel_task_route(task_id: str) -> dict[str, bool]:
    task = task_manager.get(task_id)
    if task is None:
        raise HTTPException(status_code=404, detail="Tâche introuvable ou déjà terminée.")
    if task["kind"] in _NON_CANCELLABLE_TASK_KINDS:
        raise HTTPException(status_code=409, detail="Cette tâche ne peut pas être annulée ici.")
    if not task_manager.cancel(task_id):
        raise HTTPException(status_code=404, detail="Tâche introuvable ou déjà terminée.")
    runner_name = _RUNNER_STATUS_RECONCILE.get(task["kind"])
    runner = globals().get(runner_name) if runner_name else None
    if runner is not None:
        try:
            runner.status(task_id)  # reconcilie l'etat metier avec le registre
        except Exception as exc:
            # Annulation deja enregistree : la reconciliation se refera au
            # prochain status(). Type seul (le message peut contenir un secret).
            logger.debug(
                "Reconciliation apres annulation de %s en echec : %s",
                task_id, type(exc).__name__,
            )
    return {"cancelled": True}


@app.get("/gapscan/config", dependencies=[Depends(require_token)])
def gapscan_config(profile: str = Query("c411")) -> dict[str, Any]:
    """Jamais les cles elles-memes, seulement si chaque service est
    configure (+ son URL, non sensible) -- meme principe que /auth/status
    pour NFOGEN_API_TOKEN."""
    _require_gapscan_available()
    return gapscan_config_store.status(profile)


class GapscanConfigWriteRequest(BaseModel):
    profile: str = "c411"
    tracker_api_key: Optional[str] = None
    tracker_base_url: Optional[str] = None
    tracker_announce_url: Optional[str] = None
    tracker_backup_announce_url: Optional[str] = None
    sonarr_url: Optional[str] = None
    sonarr_api_key: Optional[str] = None
    radarr_url: Optional[str] = None
    radarr_api_key: Optional[str] = None
    sonarr_path_mappings: Optional[dict[str, str]] = None
    radarr_path_mappings: Optional[dict[str, str]] = None
    staging_dir: Optional[str] = None
    qbittorrent_url: Optional[str] = None
    qbittorrent_username: Optional[str] = None
    qbittorrent_password: Optional[str] = None
    qbittorrent_verify_ssl: Optional[bool] = None
    tmdb_api_key: Optional[str] = None
    auto_seed: Optional[bool] = None


@app.put("/gapscan/config", dependencies=[Depends(require_token)])
def gapscan_config_write(req: GapscanConfigWriteRequest) -> dict[str, Any]:
    """Met a jour uniquement les champs fournis (les autres restent
    inchanges) -- voir gapscan_config_store.write()."""
    _require_gapscan_available()
    fields = req.model_dump()
    profile = fields.pop("profile")
    try:
        gapscan_config_store.write(profile=profile, **fields)
    except gapscan_config_store.GapscanConfigStoreError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return gapscan_config_store.status(profile)


def _min_request_interval(profile: str) -> float:
    """Voir tracker_profile.effective_min_request_interval."""
    return tracker_profile.effective_min_request_interval(profile)


def _build_gapscan_clients(profile: str) -> tuple[Any, Any, Any, dict[str, str], dict[str, str]]:
    """Construit les clients GapScan pour CE profil depuis
    gapscan_config_store (fichier ou environnement), plus les mappings de
    chemins configures (globaux, pas par profil). Leve ValueError (-> 400)
    si la configuration necessaire manque."""
    tracker_config = gapscan_config_store.effective_tracker(profile)
    if tracker_config is None:
        raise ValueError(
            f"Clé API du tracker '{profile}' non configurée "
            "(NFOGEN_C411_API_KEY si profile=c411, ou PUT /gapscan/config) : voir GAPSCAN.md."
        )
    tracker_key, tracker_base_url = tracker_config
    min_interval = _min_request_interval(profile)
    tracker_client = TorznabClient(
        tracker_key, base_url=tracker_base_url.rstrip("/") + "/api",
        pacer=tracker_pacer.for_profile(profile, min_interval),
    )

    sonarr_config = gapscan_config_store.effective_sonarr()
    sonarr = SonarrClient(*sonarr_config) if sonarr_config else None

    radarr_config = gapscan_config_store.effective_radarr()
    radarr = RadarrClient(*radarr_config) if radarr_config else None

    if sonarr is None and radarr is None:
        tracker_client.close()
        raise ValueError(
            "Aucune instance Sonarr ni Radarr configuree "
            "(NFOGEN_SONARR_URL/_API_KEY et/ou NFOGEN_RADARR_URL/_API_KEY, ou PUT /gapscan/config)."
        )
    return (
        tracker_client, sonarr, radarr,
        gapscan_config_store.effective_sonarr_path_mappings(),
        gapscan_config_store.effective_radarr_path_mappings(),
    )


class GapscanRunRequest(BaseModel):
    # Cles serialisees en JSON (voir gapscan.movie_key/series_key,
    # upload_history_store.key_str) -- transport opaque, decodees ci-dessous.
    selection: Optional[list[str]] = None


@app.post("/gapscan/run", dependencies=[Depends(require_token)])
def gapscan_run(
    incremental: bool = Query(False),
    only: Optional[str] = Query(None),
    profile: str = Query("c411"),
    req: GapscanRunRequest = GapscanRunRequest(),
) -> dict[str, str]:
    """`incremental=true` : reutilise les resultats du dernier scan pour les
    titres deja couverts et inchanges localement (au-dela de
    NFOGEN_GAPSCAN_INCREMENTAL_MAX_AGE_DAYS, reverifie quand meme -- C411
    retire/ajoute des torrents assez souvent). `only=movies`/`only=series` :
    ne scanne qu'une des deux bibliotheques, pour repartir la charge sur
    plusieurs sessions (limite C411 confirmee : 15 requetes/min). `profile` :
    quel tracker interroger (identifiants/reglages namespaces, voir
    gapscan_config_store.py/tracker_profile.py). `req.selection`
    (AUTOMATION.md, sous-projet 8, optionnel) : cles serialisees en JSON
    (voir gapscan.movie_key/series_key) -- decodees ici puis transmises
    telles quelles a gapscan_runner.start(). A priorite sur `only` (gere par
    run_gapscan lui-meme). Une cle mal formee (JSON invalide) -> 400 ; une
    cle bien formee mais ne correspondant a aucun item reel est simplement
    ignoree plus loin (jamais une erreur). Voir gapscan_runner.start()."""
    _require_gapscan_available()
    if only not in (None, "movies", "series"):
        raise HTTPException(status_code=400, detail="only doit valoir 'movies' ou 'series'.")
    selection: Optional[set[tuple]] = None
    if req.selection:
        try:
            selection = {tuple(json.loads(k)) for k in req.selection}
        except (json.JSONDecodeError, TypeError) as exc:
            raise HTTPException(status_code=400, detail=f"Clé de sélection invalide : {exc}") from exc
    try:
        tracker_client, sonarr, radarr, sonarr_path_mappings, radarr_path_mappings = (
            _build_gapscan_clients(profile)
        )
    except (ValueError, TorznabError, SonarrError, RadarrError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    # Bug reel trouve en audit (2026-08-27) : "au moins Sonarr OU Radarr
    # configure" (verifie par _build_gapscan_clients) ne suffit pas quand
    # `only` cible precisement celui qui MANQUE -- sans ce garde-fou, le
    # scan "reussissait" en silence avec 0 titre traite.
    if only == "movies" and radarr is None:
        tracker_client.close()
        if sonarr is not None:
            sonarr.close()
        raise HTTPException(
            status_code=400,
            detail="only=movies demande, mais Radarr n'est pas configure.",
        )
    if only == "series" and sonarr is None:
        tracker_client.close()
        if radarr is not None:
            radarr.close()
        raise HTTPException(
            status_code=400,
            detail="only=series demande, mais Sonarr n'est pas configure.",
        )

    max_age_days = float(os.environ.get("NFOGEN_GAPSCAN_INCREMENTAL_MAX_AGE_DAYS", "7"))
    max_age_seconds = max_age_days * 86400 if incremental else None
    started = gapscan_runner.start(
        tracker_client, radarr=radarr, sonarr=sonarr, incremental=incremental,
        only=only, max_age_seconds=max_age_seconds,
        sonarr_path_mappings=sonarr_path_mappings, radarr_path_mappings=radarr_path_mappings,
        selection=selection,
    )
    if not started:
        tracker_client.close()
        if sonarr is not None:
            sonarr.close()
        if radarr is not None:
            radarr.close()
        raise HTTPException(status_code=409, detail="Un scan GapScan est deja en cours.")
    return {"status": "started"}


@app.get("/gapscan/status", dependencies=[Depends(require_token)])
def gapscan_status() -> dict[str, Any]:
    _require_gapscan_available()
    return gapscan_runner.status()


@app.post("/gapscan/status/clear-log", dependencies=[Depends(require_token)])
def gapscan_clear_log() -> dict[str, str]:
    """Vide le journal en direct du scan (bouton "Vider les logs" cote
    frontend) -- ne touche a rien d'autre
    (statut, resultats)."""
    _require_gapscan_available()
    gapscan_runner.clear_log()
    return {"status": "cleared"}


@app.get("/gapscan/results", dependencies=[Depends(require_token)])
def gapscan_results(
    status: Optional[str] = Query(None),
    media_type: Optional[str] = Query(None),
    genre: Optional[str] = Query(None),
    page: int = Query(1, ge=1),
    page_size: int = Query(50, ge=1, le=500),
    profile: str = Query("c411"),
) -> dict[str, Any]:
    _require_gapscan_available()
    items = gapscan_runner.results(
        status_filter=status, media_type_filter=media_type, genre_filter=genre, profile=profile
    )
    total = len(items)
    start = (page - 1) * page_size
    page_items = items[start : start + page_size]
    serialized: list[dict[str, Any]] = []
    for r in page_items:
        d = asdict(r)
        d["genre"] = gapscan.genre_of(r, profile)
        serialized.append(d)
    return {"items": serialized, "total": total}


_CSV_COLUMNS = [
    "media_type", "title", "year", "season_number", "status", "genre",
    "imdb_id", "tmdb_id", "tvdb_id",
    "local_resolution", "local_source", "local_languages",
    "has_freeleech_alternative", "has_double_upload_window", "error",
]


@app.get("/gapscan/results/export.csv", dependencies=[Depends(require_token)])
def gapscan_results_export_csv(
    status: Optional[str] = Query(None),
    media_type: Optional[str] = Query(None),
    genre: Optional[str] = Query(None),
    profile: str = Query("c411"),
) -> Response:
    _require_gapscan_available()
    buffer = io.StringIO()
    writer = csv.writer(buffer)
    writer.writerow(_CSV_COLUMNS)
    for r in gapscan_runner.results(
        status_filter=status, media_type_filter=media_type, genre_filter=genre, profile=profile
    ):
        writer.writerow(
            [
                r.media_type, r.title, r.year, r.season_number, r.status.value,
                gapscan.genre_of(r, profile) or "",
                r.imdb_id, r.tmdb_id, r.tvdb_id,
                r.local_quality.resolution, r.local_quality.source,
                "+".join(r.local_quality.languages),
                r.has_freeleech_alternative, r.has_double_upload_window, r.error or "",
            ]
        )
    return Response(
        buffer.getvalue(),
        media_type="text/csv",
        headers={"Content-Disposition": 'attachment; filename="gapscan.csv"'},
    )


@app.get("/gapscan/library", dependencies=[Depends(require_token)])
def gapscan_library_endpoint(
    q: Optional[str] = Query(None),
    media_type: Optional[str] = Query(None),
    genre: Optional[str] = Query(None),
    tracker_genre: Optional[str] = Query(None),
    status: Optional[str] = Query(None),
    added_since_days: Optional[float] = Query(None),
    processed: Optional[bool] = Query(None),
    mediainfo: Optional[Literal["analyzed", "pending", "stale", "error"]] = Query(None),
    conformity_state: Optional[Literal["conforme", "non_conforme", "partiel", "inconnu"]] = Query(
        None, alias="conformity"
    ),
    sort: Optional[str] = Query(None),
    order: str = Query("asc"),
    page: int = Query(1, ge=1),
    page_size: int = Query(50, ge=1, le=500),
    profile: str = Query("c411"),
) -> dict[str, Any]:
    """Inventaire local Radarr/Sonarr, lu depuis le cache persistant local
    (voir library_inventory_store.py/library_sync_runner.py, AUTOMATION.md
    sous-projet 8) -- ZERO appel Radarr/Sonarr en fonctionnement normal.
    Si le cache n'a encore jamais ete rempli (tout premier demarrage, ou
    base SQLite inutilisable) : un appel live
    exceptionnel amorce/remplace le cache pour cette requete. La reponse
    inclut `synced_at`/`last_attempt_at`/`last_attempt_error` pour afficher
    la fraicheur des donnees cote frontend. `q` : recherche texte sur le
    titre (insensible a la casse, sous-chaine). `genre` : genres Radarr/
    Sonarr (LibraryItem.genres). `tracker_genre` : categorie C411 du
    dernier scan connu ("anime"/"documentaire", voir gapscan.genre_of) --
    DISTINCT de `genre`, les deux classifications restent independantes.
    `status` : statut du dernier scan connu (une valeur de GapStatus, ou
    "not_verified" pour les items jamais scannes, ou "upload_ready" pour
    slot libre, bat l'occupant et coexiste ensemble). `added_since_days` : ne
    garde que les items ajoutes il y a moins de N jours (ignore les items
    sans added_at connu). `processed` : filtre sur already_processed.
    `mediainfo` : etat de l'analyse MediaInfo de l'item (voir
    _apply_mediainfo_state ; aucun acces disque). `conformity` : verdict
    des regles techniques du profil (voir _apply_conformity ; aucun acces
    disque).
    `sort` : colonne de tri (`title`/`media_type`/`status`/`team`/
    `quality`/`added_at`/`size_bytes`, voir gapscan_library.sort_library_items)
    -- applique sur la liste deja filtree, AVANT pagination
    (le tri doit porter sur toute la bibliotheque,
    pas seulement la page affichee). `order` : `"asc"` (defaut) ou
    `"desc"`. `profile` : quel profil de tracker pour classer
    `tracker_genre` (fusion Bibliotheque/Scan : les deux pages faisaient doublon)."""
    _require_gapscan_available()
    cached = library_inventory_store.load()
    if cached is not None:
        items, synced_at = cached
    else:
        sonarr_config = gapscan_config_store.effective_sonarr()
        radarr_config = gapscan_config_store.effective_radarr()
        if sonarr_config is None and radarr_config is None:
            raise HTTPException(
                status_code=400,
                detail="Aucune instance Sonarr ni Radarr configuree "
                "(NFOGEN_SONARR_URL/_API_KEY et/ou NFOGEN_RADARR_URL/_API_KEY, ou PUT /gapscan/config).",
            )
        sonarr = SonarrClient(*sonarr_config) if sonarr_config else None
        radarr = RadarrClient(*radarr_config) if radarr_config else None
        try:
            items = library_sync_runner.sync_now(radarr=radarr, sonarr=sonarr)
        finally:
            if sonarr is not None:
                sonarr.close()
            if radarr is not None:
                radarr.close()
        if items is None:
            raise HTTPException(
                status_code=503,
                detail="Synchronisation de la Bibliothèque indisponible : "
                f"{library_sync_runner.last_attempt().last_attempt_error}",
            )
        synced_at = library_sync_runner.last_attempt().last_attempt_at

    # Statut tracker, chemins, seed_match : toujours depuis les resultats de
    # scan COURANTS, jamais depuis le cache -- celui-ci les fige a la
    # derniere synchro Radarr/Sonarr (toutes les 15 min), si bien qu'un scan
    # termine restait affiche "Non verifie" (bug reel, 2026-10-18). Aucun
    # appel Radarr/Sonarr ici, seulement une recherche par cle en memoire.
    scan_results = gapscan_runner.results()
    items = gapscan_library.apply_scan_results(items, scan_results, profile)
    # Le statut affiche est le verdict de slot (voir _apply_slots) : calcule
    # avant le filtre par statut.
    items = _apply_slots(items, scan_results, profile)
    items = _apply_on_tracker(items, scan_results)

    # Calcule sur le resultat COMPLET (avant filtre q/pagination) : sinon un
    # filtre actif masquerait des saisons pourtant concernees par un pack.
    season_packs = gapscan_library.detect_season_packs(items)

    if q:
        needle = q.strip().lower()
        items = [i for i in items if needle in i.title.lower()]
    if media_type is not None:
        items = [i for i in items if i.media_type == media_type]
    if genre is not None:
        items = [i for i in items if genre in i.genres]
    if tracker_genre is not None:
        items = [i for i in items if i.tracker_genre == tracker_genre]
    if status is not None:
        if status == "not_verified":
            items = [i for i in items if i.status is None]
        elif status == "upload_ready":
            items = [i for i in items if i.status in _UPLOAD_READY_VERDICTS]
        else:
            items = [i for i in items if i.status == status]
    if added_since_days is not None:
        cutoff = time.time() - added_since_days * 86400
        items = [i for i in items if i.added_at is not None and i.added_at >= cutoff]
    if processed is not None:
        items = [i for i in items if i.already_processed == processed]
    items = _apply_mediainfo_state(items)
    if mediainfo is not None:
        items = [i for i in items if i.mediainfo_state == mediainfo]
    items = _apply_conformity(items, profile)
    if conformity_state is not None:
        items = [i for i in items if i.conformity_state == conformity_state]

    items = gapscan_library.sort_library_items(items, sort, order)

    total = len(items)
    start = (page - 1) * page_size
    page_items = items[start : start + page_size]
    attempt = library_sync_runner.last_attempt()
    return {
        "items": [asdict(i) for i in page_items], "total": total,
        "season_packs": [asdict(p) for p in season_packs],
        "synced_at": synced_at,
        "last_attempt_at": attempt.last_attempt_at,
        "last_attempt_error": attempt.last_attempt_error,
    }


def _apply_slots(items: list[Any], results: list[Any], profile: str) -> list[Any]:
    """Remplace le statut brut du scan par le verdict de slot du tracker
    (voir slots.py), a partir des torrents gardes par le dernier scan et des
    faits MediaInfo en base (une requete par lot, aucun acces disque ni
    tracker). Inchanges : profil sans slots, titre jamais scanne, erreur de
    scan. Statut None si le slot est indeterminable, raison au survol."""
    rules = slots.rules_for(profile)
    if rules is None:
        return items
    by_key = {gapscan_library.result_key(r): r for r in results if r.media_type in ("movie", "series")}
    paths_by_item = [mediainfo_scan_runner.item_paths(i) for i in items]
    facts = mediainfo_cache.facts_for_paths(p for paths in paths_by_item for p in paths)
    out = []
    for item, paths in zip(items, paths_by_item):
        result = by_key.get(item.key)
        if result is None or item.status is None or item.status == "error":
            out.append(item)
            continue
        # Jamais la seule qualite *arr ("WEBDL-1080p") : elle ne distingue ni
        # WEB-DL de WEBRip ni BluRay de HDLight, et fausserait le slot.
        quality = slots.local_quality(item.local_quality, paths)
        item_facts = next((facts[p] for p in paths if facts.get(p)), None)
        size = item.size_bytes if item.media_type == "movie" else None
        verdict = slots.verdict_for(quality, item_facts, result.c411_matches, rules, size)
        out.append(replace(
            item, status=verdict.status, slot_code=verdict.slot, slot_main=verdict.main,
            slot_reason=verdict.reason or None, slot_estimated=verdict.estimated,
        ))
    return out


def _apply_on_tracker(items: list[Any], results: list[Any]) -> list[Any]:
    """Statut "on_tracker" (deja sur le tracker) a la place du verdict de
    slot, quand une release du dernier scan a la taille exacte du fichier
    local (voir on_tracker.py). Inchanges : titre jamais scanne, erreur de
    scan, taille inconnue."""
    by_key = {gapscan_library.result_key(r): r for r in results if r.media_type in ("movie", "series")}
    out = []
    for item in items:
        result = by_key.get(item.key)
        match = None
        if result is not None and item.status not in (None, "error"):
            match = on_tracker.find_on_tracker(item.size_bytes, result.c411_matches)
        if match is None:
            out.append(item)
            continue
        out.append(replace(
            item, status="on_tracker", slot_code=None, slot_main=None, slot_reason=None,
            slot_estimated=False,
            on_tracker_release={"name": match.title, "guid": match.guid, "infohash": match.infohash},
        ))
    return out


_UPLOAD_READY_VERDICTS = ("slot_free", "beats_occupant", "coexist")
_UPLOAD_READY_CONFORMITY = ("conforme", "non_conforme", "partiel", "inconnu")


@app.get("/gapscan/library/upload-ready", dependencies=[Depends(require_token)])
def gapscan_library_upload_ready(profile: str = Query("c411")) -> dict[str, Any]:
    """Titres uploadables cote slot (slot libre, bat l'occupant, coexiste),
    comptes par type, verdict et conformite : memes calculs que les filtres
    `status`/`conformity` de /gapscan/library, pour qu'un chiffre du tableau
    de bord ouvre exactement la liste correspondante. Sans fichier connu, la
    conformite compte comme "inconnu". Lit le cache de la Bibliotheque (aucun
    appel Radarr/Sonarr ni tracker) : tout a zero s'il n'existe pas encore."""
    _require_gapscan_available()
    counts = {
        media: {v: dict.fromkeys(_UPLOAD_READY_CONFORMITY, 0) for v in _UPLOAD_READY_VERDICTS}
        for media in ("movie", "series")
    }
    cached = library_inventory_store.load()
    if cached is None:
        return counts
    scan_results = gapscan_runner.results()
    items = gapscan_library.apply_scan_results(cached[0], scan_results, profile)
    items = _apply_slots(items, scan_results, profile)
    items = _apply_on_tracker(items, scan_results)
    items = [i for i in items if i.media_type in counts and i.status in _UPLOAD_READY_VERDICTS]
    for item in _apply_conformity(items, profile):
        counts[item.media_type][item.status][item.conformity_state or "inconnu"] += 1
    return counts


def _apply_mediainfo_state(items: list[Any]) -> list[Any]:
    """Etat de l'analyse MediaInfo par item, lu dans le cache (une requete
    par lot, aucun `stat()`) : `None` sans fichier connu ; sinon `error` si
    un fichier est en erreur, `stale` si un fichier a change depuis son
    analyse, `pending` s'il en reste a analyser, `analyzed` sinon."""
    paths_by_item = [mediainfo_scan_runner.item_paths(i) for i in items]
    states = mediainfo_cache.states_for_paths(p for paths in paths_by_item for p in paths)
    out = []
    for item, paths in zip(items, paths_by_item):
        found = [states.get(p) for p in paths]
        done = sum(1 for s in found if s == "analyzed")
        if not paths:
            state = None
        elif "error" in found:
            state = "error"
        elif "stale" in found:
            state = "stale"
        elif done < len(paths):
            state = "pending"
        else:
            state = "analyzed"
        out.append(replace(item, mediainfo_state=state, mediainfo_done=done, mediainfo_total=len(paths)))
    return out


def _apply_conformity(items: list[Any], profile: str) -> list[Any]:
    """Verdict de conformite par item, a partir des faits MediaInfo en base
    (une requete par lot, aucun `stat()`) : `None` sans fichier connu ou si
    le profil ne declare pas de regles ; sinon voir conformity.aggregate. Un
    fichier sans faits (pas encore analyse, ou analyse illisible) compte
    comme pas encore verifie."""
    rules = conformity.rules_for(profile)
    if rules is None:
        return items
    paths_by_item = [mediainfo_scan_runner.item_paths(i) for i in items]
    facts = mediainfo_cache.facts_for_paths(p for paths in paths_by_item for p in paths)
    out = []
    for item, paths in zip(items, paths_by_item):
        if not paths:
            out.append(item)
            continue
        quality = item.local_quality
        if not quality.source and item.arr_quality:
            quality = parse_release_name(item.arr_quality)
        verdicts = [
            conformity.check_file(facts[p], quality, rules) if facts.get(p) else None for p in paths
        ]
        title = conformity.aggregate(verdicts)
        out.append(replace(
            item, conformity_state=title.state, conformity_ok=title.ok, conformity_total=title.total,
            conformity_reasons=title.reasons,
        ))
    return out


class MediainfoAnalyzeRequest(BaseModel):
    keys: list[str] = Field(min_length=1, max_length=5000)


@app.post("/gapscan/mediainfo/analyze", dependencies=[Depends(require_token)])
def gapscan_mediainfo_analyze(body: MediainfoAnalyzeRequest) -> dict[str, int]:
    """Analyse MediaInfo prioritaire (et forcee) des fichiers des items
    selectionnes dans la Bibliotheque."""
    _require_gapscan_available()
    return {"queued": mediainfo_scan_runner.request(body.keys)}


@app.get("/gapscan/mediainfo/status", dependencies=[Depends(require_token)])
def gapscan_mediainfo_status() -> dict[str, Any]:
    _require_gapscan_available()
    return mediainfo_scan_runner.status()


@app.post("/gapscan/mediainfo/pause", dependencies=[Depends(require_token)])
def gapscan_mediainfo_pause() -> dict[str, Any]:
    """Pause manuelle de l'analyse de fond (memorisee, survit a un
    redemarrage). Le fichier en cours d'analyse se termine."""
    _require_gapscan_available()
    mediainfo_scan_runner.set_paused(True)
    return mediainfo_scan_runner.status()


@app.post("/gapscan/mediainfo/resume", dependencies=[Depends(require_token)])
def gapscan_mediainfo_resume() -> dict[str, Any]:
    _require_gapscan_available()
    mediainfo_scan_runner.set_paused(False)
    return mediainfo_scan_runner.status()


# --------------------------------------------------------------------------- #
# Webhook Radarr/Sonarr (Connexions -> Webhook) : voir arr_webhook.py
# --------------------------------------------------------------------------- #
def _webhook_password(authorization: Optional[str]) -> Optional[str]:
    """Mot de passe d'un en-tete `Authorization: Basic ...` (identifiant
    ignore), ou None si absent ou illisible."""
    if not authorization or not authorization.startswith("Basic "):
        return None
    try:
        decoded = base64.b64decode(authorization[len("Basic "):], validate=True).decode("utf-8")
    except (binascii.Error, UnicodeDecodeError, ValueError):
        return None
    _, sep, password = decoded.partition(":")
    return password if sep else None


@app.post("/webhooks/{source}")
async def arr_webhook_receive(
    source: str, request: Request, authorization: Optional[str] = Header(default=None),
) -> dict[str, str]:
    _require_gapscan_available()
    if source not in arr_webhook.SOURCES:
        raise HTTPException(status_code=404, detail="Source de webhook inconnue.")
    if _WEBHOOK_SECRET is None:
        raise HTTPException(
            status_code=503,
            detail="Webhook non configuré : définir NFOGEN_WEBHOOK_SECRET (voir README).",
        )
    password = _webhook_password(authorization)
    if password is None or not hmac.compare_digest(password.encode("utf-8"), _WEBHOOK_SECRET.encode("utf-8")):
        logger.warning("Webhook %s : identifiants refusés (%s)", source, _client_ip(request))
        raise HTTPException(
            status_code=401, detail="Identifiants du webhook invalides.",
            headers={"WWW-Authenticate": 'Basic realm="nfogen-webhook"'},
        )
    declared = request.headers.get("content-length")
    if declared is not None and declared.isdigit() and int(declared) > _WEBHOOK_MAX_BYTES:
        raise HTTPException(status_code=413, detail="Message trop volumineux.")
    body = bytearray()
    async for chunk in request.stream():
        body.extend(chunk)
        if len(body) > _WEBHOOK_MAX_BYTES:
            raise HTTPException(status_code=413, detail="Message trop volumineux.")
    try:
        payload = json.loads(body)
    except (ValueError, UnicodeDecodeError):
        return {"status": "ignored"}
    try:
        status = arr_webhook.receive(source, payload)
    except Exception as exc:  # noqa: BLE001 -- jamais de 500 vers Radarr/Sonarr
        logger.warning("Webhook %s : message non traité (%s)", source, type(exc).__name__)
        status = "ignored"
    return {"status": status}


@app.post("/gapscan/library/refresh", dependencies=[Depends(require_token)])
def gapscan_library_refresh() -> dict[str, Any]:
    """Declenche une synchronisation immediate de l'inventaire Bibliotheque
    (bouton "Rafraichir" cote frontend) et attend sa fin -- un simple appel
    liste Radarr/Sonarr, pas un scan MediaInfo lourd (quelques secondes au
    plus). Voir library_sync_runner.sync_now()."""
    _require_gapscan_available()
    sonarr_config = gapscan_config_store.effective_sonarr()
    radarr_config = gapscan_config_store.effective_radarr()
    sonarr = SonarrClient(*sonarr_config) if sonarr_config else None
    radarr = RadarrClient(*radarr_config) if radarr_config else None
    try:
        items = library_sync_runner.sync_now(radarr=radarr, sonarr=sonarr)
    finally:
        if sonarr is not None:
            sonarr.close()
        if radarr is not None:
            radarr.close()
    attempt = library_sync_runner.last_attempt()
    if items is None:
        raise HTTPException(
            status_code=503,
            detail=attempt.last_attempt_error or "Synchronisation indisponible.",
        )
    return {"status": "ok", "synced_at": attempt.last_attempt_at, "total": len(items)}


@app.get("/gapscan/staged", dependencies=[Depends(require_token)])
def gapscan_staged() -> dict[str, Any]:
    """Titres mis en scene (dossier de mise en scene) : a seeder ou en seed,
    etat C411 memorise. Aucun appel au tracker."""
    _require_gapscan_available()
    return {**staged_seed_service.staged_overview(), "auto_seed": gapscan_config_store.effective_auto_seed()}


@app.post("/gapscan/staged/recheck", dependencies=[Depends(require_token)])
def gapscan_staged_recheck() -> dict[str, int]:
    """Reverifie sur le tracker les titres en seed pas encore en ligne."""
    _require_gapscan_available()
    try:
        return {"checked": staged_seed_service.recheck_c411(force=True)}
    except TrackerBusy as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    except TorznabError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc


@app.post("/gapscan/staged/seed-all", dependencies=[Depends(require_token)])
def gapscan_staged_seed_all() -> dict[str, list[str]]:
    _require_gapscan_available()
    try:
        return {"job_ids": staged_seed_service.seed_all()}
    except stage_seed_job_runner.SeedUnavailable as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.post("/gapscan/staged/{infohash}/seed", dependencies=[Depends(require_token)])
def gapscan_staged_seed(infohash: str) -> dict[str, str]:
    _require_gapscan_available()
    title = staged_seed_service.find_title(infohash)
    if title is None:
        raise HTTPException(status_code=404, detail="Titre mis en scène inconnu.")
    try:
        return {"job_id": stage_seed_job_runner.seed_one(title, auto=False)}
    except (stage_seed_job_runner.SeedUnavailable, ValueError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.get("/gapscan/seed-queue", dependencies=[Depends(require_token)])
def gapscan_seed_queue() -> list[dict[str, Any]]:
    """Titres envoyes a C411 (voir POST /gapscan/prepare-upload/send) mais
    pas encore ajoutes a un client de seed -- AUTOMATION.md, sous-projet
    6. Aucun appel reseau : lecture seule de l'historique local."""
    _require_gapscan_available()
    return upload_history_store.pending_seed_entries()


@app.get("/gapscan/seed-status", dependencies=[Depends(require_token)])
def gapscan_seed_status() -> list[dict[str, Any]]:
    """Ce qui est ACTUELLEMENT en seed sur qBittorrent -- lecture seule,
    aucune modification. Renvoie la
    reponse brute de `GET /api/v2/torrents/info` (nom, taille,
    progression, ratio, statut, vitesse d'upload...)."""
    _require_gapscan_available()
    qbittorrent_config = gapscan_config_store.effective_qbittorrent()
    if qbittorrent_config is None:
        raise HTTPException(status_code=400, detail="qBittorrent non configuré (PUT /gapscan/config).")
    qb = QBittorrentClient(*qbittorrent_config)
    try:
        return qb.list_torrents()
    except QBittorrentError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    finally:
        qb.close()


@app.post("/gapscan/seed-queue/add", dependencies=[Depends(require_token)])
async def gapscan_seed_queue_add(
    key: str = Form(...),
    torrent: UploadFile = File(...),
) -> dict[str, str]:
    """Ajoute le .torrent RE-SIGNE (deja telecharge manuellement par
    l'utilisateur -- voir AUTOMATION.md, sous-projet 6, aucune
    recuperation automatique possible) au client de seed configure,
    pointe sur le contenu DEJA en scene (jamais retelecharge)."""
    _require_gapscan_available()
    qbittorrent_config = gapscan_config_store.effective_qbittorrent()
    if qbittorrent_config is None:
        raise HTTPException(status_code=400, detail="qBittorrent non configuré (PUT /gapscan/config).")

    entries = {e["key"]: e for e in upload_history_store.pending_seed_entries()}
    entry = entries.get(key)
    if entry is None:
        raise HTTPException(
            status_code=404, detail="Titre inconnu ou déjà ajouté à un client de seed."
        )
    staged_path = entry.get("staged_path")
    if not staged_path:
        raise HTTPException(
            status_code=400,
            detail="Chemin de mise en scène inconnu pour ce titre (confirmé avant l'ajout de ce champ ?).",
        )

    save_path = str(Path(staged_path).parent)
    torrent_bytes = await torrent.read()
    qb = QBittorrentClient(*qbittorrent_config)
    try:
        qb.add_torrent(torrent_bytes, save_path, filename=torrent.filename or "release.torrent")
    except QBittorrentError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    finally:
        qb.close()

    decoded_key = tuple(json.loads(key))
    upload_history_store.record(decoded_key, kind="seeding", release_name=entry["release_name"])
    return {"status": "added"}


# --------------------------------------------------------------------------- #
# Preparation d'upload (AUTOMATION.md, sous-projet 4) : nommage -> mise en
# scene + .torrent, a partir de chemins locaux deja resolus (voir
# GapResult.local_paths, sous-projet 1). Le frontend a deja ces chemins en
# memoire depuis GET /gapscan/results -- pas besoin d'un identifiant
# GapResult, ce module reste decouple du modele de donnees GapScan.
# --------------------------------------------------------------------------- #
def _run_upload_prep(fn: Any, *args: Any, **kwargs: Any) -> Any:
    try:
        return fn(*args, **kwargs)
    except TrackerBusy as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    except (ValueError, RuntimeError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        logger.exception("Erreur inattendue pendant la préparation d'upload")
        raise HTTPException(status_code=500, detail="Erreur interne du serveur.") from exc


class SeasonPackSeasonFilesRequest(BaseModel):
    season_number: int
    local_paths: list[str]


class SeasonPackRequestModel(BaseModel):
    title: str
    team: str
    is_full_series: bool
    seasons: list[SeasonPackSeasonFilesRequest]


class PrepareUploadPreviewRequest(BaseModel):
    local_paths: list[str] = []
    profile: str = "c411"
    title_override: Optional[str] = None
    season_pack: Optional[SeasonPackRequestModel] = None
    tmdb_id: Optional[int] = None
    media_type: Optional[str] = None
    fallback_title: Optional[str] = None
    # Titre *arr : le fichier mis en scene garde son nom d'origine
    # (reupload, voir original_names.py).
    radarr_movie_id: Optional[int] = None
    sonarr_series_id: Optional[int] = None


@app.post("/gapscan/prepare-upload/preview", dependencies=[Depends(require_token)])
def gapscan_prepare_upload_preview(req: PrepareUploadPreviewRequest) -> dict[str, str]:
    """Demarre le calcul de l'apercu EN TACHE DE FOND (un fichier sans debit/frame rate video embarques force
    une analyse MediaInfo complete, potentiellement tres longue -- jusque
    la, ca bloquait tout le formulaire sans le moindre retour visuel) --
    renvoie un job_id immediatement, suivi via
    GET /gapscan/prepare-upload/preview-jobs/{job_id}."""
    _require_gapscan_available()
    season_pack = None
    if req.season_pack is not None:
        season_pack = upload_prep.SeasonPackRequest(
            title=req.season_pack.title, team=req.season_pack.team,
            is_full_series=req.season_pack.is_full_series,
            seasons=[
                upload_prep.SeasonPackSeasonFiles(season_number=s.season_number, local_paths=s.local_paths)
                for s in req.season_pack.seasons
            ],
        )
    job_id = _run_upload_prep(
        upload_preview_job_runner.start, req.local_paths, profile=req.profile,
        title_override=req.title_override, season_pack=season_pack,
        tmdb_id=req.tmdb_id, media_type=req.media_type, fallback_title=req.fallback_title,
        radarr_movie_id=req.radarr_movie_id, sonarr_series_id=req.sonarr_series_id,
    )
    return {"job_id": job_id}


@app.get("/gapscan/prepare-upload/preview-jobs/{job_id}", dependencies=[Depends(require_token)])
def gapscan_prepare_upload_preview_job_status(job_id: str) -> dict[str, Any]:
    _require_gapscan_available()
    status = upload_preview_job_runner.status(job_id)
    if status is None:
        raise HTTPException(status_code=404, detail="Tâche inconnue.")
    return status


@app.post("/gapscan/prepare-upload/preview-jobs/{job_id}/cancel", dependencies=[Depends(require_token)])
def gapscan_prepare_upload_preview_job_cancel(job_id: str) -> dict[str, str]:
    _require_gapscan_available()
    status = upload_preview_job_runner.status(job_id)
    if status is None:
        raise HTTPException(status_code=404, detail="Tâche inconnue.")
    if status["state"] in ("done", "error", "cancelled"):
        raise HTTPException(status_code=409, detail="Cette tâche est déjà terminée.")
    upload_preview_job_runner.cancel(job_id)
    return {"status": "cancelling"}


class PrepareUploadFile(BaseModel):
    source_path: str
    staged_name: str


class PrepareUploadCommitRequest(BaseModel):
    release_name: str
    files: list[PrepareUploadFile]
    profile: str = "c411"
    media_type: str = "movie"
    radarr_movie_id: Optional[int] = None
    sonarr_series_id: Optional[int] = None
    season_number: Optional[int] = None


@app.post("/gapscan/prepare-upload/commit", dependencies=[Depends(require_token)])
def gapscan_prepare_upload_commit(req: PrepareUploadCommitRequest) -> dict[str, str]:
    """Demarre la mise en scene + generation de .torrent EN TACHE DE FOND
    (AUTOMATION.md, sous-projet 4c) -- renvoie un job_id immediatement,
    suivi via GET /gapscan/commit-jobs/{job_id}. Erreurs de configuration
    (staging_dir/announce_url manquants) restent surfacees immediatement
    (voir upload_prep.resolve_staging_config, verifie AVANT de demarrer la
    tache, dans commit_job_runner.start()).

    `media_type`/`radarr_movie_id`/`sonarr_series_id`/`season_number`
    (AUTOMATION.md, sous-projet 8, tous optionnels) : identifient le titre
    pour l'historique "deja traite" -- voir commit_job_runner.start()."""
    _require_gapscan_available()
    files = [
        upload_prep.ProposedFile(source_path=f.source_path, staged_name=f.staged_name) for f in req.files
    ]
    job_id = _run_upload_prep(
        commit_job_runner.start, req.release_name, files, profile=req.profile,
        media_type=req.media_type, radarr_movie_id=req.radarr_movie_id,
        sonarr_series_id=req.sonarr_series_id, season_number=req.season_number,
    )
    return {"job_id": job_id}


@app.get("/gapscan/commit-jobs", dependencies=[Depends(require_token)])
def gapscan_commit_jobs() -> list[dict[str, Any]]:
    _require_gapscan_available()
    return commit_job_runner.list_jobs()


@app.get("/gapscan/commit-jobs/{job_id}", dependencies=[Depends(require_token)])
def gapscan_commit_job_status(job_id: str) -> dict[str, Any]:
    _require_gapscan_available()
    status = commit_job_runner.status(job_id)
    if status is None:
        raise HTTPException(status_code=404, detail="Tâche inconnue.")
    return status


@app.post("/gapscan/commit-jobs/{job_id}/cancel", dependencies=[Depends(require_token)])
def gapscan_commit_job_cancel(job_id: str) -> dict[str, str]:
    _require_gapscan_available()
    status = commit_job_runner.status(job_id)
    if status is None:
        raise HTTPException(status_code=404, detail="Tâche inconnue.")
    if status["state"] in ("done", "error", "cancelled"):
        raise HTTPException(status_code=409, detail="Cette tâche est déjà terminée.")
    commit_job_runner.cancel(job_id)
    return {"status": "cancelling"}


class VerifyIntegrityRequest(BaseModel):
    staged_path: str


@app.post("/gapscan/verify-integrity", dependencies=[Depends(require_token)])
def gapscan_verify_integrity(req: VerifyIntegrityRequest) -> dict[str, str]:
    """Demarre la verification approfondie EN TACHE DE FOND (AUTOMATION.md,
    sous-projet 7) -- renvoie un job_id immediatement, suivi via
    GET /gapscan/integrity-jobs/{job_id}. `ffmpeg`/`ffprobe` absents du
    serveur -> 400 immediat (voir integrity_job_runner.start())."""
    _require_gapscan_available()
    job_id = _run_upload_prep(integrity_job_runner.start, req.staged_path)
    return {"job_id": job_id}


@app.get("/gapscan/integrity-jobs/{job_id}", dependencies=[Depends(require_token)])
def gapscan_integrity_job_status(job_id: str) -> dict[str, Any]:
    _require_gapscan_available()
    status = integrity_job_runner.status(job_id)
    if status is None:
        raise HTTPException(status_code=404, detail="Tâche inconnue.")
    return status


@app.post("/gapscan/integrity-jobs/{job_id}/cancel", dependencies=[Depends(require_token)])
def gapscan_integrity_job_cancel(job_id: str) -> dict[str, str]:
    _require_gapscan_available()
    status = integrity_job_runner.status(job_id)
    if status is None:
        raise HTTPException(status_code=404, detail="Tâche inconnue.")
    if status["state"] in ("done", "error", "cancelled"):
        raise HTTPException(status_code=409, detail="Cette tâche est déjà terminée.")
    integrity_job_runner.cancel(job_id)
    return {"status": "cancelling"}


class SeedMatchStartRequest(BaseModel):
    key: str
    guid: str
    release_name: str


@app.post("/gapscan/seed-match/start", dependencies=[Depends(require_token)])
def gapscan_seed_match_start(req: SeedMatchStartRequest, profile: str = Query("c411")) -> dict[str, str]:
    """Demarre le telechargement + verification EN TACHE DE FOND -- `key`
    ET `guid` doivent correspondre a un scan GapScan reellement connu
    (voir gapscan_library.find_result_by_key, audit securite
    2026-09-09) : jamais de telechargement sur la seule foi d'un guid
    fourni tel quel par le client."""
    _require_gapscan_available()
    result = gapscan_library.find_result_by_key(req.key, gapscan_runner.results())
    if result is None:
        raise HTTPException(status_code=400, detail="Titre inconnu (aucun scan récent ne le connaît).")
    if not any(m.guid == req.guid for m in result.c411_matches):
        raise HTTPException(status_code=400, detail="Release C411 inconnue pour ce titre.")

    qbittorrent_config = gapscan_config_store.effective_qbittorrent()
    if qbittorrent_config is None:
        raise HTTPException(status_code=400, detail="qBittorrent non configuré (voir Réglages).")

    tracker_config = gapscan_config_store.effective_tracker(profile)
    if tracker_config is None:
        raise HTTPException(status_code=400, detail=f"Clé API du tracker '{profile}' non configurée.")
    tracker_key, tracker_base_url = tracker_config
    tracker_client = TorznabClient(
        tracker_key, base_url=tracker_base_url.rstrip("/") + "/api",
        pacer=tracker_pacer.for_profile(profile, _min_request_interval(profile)),
    )
    qb_client = QBittorrentClient(*qbittorrent_config)

    local_dir = str(Path(result.local_paths[0]).parent) if result.local_paths else ""
    job_id = seed_match_job_runner.start(tracker_client, qb_client, req.guid, local_dir, req.release_name)
    return {"job_id": job_id}


@app.get("/gapscan/seed-match-jobs/{job_id}", dependencies=[Depends(require_token)])
def gapscan_seed_match_job_status(job_id: str) -> dict[str, Any]:
    _require_gapscan_available()
    status = seed_match_job_runner.status(job_id)
    if status is None:
        raise HTTPException(status_code=404, detail="Tâche inconnue.")
    return status


@app.post("/gapscan/seed-match-jobs/{job_id}/cancel", dependencies=[Depends(require_token)])
def gapscan_seed_match_job_cancel(job_id: str) -> dict[str, str]:
    _require_gapscan_available()
    status = seed_match_job_runner.status(job_id)
    if status is None:
        raise HTTPException(status_code=404, detail="Tâche inconnue.")
    if status["state"] in ("done", "mismatch", "error", "cancelled"):
        raise HTTPException(status_code=409, detail="Cette tâche est déjà terminée.")
    seed_match_job_runner.cancel(job_id)
    return {"status": "cancelling"}


class PrepareUploadSendRequest(BaseModel):
    release_name: str
    staged_path: str
    torrent_path: str
    nfo_path: str
    profile: str = "c411"
    media_type: str = "movie"
    radarr_movie_id: Optional[int] = None
    sonarr_series_id: Optional[int] = None
    tmdb_id: Optional[int] = None
    tvdb_id: Optional[int] = None
    genre: Optional[str] = None
    season_number: Optional[int] = None
    draft_id: Optional[Any] = None
    direct: bool = False


@app.post("/gapscan/prepare-upload/send", dependencies=[Depends(require_token)])
def gapscan_prepare_upload_send(req: PrepareUploadSendRequest) -> dict[str, Any]:
    """Cree (ou met a jour) un BROUILLON C411 par defaut -- jamais une
    soumission reelle en moderation (voir AUTOMATION.md, sous-projet 5,
    decision 6). `direct=True` (retour d'un membre de l'equipe C411,
    2026-09-07) : upload DIRECT (`POST /api/torrents`), part reellement
    en moderation -- voir `upload_prep.send_to_tracker`."""
    _require_gapscan_available()
    result = _run_upload_prep(
        upload_prep.send_to_tracker,
        release_name=req.release_name, staged_path=req.staged_path, torrent_path=req.torrent_path,
        nfo_path=req.nfo_path, profile=req.profile, media_type=req.media_type,
        radarr_movie_id=req.radarr_movie_id, sonarr_series_id=req.sonarr_series_id,
        tmdb_id=req.tmdb_id, tvdb_id=req.tvdb_id, genre=req.genre, season_number=req.season_number,
        draft_id=req.draft_id, direct=req.direct,
    )
    return asdict(result)


# Frontend builde, optionnel (NFOGEN_FRONTEND_DIST) : enregistre en dernier,
# les routes API ci-dessus restent prioritaires.
_frontend_dist = os.environ.get("NFOGEN_FRONTEND_DIST")
if _frontend_dist:
    _FRONTEND_DIR = Path(_frontend_dist).resolve()
    if not (_FRONTEND_DIR / "index.html").is_file():
        raise RuntimeError(
            f"NFOGEN_FRONTEND_DIST='{_frontend_dist}' ne contient pas index.html "
            "(build attendu : `cd frontend && npm run build` -> frontend/dist)."
        )
    app.mount("/assets", StaticFiles(directory=_FRONTEND_DIR / "assets"), name="frontend-assets")

    _FRONTEND_DIR_REAL = os.path.realpath(_FRONTEND_DIR) + os.sep

    @app.get("/{full_path:path}", include_in_schema=False)
    async def serve_frontend(full_path: str) -> FileResponse:
        """Sert un fichier statique reel, sinon index.html (SPA, React Router)."""
        candidate = os.path.realpath(os.path.join(str(_FRONTEND_DIR), full_path))
        if full_path and candidate.startswith(_FRONTEND_DIR_REAL) and os.path.isfile(candidate):
            return FileResponse(candidate)
        return FileResponse(_FRONTEND_DIR / "index.html")
