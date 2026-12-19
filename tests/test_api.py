"""Tests du service HTTP (`nfogen/api.py`) : auth par token, CORS, limite de
taille d'upload, et separation des erreurs 400 (client) / 500 (serveur).

`nfogen.api` lit ses options (`NFOGEN_API_TOKEN`, `NFOGEN_CORS_ORIGINS`,
`NFOGEN_MAX_UPLOAD_MB`) depuis l'environnement au moment de l'import : les
tests qui changent ces variables doivent recharger le module pour que le
changement soit pris en compte (cf. fixture `reload_api`).
"""
from __future__ import annotations

import importlib
import io
import logging
import threading
import time
import zipfile

import pyotp
import pytest
from fastapi.testclient import TestClient

from nfogen import api as api_module
from nfogen import db
from nfogen.gapscan_library import LibraryItem
from nfogen.quality import ReleaseQuality
from nfogen.radarr_client import RadarrError, RadarrMovieFile
from nfogen.registry import unregister_profile
from nfogen.sonarr_client import SonarrSeasonFile
from nfogen.torznab_client import TorznabRelease


@pytest.fixture
def reload_api(monkeypatch):
    """Recharge `nfogen.api` apres avoir pose les variables d'environnement
    voulues, et renvoie le module recharge (pour construire un TestClient).
    Remet le module dans son etat par defaut apres le test."""

    def _reload(**env: str | None) -> object:
        for key, value in env.items():
            if value is None:
                monkeypatch.delenv(key, raising=False)
            else:
                monkeypatch.setenv(key, value)
        importlib.reload(api_module)
        return api_module

    yield _reload
    # Annule l'environnement AVANT de recharger : la teardown de
    # monkeypatch passe apres celle-ci, et un rechargement fait avec
    # NFOGEN_API_TOKEN encore pose laisserait l'API protegee pour les
    # fichiers de tests suivants.
    monkeypatch.undo()
    importlib.reload(api_module)


GAME_PAYLOAD = {"category": "game", "data": {"title": "X", "platform": "PC"}}


# --------------------------------------------------------------------------- #
# Authentification par token : /profiles/store* (toujours protegees par
# NFOGEN_API_TOKEN, contrairement a la generation, cf. section suivante)
# --------------------------------------------------------------------------- #
def test_open_by_default_without_token(reload_api):
    mod = reload_api(NFOGEN_API_TOKEN=None)
    client = TestClient(mod.app)
    resp = client.post("/generate/json", json=GAME_PAYLOAD)
    assert resp.status_code == 200


def test_blocks_with_wrong_token(reload_api, tmp_path):
    mod = reload_api(NFOGEN_API_TOKEN="secret123", NFOGEN_PROFILES_DIR=str(tmp_path))
    client = TestClient(mod.app)
    resp = client.get("/profiles/store", headers={"Authorization": "Bearer mauvais"})
    assert resp.status_code == 401


def test_allows_with_correct_token(reload_api, tmp_path):
    mod = reload_api(NFOGEN_API_TOKEN="secret123", NFOGEN_PROFILES_DIR=str(tmp_path))
    client = TestClient(mod.app)
    resp = client.get("/profiles/store", headers={"Authorization": "Bearer secret123"})
    assert resp.status_code == 200


# --------------------------------------------------------------------------- #
# /generate, /generate/json, /propose-name : ouverts par defaut (deux niveaux
# distincts de la gestion des profils ci-dessus), verrouillables explicitement
# --------------------------------------------------------------------------- #
def test_generate_open_by_default_even_with_token_configured(reload_api):
    """NFOGEN_API_TOKEN protege /profiles/store* mais ne verrouille plus la
    generation a lui seul : la gestion de profils (admin) et la generation
    (ouverte a tous via le web) sont deux niveaux distincts."""
    mod = reload_api(NFOGEN_API_TOKEN="secret123", NFOGEN_REQUIRE_AUTH_FOR_GENERATE=None)
    client = TestClient(mod.app)
    resp = client.post("/generate/json", json=GAME_PAYLOAD)
    assert resp.status_code == 200


def test_generate_lockable_via_require_auth_for_generate(reload_api):
    mod = reload_api(NFOGEN_API_TOKEN="secret123", NFOGEN_REQUIRE_AUTH_FOR_GENERATE="1")
    client = TestClient(mod.app)
    assert client.post("/generate/json", json=GAME_PAYLOAD).status_code == 401
    resp = client.post(
        "/generate/json", json=GAME_PAYLOAD, headers={"Authorization": "Bearer secret123"}
    )
    assert resp.status_code == 200


# --------------------------------------------------------------------------- #
# Rate-limiting de /generate* (NFOGEN_GENERATE_RATE_LIMIT_PER_MINUTE, audit du
# 2026-08-11) : complementaire de NFOGEN_MAX_UPLOAD_MB (borne la taille d'UNE
# requete, pas leur NOMBRE). Inactif par defaut (variable absente).
# --------------------------------------------------------------------------- #
def test_generate_rate_limit_disabled_by_default(reload_api):
    mod = reload_api(NFOGEN_API_TOKEN=None, NFOGEN_GENERATE_RATE_LIMIT_PER_MINUTE=None)
    client = TestClient(mod.app)
    for _ in range(10):
        assert client.post("/generate/json", json=GAME_PAYLOAD).status_code == 200


def test_generate_rate_limit_blocks_after_threshold(reload_api):
    mod = reload_api(NFOGEN_API_TOKEN=None, NFOGEN_GENERATE_RATE_LIMIT_PER_MINUTE="2")
    client = TestClient(mod.app)
    assert client.post("/generate/json", json=GAME_PAYLOAD).status_code == 200
    assert client.post("/generate/json", json=GAME_PAYLOAD).status_code == 200

    resp = client.post("/generate/json", json=GAME_PAYLOAD)
    assert resp.status_code == 429
    assert "Retry-After" in resp.headers


def test_generate_rate_limit_applies_to_propose_name_and_upload_too(reload_api):
    """Les 3 routes de generation partagent le meme plafond (meme cle IP) --
    pas un compteur independant par route, sinon le plafond global serait
    contournable en repartissant les requetes entre les 3."""
    mod = reload_api(NFOGEN_API_TOKEN=None, NFOGEN_GENERATE_RATE_LIMIT_PER_MINUTE="2")
    client = TestClient(mod.app)
    assert client.post("/generate/json", json=GAME_PAYLOAD).status_code == 200
    assert client.post("/propose-name", json={"category": "video", "filenames": []}).status_code in (
        200,
        400,
    )  # 400 = pas de name_proposal configure pour ce profil/categorie ; peu importe ici, pas 429/401
    resp = client.post("/generate", data={"category": "game", "data": "{}"})
    assert resp.status_code == 429


def test_generate_rate_limit_is_per_client_ip(reload_api):
    mod = reload_api(NFOGEN_API_TOKEN=None, NFOGEN_GENERATE_RATE_LIMIT_PER_MINUTE="1")
    client_a = TestClient(mod.app, client=("1.2.3.4", 12345))
    client_b = TestClient(mod.app, client=("5.6.7.8", 12345))

    assert client_a.post("/generate/json", json=GAME_PAYLOAD).status_code == 200
    assert client_a.post("/generate/json", json=GAME_PAYLOAD).status_code == 429
    # client_b n'a pas encore consomme SON quota, independant de client_a.
    assert client_b.post("/generate/json", json=GAME_PAYLOAD).status_code == 200


# --------------------------------------------------------------------------- #
# NFOGEN_TRUST_PROXY_HEADERS (priorite 3 de l'audit) : derriere le reverse
# proxy Caddy ajoute par install.sh (NFOGEN_DOMAIN/NFOGEN_LOCAL_TLS),
# request.client.host vaut toujours l'IP de Caddy (127.0.0.1) sans ceci --
# tous les clients partageraient un seul quota au lieu d'un quota par IP.
# --------------------------------------------------------------------------- #
def test_rate_limit_ignores_x_forwarded_for_by_default(reload_api):
    """Sans NFOGEN_TRUST_PROXY_HEADERS, l'en-tete est ignore (comportement
    par defaut, pas de confiance accordee a un en-tete que N'IMPORTE QUEL
    client peut fournir lui-meme sans reverse proxy devant l'API)."""
    mod = reload_api(NFOGEN_API_TOKEN=None, NFOGEN_GENERATE_RATE_LIMIT_PER_MINUTE="1")
    client = TestClient(mod.app, client=("9.9.9.9", 12345))

    assert (
        client.post(
            "/generate/json", json=GAME_PAYLOAD, headers={"X-Forwarded-For": "1.1.1.1"}
        ).status_code
        == 200
    )
    # Meme "IP" annoncee par le client lui-meme (1.1.1.1) sur la 2e requete :
    # sans confiance dans l'en-tete, seule l'IP TCP reelle (9.9.9.9) compte,
    # donc le quota (1/min) est bien consomme -> 429.
    resp = client.post(
        "/generate/json", json=GAME_PAYLOAD, headers={"X-Forwarded-For": "2.2.2.2"}
    )
    assert resp.status_code == 429


def test_rate_limit_trusts_rightmost_x_forwarded_for_when_enabled(reload_api):
    """Avec NFOGEN_TRUST_PROXY_HEADERS=1, seule la valeur la PLUS A DROITE de
    X-Forwarded-For compte (celle ajoutee par notre reverse proxy immediat,
    jamais falsifiable par le client) -- pas la plus a gauche, que le client
    peut fixer lui-meme."""
    mod = reload_api(
        NFOGEN_API_TOKEN=None,
        NFOGEN_GENERATE_RATE_LIMIT_PER_MINUTE="1",
        NFOGEN_TRUST_PROXY_HEADERS="1",
    )
    # Simule deux clients reels distincts derriere le MEME reverse proxy
    # (meme IP TCP source vue par uvicorn), differencies seulement par la
    # valeur ajoutee par le proxy en fin d'en-tete.
    client_a = TestClient(mod.app, client=("127.0.0.1", 12345))
    client_b = TestClient(mod.app, client=("127.0.0.1", 12345))

    assert (
        client_a.post(
            "/generate/json", json=GAME_PAYLOAD, headers={"X-Forwarded-For": "1.2.3.4"}
        ).status_code
        == 200
    )
    assert (
        client_a.post(
            "/generate/json", json=GAME_PAYLOAD, headers={"X-Forwarded-For": "1.2.3.4"}
        ).status_code
        == 429
    )
    # client_b : IP forwardee differente -> quota independant, pas encore consomme.
    assert (
        client_b.post(
            "/generate/json", json=GAME_PAYLOAD, headers={"X-Forwarded-For": "5.6.7.8"}
        ).status_code
        == 200
    )


def test_rate_limit_trusted_header_takes_rightmost_hop_not_client_supplied_prefix(reload_api):
    """Un client pourrait pre-remplir X-Forwarded-For lui-meme avant que le
    reverse proxy n'ajoute SA valeur a droite (ex. "attaquant-invente,
    vraie-ip-tcp-du-client") : seule la valeur la plus a droite doit compter,
    jamais un prefixe que le client controle entierement. Deux vraies IP TCP
    DIFFERENTES cote serveur (sinon un en-tete simplement ignore donnerait le
    meme resultat par coincidence, cf. le test precedent) : seule l'egalite
    du dernier maillon de X-Forwarded-For doit rapprocher ces deux requetes
    du meme quota."""
    mod = reload_api(
        NFOGEN_API_TOKEN=None,
        NFOGEN_GENERATE_RATE_LIMIT_PER_MINUTE="1",
        NFOGEN_TRUST_PROXY_HEADERS="1",
    )
    client_1 = TestClient(mod.app, client=("198.51.100.1", 12345))
    client_2 = TestClient(mod.app, client=("198.51.100.2", 12345))

    assert (
        client_1.post(
            "/generate/json",
            json=GAME_PAYLOAD,
            headers={"X-Forwarded-For": "invente-par-le-client, 203.0.113.7"},
        ).status_code
        == 200
    )
    # Prefixe different, vraie IP TCP differente aussi -- mais meme dernier
    # maillon (203.0.113.7) : doit partager le meme quota (1/min), deja
    # consomme -> 429.
    resp = client_2.post(
        "/generate/json",
        json=GAME_PAYLOAD,
        headers={"X-Forwarded-For": "autre-invention, 203.0.113.7"},
    )
    assert resp.status_code == 429


def test_generate_rate_limit_window_resets_after_real_delay(reload_api, monkeypatch):
    mod = reload_api(NFOGEN_API_TOKEN=None, NFOGEN_GENERATE_RATE_LIMIT_PER_MINUTE="1")
    monkeypatch.setattr(mod, "_GENERATE_RATE_WINDOW_SECONDS", 0.15)
    client = TestClient(mod.app)
    assert client.post("/generate/json", json=GAME_PAYLOAD).status_code == 200
    assert client.post("/generate/json", json=GAME_PAYLOAD).status_code == 429

    time.sleep(0.3)
    assert client.post("/generate/json", json=GAME_PAYLOAD).status_code == 200


def test_sweep_removes_stale_generate_rate_limit_entries(reload_api, monkeypatch):
    mod = reload_api(NFOGEN_API_TOKEN=None, NFOGEN_GENERATE_RATE_LIMIT_PER_MINUTE="5")
    client = TestClient(mod.app)
    client.post("/generate/json", json=GAME_PAYLOAD)
    assert mod._GENERATE_REQUEST_LOG  # au moins une IP enregistree

    monkeypatch.setattr(mod, "_GENERATE_RATE_WINDOW_SECONDS", -1.0)  # toute entree est "hors fenetre"
    # _last_sweep=0.0 ne suffit pas a lui seul : time.monotonic() n'est PAS
    # garanti d'etre "grand" (sa reference de depart est arbitraire, ex.
    # demarrage du conteneur -- observe en CI : now ~118s, largement sous les
    # 300s de _SWEEP_INTERVAL_SECONDS, le balayage etait donc ignore alors
    # qu'il l'etait toujours sur une machine avec plus d'uptime). On neutralise
    # directement l'intervalle plutot que de deviner une valeur de _last_sweep
    # "assez ancienne".
    monkeypatch.setattr(mod, "_SWEEP_INTERVAL_SECONDS", -1.0)
    monkeypatch.setattr(mod, "_last_sweep", 0.0)
    mod._sweep_stale_entries()
    assert mod._GENERATE_REQUEST_LOG == {}


def test_auth_status_open_when_no_token_configured(reload_api):
    mod = reload_api(NFOGEN_API_TOKEN=None)
    client = TestClient(mod.app)
    resp = client.get("/auth/status")
    assert resp.status_code == 200
    assert resp.json() == {
        "auth_required": False,
        "authenticated": True,
        "username": None,
        "accounts_login_enabled": False,
        "accounts_bootstrap_available": False,
        "accounts_exist": False,
    }


def test_auth_status_requires_login_when_token_configured(reload_api):
    mod = reload_api(NFOGEN_API_TOKEN="secret123")
    client = TestClient(mod.app)
    resp = client.get("/auth/status")
    assert resp.json() == {
        "auth_required": True,
        "authenticated": False,
        "username": None,
        "accounts_login_enabled": False,
        "accounts_bootstrap_available": False,
        "accounts_exist": False,
    }


# --------------------------------------------------------------------------- #
# Connexion web en deux temps : mot de passe, puis TOTP obligatoire (ou
# enrolement du TOTP au premier passage). Le token API ne sert plus qu'en
# `Authorization: Bearer` pour les appels automatiques.
# --------------------------------------------------------------------------- #
# Pas TOTP deja utilises par secret : le serveur refuse un code deja accepte
# (anti-rejeu), donc chaque appel prend le pas suivant dans la fenetre +-1.
_USED_TOTP_STEPS: dict[str, int] = {}


def _fresh_code(secret: str) -> str:
    totp = pyotp.TOTP(secret)
    base = int(time.time() // 30)
    step = max(_USED_TOTP_STEPS.get(secret, base - 2) + 1, base - 1)
    assert step <= base + 1, "plus aucun pas TOTP libre dans la fenetre de tolerance"
    _USED_TOTP_STEPS[secret] = step
    return totp.at(step * 30)


def _wrong_code(secret: str) -> str:
    totp = pyotp.TOTP(secret)
    base = int(time.time() // 30)
    valid = {totp.at((base + offset) * 30) for offset in (-2, -1, 0, 1, 2)}
    return next(c for c in ("000000", "111111", "222222", "333333") if c not in valid)


def _enroll(client, username: str, password: str) -> tuple[str, list[str]]:
    """Premiere connexion d'un compte sans TOTP : enrolement complet,
    renvoie (secret, codes de secours). La session est posee sur `client`."""
    resp = client.post("/login", json={"username": username, "password": password})
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["step"] == "totp_setup"
    setup = client.post("/login/totp/setup", json={"challenge": body["challenge"]})
    assert setup.status_code == 200, setup.text
    secret = setup.json()["secret"]
    confirm = client.post(
        "/login/totp/confirm", json={"challenge": body["challenge"], "code": _fresh_code(secret)}
    )
    assert confirm.status_code == 200, confirm.text
    return secret, confirm.json()["recovery_codes"]


def _login(client, username: str, password: str, secret: str | None = None) -> str:
    """Connexion complete (enrolement si besoin) ; renvoie le secret TOTP."""
    if secret is None:
        return _enroll(client, username, password)[0]
    resp = client.post("/login", json={"username": username, "password": password})
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["step"] == "totp"
    done = client.post("/login/totp", json={"challenge": body["challenge"], "code": _fresh_code(secret)})
    assert done.status_code == 200, done.text
    return secret


def _accounts_api(reload_api, tmp_path, **env):
    """Instance avec token API + fichier de comptes, et un compte admin1."""
    settings = {
        "NFOGEN_API_TOKEN": "secret123",
        "NFOGEN_ACCOUNTS_FILE": str(tmp_path / "accounts.json"),
        "NFOGEN_PROFILES_DIR": str(tmp_path / "profiles"),
    }
    settings.update(env)
    mod = reload_api(**settings)
    mod.accounts.create_account("admin1", "motdepasse1")
    return mod


def test_login_sets_httponly_session_cookie_and_unlocks_access(reload_api, tmp_path):
    """Regression : remplace le stockage du token en localStorage cote
    frontend (alerte CodeQL "Clear text storage of sensitive information").
    Le cookie pose a la fin de la connexion doit etre httpOnly (jamais lisible
    par du JavaScript), et doit a lui seul suffire pour passer require_token."""
    mod = _accounts_api(reload_api, tmp_path)
    client = TestClient(mod.app)

    _login(client, "admin1", "motdepasse1")
    cookie = next(c for c in client.cookies.jar if c.name == "nfogen_session")
    assert cookie._rest.get("HttpOnly") is not None or cookie.has_nonstandard_attr("HttpOnly")

    body = client.get("/auth/status").json()
    assert body["auth_required"] is True
    assert body["authenticated"] is True

    assert client.get("/profiles/store").status_code == 200


def test_login_with_token_is_refused(reload_api, tmp_path):
    mod = reload_api(NFOGEN_API_TOKEN="secret123", NFOGEN_PROFILES_DIR=str(tmp_path))
    client = TestClient(mod.app)
    resp = client.post("/login", json={"token": "secret123"})
    assert resp.status_code == 400
    assert resp.json()["detail"] == "La connexion web par token API n'existe plus : utilisez un compte."
    assert not any(c.name == "nfogen_session" for c in client.cookies.jar)
    assert client.get("/profiles/store").status_code == 401


def test_login_requires_auth_to_be_configured(reload_api):
    mod = reload_api(NFOGEN_API_TOKEN=None, NFOGEN_ACCOUNTS_FILE=None)
    client = TestClient(mod.app)
    resp = client.post("/login", json={"username": "admin1", "password": "peu-importe"})
    assert resp.status_code == 400


def test_logout_clears_session_cookie(reload_api, tmp_path):
    mod = _accounts_api(reload_api, tmp_path)
    client = TestClient(mod.app)
    _login(client, "admin1", "motdepasse1")
    assert client.get("/profiles/store").status_code == 200

    logout = client.post("/logout")
    assert logout.status_code == 200
    assert client.get("/profiles/store").status_code == 401


def test_password_alone_opens_no_session(reload_api, tmp_path):
    mod = _accounts_api(reload_api, tmp_path)
    client = TestClient(mod.app)
    resp = client.post("/login", json={"username": "admin1", "password": "motdepasse1"})
    assert resp.status_code == 200
    assert not any(c.name == "nfogen_session" for c in client.cookies.jar)
    assert client.get("/profiles/store").status_code == 401
    assert client.get("/auth/status").json()["authenticated"] is False


def test_first_login_forces_totp_setup(reload_api, tmp_path):
    mod = _accounts_api(reload_api, tmp_path)
    client = TestClient(mod.app)
    body = client.post("/login", json={"username": "admin1", "password": "motdepasse1"}).json()
    assert body["step"] == "totp_setup"
    assert body["challenge"]

    setup = client.post("/login/totp/setup", json={"challenge": body["challenge"]})
    assert setup.status_code == 200
    data = setup.json()
    assert data["otpauth_uri"].startswith("otpauth://totp/")
    assert data["qr_data_uri"].startswith("data:image/svg+xml")
    # rappeler setup renvoie le meme secret (garde dans le challenge)
    again = client.post("/login/totp/setup", json={"challenge": body["challenge"]}).json()
    assert again["secret"] == data["secret"]
    # rien n'est ecrit avant la confirmation
    assert mod.accounts.has_totp("admin1") is False


def test_enrolled_login_asks_totp(reload_api, tmp_path):
    mod = _accounts_api(reload_api, tmp_path)
    secret = _login(TestClient(mod.app), "admin1", "motdepasse1")

    client = TestClient(mod.app)
    body = client.post("/login", json={"username": "admin1", "password": "motdepasse1"}).json()
    assert body["step"] == "totp"
    resp = client.post("/login/totp", json={"challenge": body["challenge"], "code": _fresh_code(secret)})
    assert resp.status_code == 200
    assert resp.json() == {"status": "ok"}
    assert client.get("/profiles/store").status_code == 200


def test_confirm_returns_recovery_codes_and_session(reload_api, tmp_path):
    mod = _accounts_api(reload_api, tmp_path)
    client = TestClient(mod.app)
    body = client.post("/login", json={"username": "admin1", "password": "motdepasse1"}).json()
    secret = client.post("/login/totp/setup", json={"challenge": body["challenge"]}).json()["secret"]

    challenge = body["challenge"]
    bad = client.post("/login/totp/confirm", json={"challenge": challenge, "code": _wrong_code(secret)})
    assert bad.status_code == 401
    assert mod.accounts.has_totp("admin1") is False

    resp = client.post("/login/totp/confirm", json={"challenge": challenge, "code": _fresh_code(secret)})
    assert resp.status_code == 200
    codes = resp.json()["recovery_codes"]
    assert len(codes) == 8
    assert len(set(codes)) == 8
    assert mod.accounts.has_totp("admin1") is True
    assert client.get("/profiles/store").status_code == 200


def test_recovery_code_logs_in(reload_api, tmp_path):
    mod = _accounts_api(reload_api, tmp_path)
    _secret, codes = _enroll(TestClient(mod.app), "admin1", "motdepasse1")

    client = TestClient(mod.app)
    body = client.post("/login", json={"username": "admin1", "password": "motdepasse1"}).json()
    resp = client.post("/login/totp", json={"challenge": body["challenge"], "code": codes[0]})
    assert resp.status_code == 200
    assert client.get("/profiles/store").status_code == 200

    # usage unique
    other = TestClient(mod.app)
    body = other.post("/login", json={"username": "admin1", "password": "motdepasse1"}).json()
    reuse = other.post("/login/totp", json={"challenge": body["challenge"], "code": codes[0]})
    assert reuse.status_code == 401


def test_wrong_totp_counts_toward_lockout(reload_api, tmp_path):
    mod = _accounts_api(reload_api, tmp_path)
    secret = _login(TestClient(mod.app), "admin1", "motdepasse1")

    client = TestClient(mod.app)
    body = client.post("/login", json={"username": "admin1", "password": "motdepasse1"}).json()
    for _ in range(5):
        resp = client.post("/login/totp", json={"challenge": body["challenge"], "code": _wrong_code(secret)})
        assert resp.status_code == 401
    locked = client.post("/login/totp", json={"challenge": body["challenge"], "code": _fresh_code(secret)})
    assert locked.status_code == 429
    # le verrou porte sur l'identifiant : le mot de passe aussi est bloque
    again = client.post("/login", json={"username": "admin1", "password": "motdepasse1"})
    assert again.status_code == 429


def test_password_success_does_not_reset_totp_failures(reload_api, tmp_path):
    """Sinon, connaissant le mot de passe, on pourrait enchainer 4 essais
    TOTP, se reconnecter (remise a zero), et recommencer sans fin."""
    mod = _accounts_api(reload_api, tmp_path)
    secret = _login(TestClient(mod.app), "admin1", "motdepasse1")

    client = TestClient(mod.app)
    for _ in range(5):
        body = client.post("/login", json={"username": "admin1", "password": "motdepasse1"}).json()
        resp = client.post("/login/totp", json={"challenge": body["challenge"], "code": _wrong_code(secret)})
        assert resp.status_code == 401
    assert client.post("/login", json={"username": "admin1", "password": "motdepasse1"}).status_code == 429


def test_expired_challenge_rejected(reload_api, tmp_path, monkeypatch):
    mod = _accounts_api(reload_api, tmp_path)
    secret = _login(TestClient(mod.app), "admin1", "motdepasse1")

    client = TestClient(mod.app)
    body = client.post("/login", json={"username": "admin1", "password": "motdepasse1"}).json()
    real_monotonic = time.monotonic
    monkeypatch.setattr(mod.time, "monotonic", lambda: real_monotonic() + 301)
    resp = client.post("/login/totp", json={"challenge": body["challenge"], "code": _fresh_code(secret)})
    assert resp.status_code == 401
    assert resp.json()["detail"] == "Étape de connexion expirée, recommencez."
    assert client.get("/auth/status").json()["authenticated"] is False


def test_unknown_challenge_rejected(reload_api, tmp_path):
    mod = _accounts_api(reload_api, tmp_path)
    client = TestClient(mod.app)
    for path, payload in (
        ("/login/totp", {"challenge": "inconnu", "code": "123456"}),
        ("/login/totp/setup", {"challenge": "inconnu"}),
        ("/login/totp/confirm", {"challenge": "inconnu", "code": "123456"}),
    ):
        resp = client.post(path, json=payload)
        assert resp.status_code == 401, path
        assert resp.json()["detail"] == "Étape de connexion expirée, recommencez."


def test_challenge_single_use(reload_api, tmp_path):
    mod = _accounts_api(reload_api, tmp_path)
    secret = _login(TestClient(mod.app), "admin1", "motdepasse1")

    client = TestClient(mod.app)
    body = client.post("/login", json={"username": "admin1", "password": "motdepasse1"}).json()
    ok = client.post("/login/totp", json={"challenge": body["challenge"], "code": _fresh_code(secret)})
    assert ok.status_code == 200

    other = TestClient(mod.app)
    reuse = other.post("/login/totp", json={"challenge": body["challenge"], "code": _fresh_code(secret)})
    assert reuse.status_code == 401
    assert other.get("/auth/status").json()["authenticated"] is False


def test_setup_challenge_single_use(reload_api, tmp_path):
    mod = _accounts_api(reload_api, tmp_path)
    client = TestClient(mod.app)
    body = client.post("/login", json={"username": "admin1", "password": "motdepasse1"}).json()
    secret = client.post("/login/totp/setup", json={"challenge": body["challenge"]}).json()["secret"]
    challenge = body["challenge"]
    ok = client.post("/login/totp/confirm", json={"challenge": challenge, "code": _fresh_code(secret)})
    assert ok.status_code == 200

    reuse = TestClient(mod.app).post("/login/totp/setup", json={"challenge": body["challenge"]})
    assert reuse.status_code == 401


def test_totp_challenge_unusable_for_setup(reload_api, tmp_path):
    """Un challenge de l'etape `totp` (compte deja enrole) ne doit jamais
    permettre de remplacer le second facteur avec le seul mot de passe."""
    mod = _accounts_api(reload_api, tmp_path)
    secret = _login(TestClient(mod.app), "admin1", "motdepasse1")

    client = TestClient(mod.app)
    body = client.post("/login", json={"username": "admin1", "password": "motdepasse1"}).json()
    assert body["step"] == "totp"
    assert client.post("/login/totp/setup", json={"challenge": body["challenge"]}).status_code in (401, 409)
    other_secret = mod.accounts.new_totp_secret()
    confirm = client.post(
        "/login/totp/confirm", json={"challenge": body["challenge"], "code": pyotp.TOTP(other_secret).now()}
    )
    assert confirm.status_code in (401, 409)
    # le secret d'origine est intact
    _login(TestClient(mod.app), "admin1", "motdepasse1", secret)


def test_setup_challenge_unusable_for_totp_step(reload_api, tmp_path):
    mod = _accounts_api(reload_api, tmp_path)
    client = TestClient(mod.app)
    body = client.post("/login", json={"username": "admin1", "password": "motdepasse1"}).json()
    assert body["step"] == "totp_setup"
    resp = client.post("/login/totp", json={"challenge": body["challenge"], "code": "123456"})
    assert resp.status_code == 401
    assert client.get("/auth/status").json()["authenticated"] is False


def test_setup_refused_if_totp_enrolled_meanwhile(reload_api, tmp_path):
    """Deux challenges `totp_setup` ouverts en parallele : une fois le TOTP
    enrole par l'un, l'autre ne doit plus pouvoir l'ecraser."""
    mod = _accounts_api(reload_api, tmp_path)
    first = TestClient(mod.app)
    second = TestClient(mod.app)
    body1 = first.post("/login", json={"username": "admin1", "password": "motdepasse1"}).json()
    body2 = second.post("/login", json={"username": "admin1", "password": "motdepasse1"}).json()
    secret2 = second.post("/login/totp/setup", json={"challenge": body2["challenge"]}).json()["secret"]
    secret1 = first.post("/login/totp/setup", json={"challenge": body1["challenge"]}).json()["secret"]
    ok = first.post(
        "/login/totp/confirm", json={"challenge": body1["challenge"], "code": _fresh_code(secret1)}
    )
    assert ok.status_code == 200

    late = second.post(
        "/login/totp/confirm", json={"challenge": body2["challenge"], "code": _fresh_code(secret2)}
    )
    assert late.status_code == 409
    # le challenge refuse est retire : plus utilisable ensuite
    assert second.post("/login/totp/setup", json={"challenge": body2["challenge"]}).status_code == 401

    third = TestClient(mod.app)
    body3 = third.post("/login", json={"username": "admin1", "password": "motdepasse1"}).json()
    assert body3["step"] == "totp"
    assert second.get("/auth/status").json()["authenticated"] is False
    _login(TestClient(mod.app), "admin1", "motdepasse1", secret1)


def test_setup_refused_if_totp_enrolled_before_setup(reload_api, tmp_path):
    mod = _accounts_api(reload_api, tmp_path)
    late = TestClient(mod.app)
    body = late.post("/login", json={"username": "admin1", "password": "motdepasse1"}).json()
    assert body["step"] == "totp_setup"
    _login(TestClient(mod.app), "admin1", "motdepasse1")
    assert late.post("/login/totp/setup", json={"challenge": body["challenge"]}).status_code == 409


def test_confirm_requires_setup_first(reload_api, tmp_path):
    mod = _accounts_api(reload_api, tmp_path)
    client = TestClient(mod.app)
    body = client.post("/login", json={"username": "admin1", "password": "motdepasse1"}).json()
    resp = client.post("/login/totp/confirm", json={"challenge": body["challenge"], "code": "123456"})
    assert resp.status_code == 400
    assert mod.accounts.has_totp("admin1") is False


def test_auth_status_reports_username(reload_api, tmp_path):
    mod = _accounts_api(reload_api, tmp_path)
    client = TestClient(mod.app)
    assert client.get("/auth/status").json()["username"] is None
    _login(client, "admin1", "motdepasse1")
    body = client.get("/auth/status").json()
    assert body["authenticated"] is True
    assert body["username"] == "admin1"
    assert "token_login_enabled" not in body
    # le token Bearer n'est pas une session web : pas d'identite
    bearer = TestClient(mod.app).get("/auth/status", headers={"Authorization": "Bearer secret123"}).json()
    assert bearer["username"] is None


# --------------------------------------------------------------------------- #
# Comptes administrateurs nommes (NFOGEN_ACCOUNTS_FILE). Leur gestion est
# reservee a une session web (passee par le TOTP) : le token Bearer est
# refuse sur /accounts*, sauf l'amorcage du tout premier compte.
# --------------------------------------------------------------------------- #
def test_accounts_bootstrap_open_without_auth_on_fully_open_instance(reload_api, tmp_path):
    """Le tout premier compte peut etre cree sans authentification, mais
    UNIQUEMENT si rien ne protege encore l'instance (ni token, ni compte
    existant) : equivalent a activer la protection depuis un etat
    entierement ouvert, pas a la contourner. La creation n'ouvre pas de
    session : on passe ensuite par la connexion et l'enrolement TOTP."""
    mod = reload_api(NFOGEN_API_TOKEN=None, NFOGEN_ACCOUNTS_FILE=str(tmp_path / "accounts.json"))
    client = TestClient(mod.app)
    assert client.get("/auth/status").json()["accounts_bootstrap_available"] is True

    resp = client.post("/accounts", json={"username": "admin1", "password": "secret123"})
    assert resp.status_code == 200
    status = client.get("/auth/status").json()
    assert status["accounts_bootstrap_available"] is False
    assert status["authenticated"] is False

    login = client.post("/login", json={"username": "admin1", "password": "secret123"})
    assert login.status_code == 200
    assert login.json()["step"] == "totp_setup"


def test_accounts_bootstrap_blocked_once_token_configured(reload_api, tmp_path):
    """Si un token est deja configure, la creation d'un compte exige une
    authentification valable -- on ne peut pas creer un acces admin
    supplementaire en contournant une protection deja active."""
    mod = reload_api(NFOGEN_API_TOKEN="secret123", NFOGEN_ACCOUNTS_FILE=str(tmp_path / "accounts.json"))
    client = TestClient(mod.app)
    resp = client.post("/accounts", json={"username": "admin1", "password": "secret123"})
    assert resp.status_code == 401


def test_accounts_bootstrap_blocked_once_an_account_exists(reload_api, tmp_path):
    mod = reload_api(NFOGEN_API_TOKEN=None, NFOGEN_ACCOUNTS_FILE=str(tmp_path / "accounts.json"))
    client = TestClient(mod.app)
    client.post("/accounts", json={"username": "admin1", "password": "secret123"})

    resp = client.post("/accounts", json={"username": "admin2", "password": "autresecret"})
    assert resp.status_code == 401


def test_accounts_bootstrap_is_not_a_race(reload_api, tmp_path):
    """Deux requetes POST /accounts concurrentes, toutes deux lancees pendant
    la fenetre de bootstrap (aucun compte encore visible), ne doivent PAS
    pouvoir creer chacune un compte sans authentification : une seule doit
    reussir, l'autre doit retomber sur `require_session` (401, puisqu'un
    compte existe desormais). Sans le verrou de `create_account_route`
    (`_ACCOUNTS_BOOTSTRAP_LOCK`), FastAPI execute les routes synchrones dans
    un threadpool -- les deux requetes pourraient lire "aucun compte" avant
    que l'une n'ait ecrit le sien, et donc toutes deux passer le controle de
    bootstrap. On elargit deliberement la fenetre de course avec un delai
    artificiel dans `accounts.list_accounts` pour rendre le test deterministe
    plutot que de dependre du hasard de l'ordonnancement des threads."""
    from concurrent.futures import ThreadPoolExecutor

    mod = reload_api(NFOGEN_API_TOKEN=None, NFOGEN_ACCOUNTS_FILE=str(tmp_path / "accounts.json"))
    client = TestClient(mod.app)

    original_list_accounts = mod.accounts.list_accounts

    def slow_list_accounts():
        time.sleep(0.05)
        return original_list_accounts()

    mod.accounts.list_accounts = slow_list_accounts

    def _post(username: str):
        return client.post("/accounts", json={"username": username, "password": "secret123"})

    with ThreadPoolExecutor(max_workers=2) as pool:
        f1 = pool.submit(_post, "admin1")
        f2 = pool.submit(_post, "admin2")
        statuses = sorted([f1.result().status_code, f2.result().status_code])

    assert statuses == [200, 401], (
        "les deux requetes concurrentes ont reussi sans authentification "
        f"(statuts obtenus : {statuses}) : la fenetre de bootstrap n'est pas verrouillee."
    )
    # Un seul des deux comptes a effectivement ete cree (peu importe lequel a
    # gagne la course) : la seconde tentative a bien ete traitee comme une
    # creation NORMALE (authentification requise), pas comme un second
    # bootstrap.
    assert len(original_list_accounts()) == 1


def test_accounts_create_requires_session_once_protected(reload_api, tmp_path):
    mod = reload_api(NFOGEN_API_TOKEN=None, NFOGEN_ACCOUNTS_FILE=str(tmp_path / "accounts.json"))
    client = TestClient(mod.app)
    client.post("/accounts", json={"username": "admin1", "password": "secret123"})  # amorcage
    _login(client, "admin1", "secret123")

    resp = client.post("/accounts", json={"username": "admin2", "password": "autresecret"})
    assert resp.status_code == 200
    assert client.get("/accounts").json() == [
        {"username": "admin1", "totp_enabled": True},
        {"username": "admin2", "totp_enabled": False},
    ]
    # un compte cree ainsi n'a pas de session : il enrolera son TOTP
    first = TestClient(mod.app).post("/login", json={"username": "admin2", "password": "autresecret"})
    assert first.json()["step"] == "totp_setup"


def test_accounts_routes_refuse_bearer_token(reload_api, tmp_path):
    mod = _accounts_api(reload_api, tmp_path)
    client = TestClient(mod.app)
    headers = {"Authorization": "Bearer secret123"}
    assert client.get("/accounts", headers=headers).status_code == 401
    assert client.post(
        "/accounts", json={"username": "admin2", "password": "autresecret"}, headers=headers
    ).status_code == 401
    assert client.delete("/accounts/admin1", headers=headers).status_code == 401
    reset = client.post("/accounts/admin1/reset-totp", json={"code": "123456"}, headers=headers)
    assert reset.status_code == 401
    assert client.post("/account/recovery-codes", json={"code": "123456"}, headers=headers).status_code == 401
    assert mod.accounts.list_accounts() == ["admin1"]
    # le token garde toutes les autres routes protegees
    assert client.get("/profiles/store", headers=headers).status_code == 200


def test_accounts_login_unlocks_profile_management(reload_api, tmp_path):
    mod = reload_api(NFOGEN_API_TOKEN=None, NFOGEN_ACCOUNTS_FILE=str(tmp_path / "accounts.json"))
    client = TestClient(mod.app)
    client.post("/accounts", json={"username": "admin1", "password": "secret123"})

    assert client.get("/profiles/store").status_code == 401  # le simple fichier ne suffit pas

    login = client.post("/login", json={"username": "admin1", "password": "mauvais"})
    assert login.status_code == 401

    _login(client, "admin1", "secret123")
    assert client.get("/profiles/store").status_code == 400  # NFOGEN_PROFILES_DIR absente, mais authentifie


def test_accounts_delete_revokes_active_sessions_immediately(reload_api, tmp_path):
    """L'interet de comptes distincts : revoquer UN acces precis sans
    toucher aux autres. Une session deja ouverte pour le compte supprime
    doit cesser de fonctionner immediatement, pas seulement au redemarrage."""
    mod = _accounts_api(reload_api, tmp_path)
    # un 2e compte : supprimer le dernier compte restant est refuse (cf.
    # test_accounts_delete_refuses_last_account), il en faut un autre.
    mod.accounts.create_account("admin2", "autresecret")

    victim_client = TestClient(mod.app)
    _login(victim_client, "admin1", "motdepasse1")
    assert victim_client.get("/profiles/store").status_code == 200  # session valable

    admin_client = TestClient(mod.app)
    _login(admin_client, "admin2", "autresecret")
    assert admin_client.delete("/accounts/admin1").status_code == 200
    assert victim_client.get("/profiles/store").status_code == 401  # session revoquee
    assert admin_client.get("/profiles/store").status_code == 200


def test_accounts_delete_refuses_last_account(reload_api, tmp_path):
    mod = _accounts_api(reload_api, tmp_path)
    client = TestClient(mod.app)
    _login(client, "admin1", "motdepasse1")

    resp = client.delete("/accounts/admin1")
    assert resp.status_code == 400


def test_reset_totp_requires_fresh_code(reload_api, tmp_path):
    mod = _accounts_api(reload_api, tmp_path)
    mod.accounts.create_account("admin2", "autresecret")
    admin = TestClient(mod.app)
    admin_secret, admin_codes = _enroll(admin, "admin1", "motdepasse1")
    target = TestClient(mod.app)
    _login(target, "admin2", "autresecret")
    assert target.get("/profiles/store").status_code == 200

    assert admin.post("/accounts/admin2/reset-totp", json={}).status_code == 403
    wrong = admin.post("/accounts/admin2/reset-totp", json={"code": _wrong_code(admin_secret)})
    assert wrong.status_code == 403
    assert wrong.json()["detail"] == "Code de vérification invalide."
    # un code de secours ne suffit pas pour une action sensible
    assert admin.post("/accounts/admin2/reset-totp", json={"code": admin_codes[0]}).status_code == 403
    assert mod.accounts.has_totp("admin2") is True

    ok = admin.post("/accounts/admin2/reset-totp", json={"code": _fresh_code(admin_secret)})
    assert ok.status_code == 200
    assert mod.accounts.has_totp("admin2") is False
    assert target.get("/profiles/store").status_code == 401  # sessions de la cible revoquees
    assert admin.get("/profiles/store").status_code == 200
    again = TestClient(mod.app).post("/login", json={"username": "admin2", "password": "autresecret"})
    assert again.json()["step"] == "totp_setup"


def test_regenerate_recovery_codes_requires_fresh_code(reload_api, tmp_path):
    mod = _accounts_api(reload_api, tmp_path)
    client = TestClient(mod.app)
    secret, old_codes = _enroll(client, "admin1", "motdepasse1")

    assert client.post("/account/recovery-codes", json={}).status_code == 403
    assert client.post("/account/recovery-codes", json={"code": _wrong_code(secret)}).status_code == 403
    assert client.post("/account/recovery-codes", json={"code": old_codes[0]}).status_code == 403

    resp = client.post("/account/recovery-codes", json={"code": _fresh_code(secret)})
    assert resp.status_code == 200
    new_codes = resp.json()["recovery_codes"]
    assert len(new_codes) == 8
    assert not set(new_codes) & set(old_codes)

    other = TestClient(mod.app)
    body = other.post("/login", json={"username": "admin1", "password": "motdepasse1"}).json()
    challenge = body["challenge"]
    assert other.post("/login/totp", json={"challenge": challenge, "code": old_codes[1]}).status_code == 401
    assert other.post("/login/totp", json={"challenge": challenge, "code": new_codes[0]}).status_code == 200


def test_sensitive_account_routes_require_session(reload_api, tmp_path):
    mod = _accounts_api(reload_api, tmp_path)
    client = TestClient(mod.app)
    assert client.get("/accounts").status_code == 401
    assert client.post("/accounts/admin1/reset-totp", json={"code": "123456"}).status_code == 401
    assert client.post("/account/recovery-codes", json={"code": "123456"}).status_code == 401


# --------------------------------------------------------------------------- #
# Cles API nommees : Bearer a la place du token unique, gerees depuis une
# session web (routes /api-keys*, TOTP frais pour creer et revoquer).
# --------------------------------------------------------------------------- #
def _keys_api(reload_api, tmp_path, **env):
    settings = {"NFOGEN_API_KEYS_FILE": str(tmp_path / "keys.json")}
    settings.update(env)
    return _accounts_api(reload_api, tmp_path, **settings)


def _create_key(client, secret: str, name: str = "radarr") -> tuple[dict, str]:
    resp = client.post("/api-keys", json={"name": name, "code": _fresh_code(secret)})
    assert resp.status_code == 200, resp.text
    body = resp.json()
    return body["key"], body["secret"]


def test_named_key_authorizes_token_routes(reload_api, tmp_path):
    mod = _keys_api(reload_api, tmp_path)
    admin = TestClient(mod.app)
    secret = _login(admin, "admin1", "motdepasse1")
    key, key_secret = _create_key(admin, secret)
    assert key_secret.startswith("nfogen_")
    assert "hash" not in key

    caller = TestClient(mod.app)
    assert caller.get("/dashboard").status_code == 401
    assert caller.get("/dashboard", headers={"Authorization": f"Bearer {key_secret}"}).status_code == 200
    listed = admin.get("/api-keys").json()["keys"]
    assert listed[0]["last_used_at"] is not None


def test_named_key_works_without_env_token(reload_api, tmp_path):
    mod = _keys_api(reload_api, tmp_path, NFOGEN_API_TOKEN=None)
    admin = TestClient(mod.app)
    secret = _login(admin, "admin1", "motdepasse1")
    _key, key_secret = _create_key(admin, secret)

    caller = TestClient(mod.app)
    assert caller.get("/dashboard", headers={"Authorization": f"Bearer {key_secret}"}).status_code == 200
    assert caller.get("/dashboard", headers={"Authorization": "Bearer nfogen_faux"}).status_code == 401
    assert caller.get("/dashboard").status_code == 401


def test_bearer_never_reaches_session_routes(reload_api, tmp_path):
    mod = _keys_api(reload_api, tmp_path)
    admin = TestClient(mod.app)
    secret = _login(admin, "admin1", "motdepasse1")
    key, key_secret = _create_key(admin, secret)

    caller = TestClient(mod.app)
    for bearer in ("secret123", key_secret):
        headers = {"Authorization": f"Bearer {bearer}"}
        assert caller.get("/accounts", headers=headers).status_code == 401
        assert caller.post(
            "/accounts", json={"username": "admin2", "password": "autresecret"}, headers=headers
        ).status_code == 401
        assert caller.delete("/accounts/x", headers=headers).status_code == 401
        assert caller.post("/accounts/x/reset-totp", json={"code": "123456"}, headers=headers).status_code == 401
        assert caller.post("/account/recovery-codes", json={"code": "123456"}, headers=headers).status_code == 401
        assert caller.get("/api-keys", headers=headers).status_code == 401
        assert caller.post("/api-keys", json={"name": "x", "code": "123456"}, headers=headers).status_code == 401
        assert caller.post(
            f"/api-keys/{key['id']}/revoke", json={"code": "123456"}, headers=headers
        ).status_code == 401
    assert len(mod.api_keys.list_keys()) == 1


def test_create_and_revoke_need_fresh_totp(reload_api, tmp_path):
    mod = _keys_api(reload_api, tmp_path)
    admin = TestClient(mod.app)
    secret = _login(admin, "admin1", "motdepasse1")

    assert admin.post("/api-keys", json={"name": "radarr"}).status_code == 403
    wrong = admin.post("/api-keys", json={"name": "radarr", "code": _wrong_code(secret)})
    assert wrong.status_code == 403
    assert mod.api_keys.list_keys() == []

    code = _fresh_code(secret)
    ok = admin.post("/api-keys", json={"name": "radarr", "code": code})
    assert ok.status_code == 200
    # code deja utilise : refuse
    assert admin.post("/api-keys", json={"name": "autre", "code": code}).status_code == 403
    key_secret = ok.json()["secret"]
    key_id = ok.json()["key"]["id"]
    caller = TestClient(mod.app)
    headers = {"Authorization": f"Bearer {key_secret}"}
    assert caller.get("/dashboard", headers=headers).status_code == 200

    assert admin.post(f"/api-keys/{key_id}/revoke", json={"code": _wrong_code(secret)}).status_code == 403
    assert caller.get("/dashboard", headers=headers).status_code == 200
    revoked = admin.post(f"/api-keys/{key_id}/revoke", json={"code": _fresh_code(secret)})
    assert revoked.status_code == 200
    assert revoked.json() == {"status": "ok"}
    assert caller.get("/dashboard", headers=headers).status_code == 401


def test_create_empty_name_and_revoke_unknown_id(reload_api, tmp_path):
    mod = _keys_api(reload_api, tmp_path)
    admin = TestClient(mod.app)
    secret = _login(admin, "admin1", "motdepasse1")

    empty = admin.post("/api-keys", json={"name": "   ", "code": _fresh_code(secret)})
    assert empty.status_code == 400
    unknown = admin.post("/api-keys/inconnu/revoke", json={"code": _fresh_code(secret)})
    assert unknown.status_code == 404


def test_list_hides_hash_and_reports_env_token(reload_api, tmp_path):
    mod = _keys_api(reload_api, tmp_path)
    admin = TestClient(mod.app)
    secret = _login(admin, "admin1", "motdepasse1")
    _create_key(admin, secret)
    body = admin.get("/api-keys").json()
    assert body["configured"] is True
    assert body["env_token"] is True
    assert len(body["keys"]) == 1
    assert all("hash" not in k for k in body["keys"])
    assert "hash" not in admin.get("/api-keys").text



def test_list_reports_no_env_token(reload_api, tmp_path):
    mod = _keys_api(reload_api, tmp_path, NFOGEN_API_TOKEN=None)
    admin = TestClient(mod.app)
    _login(admin, "admin1", "motdepasse1")
    assert admin.get("/api-keys").json()["env_token"] is False


def test_keys_file_defaults_next_to_accounts(reload_api, tmp_path):
    mod = _keys_api(reload_api, tmp_path, NFOGEN_API_KEYS_FILE=None)
    admin = TestClient(mod.app)
    secret = _login(admin, "admin1", "motdepasse1")
    assert admin.get("/api-keys").json()["configured"] is True
    _create_key(admin, secret)
    assert (tmp_path / "api_keys.json").is_file()


def test_delete_account_revokes_its_keys(reload_api, tmp_path):
    mod = _keys_api(reload_api, tmp_path)
    mod.accounts.create_account("admin2", "autresecret")
    admin1 = TestClient(mod.app)
    secret1 = _login(admin1, "admin1", "motdepasse1")
    _k1, key1 = _create_key(admin1, secret1, "cle admin1")
    admin2 = TestClient(mod.app)
    secret2 = _login(admin2, "admin2", "autresecret")
    _k2, key2 = _create_key(admin2, secret2, "cle admin2")

    assert admin1.delete("/accounts/admin2").status_code == 200
    caller = TestClient(mod.app)
    assert caller.get("/dashboard", headers={"Authorization": f"Bearer {key2}"}).status_code == 401
    assert caller.get("/dashboard", headers={"Authorization": f"Bearer {key1}"}).status_code == 200


def test_reset_totp_keeps_keys(reload_api, tmp_path):
    mod = _keys_api(reload_api, tmp_path)
    mod.accounts.create_account("admin2", "autresecret")
    admin1 = TestClient(mod.app)
    secret1 = _login(admin1, "admin1", "motdepasse1")
    admin2 = TestClient(mod.app)
    secret2 = _login(admin2, "admin2", "autresecret")
    _k2, key2 = _create_key(admin2, secret2, "cle admin2")

    reset = admin1.post("/accounts/admin2/reset-totp", json={"code": _fresh_code(secret1)})
    assert reset.status_code == 200
    caller = TestClient(mod.app)
    assert caller.get("/dashboard", headers={"Authorization": f"Bearer {key2}"}).status_code == 200


def test_key_usage_flush_failure_does_not_block_request(reload_api, tmp_path, monkeypatch):
    mod = _keys_api(reload_api, tmp_path)
    admin = TestClient(mod.app)
    secret = _login(admin, "admin1", "motdepasse1")
    _key, key_secret = _create_key(admin, secret)

    def boom(_key_id):
        raise OSError("disque plein")

    monkeypatch.setattr(mod.api_keys, "mark_used", boom)
    caller = TestClient(mod.app)
    assert caller.get("/dashboard", headers={"Authorization": f"Bearer {key_secret}"}).status_code == 200


def test_login_lockout_after_too_many_failed_attempts(reload_api, tmp_path):
    mod = reload_api(NFOGEN_API_TOKEN=None, NFOGEN_ACCOUNTS_FILE=str(tmp_path / "accounts.json"))
    client = TestClient(mod.app)
    client.post("/accounts", json={"username": "admin1", "password": "secret123"})

    for _ in range(5):
        resp = client.post("/login", json={"username": "admin1", "password": "mauvais"})
        assert resp.status_code == 401

    locked = client.post("/login", json={"username": "admin1", "password": "secret123"})
    assert locked.status_code == 429


def test_login_lockout_is_per_account_not_global(reload_api, tmp_path):
    mod = _accounts_api(reload_api, tmp_path)
    mod.accounts.create_account("admin2", "autresecret")
    client = TestClient(mod.app)

    for _ in range(5):
        client.post("/login", json={"username": "admin1", "password": "mauvais"})
    assert client.post("/login", json={"username": "admin1", "password": "motdepasse1"}).status_code == 429

    # admin1 verrouille, mais admin2 doit toujours pouvoir se connecter normalement
    _login(TestClient(mod.app), "admin2", "autresecret")


def test_login_requires_some_credential(reload_api):
    mod = reload_api(NFOGEN_API_TOKEN=None)
    client = TestClient(mod.app)
    resp = client.post("/login", json={})
    assert resp.status_code == 400


# --------------------------------------------------------------------------- #
# Expiration des sessions (audit du 2026-08-11) : avant ce correctif, une
# session ne disparaissait jamais tant que le processus tournait, meme
# totalement inactive -- un cookie vole restait valable indefiniment. Deux
# mecanismes independants, testes separement : inactivite (glissante) et duree
# de vie absolue (non glissante, protege meme un cookie reutilise a intervalles
# reguliers). `_LOGIN_ATTEMPTS`/`_SESSIONS`/`_CHALLENGES` sont aussi purges pour
# eviter une croissance non bornee (attaquant anonyme sur /login avec des
# identifiants distincts, sessions ou challenges jamais reutilises).
# --------------------------------------------------------------------------- #
def test_session_default_timeouts_match_documented_defaults(reload_api):
    """24h d'inactivite, 7 jours de duree de vie absolue -- valeurs par defaut
    sans NFOGEN_SESSION_IDLE_TIMEOUT_MINUTES/NFOGEN_SESSION_MAX_LIFETIME_HOURS."""
    mod = reload_api(NFOGEN_SESSION_IDLE_TIMEOUT_MINUTES=None, NFOGEN_SESSION_MAX_LIFETIME_HOURS=None)
    assert mod._SESSION_IDLE_TIMEOUT_SECONDS == 1440 * 60
    assert mod._SESSION_MAX_LIFETIME_SECONDS == 168 * 3600


def test_session_expires_after_real_idle_timeout(reload_api, tmp_path):
    """Bout en bout, avec un vrai delai (pas de mock d'horloge) : prouve que
    NFOGEN_SESSION_IDLE_TIMEOUT_MINUTES est bien branchee jusqu'a l'appel HTTP,
    pas seulement en isolation sur les fonctions internes ci-dessous."""
    mod = _accounts_api(reload_api, tmp_path, NFOGEN_SESSION_IDLE_TIMEOUT_MINUTES="0.002")  # ~0.12s
    client = TestClient(mod.app)
    _login(client, "admin1", "motdepasse1")
    assert client.get("/profiles/store").status_code == 200

    time.sleep(0.3)
    assert client.get("/profiles/store").status_code == 401


def _session_cookie(client) -> str:
    return next(c.value for c in client.cookies.jar if c.name == "nfogen_session")


def test_touch_session_expires_on_idle_timeout(reload_api, tmp_path, monkeypatch):
    """Version deterministe (sans sleep) de la meme garantie, sur la fonction
    interne : `_touch_session` purge IMMEDIATEMENT une session expiree par
    inactivite, sans attendre le balayage periodique."""
    mod = _accounts_api(reload_api, tmp_path)
    client = TestClient(mod.app)
    _login(client, "admin1", "motdepasse1")
    cookie = _session_cookie(client)
    assert cookie in mod._SESSIONS

    monkeypatch.setattr(mod, "_SESSION_IDLE_TIMEOUT_SECONDS", -1.0)  # deja "expiree" par definition
    assert mod._touch_session(cookie) is False
    assert cookie not in mod._SESSIONS  # purgee immediatement, pas seulement rejetee


def test_touch_session_expires_at_max_lifetime_despite_recent_activity(reload_api, tmp_path, monkeypatch):
    """La duree de vie ABSOLUE n'est pas glissante : une session tres recemment
    utilisee (idle timeout large, donc pas expiree par inactivite) doit quand
    meme expirer si sa duree de vie totale depasse NFOGEN_SESSION_MAX_LIFETIME_HOURS."""
    mod = _accounts_api(reload_api, tmp_path)
    client = TestClient(mod.app)
    _login(client, "admin1", "motdepasse1")
    assert client.get("/profiles/store").status_code == 200  # rafraichit last_seen

    monkeypatch.setattr(mod, "_SESSION_MAX_LIFETIME_SECONDS", -1.0)  # deja "trop vieille" par definition
    resp = client.get("/profiles/store")
    assert resp.status_code == 401


def test_sweep_removes_stale_login_attempts(reload_api, monkeypatch):
    """`_LOGIN_ATTEMPTS` ne doit pas grossir indefiniment : une entree sans
    nouvelle tentative depuis NFOGEN_LOGIN_ATTEMPTS_TTL (ici forcee a expirer
    immediatement) est purgee par `_sweep_stale_entries`."""
    mod = reload_api(NFOGEN_API_TOKEN="secret123")
    mod._record_login_failure("un_identifiant_quelconque")
    assert "un_identifiant_quelconque" in mod._LOGIN_ATTEMPTS

    monkeypatch.setattr(mod, "_LOGIN_ATTEMPTS_TTL_SECONDS", -1.0)
    # cf. test_sweep_removes_stale_generate_rate_limit_entries : neutralise
    # l'intervalle plutot que de supposer que time.monotonic() est "grand".
    monkeypatch.setattr(mod, "_SWEEP_INTERVAL_SECONDS", -1.0)
    monkeypatch.setattr(mod, "_last_sweep", 0.0)  # contourne le throttle du balayage (300s) pour le test
    mod._sweep_stale_entries()
    assert "un_identifiant_quelconque" not in mod._LOGIN_ATTEMPTS


def test_sweep_removes_expired_sessions(reload_api, tmp_path, monkeypatch):
    mod = _accounts_api(reload_api, tmp_path)
    client = TestClient(mod.app)
    _login(client, "admin1", "motdepasse1")
    cookie = _session_cookie(client)
    assert cookie in mod._SESSIONS

    monkeypatch.setattr(mod, "_SESSION_IDLE_TIMEOUT_SECONDS", -1.0)
    monkeypatch.setattr(mod, "_SWEEP_INTERVAL_SECONDS", -1.0)  # idem : cf. test ci-dessus
    monkeypatch.setattr(mod, "_last_sweep", 0.0)
    mod._sweep_stale_entries()
    assert cookie not in mod._SESSIONS


def test_sweep_removes_expired_challenges(reload_api, tmp_path, monkeypatch):
    mod = _accounts_api(reload_api, tmp_path)
    client = TestClient(mod.app)
    body = client.post("/login", json={"username": "admin1", "password": "motdepasse1"}).json()
    assert body["challenge"] in mod._CHALLENGES

    monkeypatch.setattr(mod, "_CHALLENGE_TTL_SECONDS", -1.0)
    monkeypatch.setattr(mod, "_SWEEP_INTERVAL_SECONDS", -1.0)
    monkeypatch.setattr(mod, "_last_sweep", 0.0)
    mod._sweep_stale_entries()
    assert body["challenge"] not in mod._CHALLENGES


def test_sweep_is_throttled_and_does_not_scan_every_request(reload_api, monkeypatch):
    """Le balayage ne doit PAS parcourir les dicts a chaque requete (cout O(n)
    inutile) : tant que NFOGEN... _SWEEP_INTERVAL_SECONDS n'est pas ecoule
    depuis le dernier balayage, un appel supplementaire est un no-op."""
    mod = reload_api(NFOGEN_API_TOKEN="secret123")
    mod._record_login_failure("un_identifiant_quelconque")
    monkeypatch.setattr(mod, "_LOGIN_ATTEMPTS_TTL_SECONDS", -1.0)
    monkeypatch.setattr(mod, "_last_sweep", time.monotonic())  # balayage "tres recent" : throttle actif
    mod._sweep_stale_entries()
    assert "un_identifiant_quelconque" in mod._LOGIN_ATTEMPTS  # pas balaye : throttle non ecoule


def test_health_never_requires_token(reload_api):
    """/health doit rester accessible (supervision) meme avec un token configure."""
    mod = reload_api(NFOGEN_API_TOKEN="secret123")
    client = TestClient(mod.app)
    assert client.get("/health").status_code == 200


# --------------------------------------------------------------------------- #
# CORS
# --------------------------------------------------------------------------- #
def test_no_cors_header_by_default(reload_api):
    mod = reload_api(NFOGEN_CORS_ORIGINS=None)
    client = TestClient(mod.app)
    resp = client.get("/health", headers={"Origin": "http://localhost:5173"})
    assert "access-control-allow-origin" not in resp.headers


def test_cors_header_for_configured_origin(reload_api):
    mod = reload_api(NFOGEN_CORS_ORIGINS="http://localhost:5173")
    client = TestClient(mod.app)
    resp = client.get("/health", headers={"Origin": "http://localhost:5173"})
    assert resp.headers["access-control-allow-origin"] == "http://localhost:5173"


# --------------------------------------------------------------------------- #
# Limite de taille d'upload
# --------------------------------------------------------------------------- #
def test_rejects_oversized_payload(reload_api):
    mod = reload_api(NFOGEN_MAX_UPLOAD_MB="1")
    client = TestClient(mod.app)
    payload = {"category": "game", "data": {"title": "x" * 2_000_000, "platform": "PC"}}
    resp = client.post("/generate/json", json=payload)
    assert resp.status_code == 413


def test_accepts_payload_under_limit(reload_api):
    mod = reload_api(NFOGEN_MAX_UPLOAD_MB="1")
    client = TestClient(mod.app)
    resp = client.post("/generate/json", json=GAME_PAYLOAD)
    assert resp.status_code == 200


def test_generate_upload_enforces_real_byte_count_even_if_content_length_lies(reload_api):
    """Regression : le middleware `_limit_upload_size` ne controle que le
    Content-Length DECLARE par le client -- un client malhonnete (ou un
    transfert sans Content-Length) le contournerait entierement. Le total des
    octets REELLEMENT ecrits sur disque dans `generate_upload` doit lui aussi
    appliquer la limite, independamment de l'en-tete annonce."""
    mod = reload_api(NFOGEN_API_TOKEN=None, NFOGEN_MAX_UPLOAD_MB="1")
    client = TestClient(mod.app)
    big = b"x" * (2 * 1024 * 1024)  # 2 Mo > plafond de 1 Mo
    resp = client.post(
        "/generate",
        data={"category": "ebook", "data": '{"title": "Test"}'},
        files={"files": ("big.bin", big, "application/octet-stream")},
        headers={"content-length": "100"},  # ment sur la taille declaree
    )
    assert resp.status_code == 413


# --------------------------------------------------------------------------- #
# Nom de fichier pour Content-Disposition : pas d'injection d'en-tete HTTP
# --------------------------------------------------------------------------- #
def test_filename_strips_crlf_from_profile_declared_name():
    """Regression : un release_name fourni par l'utilisateur peut devenir le
    nom de fichier impose par un profil (`filename_template`), qui finit
    directement dans l'en-tete Content-Disposition. uvicorn rejette une
    injection CRLF au niveau protocole (verifie manuellement), mais le code
    ne doit pas en dependre : `_filename` doit neutraliser ces caracteres
    lui-meme, quel que soit le serveur ASGI utilise."""
    name = api_module._filename("video", {}, "foo\r\nX-Evil: 1\r\n\r\n<script>")
    assert "\r" not in name
    assert "\n" not in name
    assert name == "fooX-Evil: 1<script>"


def test_filename_strips_quotes_and_backslash():
    name = api_module._filename("video", {}, 'foo".nfo\\')
    assert '"' not in name
    assert "\\" not in name


def test_filename_fallback_path_already_safe():
    name = api_module._filename("game", {"title": "foo\r\nX-Evil: 1"}, None)
    assert "\r" not in name and "\n" not in name


# --------------------------------------------------------------------------- #
# Frontend buildé optionnel (NFOGEN_FRONTEND_DIST) : pas de traversee de chemin
# --------------------------------------------------------------------------- #
def test_frontend_dist_serves_real_files(reload_api, tmp_path):
    frontend_dir = tmp_path / "dist"
    (frontend_dir / "assets").mkdir(parents=True)
    (frontend_dir / "index.html").write_text("<html>index</html>", encoding="utf-8")
    (frontend_dir / "favicon.svg").write_text("<svg></svg>", encoding="utf-8")

    mod = reload_api(NFOGEN_API_TOKEN=None, NFOGEN_FRONTEND_DIST=str(frontend_dir))
    client = TestClient(mod.app)

    assert client.get("/").text == "<html>index</html>"
    assert client.get("/favicon.svg").text == "<svg></svg>"
    assert client.get("/settings").text == "<html>index</html>"  # repli SPA


def test_frontend_dist_blocks_path_traversal(reload_api, tmp_path):
    """Regression : `full_path` (issu de l'URL) etait utilise sans
    normalisation pour construire un chemin disque -- une requete comme
    `GET /../secret.txt` pouvait potentiellement lire un fichier hors du
    dossier frontend, sur une route sans authentification (alerte CodeQL,
    cf. ROADMAP.md)."""
    frontend_dir = tmp_path / "dist"
    (frontend_dir / "assets").mkdir(parents=True)
    (frontend_dir / "index.html").write_text("<html>index</html>", encoding="utf-8")
    secret = tmp_path / "secret.txt"
    secret.write_text("ne doit jamais etre lisible via l'API", encoding="utf-8")

    mod = reload_api(NFOGEN_API_TOKEN=None, NFOGEN_FRONTEND_DIST=str(frontend_dir))
    client = TestClient(mod.app)

    for path in ("/../secret.txt", "/assets/../../secret.txt", "/%2e%2e/secret.txt"):
        resp = client.get(path)
        assert "ne doit jamais" not in resp.text, f"fuite via {path!r}"


# --------------------------------------------------------------------------- #
# Proposition de nom (POST /propose-name, noms de fichiers seuls)
# --------------------------------------------------------------------------- #
def test_propose_name_open_by_default_even_with_token_configured(reload_api):
    mod = reload_api(NFOGEN_API_TOKEN="secret123")
    client = TestClient(mod.app)
    resp = client.post("/propose-name", json={"category": "video", "filenames": ["x.mkv"]})
    assert resp.status_code == 200


def test_propose_name_lockable_via_require_auth_for_generate(reload_api):
    mod = reload_api(NFOGEN_API_TOKEN="secret123", NFOGEN_REQUIRE_AUTH_FOR_GENERATE="1")
    client = TestClient(mod.app)
    resp = client.post("/propose-name", json={"category": "video", "filenames": ["x.mkv"]})
    assert resp.status_code == 401


def test_propose_name_real_c411_video_convention(reload_api):
    mod = reload_api(NFOGEN_API_TOKEN=None)
    client = TestClient(mod.app)
    filenames = [
        "One Piece (1999) - S01E01 - 001 - Im Luffy! [WEBDL-1080p][AC3 2.0][FR+JA][x264 8bit].mkv",
        "One Piece (1999) - S01E02 - 002 - Enter Zoro! [WEBDL-1080p][AC3 2.0][FR+JA][x264 8bit].mkv",
    ]
    resp = client.post("/propose-name", json={"category": "video", "filenames": filenames})
    assert resp.status_code == 200
    body = resp.json()
    # H264, pas x264 : convention C411 pour une source WEB (exigence de
    # moderation C411).
    assert body["name"] == "One.Piece.S01.MULTI.VFF.1080p.WEB.AC3.2.0.H264-NOTAG"
    assert any("équipe" in w for w in body["warnings"])


def test_propose_name_title_hint_fills_gaps_left_by_generic_filename(reload_api):
    """Le tag `Title` embarque dans le conteneur (extrait cote client, ex.
    via mediainfo.js) peut etre transmis en complement des noms de fichiers
    quand ceux-ci ne suffisent pas a determiner la resolution/le codec/l'equipe."""
    mod = reload_api(NFOGEN_API_TOKEN=None)
    client = TestClient(mod.app)
    resp = client.post(
        "/propose-name",
        json={
            "category": "video",
            "filenames": ["One Piece - S01E01 - 001 - Im Luffy!.mkv"],
            "title_hints": ["One Piece S01 ''Arc Morgan'' WebDl 1080p x264 - Chris44"],
        },
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["fields"]["resolution"] == "1080"
    # source WEB (WebDl) -> convention H264, pas x264 (exigence de
    # moderation C411).
    assert body["fields"]["video_codec"] == "H264"
    assert body["fields"]["team"] == "Chris44"


def test_propose_name_unsupported_profile_category_is_400(reload_api):
    mod = reload_api(NFOGEN_API_TOKEN=None)
    client = TestClient(mod.app)
    resp = client.post("/propose-name", json={"category": "audio", "filenames": ["x.flac"]})
    assert resp.status_code == 400


# --------------------------------------------------------------------------- #
# Upload multipart : nom de fichier "speciaux" sans crash
# --------------------------------------------------------------------------- #
def test_generate_upload_filename_dotdot_does_not_crash(reload_api):
    """Regression : Path("..").name vaut litteralement ".." (pas une chaine
    vide) -- un fichier uploade nomme ".." ecrivait dans le PARENT du dossier
    temporaire (IsADirectoryError non rattrapee -> erreur serveur brute)."""
    mod = reload_api(NFOGEN_API_TOKEN=None)
    client = TestClient(mod.app)
    resp = client.post(
        "/generate",
        data={"category": "ebook", "data": '{"title": "Test"}'},
        files={"files": ("..", b"contenu", "application/octet-stream")},
    )
    assert resp.status_code == 200


def test_generate_upload_filename_dot_does_not_crash(reload_api):
    mod = reload_api(NFOGEN_API_TOKEN=None)
    client = TestClient(mod.app)
    resp = client.post(
        "/generate",
        data={"category": "ebook", "data": '{"title": "Test"}'},
        files={"files": (".", b"contenu", "application/octet-stream")},
    )
    assert resp.status_code == 200


# --------------------------------------------------------------------------- #
# Separation erreurs 400 (client) / 500 (serveur, sans fuite de details)
# --------------------------------------------------------------------------- #
def test_run_generate_translates_value_error_to_400(monkeypatch):
    monkeypatch.setattr(
        api_module.engine, "generate", lambda **_: (_ for _ in ()).throw(ValueError("message clair"))
    )
    with pytest.raises(api_module.HTTPException) as exc_info:
        api_module._run_generate()
    assert exc_info.value.status_code == 400
    assert "message clair" in exc_info.value.detail


def test_run_generate_hides_unexpected_error_as_500(monkeypatch):
    monkeypatch.setattr(
        api_module.engine,
        "generate",
        lambda **_: (_ for _ in ()).throw(RuntimeError("secret interne tres prive")),
    )
    with pytest.raises(api_module.HTTPException) as exc_info:
        api_module._run_generate()
    assert exc_info.value.status_code == 500
    assert "secret interne" not in exc_info.value.detail


def test_unknown_category_is_400_via_http(reload_api):
    mod = reload_api(NFOGEN_API_TOKEN=None)
    client = TestClient(mod.app)
    resp = client.post(
        "/generate/json", json={"category": "video", "profile": "inconnu", "data": {"raw_text": "x"}}
    )
    assert resp.status_code == 400


# --------------------------------------------------------------------------- #
# Gestion de profils utilisateur (/profiles/store*)
# --------------------------------------------------------------------------- #
MANAGED_RULES = {
    "game": {
        "requires_field": "release_name",
        "doc": "doc de test",
        "example": "Mon.Jeu-TEAM",
        "tokens": [{"name": "team", "pattern": r"-[A-Z]+$", "level": "required", "error": "team manquante"}],
        "filename_template": "{release_name}.nfo",
    }
}
MANAGED_TEMPLATES = {"game": "{{ title }} - {{ release_name }}"}


@pytest.fixture(autouse=True)
def _cleanup_managed_profiles():
    yield
    for name in ("monprofil", "clone"):
        unregister_profile(name)


def test_store_requires_profiles_dir_configured(reload_api):
    mod = reload_api(NFOGEN_PROFILES_DIR=None, NFOGEN_API_TOKEN=None)
    client = TestClient(mod.app)
    resp = client.get("/profiles/store")
    assert resp.status_code == 400


def test_store_requires_token_when_configured(reload_api, tmp_path):
    mod = reload_api(NFOGEN_PROFILES_DIR=str(tmp_path), NFOGEN_API_TOKEN="secret123")
    client = TestClient(mod.app)
    assert client.get("/profiles/store").status_code == 401
    resp = client.get("/profiles/store", headers={"Authorization": "Bearer secret123"})
    assert resp.status_code == 200


def test_store_full_crud_flow(reload_api, tmp_path):
    mod = reload_api(NFOGEN_PROFILES_DIR=str(tmp_path), NFOGEN_API_TOKEN=None)
    client = TestClient(mod.app)

    create = client.put(
        "/profiles/store/monprofil", json={"rules": MANAGED_RULES, "templates": MANAGED_TEMPLATES}
    )
    assert create.status_code == 200

    assert client.get("/profiles/store").json() == ["monprofil"]

    read = client.get("/profiles/store/monprofil")
    assert read.status_code == 200
    assert read.json()["rules"] == MANAGED_RULES

    delete = client.delete("/profiles/store/monprofil")
    assert delete.status_code == 200
    assert client.get("/profiles/store").json() == []


def test_store_write_invalid_schema_is_400(reload_api, tmp_path):
    mod = reload_api(NFOGEN_PROFILES_DIR=str(tmp_path), NFOGEN_API_TOKEN=None)
    client = TestClient(mod.app)
    resp = client.put(
        "/profiles/store/monprofil", json={"rules": {"game": {"unknown_key": True}}, "templates": {}}
    )
    assert resp.status_code == 400


def test_store_export_then_import(reload_api, tmp_path):
    mod = reload_api(NFOGEN_PROFILES_DIR=str(tmp_path), NFOGEN_API_TOKEN=None)
    client = TestClient(mod.app)
    client.put("/profiles/store/monprofil", json={"rules": MANAGED_RULES, "templates": MANAGED_TEMPLATES})

    export = client.get("/profiles/store/monprofil/export")
    assert export.status_code == 200
    assert export.headers["content-type"] == "application/zip"
    with zipfile.ZipFile(io.BytesIO(export.content)) as zf:
        assert "rules.json" in zf.namelist()
        assert "templates/game.j2" in zf.namelist()

    imported = client.post(
        "/profiles/store/clone/import",
        files={"file": ("monprofil.zip", export.content, "application/zip")},
    )
    assert imported.status_code == 200
    assert client.get("/profiles/store/clone").json()["rules"] == MANAGED_RULES


def test_store_read_unknown_profile_is_400(reload_api, tmp_path):
    mod = reload_api(NFOGEN_PROFILES_DIR=str(tmp_path), NFOGEN_API_TOKEN=None)
    client = TestClient(mod.app)
    resp = client.get("/profiles/store/inexistant")
    assert resp.status_code == 400


# --------------------------------------------------------------------------- #
# Profil livre avec le paquet (C411) : lisible et modifiable comme un profil
# utilisateur normal via /profiles/store/c411 (surcharge du meme nom, cf.
# nfogen/profiles/__init__.py et profile_store.py).
# --------------------------------------------------------------------------- #
def test_store_reads_builtin_c411_without_prior_override(reload_api, tmp_path):
    mod = reload_api(NFOGEN_PROFILES_DIR=str(tmp_path), NFOGEN_API_TOKEN=None)
    client = TestClient(mod.app)
    resp = client.get("/profiles/store/c411")
    assert resp.status_code == 200
    assert "video" in resp.json()["rules"]
    assert client.get("/profiles/store").json() == []  # pas (encore) un profil GERE


def test_store_can_override_then_restore_builtin_c411(reload_api, tmp_path):
    """L'admin peut modifier C411 'dans tous les cas' (token valide) : PUT
    sur /profiles/store/c411 le surcharge comme n'importe quel profil
    utilisateur ; DELETE restaure ensuite la version livree avec le paquet."""
    mod = reload_api(NFOGEN_PROFILES_DIR=str(tmp_path), NFOGEN_API_TOKEN=None)
    client = TestClient(mod.app)

    original = client.get("/profiles/store/c411").json()["rules"]

    put = client.put("/profiles/store/c411", json={"rules": MANAGED_RULES, "templates": MANAGED_TEMPLATES})
    assert put.status_code == 200
    assert client.get("/profiles/store/c411").json()["rules"] == MANAGED_RULES
    assert client.get("/profiles/store").json() == ["c411"]

    delete = client.delete("/profiles/store/c411")
    assert delete.status_code == 200
    assert client.get("/profiles/store").json() == []
    assert client.get("/profiles/store/c411").json()["rules"] == original


# --------------------------------------------------------------------------- #
# /gapscan/* : proteges comme /profiles/store* (meme modele, cf. GAPSCAN.md).
# Clients C411/Sonarr/Radarr remplaces par des doubles de test (pas de reseau
# reel) via monkeypatch des classes importees dans nfogen.api.
# --------------------------------------------------------------------------- #
class _FakeGapscanC411:
    def __init__(self, *args, **kwargs):
        self.closed = False

    def search_movie(self, query=None, imdb_id=None, tmdb_id=None):
        return []

    def search_tv(self, query=None, imdb_id=None, tmdb_id=None, season=None, ep=None):
        return []

    def close(self):
        self.closed = True


class _FakeGapscanRadarr:
    gate: object = None

    def __init__(self, *args, **kwargs):
        self.closed = False

    def list_movie_files(self):
        if self.gate is not None:
            self.gate.wait(timeout=5)
        return [RadarrMovieFile(movie_id=1, title="Matrix", year=1999, imdb_id="tt0133093", tmdb_id=603)]

    def close(self):
        self.closed = True


class _FakeGapscanC411Covered(_FakeGapscanC411):
    """Renvoie toujours une release couvrant exactement 'Matrix' -- utilise
    pour verifier le mode incremental (POST /gapscan/run?incremental=true)."""

    def search_movie(self, query=None, imdb_id=None, tmdb_id=None):
        return [TorznabRelease(title="Matrix", guid="g", link="https://c411.org/x", imdb_id="tt0133093")]


class _FakeGapscanSonarr:
    def __init__(self, *args, **kwargs):
        self.closed = False

    def list_season_files(self):
        return [
            SonarrSeasonFile(
                series_id=1, title="Breaking Bad", year=2008, tvdb_id=81189, imdb_id="tt0903747",
                season_number=1, episode_file_count=1,
            )
        ]

    def close(self):
        self.closed = True


def _patch_gapscan_clients(monkeypatch, mod, radarr_cls=_FakeGapscanRadarr, sonarr_cls=None):
    monkeypatch.setattr(mod, "TorznabClient", _FakeGapscanC411)
    monkeypatch.setattr(mod, "RadarrClient", radarr_cls)
    if sonarr_cls is not None:
        monkeypatch.setattr(mod, "SonarrClient", sonarr_cls)


def _wait_gapscan_done(client, timeout: float = 5.0) -> dict:
    deadline = time.monotonic() + timeout
    while True:
        status = client.get("/gapscan/status").json()
        if status["state"] != "running":
            return status
        if time.monotonic() > deadline:
            raise TimeoutError("le scan de test ne s'est jamais termine")
        time.sleep(0.01)


def test_gapscan_routes_return_501_when_extra_not_installed(reload_api, monkeypatch):
    """Nfogen[api] sans nfogen[gapscan] (httpx absent) doit continuer a
    demarrer normalement -- seules les routes /gapscan/* deviennent
    indisponibles, avec un message explicite plutot qu'une ImportError."""
    mod = reload_api(NFOGEN_API_TOKEN=None)
    monkeypatch.setattr(mod, "_GAPSCAN_AVAILABLE", False)
    client = TestClient(mod.app)
    resp = client.post("/gapscan/run")
    assert resp.status_code == 501
    assert "gapscan" in resp.json()["detail"].lower()


def test_gapscan_routes_require_auth_when_token_configured(reload_api):
    mod = reload_api(NFOGEN_API_TOKEN="secret123")
    client = TestClient(mod.app)
    assert client.get("/gapscan/config").status_code == 401
    assert client.post("/gapscan/run").status_code == 401
    assert client.get("/gapscan/status").status_code == 401
    assert client.get("/gapscan/results").status_code == 401


def test_gapscan_config_reports_which_services_are_configured(reload_api):
    # Cles factices distinctives (pas "x"/"y" -- trop courtes, un simple
    # nom de champ comme "verify_ssl" contient deja un "y" par coincidence,
    # ce qui declenchait un faux positif sur l'assertion anti-fuite plus
    # bas). "SECRETC411"/"SECRETRADARR" restent uniques et improbables en
    # sous-chaine d'un nom de champ JSON.
    mod = reload_api(
        NFOGEN_API_TOKEN=None,
        NFOGEN_C411_API_KEY="SECRETC411",
        NFOGEN_SONARR_URL=None,
        NFOGEN_SONARR_API_KEY=None,
        NFOGEN_RADARR_URL="http://radarr.local",
        NFOGEN_RADARR_API_KEY="SECRETRADARR",
    )
    client = TestClient(mod.app)
    resp = client.get("/gapscan/config")
    assert resp.status_code == 200
    assert resp.json() == {
        "profile": "c411",
        "tracker_configured": True,
        "tracker_base_url": "https://c411.org",
        "sonarr_configured": False,
        "sonarr_url": None,
        "radarr_configured": True,
        "radarr_url": "http://radarr.local",
        "sonarr_path_mappings": {},
        "radarr_path_mappings": {},
        "tracker_announce_url_configured": False,
        "tracker_backup_announce_url_configured": False,
        "staging_dir": str(db.data_dir() / "staging"),
        "qbittorrent_configured": False,
        "qbittorrent_url": None,
        "qbittorrent_verify_ssl": True,
        "tmdb_configured": False,
        "auto_seed": False,
    }
    # jamais la cle elle-meme dans la reponse, meme par accident.
    assert "SECRETC411" not in resp.text and "SECRETRADARR" not in resp.text


def test_gapscan_config_get_defaults_to_c411_profile(reload_api):
    mod = reload_api(NFOGEN_API_TOKEN=None)
    client = TestClient(mod.app)
    resp = client.get("/gapscan/config")
    assert resp.status_code == 200
    assert resp.json()["profile"] == "c411"


def test_gapscan_config_get_accepts_a_profile_query_param(reload_api):
    mod = reload_api(NFOGEN_API_TOKEN=None)
    client = TestClient(mod.app)
    resp = client.get("/gapscan/config", params={"profile": "ygg"})
    assert resp.status_code == 200
    assert resp.json()["profile"] == "ygg"
    assert resp.json()["tracker_configured"] is False  # rien configure pour ce profil


def test_gapscan_config_write_then_read_back(reload_api, tmp_path):
    mod = reload_api(
        NFOGEN_API_TOKEN=None,
    )
    client = TestClient(mod.app)

    put = client.put(
        "/gapscan/config",
        json={"tracker_api_key": "secret", "sonarr_url": "http://sonarr.local", "sonarr_api_key": "sk"},
    )
    assert put.status_code == 200
    assert "secret" not in put.text and "sk" not in put.text  # jamais la cle en retour

    status = client.get("/gapscan/config").json()
    assert status["tracker_configured"] is True
    assert status["sonarr_configured"] is True
    assert status["sonarr_url"] == "http://sonarr.local"


def test_gapscan_config_write_uses_tracker_field_names(reload_api, tmp_path):
    mod = reload_api(
        NFOGEN_API_TOKEN=None,
    )
    client = TestClient(mod.app)

    resp = client.put(
        "/gapscan/config",
        json={"profile": "c411", "tracker_api_key": "secret", "tracker_base_url": "https://c411.org"},
    )
    assert resp.status_code == 200
    assert resp.json()["tracker_configured"] is True
    assert "secret" not in resp.text


def test_gapscan_config_write_accepts_a_profile_field(reload_api, tmp_path):
    mod = reload_api(
        NFOGEN_API_TOKEN=None,
    )
    client = TestClient(mod.app)

    put = client.put(
        "/gapscan/config",
        json={"profile": "ygg", "tracker_api_key": "ygg-key", "tracker_base_url": "https://ygg.example"},
    )
    assert put.status_code == 200
    assert put.json()["profile"] == "ygg"
    assert put.json()["tracker_configured"] is True

    # Le profil c411 (defaut) n'a rien recu de ce PUT -- namespaces separement.
    assert client.get("/gapscan/config").json()["tracker_configured"] is False


def test_gapscan_config_write_succeeds_without_any_config_variable(reload_api):
    # La configuration vit dans la base SQLite : plus aucune variable
    # d'environnement requise pour pouvoir enregistrer.
    mod = reload_api(NFOGEN_API_TOKEN=None)
    client = TestClient(mod.app)
    resp = client.put("/gapscan/config", json={"tracker_api_key": "x"})
    assert resp.status_code == 200
    assert resp.json()["tracker_configured"] is True


def test_gapscan_config_partial_write_preserves_other_fields(reload_api, tmp_path):
    mod = reload_api(
        NFOGEN_API_TOKEN=None,
    )
    client = TestClient(mod.app)

    client.put("/gapscan/config", json={"tracker_api_key": "secret"})
    client.put("/gapscan/config", json={"sonarr_url": "http://sonarr.local", "sonarr_api_key": "sk"})

    status = client.get("/gapscan/config").json()
    assert status["tracker_configured"] is True  # pas efface par le 2e PUT
    assert status["sonarr_configured"] is True


def test_gapscan_config_write_then_read_back_path_mappings(reload_api, tmp_path):
    mod = reload_api(
        NFOGEN_API_TOKEN=None,
    )
    client = TestClient(mod.app)

    put = client.put(
        "/gapscan/config",
        json={"radarr_path_mappings": {"/data/movies": "/mnt/nas/movies"}},
    )
    assert put.status_code == 200
    assert put.json()["radarr_path_mappings"] == {"/data/movies": "/mnt/nas/movies"}

    status = client.get("/gapscan/config").json()
    assert status["radarr_path_mappings"] == {"/data/movies": "/mnt/nas/movies"}
    assert status["sonarr_path_mappings"] == {}


def test_gapscan_config_write_then_read_back_announce_url_and_staging_dir(reload_api, tmp_path):
    mod = reload_api(
        NFOGEN_API_TOKEN=None,
    )
    client = TestClient(mod.app)

    put = client.put(
        "/gapscan/config",
        json={
            "tracker_announce_url": "https://c411.org/announce/SECRET",
            "staging_dir": "/data/staging",
        },
    )
    assert put.status_code == 200
    assert put.json()["tracker_announce_url_configured"] is True
    assert put.json()["staging_dir"] == "/data/staging"
    assert "SECRET" not in put.text  # jamais l'URL en clair, meme dans la reponse du PUT

    status = client.get("/gapscan/config").json()
    assert status["tracker_announce_url_configured"] is True
    assert status["staging_dir"] == "/data/staging"


def test_gapscan_config_write_then_read_back_backup_announce_url(reload_api, tmp_path):
    mod = reload_api(
        NFOGEN_API_TOKEN=None,
    )
    client = TestClient(mod.app)

    put = client.put(
        "/gapscan/config",
        json={"tracker_backup_announce_url": "https://tk.c411.tw/announce/SECRET"},
    )
    assert put.status_code == 200
    assert put.json()["tracker_backup_announce_url_configured"] is True
    assert "SECRET" not in put.text  # jamais l'URL en clair, meme dans la reponse du PUT

    status = client.get("/gapscan/config").json()
    assert status["tracker_backup_announce_url_configured"] is True


def test_gapscan_config_write_then_read_back_qbittorrent(reload_api, tmp_path):
    mod = reload_api(
        NFOGEN_API_TOKEN=None
    )
    client = TestClient(mod.app)

    put = client.put(
        "/gapscan/config",
        json={
            "qbittorrent_url": "http://qbittorrent.local:8080",
            "qbittorrent_username": "admin", "qbittorrent_password": "secret",
        },
    )
    assert put.status_code == 200

    body = client.get("/gapscan/config").json()
    assert body["qbittorrent_configured"] is True
    assert body["qbittorrent_url"] == "http://qbittorrent.local:8080"
    assert body["qbittorrent_verify_ssl"] is True


def test_gapscan_config_write_qbittorrent_verify_ssl_false(reload_api, tmp_path):
    """Certificat auto-signe frequent sur
    un WebUI qBittorrent en HTTPS local -- l'utilisateur peut assouplir
    la verification TLS pour SON instance."""
    mod = reload_api(
        NFOGEN_API_TOKEN=None
    )
    client = TestClient(mod.app)

    put = client.put(
        "/gapscan/config",
        json={
            "qbittorrent_url": "https://qbittorrent.local:8080",
            "qbittorrent_username": "admin", "qbittorrent_password": "secret",
            "qbittorrent_verify_ssl": False,
        },
    )
    assert put.status_code == 200
    assert put.json()["qbittorrent_verify_ssl"] is False

    body = client.get("/gapscan/config").json()
    assert body["qbittorrent_verify_ssl"] is False


# --------------------------------------------------------------------------- #
# Preparation d'upload (POST /gapscan/prepare-upload/preview, /commit --
# AUTOMATION.md sous-projet 4)
# --------------------------------------------------------------------------- #
def test_prepare_upload_routes_require_gapscan_available(reload_api, monkeypatch):
    mod = reload_api(NFOGEN_API_TOKEN=None)
    monkeypatch.setattr(mod, "_GAPSCAN_AVAILABLE", False)
    client = TestClient(mod.app)
    assert client.post("/gapscan/prepare-upload/preview", json={"local_paths": []}).status_code == 501
    assert (
        client.post("/gapscan/prepare-upload/commit", json={"release_name": "x", "files": []}).status_code
        == 501
    )
    assert client.get("/gapscan/commit-jobs").status_code == 501
    assert client.get("/gapscan/commit-jobs/x").status_code == 501
    assert client.post("/gapscan/commit-jobs/x/cancel").status_code == 501


def test_prepare_upload_routes_require_auth_when_token_configured(reload_api):
    mod = reload_api(NFOGEN_API_TOKEN="secret123")
    client = TestClient(mod.app)
    assert client.post("/gapscan/prepare-upload/preview", json={"local_paths": []}).status_code == 401
    assert (
        client.post("/gapscan/prepare-upload/commit", json={"release_name": "x", "files": []}).status_code
        == 401
    )
    assert client.get("/gapscan/commit-jobs").status_code == 401
    assert client.get("/gapscan/commit-jobs/x").status_code == 401
    assert client.post("/gapscan/commit-jobs/x/cancel").status_code == 401


def _wait_preview_job_terminal(client, job_id: str, timeout: float = 5.0) -> dict:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        status = client.get(f"/gapscan/prepare-upload/preview-jobs/{job_id}").json()
        if status["state"] in ("done", "error", "cancelled"):
            return status
        time.sleep(0.01)
    raise TimeoutError("la tâche de test ne s'est jamais terminée")


def test_prepare_upload_preview_empty_paths_returns_empty_list(reload_api):
    """Calcul de l'apercu EN TACHE DE FOND (un fichier sans debit/frame rate embarques peut forcer une analyse
    MediaInfo tres longue) -- POST renvoie un job_id immediatement, suivi
    via GET .../preview-jobs/{job_id}."""
    mod = reload_api(NFOGEN_API_TOKEN=None)
    client = TestClient(mod.app)
    resp = client.post("/gapscan/prepare-upload/preview", json={"local_paths": []})
    assert resp.status_code == 200
    job_id = resp.json()["job_id"]
    assert job_id

    status = _wait_preview_job_terminal(client, job_id)
    assert status["state"] == "done"
    assert status["result"] == []


def test_prepare_upload_preview_real_c411_profile(reload_api, monkeypatch):
    """Bout-en-bout via l'API : pas de fichier reel necessaire, MediaInfo
    echouera sur un chemin inexistant (extraction best-effort, voir
    upload_prep.preview_upload) mais le nommage/groupement fonctionnent
    quand meme sur le nom de fichier seul."""
    mod = reload_api(NFOGEN_API_TOKEN=None)
    monkeypatch.setattr(mod.upload_prep, "_validate_known_source_paths", lambda paths: None)
    client = TestClient(mod.app)
    resp = client.post(
        "/gapscan/prepare-upload/preview",
        json={"local_paths": ["/media/Kaamelott.2005.VFF.1080p.BluRay.AC3.x264-Dam.mkv"]},
    )
    assert resp.status_code == 200
    job_id = resp.json()["job_id"]

    status = _wait_preview_job_terminal(client, job_id)
    assert status["state"] == "done"
    body = status["result"]
    assert len(body) == 1
    assert body[0]["release_name"].startswith("Kaamelott")
    assert body[0]["files"][0]["source_path"] == "/media/Kaamelott.2005.VFF.1080p.BluRay.AC3.x264-Dam.mkv"


def test_prepare_upload_preview_season_pack(reload_api, monkeypatch):
    """Pack multi-saisons -- pas de fichier
    reel necessaire (extraction MediaInfo best-effort sur un chemin
    inexistant, meme comportement que test_prepare_upload_preview_real_c411_profile)."""
    mod = reload_api(NFOGEN_API_TOKEN=None)
    monkeypatch.setattr(mod.upload_prep, "_validate_known_source_paths", lambda paths: None)
    client = TestClient(mod.app)
    resp = client.post(
        "/gapscan/prepare-upload/preview",
        json={
            "profile": "c411",
            "season_pack": {
                "title": "Lucifer", "team": "Frosties", "is_full_series": True,
                "seasons": [
                    {"season_number": 5, "local_paths": ["/media/S05/ep1.mkv"]},
                    {"season_number": 6, "local_paths": ["/media/S06/ep1.mkv"]},
                ],
            },
        },
    )
    assert resp.status_code == 200
    job_id = resp.json()["job_id"]

    status = _wait_preview_job_terminal(client, job_id)
    assert status["state"] == "done"
    body = status["result"]
    assert len(body) == 1
    assert "INTEGRALE" in body[0]["release_name"]
    assert body[0]["files"][0]["staged_name"] == "S05/ep1.mkv"
    assert body[0]["files"][1]["staged_name"] == "S06/ep1.mkv"


def test_prepare_upload_preview_title_override(reload_api, monkeypatch):
    """Cas reel (2026-08-28) : le titre Sonarr/Radarr ne correspond pas au
    titre officiel attendu par C411 -- override manuel."""
    mod = reload_api(NFOGEN_API_TOKEN=None)
    monkeypatch.setattr(mod.upload_prep, "_validate_known_source_paths", lambda paths: None)
    client = TestClient(mod.app)
    resp = client.post(
        "/gapscan/prepare-upload/preview",
        json={
            "local_paths": ["/media/A.Guy.And.A.Girl.S02E01.1080p.WEB.AC3.x264-Valentin.mkv"],
            "title_override": "Un Gars, Une Fille",
        },
    )
    assert resp.status_code == 200
    job_id = resp.json()["job_id"]

    status = _wait_preview_job_terminal(client, job_id)
    assert status["state"] == "done"
    assert status["result"][0]["release_name"].startswith("Un.Gars.Une.Fille.")


def test_prepare_upload_commit_without_announce_url_is_400(reload_api, tmp_path):
    # staging_dir a desormais un defaut (dossier de donnees) : c'est l'adresse
    # d'annonce manquante qui bloque.
    mod = reload_api(
        NFOGEN_API_TOKEN=None
    )
    client = TestClient(mod.app)
    resp = client.post(
        "/gapscan/prepare-upload/commit",
        json={"release_name": "X", "files": [{"source_path": "/x.mkv", "staged_name": "X.mkv"}]},
    )
    assert resp.status_code == 400
    assert "annonce" in resp.json()["detail"].lower()


def test_prepare_upload_commit_real_flow(reload_api, tmp_path, monkeypatch):
    staging_dir = tmp_path / "staging"
    staging_dir.mkdir()
    source = tmp_path / "source.mkv"
    source.write_bytes(b"contenu de test")

    mod = reload_api(
        NFOGEN_API_TOKEN=None
    )
    monkeypatch.setattr(mod.upload_prep, "_validate_known_source_paths", lambda paths: None)
    client = TestClient(mod.app)
    put = client.put(
        "/gapscan/config",
        json={
            "tracker_announce_url": "https://c411.example/announce/abc123",
            "staging_dir": str(staging_dir),
        },
    )
    assert put.status_code == 200

    resp = client.post(
        "/gapscan/prepare-upload/commit",
        json={
            "release_name": "Movie.2020.1080p.x264-TEAM",
            "files": [{"source_path": str(source), "staged_name": "Movie.2020.1080p.x264-TEAM.mkv"}],
        },
    )
    assert resp.status_code == 200
    job_id = resp.json()["job_id"]
    assert job_id

    deadline = time.monotonic() + 5.0
    status = None
    while time.monotonic() < deadline:
        status = client.get(f"/gapscan/commit-jobs/{job_id}").json()
        if status["state"] in ("done", "error", "cancelled"):
            break
        time.sleep(0.01)

    assert status["state"] == "done"
    body = status["result"]
    assert body["release_name"] == "Movie.2020.1080p.x264-TEAM"
    assert body["staged_path"] == str(staging_dir / "Movie.2020.1080p.x264-TEAM.mkv")
    assert body["torrent_path"] == str(staging_dir / "Movie.2020.1080p.x264-TEAM.torrent")
    assert body["nfo_path"] == str(staging_dir / "Movie.2020.1080p.x264-TEAM.nfo")
    assert (staging_dir / "Movie.2020.1080p.x264-TEAM.nfo").is_file()


# --------------------------------------------------------------------------- #
# Audit securite, 2026-09-09 : /gapscan/prepare-upload/preview et /commit
# rejettent desormais un source_path jamais retourne par un scan connu, et
# /commit + /verify-integrity + /prepare-upload/send rejettent un chemin qui
# sortirait du dossier de mise en scene (voir upload_prep.py).
# --------------------------------------------------------------------------- #
def test_prepare_upload_preview_400_for_unknown_source_path(reload_api):
    """Sans mock : gapscan_runner n'a jamais eu de resultat de scan pour
    ce chemin -- /prepare-upload/preview doit refuser de le traiter. La
    validation reste faite DANS le job (voir upload_prep.preview_upload,
    appele depuis le thread de fond) -- meme patron que /commit (voir
    test_prepare_upload_commit_400_for_a_staged_name_escaping_staging_dir) :
    le POST demarre toujours le job (200), l'erreur surgit en etat "error"."""
    mod = reload_api(NFOGEN_API_TOKEN=None)
    client = TestClient(mod.app)
    resp = client.post(
        "/gapscan/prepare-upload/preview",
        json={"local_paths": ["/nas/forged.mkv"]},
    )
    assert resp.status_code == 200
    job_id = resp.json()["job_id"]

    status = _wait_preview_job_terminal(client, job_id)
    assert status["state"] == "error"
    assert "non reconnu" in status["error"]


def test_prepare_upload_commit_400_for_a_staged_name_escaping_staging_dir(reload_api, tmp_path, monkeypatch):
    staging_dir = tmp_path / "staging"
    staging_dir.mkdir()
    source = tmp_path / "source.mkv"
    source.write_bytes(b"contenu")

    mod = reload_api(
        NFOGEN_API_TOKEN=None
    )
    monkeypatch.setattr(mod.upload_prep, "_validate_known_source_paths", lambda paths: None)
    client = TestClient(mod.app)
    client.put(
        "/gapscan/config",
        json={
            "tracker_announce_url": "https://c411.example/announce/abc123",
            "staging_dir": str(staging_dir),
        },
    )

    resp = client.post(
        "/gapscan/prepare-upload/commit",
        json={
            "release_name": "X",
            "files": [{"source_path": str(source), "staged_name": str(tmp_path / "outside" / "evil.mkv")}],
        },
    )
    assert resp.status_code == 200
    job_id = resp.json()["job_id"]

    deadline = time.monotonic() + 5.0
    status = None
    while time.monotonic() < deadline:
        status = client.get(f"/gapscan/commit-jobs/{job_id}").json()
        if status["state"] in ("done", "error", "cancelled"):
            break
        time.sleep(0.01)

    assert status["state"] == "error"
    assert "dossier de mise en scène" in status["error"]
    assert not (tmp_path / "outside" / "evil.mkv").exists()


def test_verify_integrity_400_for_a_staged_path_outside_staging_dir(reload_api, tmp_path, monkeypatch):
    staging_dir = tmp_path / "staging"
    staging_dir.mkdir()
    mod = reload_api(
        NFOGEN_API_TOKEN=None
    )
    client = TestClient(mod.app)
    client.put(
        "/gapscan/config",
        json={
            "tracker_announce_url": "https://c411.example/announce/abc123",
            "staging_dir": str(staging_dir),
        },
    )

    resp = client.post(
        "/gapscan/verify-integrity", json={"staged_path": str(tmp_path / "outside.mkv")},
    )
    assert resp.status_code == 400
    assert "dossier de mise en scène" in resp.json()["detail"]


def test_prepare_upload_commit_relays_identifiers(reload_api, monkeypatch):
    captured: dict = {}

    def fake_start(release_name, files, profile="c411", **kwargs):
        captured.update(kwargs)
        return "job-1"

    mod = reload_api(NFOGEN_API_TOKEN=None)
    monkeypatch.setattr(mod.commit_job_runner, "start", fake_start)
    client = TestClient(mod.app)

    resp = client.post(
        "/gapscan/prepare-upload/commit",
        json={
            "release_name": "R", "files": [],
            "media_type": "movie", "radarr_movie_id": 42,
        },
    )
    assert resp.status_code == 200
    assert captured["media_type"] == "movie"
    assert captured["radarr_movie_id"] == 42


def test_prepare_upload_commit_identifiers_default_to_none(reload_api, monkeypatch):
    captured: dict = {}

    def fake_start(release_name, files, profile="c411", **kwargs):
        captured.update(kwargs)
        return "job-1"

    mod = reload_api(NFOGEN_API_TOKEN=None)
    monkeypatch.setattr(mod.commit_job_runner, "start", fake_start)
    client = TestClient(mod.app)

    resp = client.post(
        "/gapscan/prepare-upload/commit", json={"release_name": "R", "files": []},
    )
    assert resp.status_code == 200
    assert captured["radarr_movie_id"] is None
    assert captured["sonarr_series_id"] is None


def test_commit_job_status_404_for_unknown_job(reload_api):
    mod = reload_api(NFOGEN_API_TOKEN=None)
    client = TestClient(mod.app)
    resp = client.get("/gapscan/commit-jobs/does-not-exist")
    assert resp.status_code == 404


def test_commit_jobs_list_is_empty_initially(reload_api):
    # commit_job_runner est un singleton de module (comme gapscan_runner),
    # pas reinitialise par reload_api -- rechargement explicite ici pour
    # partir d'un registre vierge, independamment de l'ordre des tests.
    mod = reload_api(NFOGEN_API_TOKEN=None)
    importlib.reload(mod.commit_job_runner)
    client = TestClient(mod.app)
    resp = client.get("/gapscan/commit-jobs")
    assert resp.status_code == 200
    assert resp.json() == []


def test_cancel_unknown_job_is_404(reload_api):
    mod = reload_api(NFOGEN_API_TOKEN=None)
    client = TestClient(mod.app)
    resp = client.post("/gapscan/commit-jobs/does-not-exist/cancel")
    assert resp.status_code == 404


def test_cancel_already_finished_job_is_409(reload_api, tmp_path):
    staging_dir = tmp_path / "staging"
    staging_dir.mkdir()
    source = tmp_path / "source.mkv"
    source.write_bytes(b"contenu")

    mod = reload_api(
        NFOGEN_API_TOKEN=None
    )
    client = TestClient(mod.app)
    client.put(
        "/gapscan/config",
        json={
            "tracker_announce_url": "https://c411.example/announce/abc123",
            "staging_dir": str(staging_dir),
        },
    )
    resp = client.post(
        "/gapscan/prepare-upload/commit",
        json={"release_name": "X", "files": [{"source_path": str(source), "staged_name": "X.mkv"}]},
    )
    job_id = resp.json()["job_id"]

    deadline = time.monotonic() + 5.0
    status = {"state": "staging"}
    while time.monotonic() < deadline and status["state"] not in ("done", "error", "cancelled"):
        status = client.get(f"/gapscan/commit-jobs/{job_id}").json()
        time.sleep(0.01)

    cancel_resp = client.post(f"/gapscan/commit-jobs/{job_id}/cancel")
    assert cancel_resp.status_code == 409


# --------------------------------------------------------------------------- #
# Verification approfondie du fichier video (AUTOMATION.md, sous-projet 7)
# --------------------------------------------------------------------------- #
def test_verify_integrity_returns_job_id(reload_api, monkeypatch):
    mod = reload_api(NFOGEN_API_TOKEN=None)
    monkeypatch.setattr(mod.integrity_job_runner, "start", lambda staged_path: "job-1")
    client = TestClient(mod.app)

    resp = client.post("/gapscan/verify-integrity", json={"staged_path": "/staging/movie.mkv"})
    assert resp.status_code == 200
    assert resp.json() == {"job_id": "job-1"}


def test_verify_integrity_400_when_ffmpeg_absent(reload_api, monkeypatch):
    mod = reload_api(NFOGEN_API_TOKEN=None)

    def fake_start(staged_path):
        raise RuntimeError("ffmpeg/ffprobe requis pour la vérification — non trouvés sur le serveur nfogen.")

    monkeypatch.setattr(mod.integrity_job_runner, "start", fake_start)
    client = TestClient(mod.app)

    resp = client.post("/gapscan/verify-integrity", json={"staged_path": "/staging/movie.mkv"})
    assert resp.status_code == 400
    assert "ffmpeg" in resp.json()["detail"]


def test_integrity_job_status_404_for_unknown_job(reload_api):
    mod = reload_api(NFOGEN_API_TOKEN=None)
    client = TestClient(mod.app)
    resp = client.get("/gapscan/integrity-jobs/does-not-exist")
    assert resp.status_code == 404


def test_integrity_job_status_returns_job(reload_api, monkeypatch):
    mod = reload_api(NFOGEN_API_TOKEN=None)
    fake_status = {
        "job_id": "job-1", "state": "done", "percent": 100.0,
        "started_at": 1.0, "finished_at": 2.0, "error": None,
        "result": {"passed": True, "errors": [], "warnings": []},
    }
    monkeypatch.setattr(mod.integrity_job_runner, "status", lambda job_id: fake_status)
    client = TestClient(mod.app)

    resp = client.get("/gapscan/integrity-jobs/job-1")
    assert resp.status_code == 200
    assert resp.json() == fake_status


def test_cancel_integrity_job_unknown_is_404(reload_api):
    mod = reload_api(NFOGEN_API_TOKEN=None)
    client = TestClient(mod.app)
    resp = client.post("/gapscan/integrity-jobs/does-not-exist/cancel")
    assert resp.status_code == 404


def test_cancel_integrity_job_already_finished_is_409(reload_api, monkeypatch):
    mod = reload_api(NFOGEN_API_TOKEN=None)
    monkeypatch.setattr(
        mod.integrity_job_runner, "status",
        lambda job_id: {"job_id": job_id, "state": "done", "percent": 100.0,
                         "started_at": 1.0, "finished_at": 2.0, "error": None, "result": None},
    )
    client = TestClient(mod.app)

    resp = client.post("/gapscan/integrity-jobs/job-1/cancel")
    assert resp.status_code == 409


def test_cancel_integrity_job_cancels(reload_api, monkeypatch):
    mod = reload_api(NFOGEN_API_TOKEN=None)
    monkeypatch.setattr(
        mod.integrity_job_runner, "status",
        lambda job_id: {"job_id": job_id, "state": "verifying", "percent": 10.0,
                         "started_at": 1.0, "finished_at": None, "error": None, "result": None},
    )
    cancelled = []
    monkeypatch.setattr(mod.integrity_job_runner, "cancel", lambda job_id: cancelled.append(job_id) or True)
    client = TestClient(mod.app)

    resp = client.post("/gapscan/integrity-jobs/job-1/cancel")
    assert resp.status_code == 200
    assert resp.json() == {"status": "cancelling"}
    assert cancelled == ["job-1"]


def test_verify_integrity_endpoints_501_without_gapscan_extra(reload_api, monkeypatch):
    mod = reload_api(NFOGEN_API_TOKEN=None)
    monkeypatch.setattr(mod, "_GAPSCAN_AVAILABLE", False)
    client = TestClient(mod.app)

    assert client.post("/gapscan/verify-integrity", json={"staged_path": "x"}).status_code == 501
    assert client.get("/gapscan/integrity-jobs/x").status_code == 501
    assert client.post("/gapscan/integrity-jobs/x/cancel").status_code == 501


def test_verify_integrity_endpoints_401_without_token(reload_api):
    mod = reload_api(NFOGEN_API_TOKEN="secret")
    client = TestClient(mod.app)

    assert client.post("/gapscan/verify-integrity", json={"staged_path": "x"}).status_code == 401
    assert client.get("/gapscan/integrity-jobs/x").status_code == 401
    assert client.post("/gapscan/integrity-jobs/x/cancel").status_code == 401


# --------------------------------------------------------------------------- #
# Seed d'une release C411 existante deja possedee -- /gapscan/seed-match/start + /gapscan/seed-match-jobs/*
# --------------------------------------------------------------------------- #
def test_seed_match_start_returns_job_id(reload_api, monkeypatch):
    mod = reload_api(NFOGEN_API_TOKEN=None)
    fake_result = type("R", (), {
        "c411_matches": [type("Rel", (), {"guid": "guid-1"})()],
        "local_paths": ["/staging/Movie/Movie.2020-TEAM.mkv"],
    })()
    monkeypatch.setattr(mod.gapscan_runner, "results", lambda **k: [fake_result])
    monkeypatch.setattr(mod.gapscan_library, "find_result_by_key", lambda key, results: fake_result)
    monkeypatch.setattr(
        mod.gapscan_config_store, "effective_tracker",
        lambda profile: ("api-key", "https://c411.example"),
    )
    monkeypatch.setattr(
        mod.gapscan_config_store, "effective_qbittorrent",
        lambda: ("http://qb.local", "admin", "pw", True),
    )
    monkeypatch.setattr(mod.seed_match_job_runner, "start", lambda *a, **k: "job-1")
    client = TestClient(mod.app)

    resp = client.post(
        "/gapscan/seed-match/start",
        json={"key": "some-key", "guid": "guid-1", "release_name": "Movie.2020-TEAM"},
    )
    assert resp.status_code == 200
    assert resp.json() == {"job_id": "job-1"}


def test_seed_match_start_400_when_key_not_found(reload_api, monkeypatch):
    mod = reload_api(NFOGEN_API_TOKEN=None)
    monkeypatch.setattr(mod.gapscan_runner, "results", lambda **k: [])
    monkeypatch.setattr(mod.gapscan_library, "find_result_by_key", lambda key, results: None)
    client = TestClient(mod.app)

    resp = client.post(
        "/gapscan/seed-match/start",
        json={"key": "unknown", "guid": "guid-1", "release_name": "X"},
    )
    assert resp.status_code == 400


def test_seed_match_start_400_when_guid_not_in_matches(reload_api, monkeypatch):
    mod = reload_api(NFOGEN_API_TOKEN=None)
    fake_result = type("R", (), {"c411_matches": []})()
    monkeypatch.setattr(mod.gapscan_runner, "results", lambda **k: [fake_result])
    monkeypatch.setattr(mod.gapscan_library, "find_result_by_key", lambda key, results: fake_result)
    client = TestClient(mod.app)

    resp = client.post(
        "/gapscan/seed-match/start",
        json={"key": "some-key", "guid": "guid-inconnu", "release_name": "X"},
    )
    assert resp.status_code == 400


def test_seed_match_job_status_404_for_unknown_job(reload_api):
    mod = reload_api(NFOGEN_API_TOKEN=None)
    client = TestClient(mod.app)
    resp = client.get("/gapscan/seed-match-jobs/does-not-exist")
    assert resp.status_code == 404


def test_seed_match_job_status_returns_job(reload_api, monkeypatch):
    mod = reload_api(NFOGEN_API_TOKEN=None)
    fake_status = {
        "job_id": "job-1", "state": "done", "started_at": 1.0, "finished_at": 2.0,
        "error": None, "result": {"warning": None},
    }
    monkeypatch.setattr(mod.seed_match_job_runner, "status", lambda job_id: fake_status)
    client = TestClient(mod.app)

    resp = client.get("/gapscan/seed-match-jobs/job-1")
    assert resp.status_code == 200
    assert resp.json() == fake_status


def test_seed_match_cancel_unknown_is_404(reload_api):
    mod = reload_api(NFOGEN_API_TOKEN=None)
    client = TestClient(mod.app)
    resp = client.post("/gapscan/seed-match-jobs/does-not-exist/cancel")
    assert resp.status_code == 404


def test_seed_match_endpoints_401_without_token(reload_api):
    mod = reload_api(NFOGEN_API_TOKEN="secret")
    client = TestClient(mod.app)

    assert client.post(
        "/gapscan/seed-match/start", json={"key": "x", "guid": "y", "release_name": "z"},
    ).status_code == 401
    assert client.get("/gapscan/seed-match-jobs/x").status_code == 401
    assert client.post("/gapscan/seed-match-jobs/x/cancel").status_code == 401


def test_prepare_upload_send_creates_a_draft(reload_api, tmp_path, monkeypatch):
    staged = tmp_path / "Movie.2020.BluRay-TEAM.mkv"
    staged.write_bytes(b"video")
    torrent = tmp_path / "Movie.2020.BluRay-TEAM.torrent"
    torrent.write_bytes(b"torrent")
    nfo = tmp_path / "Movie.2020.BluRay-TEAM.nfo"
    nfo.write_text("General\nFormat : Matroska", encoding="utf-8")

    mod = reload_api(NFOGEN_API_TOKEN=None)
    monkeypatch.setattr(
        mod.upload_prep, "send_to_tracker",
        lambda **kwargs: mod.upload_prep.SendResult(draft_id=555, draft_url="https://c411.org/user/drafts/555"),
    )
    client = TestClient(mod.app)

    resp = client.post(
        "/gapscan/prepare-upload/send",
        json={
            "release_name": "Movie.2020.BluRay-TEAM",
            "staged_path": str(staged), "torrent_path": str(torrent), "nfo_path": str(nfo),
            "profile": "c411", "media_type": "movie", "radarr_movie_id": 42, "tmdb_id": 603,
        },
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["draft_id"] == 555
    assert body["draft_url"] == "https://c411.org/user/drafts/555"
    assert body["duplicate_warning"] is None


def test_prepare_upload_send_forwards_direct_flag(reload_api, tmp_path, monkeypatch):
    """Retour d'un membre de l'equipe C411, 2026-09-07 : upload direct
    (POST /api/torrents), distinct des brouillons."""
    staged = tmp_path / "Movie.2020.BluRay-TEAM.mkv"
    staged.write_bytes(b"video")
    torrent = tmp_path / "Movie.2020.BluRay-TEAM.torrent"
    torrent.write_bytes(b"torrent")
    nfo = tmp_path / "Movie.2020.BluRay-TEAM.nfo"
    nfo.write_text("General\nFormat : Matroska", encoding="utf-8")

    mod = reload_api(NFOGEN_API_TOKEN=None)
    captured: dict = {}

    def fake_send_to_tracker(**kwargs):
        captured.update(kwargs)
        return mod.upload_prep.SendResult(draft_id=777, draft_url="https://c411.org/torrents/abc123")

    monkeypatch.setattr(mod.upload_prep, "send_to_tracker", fake_send_to_tracker)
    client = TestClient(mod.app)

    resp = client.post(
        "/gapscan/prepare-upload/send",
        json={
            "release_name": "Movie.2020.BluRay-TEAM",
            "staged_path": str(staged), "torrent_path": str(torrent), "nfo_path": str(nfo),
            "profile": "c411", "media_type": "movie", "radarr_movie_id": 42, "tmdb_id": 603,
            "direct": True,
        },
    )
    assert resp.status_code == 200
    assert captured["direct"] is True


def test_prepare_upload_send_requires_auth_when_token_configured(reload_api):
    mod = reload_api(NFOGEN_API_TOKEN="secret123")
    client = TestClient(mod.app)
    resp = client.post("/gapscan/prepare-upload/send", json={
        "release_name": "X", "staged_path": "/x.mkv", "torrent_path": "/x.torrent", "nfo_path": "/x.nfo",
    })
    assert resp.status_code == 401


def test_prepare_upload_send_requires_gapscan_available(reload_api, monkeypatch):
    mod = reload_api(NFOGEN_API_TOKEN=None)
    monkeypatch.setattr(mod, "_GAPSCAN_AVAILABLE", False)
    client = TestClient(mod.app)
    resp = client.post("/gapscan/prepare-upload/send", json={
        "release_name": "X", "staged_path": "/x.mkv", "torrent_path": "/x.torrent", "nfo_path": "/x.nfo",
    })
    assert resp.status_code == 501


def test_gapscan_run_rejects_when_c411_not_configured(reload_api):
    mod = reload_api(NFOGEN_API_TOKEN=None, NFOGEN_C411_API_KEY=None)
    client = TestClient(mod.app)
    resp = client.post("/gapscan/run")
    assert resp.status_code == 400


def test_gapscan_run_rejects_when_neither_sonarr_nor_radarr_configured(reload_api):
    mod = reload_api(
        NFOGEN_API_TOKEN=None, NFOGEN_C411_API_KEY="x",
        NFOGEN_SONARR_URL=None, NFOGEN_RADARR_URL=None,
    )
    client = TestClient(mod.app)
    resp = client.post("/gapscan/run")
    assert resp.status_code == 400


def test_gapscan_run_rejects_only_movies_when_radarr_not_configured(reload_api, monkeypatch):
    """Bug reel trouve en audit (2026-08-27) : Sonarr seul configure +
    `only=movies` faisait "reussir" un scan de 0 titre en silence (aucune
    des deux bibliotheques n'etait interrogee), au lieu de signaler que
    `only=movies` n'a pas de sens sans Radarr."""
    mod = reload_api(
        NFOGEN_API_TOKEN=None, NFOGEN_C411_API_KEY="x",
        NFOGEN_SONARR_URL="http://sonarr.local", NFOGEN_SONARR_API_KEY="y",
        NFOGEN_RADARR_URL=None,
    )
    _patch_gapscan_clients(monkeypatch, mod, sonarr_cls=_FakeGapscanSonarr)
    client = TestClient(mod.app)
    resp = client.post("/gapscan/run", params={"only": "movies"})
    assert resp.status_code == 400


def test_gapscan_run_rejects_only_series_when_sonarr_not_configured(reload_api, monkeypatch):
    mod = reload_api(
        NFOGEN_API_TOKEN=None, NFOGEN_C411_API_KEY="x",
        NFOGEN_RADARR_URL="http://radarr.local", NFOGEN_RADARR_API_KEY="y",
        NFOGEN_SONARR_URL=None,
    )
    _patch_gapscan_clients(monkeypatch, mod)
    client = TestClient(mod.app)
    resp = client.post("/gapscan/run", params={"only": "series"})
    assert resp.status_code == 400


def test_gapscan_run_then_status_then_results(reload_api, monkeypatch):
    mod = reload_api(
        NFOGEN_API_TOKEN=None, NFOGEN_C411_API_KEY="x",
        NFOGEN_RADARR_URL="http://radarr.local", NFOGEN_RADARR_API_KEY="y",
    )
    _patch_gapscan_clients(monkeypatch, mod)
    client = TestClient(mod.app)

    run = client.post("/gapscan/run")
    assert run.status_code == 200

    status = _wait_gapscan_done(client)
    assert status["state"] == "done"
    assert status["total"] == 1
    assert status["processed"] == 1

    body = client.get("/gapscan/results").json()
    assert body["total"] == 1
    assert len(body["items"]) == 1
    assert body["items"][0]["media_type"] == "movie"
    assert body["items"][0]["title"] == "Matrix"


def test_gapscan_status_includes_the_scan_log(reload_api, monkeypatch):
    mod = reload_api(
        NFOGEN_API_TOKEN=None, NFOGEN_C411_API_KEY="x",
        NFOGEN_RADARR_URL="http://radarr.local", NFOGEN_RADARR_API_KEY="y",
    )
    _patch_gapscan_clients(monkeypatch, mod)
    client = TestClient(mod.app)

    client.post("/gapscan/run")
    status = _wait_gapscan_done(client)

    assert len(status["log"]) == 1
    assert status["log"][0]["title"] == "Matrix"


def test_gapscan_clear_log_empties_it_without_resetting_the_scan_state(reload_api, monkeypatch):
    mod = reload_api(
        NFOGEN_API_TOKEN=None, NFOGEN_C411_API_KEY="x",
        NFOGEN_RADARR_URL="http://radarr.local", NFOGEN_RADARR_API_KEY="y",
    )
    _patch_gapscan_clients(monkeypatch, mod)
    client = TestClient(mod.app)

    client.post("/gapscan/run")
    _wait_gapscan_done(client)

    resp = client.post("/gapscan/status/clear-log")
    assert resp.status_code == 200

    status = client.get("/gapscan/status").json()
    assert status["log"] == []
    assert status["state"] == "done"


def test_gapscan_run_uses_a_rate_limit_safe_default_interval(reload_api, monkeypatch):
    """15 requetes/min confirmees directement par les admins C411
    (2026-08-27) -- l'intervalle par defaut doit rester strictement sous ce
    seuil (60/15 = 4s pile), avec marge (4.5s -> ~13,3/min)."""
    captured: dict = {}

    class CapturingC411(_FakeGapscanC411):
        def __init__(self, *args, **kwargs):
            captured.update(kwargs)
            super().__init__(*args, **kwargs)

    mod = reload_api(
        NFOGEN_API_TOKEN=None, NFOGEN_C411_API_KEY="x",
        NFOGEN_RADARR_URL="http://radarr.local", NFOGEN_RADARR_API_KEY="y",
        NFOGEN_C411_MIN_INTERVAL_SECONDS=None,
    )
    monkeypatch.setattr(mod, "TorznabClient", CapturingC411)
    monkeypatch.setattr(mod, "RadarrClient", _FakeGapscanRadarr)
    client = TestClient(mod.app)

    client.post("/gapscan/run")

    # La cadence est desormais portee par le regulateur partage du profil.
    assert captured["pacer"].status()["base_interval"] >= 4.0


def test_gapscan_run_only_movies_excludes_series(reload_api, monkeypatch):
    """`?only=movies` : scanne Radarr sans
    interroger Sonarr, meme quand les deux sont configures."""
    mod = reload_api(
        NFOGEN_API_TOKEN=None, NFOGEN_C411_API_KEY="x",
        NFOGEN_RADARR_URL="http://radarr.local", NFOGEN_RADARR_API_KEY="y",
        NFOGEN_SONARR_URL="http://sonarr.local", NFOGEN_SONARR_API_KEY="z",
    )
    _patch_gapscan_clients(monkeypatch, mod, sonarr_cls=_FakeGapscanSonarr)
    client = TestClient(mod.app)

    run = client.post("/gapscan/run", params={"only": "movies"})
    assert run.status_code == 200
    _wait_gapscan_done(client)

    body = client.get("/gapscan/results").json()
    assert {r["media_type"] for r in body["items"]} == {"movie"}


def test_gapscan_run_rejects_an_invalid_only_value(reload_api, monkeypatch):
    mod = reload_api(
        NFOGEN_API_TOKEN=None, NFOGEN_C411_API_KEY="x",
        NFOGEN_RADARR_URL="http://radarr.local", NFOGEN_RADARR_API_KEY="y",
    )
    _patch_gapscan_clients(monkeypatch, mod)
    client = TestClient(mod.app)
    resp = client.post("/gapscan/run", params={"only": "bogus"})
    assert resp.status_code == 400


def test_gapscan_run_reads_the_incremental_max_age_env_var(reload_api, monkeypatch):
    """`NFOGEN_GAPSCAN_INCREMENTAL_MAX_AGE_DAYS` (C411 retire/ajoute des torrents assez souvent) -- converti
    en secondes et transmis a gapscan_runner.start() seulement quand
    incremental=true."""
    captured: dict = {}

    def fake_start(
        c411, radarr=None, sonarr=None, incremental=False, only=None, max_age_seconds=None,
        sonarr_path_mappings=None, radarr_path_mappings=None, selection=None,
    ):
        captured["max_age_seconds"] = max_age_seconds
        return True

    mod = reload_api(
        NFOGEN_API_TOKEN=None, NFOGEN_C411_API_KEY="x",
        NFOGEN_RADARR_URL="http://radarr.local", NFOGEN_RADARR_API_KEY="y",
        NFOGEN_GAPSCAN_INCREMENTAL_MAX_AGE_DAYS="3",
    )
    _patch_gapscan_clients(monkeypatch, mod)
    monkeypatch.setattr(mod.gapscan_runner, "start", fake_start)
    client = TestClient(mod.app)

    resp = client.post("/gapscan/run", params={"incremental": "true"})
    assert resp.status_code == 200
    assert captured["max_age_seconds"] == 3 * 86400


def test_gapscan_run_passes_configured_path_mappings_to_the_runner(reload_api, monkeypatch, tmp_path):
    captured: dict = {}

    def fake_start(
        c411, radarr=None, sonarr=None, incremental=False, only=None, max_age_seconds=None,
        sonarr_path_mappings=None, radarr_path_mappings=None, selection=None,
    ):
        captured["radarr_path_mappings"] = radarr_path_mappings
        captured["sonarr_path_mappings"] = sonarr_path_mappings
        return True

    mod = reload_api(
        NFOGEN_API_TOKEN=None, NFOGEN_C411_API_KEY="x",
        NFOGEN_RADARR_URL="http://radarr.local", NFOGEN_RADARR_API_KEY="y",
    )
    client = TestClient(mod.app)
    client.put("/gapscan/config", json={"radarr_path_mappings": {"/data/movies": "/mnt/nas/movies"}})
    _patch_gapscan_clients(monkeypatch, mod)
    monkeypatch.setattr(mod.gapscan_runner, "start", fake_start)

    resp = client.post("/gapscan/run")

    assert resp.status_code == 200
    assert captured["radarr_path_mappings"] == {"/data/movies": "/mnt/nas/movies"}
    assert captured["sonarr_path_mappings"] == {}


def test_gapscan_run_with_selection_decodes_and_relays(reload_api, monkeypatch):
    """AUTOMATION.md, sous-projet 8 : POST /gapscan/run accepte un corps
    JSON {"selection": [...]}, decode chaque cle et la relaie a
    gapscan_runner.start()."""
    captured: dict = {}

    def fake_start(
        c411, radarr=None, sonarr=None, incremental=False, only=None, max_age_seconds=None,
        sonarr_path_mappings=None, radarr_path_mappings=None, selection=None,
    ):
        captured["selection"] = selection
        return True

    mod = reload_api(
        NFOGEN_API_TOKEN=None, NFOGEN_C411_API_KEY="x",
        NFOGEN_RADARR_URL="http://radarr.local", NFOGEN_RADARR_API_KEY="y",
    )
    _patch_gapscan_clients(monkeypatch, mod)
    monkeypatch.setattr(mod.gapscan_runner, "start", fake_start)
    client = TestClient(mod.app)

    resp = client.post("/gapscan/run", json={"selection": ['["movie", "tt001", 2020]']})

    assert resp.status_code == 200
    assert captured["selection"] == {("movie", "tt001", 2020)}


def test_gapscan_run_with_invalid_selection_key_returns_400(reload_api, monkeypatch):
    mod = reload_api(
        NFOGEN_API_TOKEN=None, NFOGEN_C411_API_KEY="x",
        NFOGEN_RADARR_URL="http://radarr.local", NFOGEN_RADARR_API_KEY="y",
    )
    _patch_gapscan_clients(monkeypatch, mod)
    client = TestClient(mod.app)

    resp = client.post("/gapscan/run", json={"selection": ["not json"]})
    assert resp.status_code == 400


def test_gapscan_run_without_selection_still_works(reload_api, monkeypatch):
    """Non-regression : le corps de requete est optionnel, l'appel existant
    sans body (query params seuls) continue de fonctionner."""
    mod = reload_api(
        NFOGEN_API_TOKEN=None, NFOGEN_C411_API_KEY="x",
        NFOGEN_RADARR_URL="http://radarr.local", NFOGEN_RADARR_API_KEY="y",
    )
    _patch_gapscan_clients(monkeypatch, mod)
    client = TestClient(mod.app)

    resp = client.post("/gapscan/run")
    assert resp.status_code == 200


def test_gapscan_run_incremental_reuses_covered_results(reload_api, monkeypatch):
    """POST /gapscan/run?incremental=true : un titre COVERED au scan
    precedent est repris tel quel, sans reinterroger C411
    (voir gapscan_runner.py)."""
    mod = reload_api(
        NFOGEN_API_TOKEN=None, NFOGEN_C411_API_KEY="x",
        NFOGEN_RADARR_URL="http://radarr.local", NFOGEN_RADARR_API_KEY="y",
    )
    monkeypatch.setattr(mod, "RadarrClient", _FakeGapscanRadarr)
    monkeypatch.setattr(mod, "TorznabClient", _FakeGapscanC411Covered)
    client = TestClient(mod.app)

    client.post("/gapscan/run")
    status = _wait_gapscan_done(client)
    assert status["state"] == "done"
    assert client.get("/gapscan/results").json()["items"][0]["status"] == "covered"

    # Si reinterroge, ce client renverrait ABSENT (aucun match) : revelateur.
    monkeypatch.setattr(mod, "TorznabClient", _FakeGapscanC411)
    run2 = client.post("/gapscan/run", params={"incremental": "true"})
    assert run2.status_code == 200
    status2 = _wait_gapscan_done(client)
    assert status2["state"] == "done"
    assert client.get("/gapscan/results").json()["items"][0]["status"] == "covered"


def test_gapscan_results_filterable_by_status_query_param(reload_api, monkeypatch):
    mod = reload_api(
        NFOGEN_API_TOKEN=None, NFOGEN_C411_API_KEY="x",
        NFOGEN_RADARR_URL="http://radarr.local", NFOGEN_RADARR_API_KEY="y",
    )
    _patch_gapscan_clients(monkeypatch, mod)
    client = TestClient(mod.app)

    client.post("/gapscan/run")
    _wait_gapscan_done(client)

    assert client.get("/gapscan/results", params={"status": "absent"}).json()["total"] == 1
    assert client.get("/gapscan/results", params={"status": "covered"}).json() == {"items": [], "total": 0}


# --------------------------------------------------------------------------- #
# GET /gapscan/library (AUTOMATION.md, sous-projet 8) : inventaire local,
# ZERO appel tracker -- pas de TorznabClient/_FakeGapscanC411 implique ici.
# --------------------------------------------------------------------------- #
def test_gapscan_library_returns_items_from_radarr(reload_api, monkeypatch):
    mod = reload_api(
        NFOGEN_API_TOKEN=None,
        NFOGEN_RADARR_URL="http://radarr.local", NFOGEN_RADARR_API_KEY="y",
    )
    monkeypatch.setattr(mod, "RadarrClient", _FakeGapscanRadarr)
    client = TestClient(mod.app)

    resp = client.get("/gapscan/library")
    assert resp.status_code == 200
    body = resp.json()
    assert body["total"] == 1
    assert body["items"][0]["title"] == "Matrix"
    assert body["items"][0]["media_type"] == "movie"


def test_gapscan_library_400_without_sonarr_or_radarr(reload_api):
    mod = reload_api(NFOGEN_API_TOKEN=None, NFOGEN_RADARR_URL=None, NFOGEN_SONARR_URL=None)
    client = TestClient(mod.app)
    resp = client.get("/gapscan/library")
    assert resp.status_code == 400


def test_gapscan_library_filters_by_media_type(reload_api, monkeypatch):
    mod = reload_api(
        NFOGEN_API_TOKEN=None,
        NFOGEN_RADARR_URL="http://radarr.local", NFOGEN_RADARR_API_KEY="y",
        NFOGEN_SONARR_URL="http://sonarr.local", NFOGEN_SONARR_API_KEY="z",
    )
    monkeypatch.setattr(mod, "RadarrClient", _FakeGapscanRadarr)
    monkeypatch.setattr(mod, "SonarrClient", _FakeGapscanSonarr)
    client = TestClient(mod.app)

    resp = client.get("/gapscan/library", params={"media_type": "series"})
    assert resp.status_code == 200
    body = resp.json()
    assert body["total"] == 1
    assert body["items"][0]["media_type"] == "series"


def test_gapscan_library_filters_by_text_search(reload_api, monkeypatch):
    mod = reload_api(
        NFOGEN_API_TOKEN=None,
        NFOGEN_RADARR_URL="http://radarr.local", NFOGEN_RADARR_API_KEY="y",
    )
    monkeypatch.setattr(mod, "RadarrClient", _FakeGapscanRadarr)
    client = TestClient(mod.app)

    assert client.get("/gapscan/library", params={"q": "matrix"}).json()["total"] == 1
    assert client.get("/gapscan/library", params={"q": "nothing-like-this"}).json()["total"] == 0


def test_gapscan_library_paginates(reload_api, monkeypatch):
    mod = reload_api(
        NFOGEN_API_TOKEN=None,
        NFOGEN_RADARR_URL="http://radarr.local", NFOGEN_RADARR_API_KEY="y",
    )
    monkeypatch.setattr(mod, "RadarrClient", _FakeGapscanRadarrThreeMovies)
    client = TestClient(mod.app)

    resp = client.get("/gapscan/library", params={"page": 1, "page_size": 2})
    body = resp.json()
    assert body["total"] == 3
    assert len(body["items"]) == 2


# --------------------------------------------------------------------------- #
# Fusion Bibliotheque/Scan ("ca fait doublon")
# -- GET /gapscan/library reprend le statut tracker du dernier scan connu.
# --------------------------------------------------------------------------- #
def test_gapscan_library_status_is_not_verified_before_any_scan(reload_api, monkeypatch):
    mod = reload_api(
        NFOGEN_API_TOKEN=None,
        NFOGEN_RADARR_URL="http://radarr.local", NFOGEN_RADARR_API_KEY="y",
    )
    # gapscan_runner est un singleton de module, pas reinitialise par
    # reload_api (meme convention que commit_job_runner) -- rechargement
    # explicite pour partir d'un etat "jamais scanne", independamment de
    # l'ordre des tests.
    importlib.reload(mod.gapscan_runner)
    monkeypatch.setattr(mod, "RadarrClient", _FakeGapscanRadarr)
    client = TestClient(mod.app)

    body = client.get("/gapscan/library").json()
    assert body["items"][0]["status"] is None


def test_gapscan_library_includes_known_tracker_status_after_a_scan(reload_api, monkeypatch):
    mod = reload_api(
        NFOGEN_API_TOKEN=None, NFOGEN_C411_API_KEY="x",
        NFOGEN_RADARR_URL="http://radarr.local", NFOGEN_RADARR_API_KEY="y",
    )
    monkeypatch.setattr(mod.slots, "rules_for", lambda profile: None)  # statut brut : profil sans slots
    _patch_gapscan_clients(monkeypatch, mod)
    client = TestClient(mod.app)

    client.post("/gapscan/run")
    _wait_gapscan_done(client)

    body = client.get("/gapscan/library").json()
    assert body["items"][0]["status"] == "absent"  # _FakeGapscanC411 ne renvoie jamais de match


def test_gapscan_library_filters_by_status_not_verified(reload_api, monkeypatch):
    mod = reload_api(
        NFOGEN_API_TOKEN=None,
        NFOGEN_RADARR_URL="http://radarr.local", NFOGEN_RADARR_API_KEY="y",
    )
    importlib.reload(mod.gapscan_runner)
    monkeypatch.setattr(mod, "RadarrClient", _FakeGapscanRadarr)
    client = TestClient(mod.app)

    assert client.get("/gapscan/library", params={"status": "not_verified"}).json()["total"] == 1
    assert client.get("/gapscan/library", params={"status": "absent"}).json()["total"] == 0


def test_gapscan_library_filters_by_status_after_a_scan(reload_api, monkeypatch):
    mod = reload_api(
        NFOGEN_API_TOKEN=None, NFOGEN_C411_API_KEY="x",
        NFOGEN_RADARR_URL="http://radarr.local", NFOGEN_RADARR_API_KEY="y",
    )
    monkeypatch.setattr(mod.slots, "rules_for", lambda profile: None)  # statut brut : profil sans slots
    _patch_gapscan_clients(monkeypatch, mod)
    client = TestClient(mod.app)

    client.post("/gapscan/run")
    _wait_gapscan_done(client)

    assert client.get("/gapscan/library", params={"status": "absent"}).json()["total"] == 1
    assert client.get("/gapscan/library", params={"status": "not_verified"}).json()["total"] == 0


def test_gapscan_library_filters_by_tracker_genre(reload_api, monkeypatch):
    mod = reload_api(
        NFOGEN_API_TOKEN=None, NFOGEN_C411_API_KEY="x",
        NFOGEN_RADARR_URL="http://radarr.local", NFOGEN_RADARR_API_KEY="y",
    )
    _patch_gapscan_clients(monkeypatch, mod)
    client = TestClient(mod.app)

    client.post("/gapscan/run")
    _wait_gapscan_done(client)

    # _FakeGapscanC411 ne renvoie jamais de match -> jamais de genre tracker connu.
    assert client.get("/gapscan/library", params={"tracker_genre": "anime"}).json()["total"] == 0


def test_gapscan_library_exposes_season_packs(reload_api, monkeypatch, tmp_path):
    """Detection de packs multi-saisons/
    INTEGRALE (voir gapscan_library.detect_season_packs) -- path_resolved
    exige un VRAI fichier sur disque (voir path_mapping.resolve_and_validate),
    d'ou les fichiers tmp_path reels ici plutot qu'un chemin factice."""
    season5_file = tmp_path / "S05E01.mkv"
    season5_file.write_bytes(b"x")
    season6_file = tmp_path / "S06E01.mkv"
    season6_file.write_bytes(b"x")

    class _FakeGapscanSonarrTwoSeasonsSameTeam:
        def __init__(self, *args, **kwargs):
            self.closed = False

        def list_season_files(self):
            return [
                SonarrSeasonFile(
                    series_id=7, title="Lucifer", year=2016, tvdb_id=99, imdb_id=None,
                    season_number=5, episode_file_count=1,
                    scene_name="Lucifer.S05.MULTI.VFF.1080p.WEB.AAC.2.0.x265-Frosties",
                    remote_paths=[str(season5_file)],
                ),
                SonarrSeasonFile(
                    series_id=7, title="Lucifer", year=2016, tvdb_id=99, imdb_id=None,
                    season_number=6, episode_file_count=1,
                    scene_name="Lucifer.S06.MULTI.VFF.1080p.WEB.AAC.2.0.x265-Frosties",
                    remote_paths=[str(season6_file)],
                ),
            ]

        def close(self):
            self.closed = True

    mod = reload_api(
        NFOGEN_API_TOKEN=None, NFOGEN_C411_API_KEY="x",
        NFOGEN_SONARR_URL="http://sonarr.local", NFOGEN_SONARR_API_KEY="y",
    )
    _patch_gapscan_clients(
        monkeypatch, mod, radarr_cls=_FakeGapscanRadarr, sonarr_cls=_FakeGapscanSonarrTwoSeasonsSameTeam,
    )
    client = TestClient(mod.app)

    client.post("/gapscan/run")
    _wait_gapscan_done(client)

    body = client.get("/gapscan/library").json()
    assert len(body["season_packs"]) == 1
    assert body["season_packs"][0]["team"] == "Frosties"
    assert body["season_packs"][0]["season_numbers"] == [5, 6]
    assert body["season_packs"][0]["is_full_series"] is True



class _ThreeNamedMoviesFakeRadarr(_FakeGapscanRadarr):
    def list_movie_files(self):
        return [
            RadarrMovieFile(movie_id=1, title="Beta", year=1999, imdb_id="tt1", tmdb_id=1),
            RadarrMovieFile(movie_id=2, title="Alpha", year=1999, imdb_id="tt2", tmdb_id=2),
            RadarrMovieFile(movie_id=3, title="Gamma", year=1999, imdb_id="tt3", tmdb_id=3),
        ]


def test_gapscan_library_sort_by_title_ascending(reload_api, monkeypatch):
    mod = reload_api(
        NFOGEN_API_TOKEN=None,
        NFOGEN_RADARR_URL="http://radarr.local", NFOGEN_RADARR_API_KEY="y",
    )
    monkeypatch.setattr(mod, "RadarrClient", _ThreeNamedMoviesFakeRadarr)
    client = TestClient(mod.app)

    body = client.get("/gapscan/library", params={"sort": "title", "order": "asc"}).json()

    assert [i["title"] for i in body["items"]] == ["Alpha", "Beta", "Gamma"]


def test_gapscan_library_sort_by_title_descending(reload_api, monkeypatch):
    mod = reload_api(
        NFOGEN_API_TOKEN=None,
        NFOGEN_RADARR_URL="http://radarr.local", NFOGEN_RADARR_API_KEY="y",
    )
    monkeypatch.setattr(mod, "RadarrClient", _ThreeNamedMoviesFakeRadarr)
    client = TestClient(mod.app)

    body = client.get("/gapscan/library", params={"sort": "title", "order": "desc"}).json()

    assert [i["title"] for i in body["items"]] == ["Gamma", "Beta", "Alpha"]


def test_gapscan_library_sort_applies_before_pagination(reload_api, monkeypatch):
    """Le tri doit porter sur toute la liste, PUIS etre pagine -- pas
    l'inverse (sinon page=2 ne serait pas trie par rapport a page=1)."""
    mod = reload_api(
        NFOGEN_API_TOKEN=None,
        NFOGEN_RADARR_URL="http://radarr.local", NFOGEN_RADARR_API_KEY="y",
    )
    monkeypatch.setattr(mod, "RadarrClient", _ThreeNamedMoviesFakeRadarr)
    client = TestClient(mod.app)

    body = client.get(
        "/gapscan/library", params={"sort": "title", "order": "asc", "page": 1, "page_size": 2},
    ).json()

    assert [i["title"] for i in body["items"]] == ["Alpha", "Beta"]


def test_gapscan_library_uses_persisted_cache_without_calling_radarr(reload_api, monkeypatch, tmp_path):
    """Le test le plus important de cette tache : une fois le cache
    rempli, AUCUN appel Radarr/Sonarr ne doit plus avoir lieu."""
    mod = reload_api(
        NFOGEN_API_TOKEN=None,
        NFOGEN_RADARR_URL="http://radarr.local", NFOGEN_RADARR_API_KEY="y",
    )

    class _ExplodingRadarr:
        def __init__(self, *a, **k):
            raise AssertionError("Radarr ne doit pas etre appele quand le cache est deja rempli")

    # Remplit le cache directement via le store (simule une synchro deja
    # passee), SANS jamais appeler RadarrClient.
    mod.library_inventory_store.save(
        [
            LibraryItem(
                media_type="movie", title="Matrix", year=1999, season_number=None,
                imdb_id="tt0133093", tvdb_id=None, tmdb_id="603", genres=[], added_at=None,
                local_quality=ReleaseQuality(raw="x"), radarr_movie_id=1, sonarr_series_id=None,
                already_processed=False, last_processed_at=None, key="k",
            )
        ],
        synced_at=1700000000.0,
    )
    monkeypatch.setattr(mod, "RadarrClient", _ExplodingRadarr)
    client = TestClient(mod.app)

    resp = client.get("/gapscan/library")

    assert resp.status_code == 200
    body = resp.json()
    assert body["total"] == 1
    assert body["items"][0]["title"] == "Matrix"
    assert body["synced_at"] == 1700000000.0


def test_gapscan_library_reflects_a_scan_finished_after_the_cache_sync(reload_api, monkeypatch, tmp_path):
    """Bug reel : un scan termine ("OK" au
    journal) laissait le titre en "Non verifie" dans la Bibliotheque. Le
    cache d'inventaire fige le statut au moment de la DERNIERE synchro
    Radarr/Sonarr (toutes les 15 min) : le statut doit venir des resultats
    de scan COURANTS a chaque lecture, jamais du cache."""
    from nfogen.gapscan import GapResult, GapStatus
    from nfogen.gapscan_library import _previous_key

    mod = reload_api(
        NFOGEN_API_TOKEN=None,
        NFOGEN_RADARR_URL="http://radarr.local", NFOGEN_RADARR_API_KEY="y",
    )
    scanned = GapResult(
        media_type="movie", title="Matrix", year=1999, season_number=None,
        imdb_id="tt0133093", tmdb_id="603", tvdb_id=None, status=GapStatus.COVERED,
        local_quality=ReleaseQuality(raw="x"), checked_at=1700000500.0,
        local_paths=["/media/matrix.mkv"], path_resolved=True,
    )
    # Synchro passee AVANT le scan : statut encore inconnu dans le cache.
    mod.library_inventory_store.save(
        [
            LibraryItem(
                media_type="movie", title="Matrix", year=1999, season_number=None,
                imdb_id="tt0133093", tvdb_id=None, tmdb_id="603", genres=[], added_at=None,
                local_quality=ReleaseQuality(raw="x"), radarr_movie_id=1, sonarr_series_id=None,
                already_processed=False, last_processed_at=None, key=_previous_key(scanned),
            )
        ],
        synced_at=1700000000.0,
    )
    # Le scan se termine ensuite (resultats en memoire), sans nouvelle synchro.
    monkeypatch.setattr(mod.slots, "rules_for", lambda profile: None)  # statut brut : profil sans slots
    monkeypatch.setattr(mod.gapscan_runner, "results", lambda **k: [scanned])
    client = TestClient(mod.app)

    item = client.get("/gapscan/library").json()["items"][0]

    assert item["status"] == "covered"
    assert item["checked_at"] == 1700000500.0
    assert item["local_paths"] == ["/media/matrix.mkv"]
    assert item["path_resolved"] is True
    # Et le filtre par statut s'appuie sur ce statut a jour.
    assert client.get("/gapscan/library", params={"status": "not_verified"}).json()["total"] == 0


def test_gapscan_library_syncs_once_when_cache_is_empty(reload_api, monkeypatch, tmp_path):
    mod = reload_api(
        NFOGEN_API_TOKEN=None,
        NFOGEN_RADARR_URL="http://radarr.local", NFOGEN_RADARR_API_KEY="y",
    )
    monkeypatch.setattr(mod, "RadarrClient", _FakeGapscanRadarr)
    client = TestClient(mod.app)

    resp = client.get("/gapscan/library")

    assert resp.status_code == 200
    assert resp.json()["items"][0]["title"] == "Matrix"
    # La synchro a bien persiste le resultat -- une requete suivante n'aura
    # plus besoin de RadarrClient (couvert par le test precedent).
    assert mod.library_inventory_store.load() is not None


def test_gapscan_library_refresh_endpoint_triggers_a_sync(reload_api, monkeypatch, tmp_path):
    mod = reload_api(
        NFOGEN_API_TOKEN=None,
        NFOGEN_RADARR_URL="http://radarr.local", NFOGEN_RADARR_API_KEY="y",
    )
    monkeypatch.setattr(mod, "RadarrClient", _FakeGapscanRadarr)
    client = TestClient(mod.app)

    resp = client.post("/gapscan/library/refresh")

    assert resp.status_code == 200
    body = resp.json()
    assert body["status"] == "ok"
    assert body["total"] == 1
    assert mod.library_inventory_store.load() is not None


def test_gapscan_library_refresh_endpoint_503_when_radarr_fails(reload_api, monkeypatch):
    mod = reload_api(
        NFOGEN_API_TOKEN=None,
        NFOGEN_RADARR_URL="http://radarr.local", NFOGEN_RADARR_API_KEY="y",
    )

    class _FailingRadarr(_FakeGapscanRadarr):
        def list_movie_files(self):
            raise RadarrError("Radarr injoignable")

    monkeypatch.setattr(mod, "RadarrClient", _FailingRadarr)
    client = TestClient(mod.app)

    resp = client.post("/gapscan/library/refresh")

    assert resp.status_code == 503
    assert "Radarr injoignable" in resp.json()["detail"]


class _FakeGapscanRadarrThreeMovies(_FakeGapscanRadarr):
    def list_movie_files(self):
        return [
            RadarrMovieFile(movie_id=1, title="A", year=1999, imdb_id="tt1", tmdb_id=1),
            RadarrMovieFile(movie_id=2, title="B", year=1999, imdb_id="tt2", tmdb_id=2),
            RadarrMovieFile(movie_id=3, title="C", year=1999, imdb_id="tt3", tmdb_id=3),
        ]


def test_gapscan_results_paginated(reload_api, monkeypatch):
    mod = reload_api(
        NFOGEN_API_TOKEN=None, NFOGEN_C411_API_KEY="x",
        NFOGEN_RADARR_URL="http://radarr.local", NFOGEN_RADARR_API_KEY="y",
    )
    _patch_gapscan_clients(monkeypatch, mod, radarr_cls=_FakeGapscanRadarrThreeMovies)
    client = TestClient(mod.app)

    client.post("/gapscan/run")
    _wait_gapscan_done(client)

    page1 = client.get("/gapscan/results", params={"page": 1, "page_size": 2}).json()
    assert page1["total"] == 3
    assert len(page1["items"]) == 2

    page2 = client.get("/gapscan/results", params={"page": 2, "page_size": 2}).json()
    assert page2["total"] == 3
    assert len(page2["items"]) == 1


def test_gapscan_results_filterable_by_media_type_and_genre(reload_api, monkeypatch):
    mod = reload_api(
        NFOGEN_API_TOKEN=None, NFOGEN_C411_API_KEY="x",
        NFOGEN_RADARR_URL="http://radarr.local", NFOGEN_RADARR_API_KEY="y",
    )
    _patch_gapscan_clients(monkeypatch, mod)
    client = TestClient(mod.app)

    client.post("/gapscan/run")
    _wait_gapscan_done(client)

    assert client.get("/gapscan/results", params={"media_type": "movie"}).json()["total"] == 1
    assert client.get("/gapscan/results", params={"media_type": "series"}).json()["total"] == 0
    assert client.get("/gapscan/results", params={"genre": "anime"}).json() == {"items": [], "total": 0}


def test_gapscan_results_genre_filter_uses_the_given_profile(reload_api, monkeypatch):
    mod = reload_api(
        NFOGEN_API_TOKEN=None, NFOGEN_C411_API_KEY="x",
        NFOGEN_RADARR_URL="http://radarr.local", NFOGEN_RADARR_API_KEY="y",
    )

    class _AnimeC411(_FakeGapscanC411):
        def search_movie(self, query=None, imdb_id=None, tmdb_id=None):
            return [TorznabRelease(title="Matrix", guid="g", link="https://c411.org/x", category="2060")]

    monkeypatch.setattr(mod, "RadarrClient", _FakeGapscanRadarr)
    monkeypatch.setattr(mod, "TorznabClient", _AnimeC411)
    client = TestClient(mod.app)

    client.post("/gapscan/run")
    _wait_gapscan_done(client)

    # Aucune section "tracker" declaree pour 'other' : jamais de genre.
    assert client.get("/gapscan/results", params={"genre": "anime", "profile": "other"}).json() == {
        "items": [], "total": 0
    }
    assert client.get("/gapscan/results", params={"genre": "anime"}).json()["total"] == 1


def test_gapscan_results_items_include_genre_field(reload_api, monkeypatch):
    mod = reload_api(
        NFOGEN_API_TOKEN=None, NFOGEN_C411_API_KEY="x",
        NFOGEN_RADARR_URL="http://radarr.local", NFOGEN_RADARR_API_KEY="y",
    )
    _patch_gapscan_clients(monkeypatch, mod)
    client = TestClient(mod.app)

    client.post("/gapscan/run")
    _wait_gapscan_done(client)

    body = client.get("/gapscan/results").json()
    assert body["items"][0]["genre"] is None  # FakeGapscanC411 : aucun match -> pas de genre


def test_gapscan_results_export_csv(reload_api, monkeypatch):
    mod = reload_api(
        NFOGEN_API_TOKEN=None, NFOGEN_C411_API_KEY="x",
        NFOGEN_RADARR_URL="http://radarr.local", NFOGEN_RADARR_API_KEY="y",
    )
    _patch_gapscan_clients(monkeypatch, mod)
    client = TestClient(mod.app)

    client.post("/gapscan/run")
    _wait_gapscan_done(client)

    resp = client.get("/gapscan/results/export.csv")
    assert resp.status_code == 200
    assert "text/csv" in resp.headers["content-type"]
    assert "Matrix" in resp.text
    assert resp.text.splitlines()[0].startswith("media_type,")


def test_gapscan_results_export_csv_includes_genre_column_and_filters(reload_api, monkeypatch):
    mod = reload_api(
        NFOGEN_API_TOKEN=None, NFOGEN_C411_API_KEY="x",
        NFOGEN_RADARR_URL="http://radarr.local", NFOGEN_RADARR_API_KEY="y",
    )
    _patch_gapscan_clients(monkeypatch, mod)
    client = TestClient(mod.app)

    client.post("/gapscan/run")
    _wait_gapscan_done(client)

    resp = client.get("/gapscan/results/export.csv")
    assert resp.status_code == 200
    header = resp.text.splitlines()[0]
    assert "genre" in header.split(",")

    filtered = client.get("/gapscan/results/export.csv", params={"media_type": "series"})
    assert filtered.status_code == 200
    assert len(filtered.text.splitlines()) == 1  # seulement l'en-tete, aucun resultat serie


def test_gapscan_run_returns_409_when_a_scan_is_already_running(reload_api, monkeypatch):
    mod = reload_api(
        NFOGEN_API_TOKEN=None, NFOGEN_C411_API_KEY="x",
        NFOGEN_RADARR_URL="http://radarr.local", NFOGEN_RADARR_API_KEY="y",
    )
    gate_event = threading.Event()

    class _GatedRadarr(_FakeGapscanRadarr):
        gate = gate_event

    _patch_gapscan_clients(monkeypatch, mod, radarr_cls=_GatedRadarr)
    client = TestClient(mod.app)

    first = client.post("/gapscan/run")
    assert first.status_code == 200

    second = client.post("/gapscan/run")
    assert second.status_code == 409

    gate_event.set()
    _wait_gapscan_done(client)


def test_gapscan_run_accepts_a_profile_query_param(reload_api, monkeypatch, tmp_path):
    mod = reload_api(
        NFOGEN_API_TOKEN=None,
        NFOGEN_RADARR_URL="http://radarr.local", NFOGEN_RADARR_API_KEY="y",
    )
    client = TestClient(mod.app)
    put = client.put(
        "/gapscan/config",
        json={"profile": "ygg", "tracker_api_key": "k", "tracker_base_url": "https://ygg.example"},
    )
    assert put.status_code == 200
    _patch_gapscan_clients(monkeypatch, mod)

    resp = client.post("/gapscan/run", params={"profile": "ygg"})
    assert resp.status_code == 200
    _wait_gapscan_done(client)


def test_gapscan_run_defaults_to_c411_profile_when_none_given(reload_api, monkeypatch):
    mod = reload_api(
        NFOGEN_API_TOKEN=None, NFOGEN_C411_API_KEY="x",
        NFOGEN_RADARR_URL="http://radarr.local", NFOGEN_RADARR_API_KEY="y",
    )
    _patch_gapscan_clients(monkeypatch, mod)
    client = TestClient(mod.app)

    resp = client.post("/gapscan/run")
    assert resp.status_code == 200
    _wait_gapscan_done(client)


# --------------------------------------------------------------------------- #
# GET/POST /gapscan/seed-queue (AUTOMATION.md, sous-projet 6) : mise en seed
# apres upload -- import manuel du .torrent re-signe (aucune API C411 ne
# permet de le recuperer automatiquement, verifie en conditions reelles).
# --------------------------------------------------------------------------- #
class _FakeQBittorrentClient:
    instances: list["_FakeQBittorrentClient"] = []

    def __init__(self, *args, **kwargs):
        self.args = args
        self.added: list[tuple] = []
        _FakeQBittorrentClient.instances.append(self)

    def add_torrent(self, torrent_bytes, save_path, filename="release.torrent"):
        self.added.append((torrent_bytes, save_path, filename))

    def close(self):
        pass


def test_gapscan_seed_queue_lists_pending_entries(reload_api, tmp_path):
    mod = reload_api(
        NFOGEN_API_TOKEN=None,
    )
    mod.upload_history_store.record(
        ("movie", 42), kind="committed", release_name="R", staged_path=str(tmp_path / "staging" / "R.mkv")
    )
    mod.upload_history_store.record(("movie", 42), kind="sent", release_name="R")
    client = TestClient(mod.app)

    resp = client.get("/gapscan/seed-queue")
    assert resp.status_code == 200
    body = resp.json()
    assert len(body) == 1
    assert body[0]["release_name"] == "R"


def test_gapscan_seed_queue_add_400_without_qbittorrent_configured(reload_api, tmp_path):
    mod = reload_api(
        NFOGEN_API_TOKEN=None,
    )
    client = TestClient(mod.app)
    resp = client.post(
        "/gapscan/seed-queue/add",
        data={"key": '["movie",42]'},
        files={"torrent": ("R.torrent", b"data", "application/x-bittorrent")},
    )
    assert resp.status_code == 400


def _configure_qbittorrent(client: TestClient) -> None:
    put = client.put(
        "/gapscan/config",
        json={
            "qbittorrent_url": "http://qbittorrent.local:8080",
            "qbittorrent_username": "admin", "qbittorrent_password": "secret",
        },
    )
    assert put.status_code == 200


def test_gapscan_seed_queue_add_success(reload_api, monkeypatch, tmp_path):
    mod = reload_api(
        NFOGEN_API_TOKEN=None,
    )
    client = TestClient(mod.app)
    _configure_qbittorrent(client)

    staged_path = str(tmp_path / "staging" / "R.mkv")
    mod.upload_history_store.record(
        ("movie", 42), kind="committed", release_name="R", staged_path=staged_path
    )
    mod.upload_history_store.record(("movie", 42), kind="sent", release_name="R")

    _FakeQBittorrentClient.instances.clear()
    monkeypatch.setattr(mod, "QBittorrentClient", _FakeQBittorrentClient)

    key = mod.upload_history_store.key_str(("movie", 42))
    resp = client.post(
        "/gapscan/seed-queue/add",
        data={"key": key},
        files={"torrent": ("R.torrent", b"torrent-bytes", "application/x-bittorrent")},
    )

    assert resp.status_code == 200
    assert _FakeQBittorrentClient.instances[0].added == [
        (b"torrent-bytes", str(tmp_path / "staging"), "R.torrent")
    ]
    # Marque "seeding" : disparait de la file d'attente.
    assert client.get("/gapscan/seed-queue").json() == []


def test_gapscan_seed_queue_add_404_unknown_key(reload_api, tmp_path):
    mod = reload_api(
        NFOGEN_API_TOKEN=None,
    )
    client = TestClient(mod.app)
    _configure_qbittorrent(client)

    resp = client.post(
        "/gapscan/seed-queue/add",
        data={"key": '["movie",999]'},
        files={"torrent": ("R.torrent", b"x", "application/x-bittorrent")},
    )
    assert resp.status_code == 404


def test_gapscan_seed_queue_add_400_missing_staged_path(reload_api, tmp_path):
    mod = reload_api(
        NFOGEN_API_TOKEN=None,
    )
    client = TestClient(mod.app)
    _configure_qbittorrent(client)
    # "sent" sans "committed" prealable -- staged_path introuvable.
    mod.upload_history_store.record(("movie", 42), kind="sent", release_name="R")
    key = mod.upload_history_store.key_str(("movie", 42))

    resp = client.post(
        "/gapscan/seed-queue/add",
        data={"key": key},
        files={"torrent": ("R.torrent", b"x", "application/x-bittorrent")},
    )
    assert resp.status_code == 400


def test_gapscan_seed_queue_add_400_on_qbittorrent_error(reload_api, monkeypatch, tmp_path):
    mod = reload_api(
        NFOGEN_API_TOKEN=None,
    )
    client = TestClient(mod.app)
    _configure_qbittorrent(client)

    staged_path = str(tmp_path / "staging" / "R.mkv")
    mod.upload_history_store.record(
        ("movie", 42), kind="committed", release_name="R", staged_path=staged_path
    )
    mod.upload_history_store.record(("movie", 42), kind="sent", release_name="R")

    class _FailingQBittorrentClient:
        def __init__(self, *args, **kwargs):
            pass

        def add_torrent(self, *args, **kwargs):
            raise mod.QBittorrentError("connexion refusée")

        def close(self):
            pass

    monkeypatch.setattr(mod, "QBittorrentClient", _FailingQBittorrentClient)
    key = mod.upload_history_store.key_str(("movie", 42))

    resp = client.post(
        "/gapscan/seed-queue/add",
        data={"key": key},
        files={"torrent": ("R.torrent", b"x", "application/x-bittorrent")},
    )
    assert resp.status_code == 400


# --------------------------------------------------------------------------- #
# GET /gapscan/seed-status : lecture seule
# de ce qui est actuellement en seed sur qBittorrent.
# --------------------------------------------------------------------------- #
class _FakeQBittorrentClientWithTorrents:
    def __init__(self, *args, **kwargs):
        pass

    def list_torrents(self):
        return [
            {
                "name": "Movie.2020.1080p.x264-TEAM", "size": 4294967296, "progress": 1.0,
                "ratio": 1.42, "state": "uploading", "upspeed": 512000, "added_on": 1700000000,
            },
        ]

    def close(self):
        pass


def test_gapscan_seed_status_400_without_qbittorrent_configured(reload_api):
    mod = reload_api(NFOGEN_API_TOKEN=None)
    client = TestClient(mod.app)
    resp = client.get("/gapscan/seed-status")
    assert resp.status_code == 400


def test_gapscan_seed_status_returns_current_torrents(reload_api, monkeypatch, tmp_path):
    mod = reload_api(
        NFOGEN_API_TOKEN=None
    )
    client = TestClient(mod.app)
    _configure_qbittorrent(client)
    monkeypatch.setattr(mod, "QBittorrentClient", _FakeQBittorrentClientWithTorrents)

    resp = client.get("/gapscan/seed-status")
    assert resp.status_code == 200
    body = resp.json()
    assert len(body) == 1
    assert body[0]["name"] == "Movie.2020.1080p.x264-TEAM"


def test_gapscan_seed_status_400_on_qbittorrent_error(reload_api, monkeypatch, tmp_path):
    mod = reload_api(
        NFOGEN_API_TOKEN=None
    )
    client = TestClient(mod.app)
    _configure_qbittorrent(client)

    class _FailingQBittorrentClient:
        def __init__(self, *args, **kwargs):
            pass

        def list_torrents(self):
            raise mod.QBittorrentError("connexion refusée")

        def close(self):
            pass

    monkeypatch.setattr(mod, "QBittorrentClient", _FailingQBittorrentClient)

    resp = client.get("/gapscan/seed-status")
    assert resp.status_code == 400


# --------------------------------------------------------------------------- #
# Regulateur tracker partage (tracker_pacer)
# --------------------------------------------------------------------------- #
def test_send_to_tracker_busy_is_503(reload_api, tmp_path, monkeypatch):
    from nfogen.tracker_pacer import TrackerBusy

    mod = reload_api(NFOGEN_API_TOKEN=None)
    staged = tmp_path / "Movie.2020.BluRay-TEAM.mkv"
    staged.write_bytes(b"video")
    torrent = tmp_path / "Movie.2020.BluRay-TEAM.torrent"
    torrent.write_bytes(b"torrent")
    nfo = tmp_path / "Movie.2020.BluRay-TEAM.nfo"
    nfo.write_text("General\nFormat : Matroska", encoding="utf-8")

    def busy(**kwargs):
        raise TrackerBusy(12)

    monkeypatch.setattr(mod.upload_prep, "send_to_tracker", busy)
    client = TestClient(mod.app)
    resp = client.post(
        "/gapscan/prepare-upload/send",
        json={
            "release_name": "Movie.2020.BluRay-TEAM",
            "staged_path": str(staged), "torrent_path": str(torrent), "nfo_path": str(nfo),
            "profile": "c411", "media_type": "movie", "radarr_movie_id": 42, "tmdb_id": 603,
        },
    )
    assert resp.status_code == 503
    assert resp.json()["detail"] == "Tracker occupé ou en pause, réessayez dans 12 s."


def test_gapscan_and_seed_match_share_profile_pacer(reload_api, monkeypatch):
    mod = reload_api(NFOGEN_API_TOKEN=None)
    monkeypatch.setattr(
        mod.gapscan_config_store, "effective_tracker", lambda profile: ("api-key", "https://c411.example"),
    )
    monkeypatch.setattr(mod.gapscan_config_store, "effective_radarr", lambda: ("http://radarr", "k"))
    monkeypatch.setattr(mod.gapscan_config_store, "effective_sonarr", lambda: None)
    monkeypatch.setattr(mod.gapscan_config_store, "effective_sonarr_path_mappings", lambda: {})
    monkeypatch.setattr(mod.gapscan_config_store, "effective_radarr_path_mappings", lambda: {})
    gap_client = mod._build_gapscan_clients("c411")[0]

    fake_result = type("R", (), {
        "c411_matches": [type("Rel", (), {"guid": "guid-1"})()],
        "local_paths": ["/staging/Movie/Movie.2020-TEAM.mkv"],
    })()
    monkeypatch.setattr(mod.gapscan_runner, "results", lambda **k: [fake_result])
    monkeypatch.setattr(mod.gapscan_library, "find_result_by_key", lambda key, results: fake_result)
    monkeypatch.setattr(
        mod.gapscan_config_store, "effective_qbittorrent", lambda: ("http://qb.local", "admin", "pw", True),
    )
    captured = {}
    monkeypatch.setattr(
        mod.seed_match_job_runner, "start",
        lambda tracker_client, *a, **k: captured.update(c=tracker_client) or "j",
    )
    resp = TestClient(mod.app).post(
        "/gapscan/seed-match/start",
        json={"key": "k", "guid": "guid-1", "release_name": "Movie.2020-TEAM"},
    )
    assert resp.status_code == 200
    assert gap_client.pacer is not None
    assert gap_client.pacer is captured["c"].pacer
    gap_client.close()


# --------------------------------------------------------------------------- #
# Registre des taches : GET /tasks, POST /tasks/{id}/cancel, reprise au demarrage
# --------------------------------------------------------------------------- #
def _wait_task_state(task_id: str, state: str, timeout: float = 5.0) -> None:
    from nfogen import task_manager

    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        snap = task_manager.get(task_id)
        if snap is not None and snap["state"] == state:
            return
        time.sleep(0.01)
    raise AssertionError(f"tache {task_id} jamais passee a {state}")


def test_tasks_lists_active_queued_recent_and_pacers(reload_api):
    from nfogen import task_manager, tracker_pacer

    mod = reload_api(NFOGEN_API_TOKEN=None)
    gate = threading.Event()
    running_id = task_manager.submit("commit", "Run", lambda h: gate.wait(5), queue="q")
    queued_id = task_manager.submit("commit", "Wait", lambda h: None, queue="q")
    done_id = task_manager.submit("seed_match", "Fini", lambda h: None)
    _wait_task_state(done_id, "done")
    tracker_pacer.for_profile("c411", 0.0)
    try:
        client = TestClient(mod.app)
        resp = client.get("/tasks")
        assert resp.status_code == 200
        data = resp.json()
        assert [t["id"] for t in data["active"]] == [running_id]
        assert [t["id"] for t in data["queued"]] == [queued_id]
        assert [t["id"] for t in data["recent"]] == [done_id]
        assert data["active"][0]["cancellable"] is True
        assert data["queued"][0]["cancellable"] is True
        assert data["recent"][0]["cancellable"] is False
        assert "c411" in data["pacers"]
    finally:
        gate.set()


def test_tasks_gapscan_and_library_sync_not_cancellable(reload_api):
    from nfogen import task_manager

    mod = reload_api(NFOGEN_API_TOKEN=None)
    gate = threading.Event()
    gap_id = task_manager.submit("gapscan", "Scan", lambda h: gate.wait(5))
    sync_id = task_manager.submit("library_sync", "Synchro", lambda h: gate.wait(5))
    try:
        client = TestClient(mod.app)
        active = {t["id"]: t for t in client.get("/tasks").json()["active"]}
        assert active[gap_id]["cancellable"] is False
        assert active[sync_id]["cancellable"] is False
        for task_id in (gap_id, sync_id):
            resp = client.post(f"/tasks/{task_id}/cancel")
            assert resp.status_code == 409
            assert resp.json()["detail"] == "Cette tâche ne peut pas être annulée ici."
    finally:
        gate.set()


def test_tasks_requires_token(reload_api):
    mod = reload_api(NFOGEN_API_TOKEN="secret123")
    client = TestClient(mod.app)
    assert client.get("/tasks").status_code == 401
    assert client.post("/tasks/x/cancel").status_code == 401
    assert client.get("/tasks", headers={"Authorization": "Bearer secret123"}).status_code == 200


def test_tasks_recent_out_of_range_is_422(reload_api):
    mod = reload_api(NFOGEN_API_TOKEN=None)
    client = TestClient(mod.app)
    assert client.get("/tasks?recent=0").status_code == 422
    assert client.get("/tasks?recent=201").status_code == 422
    assert client.get("/tasks?recent=200").status_code == 200
    assert client.get("/tasks?recent=1").status_code == 200


def test_cancel_task_route(reload_api):
    from nfogen import task_manager

    mod = reload_api(NFOGEN_API_TOKEN=None)
    gate = threading.Event()
    seen: dict = {}

    def target(handle):
        seen["event"] = handle.cancel_event
        gate.wait(5)

    task_id = task_manager.submit("seed_match", "Long", target)
    try:
        client = TestClient(mod.app)
        resp = client.post(f"/tasks/{task_id}/cancel")
        assert resp.status_code == 200
        assert resp.json() == {"cancelled": True}
        deadline = time.monotonic() + 5.0
        while "event" not in seen and time.monotonic() < deadline:
            time.sleep(0.01)
        assert seen["event"].is_set()
    finally:
        gate.set()


def test_cancel_unknown_task_is_404(reload_api):
    from nfogen import task_manager

    mod = reload_api(NFOGEN_API_TOKEN=None)
    client = TestClient(mod.app)
    resp = client.post("/tasks/inconnue/cancel")
    assert resp.status_code == 404
    assert resp.json()["detail"] == "Tâche introuvable ou déjà terminée."
    done_id = task_manager.submit("seed_match", "Fini", lambda h: None)
    _wait_task_state(done_id, "done")
    resp = client.post(f"/tasks/{done_id}/cancel")
    assert resp.status_code == 404
    assert resp.json()["detail"] == "Tâche introuvable ou déjà terminée."


def test_cancel_queued_commit_via_tasks_reflected_in_runner(reload_api, tmp_path, monkeypatch):
    staging_dir = tmp_path / "staging"
    staging_dir.mkdir()
    source = tmp_path / "source.mkv"
    source.write_bytes(b"contenu")
    mod = reload_api(NFOGEN_API_TOKEN=None)
    importlib.reload(mod.commit_job_runner)
    gate = threading.Event()

    def blocking_commit(*args, **kwargs):
        gate.wait(5)
        raise RuntimeError("stop")

    monkeypatch.setattr(mod.upload_prep, "commit_upload", blocking_commit)
    client = TestClient(mod.app)
    client.put(
        "/gapscan/config",
        json={
            "tracker_announce_url": "https://c411.example/announce/abc123",
            "staging_dir": str(staging_dir),
        },
    )
    body = {"release_name": "X", "files": [{"source_path": str(source), "staged_name": "X.mkv"}]}
    try:
        job_a = client.post("/gapscan/prepare-upload/commit", json=body).json()["job_id"]
        job_b = client.post("/gapscan/prepare-upload/commit", json=body).json()["job_id"]
        assert client.get(f"/gapscan/commit-jobs/{job_b}").json()["state"] == "queued"
        resp = client.post(f"/tasks/{job_b}/cancel")
        assert resp.status_code == 200
        assert client.get(f"/gapscan/commit-jobs/{job_b}").json()["state"] == "cancelled"
        assert client.get(f"/gapscan/commit-jobs/{job_a}").json()["state"] != "cancelled"
    finally:
        gate.set()


def test_tasks_payload_contains_no_secret(reload_api, tmp_path):
    from nfogen import task_manager

    mod = reload_api(NFOGEN_API_TOKEN=None)
    client = TestClient(mod.app)
    client.put(
        "/gapscan/config",
        json={
            "tracker_api_key": "TRK-KEY-9",
            "tracker_announce_url": "https://c411.example/announce/PASSKEY-XYZ",
        },
    )
    task_manager.submit("seed_match", "Titre", lambda h: None)
    done_id = task_manager.submit("seed_match", "Echec", lambda h: (_ for _ in ()).throw(
        RuntimeError("https://c411.example/announce/PASSKEY-XYZ?apikey=TRK-KEY-9")))
    _wait_task_state(done_id, "error")
    text = client.get("/tasks").text
    assert "TRK-KEY-9" not in text
    assert "PASSKEY-XYZ" not in text


def test_startup_recovers_interrupted_tasks(reload_api):
    from nfogen import task_manager

    mod = reload_api(NFOGEN_API_TOKEN=None)
    conn = db.connect()
    conn.execute(
        "INSERT INTO tasks(id, kind, title, state, created_at, started_at) "
        "VALUES('old-1', 'commit', 'Ancienne', 'running', 1.0, 1.0)"
    )
    conn.commit()
    with TestClient(mod.app) as client:
        data = client.get("/tasks").json()
    assert data["active"] == []
    old = [t for t in data["recent"] if t["id"] == "old-1"]
    assert old and old[0]["state"] == "interrupted"
    assert old[0]["error"] == task_manager.RECOVER_MESSAGE


def test_startup_survives_recover_failure(reload_api, monkeypatch):
    from nfogen import task_manager

    mod = reload_api(NFOGEN_API_TOKEN=None)

    def boom():
        raise RuntimeError("base cassee")

    monkeypatch.setattr(task_manager, "recover", boom)
    with TestClient(mod.app) as client:
        assert client.get("/tasks").status_code == 200


def test_startup_recover_failure_logs_exception_type(reload_api, monkeypatch, caplog):
    from nfogen import task_manager

    mod = reload_api(NFOGEN_API_TOKEN=None)

    def boom():
        raise RuntimeError("base cassee SECRET-XYZ")

    monkeypatch.setattr(task_manager, "recover", boom)
    with caplog.at_level(logging.WARNING, logger="nfogen.api"):
        with TestClient(mod.app):
            pass
    messages = [r.getMessage() for r in caplog.records if r.name == "nfogen.api"]
    assert any("RuntimeError" in m for m in messages)
    assert not any("SECRET-XYZ" in m for m in messages)


def test_cancel_task_logs_runner_status_failure_at_debug(reload_api, monkeypatch, caplog):
    from nfogen import task_manager

    mod = reload_api(NFOGEN_API_TOKEN=None)
    gate = threading.Event()
    task_id = task_manager.submit("seed_match", "Long", lambda h: gate.wait(5))

    def broken_status(_task_id):
        raise ValueError("apikey=SECRET-XYZ")

    monkeypatch.setattr(mod.seed_match_job_runner, "status", broken_status)
    try:
        client = TestClient(mod.app)
        with caplog.at_level(logging.DEBUG, logger="nfogen.api"):
            resp = client.post(f"/tasks/{task_id}/cancel")
        assert resp.status_code == 200
        records = [r for r in caplog.records if r.name == "nfogen.api"]
        assert any(r.levelno == logging.DEBUG and "ValueError" in r.getMessage() for r in records)
        assert not any("SECRET-XYZ" in r.getMessage() for r in records)
    finally:
        gate.set()


# --------------------------------------------------------------------------- #
# Cache MediaInfo : etat par ligne de la Bibliotheque et pilotage de l'analyse
# --------------------------------------------------------------------------- #
def _mi_item(key: str, paths: list[str], media_type: str = "movie") -> LibraryItem:
    return LibraryItem(
        media_type=media_type, title=key, year=2000, season_number=1 if media_type == "series" else None,
        imdb_id=None, tvdb_id=None, tmdb_id=None, genres=[], added_at=None,
        local_quality=ReleaseQuality(raw="x"), radarr_movie_id=1, sonarr_series_id=None,
        already_processed=False, last_processed_at=None, key=key, file_paths=paths,
    )


def _mi_store(path: str) -> None:
    from nfogen import mediainfo_cache
    from nfogen.mediainfo_cache import Fingerprint

    name = path.rsplit("/", 1)[-1]
    mediainfo_cache.store(path, Fingerprint(name, 1, 1), scan_mode="quick", xml="<x/>", text="T", summary={})


def _mi_client(reload_api, items):
    mod = reload_api(
        NFOGEN_API_TOKEN=None, NFOGEN_RADARR_URL="http://radarr.local", NFOGEN_RADARR_API_KEY="y",
    )
    mod.library_inventory_store.save(items, synced_at=1700000000.0)
    return mod, TestClient(mod.app)


def test_library_items_expose_mediainfo_state(reload_api):
    _mi_store("/m/a.mkv")
    _, client = _mi_client(reload_api, [_mi_item("a", ["/m/a.mkv"]), _mi_item("b", [])])
    items = {i["key"]: i for i in client.get("/gapscan/library").json()["items"]}
    assert (items["a"]["mediainfo_state"], items["a"]["mediainfo_done"], items["a"]["mediainfo_total"]) == (
        "analyzed", 1, 1)
    assert items["b"]["mediainfo_state"] is None
    assert items["b"]["mediainfo_total"] == 0


def test_library_season_partial_is_pending_with_counts(reload_api):
    paths = [f"/s/e{i}.mkv" for i in range(10)]
    for p in paths[:8]:
        _mi_store(p)
    _, client = _mi_client(reload_api, [_mi_item("s", paths, "series")])
    item = client.get("/gapscan/library").json()["items"][0]
    assert (item["mediainfo_state"], item["mediainfo_done"], item["mediainfo_total"]) == ("pending", 8, 10)


def test_library_state_error_and_stale_take_precedence(reload_api):
    from nfogen import mediainfo_cache
    from nfogen.mediainfo_cache import Fingerprint

    _mi_store("/s/ok.mkv")
    mediainfo_cache.mark_error("/s/bad.mkv", Fingerprint("bad.mkv", 1, 1), "echec")
    _mi_store("/m/old.mkv")
    mediainfo_cache.lookup("/m/old.mkv", Fingerprint("old.mkv", 2, 2))  # empreinte changee
    _, client = _mi_client(reload_api, [
        _mi_item("err", ["/s/ok.mkv", "/s/bad.mkv"], "series"), _mi_item("old", ["/m/old.mkv"]),
    ])
    items = {i["key"]: i for i in client.get("/gapscan/library").json()["items"]}
    assert items["err"]["mediainfo_state"] == "error"
    assert items["old"]["mediainfo_state"] == "stale"


def test_library_filter_mediainfo_analyzed_excludes_partial(reload_api):
    _mi_store("/m/a.mkv")
    _mi_store("/s/e1.mkv")
    _, client = _mi_client(reload_api, [
        _mi_item("a", ["/m/a.mkv"]), _mi_item("s", ["/s/e1.mkv", "/s/e2.mkv"], "series"), _mi_item("n", []),
    ])
    def keys(state):
        return [i["key"] for i in client.get("/gapscan/library", params={"mediainfo": state}).json()["items"]]

    assert keys("analyzed") == ["a"]
    assert keys("pending") == ["s"]
    assert client.get("/gapscan/library", params={"mediainfo": "nope"}).status_code == 422


def test_library_never_stats_files(reload_api, monkeypatch):
    import os

    _, client = _mi_client(reload_api, [_mi_item("a", ["/m/a.mkv"])])

    real_stat = os.stat
    touched: list[str] = []

    def guarded_stat(path, *a, **k):
        if str(path).replace("\\", "/").startswith("/m/"):
            touched.append(str(path))
        return real_stat(path, *a, **k)

    monkeypatch.setattr(os, "stat", guarded_stat)
    resp = client.get("/gapscan/library")
    monkeypatch.setattr(os, "stat", real_stat)
    assert resp.status_code == 200
    assert touched == []


def _conf_store(path: str, facts):
    from nfogen import mediainfo_cache
    from nfogen.mediainfo_cache import Fingerprint

    name = path.rsplit("/", 1)[-1]
    mediainfo_cache.store(
        path, Fingerprint(name, 1, 1), scan_mode="quick", xml="<x/>", text="T", summary={}, facts=facts,
    )


def _conf_facts(bit_rate: int) -> dict:
    return {
        "video_format": "HEVC", "width": 1920, "height": 1080, "video_bit_rate": bit_rate,
        "encoder": "x265", "reencoded": True, "container": "MKV", "hdr_format": None, "dv_profile": None,
        "audio": [{"language": "fr", "channels": 6, "codec": "E-AC-3"}], "subtitles": [],
    }


def _conf_items():
    _conf_store("/m/ok.mkv", _conf_facts(7_000_000))
    _conf_store("/m/low.mkv", _conf_facts(980_000))
    _conf_store("/m/old.mkv", None)
    return [_mi_item("ok", ["/m/ok.mkv"]), _mi_item("low", ["/m/low.mkv"]), _mi_item("old", ["/m/old.mkv"])]


def test_library_conformity_states_and_reasons(reload_api):
    _, client = _mi_client(reload_api, _conf_items() + [_mi_item("none", [])])
    items = {i["key"]: i for i in client.get("/gapscan/library").json()["items"]}
    assert items["ok"]["conformity_state"] == "conforme"
    assert items["low"]["conformity_state"] == "non_conforme"
    assert any("1 200 kb/s" in r for r in items["low"]["conformity_reasons"])
    assert items["old"]["conformity_state"] == "inconnu"
    assert items["none"]["conformity_state"] is None


def test_library_conformity_filter(reload_api):
    _, client = _mi_client(reload_api, _conf_items())

    def keys(state):
        resp = client.get("/gapscan/library", params={"conformity": state})
        return [i["key"] for i in resp.json()["items"]]

    assert keys("non_conforme") == ["low"]
    assert keys("inconnu") == ["old"]
    assert client.get("/gapscan/library", params={"conformity": "nope"}).status_code == 422


def test_library_conformity_partial_season(reload_api):
    _conf_store("/s/e1.mkv", _conf_facts(7_000_000))
    _conf_store("/s/e2.mkv", None)
    _, client = _mi_client(reload_api, [_mi_item("s", ["/s/e1.mkv", "/s/e2.mkv"], "series")])
    item = client.get("/gapscan/library").json()["items"][0]
    assert (item["conformity_state"], item["conformity_ok"], item["conformity_total"]) == ("partiel", 1, 2)


def test_library_conformity_unreadable_facts_are_unknown(reload_api):
    _conf_store("/m/bad.mkv", {})
    _, client = _mi_client(reload_api, [_mi_item("bad", ["/m/bad.mkv"])])
    assert client.get("/gapscan/library").json()["items"][0]["conformity_state"] == "inconnu"


def test_library_conformity_webdl_exemption_from_arr_quality(reload_api):
    """Sans nom de release d'origine, la source vient de la qualite *arr."""
    from dataclasses import replace

    _conf_store("/m/web.mkv", _conf_facts(980_000))
    _conf_store("/m/rip.mkv", _conf_facts(980_000))
    web = replace(_mi_item("web", ["/m/web.mkv"]), arr_quality="WEBDL-1080p")
    rip = replace(_mi_item("rip", ["/m/rip.mkv"]), arr_quality="WEBRip-1080p")
    _, client = _mi_client(reload_api, [web, rip])
    items = {i["key"]: i for i in client.get("/gapscan/library").json()["items"]}
    assert items["web"]["conformity_state"] == "conforme"
    assert items["rip"]["conformity_state"] == "non_conforme"


def test_library_conformity_no_stat(reload_api, monkeypatch):
    import os

    _, client = _mi_client(reload_api, _conf_items())
    real_stat = os.stat
    touched: list[str] = []

    def guarded_stat(path, *a, **k):
        if str(path).replace("\\", "/").startswith("/m/"):
            touched.append(str(path))
        return real_stat(path, *a, **k)

    monkeypatch.setattr(os, "stat", guarded_stat)
    resp = client.get("/gapscan/library")
    monkeypatch.setattr(os, "stat", real_stat)
    assert resp.status_code == 200
    assert touched == []


def test_analyze_endpoint_queues_keys(reload_api, tmp_path):
    f = tmp_path / "a.mkv"
    f.write_bytes(b"x")
    mod, client = _mi_client(reload_api, [_mi_item("a", [str(f)]), _mi_item("b", [])])
    resp = client.post("/gapscan/mediainfo/analyze", json={"keys": ["a", "b", "inconnue"]})
    assert resp.status_code == 200
    assert resp.json() == {"queued": 1}
    assert mod.mediainfo_scan_runner.status()["queued"] == 1
    assert client.post("/gapscan/mediainfo/analyze", json={"keys": []}).status_code == 422


def test_mediainfo_status_and_pause_resume_endpoints(reload_api):
    _, client = _mi_client(reload_api, [])
    assert client.get("/gapscan/mediainfo/status").json()["state"] == "idle"
    paused = client.post("/gapscan/mediainfo/pause").json()
    assert (paused["state"], paused["pause_reason"]) == ("paused", "manual")
    assert client.post("/gapscan/mediainfo/resume").json()["state"] == "idle"


def test_mediainfo_endpoints_require_token(reload_api):
    mod = reload_api(NFOGEN_API_TOKEN="secret123")
    client = TestClient(mod.app)
    assert client.get("/gapscan/mediainfo/status").status_code == 401
    assert client.post("/gapscan/mediainfo/pause").status_code == 401
    assert client.post("/gapscan/mediainfo/resume").status_code == 401
    assert client.post("/gapscan/mediainfo/analyze", json={"keys": ["a"]}).status_code == 401


def test_mediainfo_scan_task_is_not_cancellable(reload_api):
    from nfogen import task_manager

    mod = reload_api(NFOGEN_API_TOKEN=None)
    client = TestClient(mod.app)
    with task_manager.track("mediainfo_scan", "Analyse MediaInfo") as handle:
        task = client.get("/tasks").json()["active"][0]
        assert task["cancellable"] is False
        assert client.post(f"/tasks/{handle.id}/cancel").status_code == 409


# --------------------------------------------------------------------------- #
# Webhook Radarr/Sonarr (/webhooks/{source}) : HTTP Basic, mot de passe =
# NFOGEN_WEBHOOK_SECRET, identifiant libre
# --------------------------------------------------------------------------- #
_WEBHOOK_SECRET = "s3cret-webhook"


@pytest.fixture
def webhook_api(reload_api, monkeypatch):
    from nfogen import arr_webhook

    mod = reload_api(NFOGEN_WEBHOOK_SECRET=_WEBHOOK_SECRET, NFOGEN_API_TOKEN="tok")
    calls: list[tuple[str, object]] = []

    def fake_receive(source, payload, *, now=None):
        calls.append((source, payload))
        return "queued"

    monkeypatch.setattr(arr_webhook, "receive", fake_receive)
    return TestClient(mod.app), calls


def test_webhook_accepts_basic_auth_any_username(webhook_api):
    client, calls = webhook_api
    payload = {"eventType": "Download", "movieFile": {"path": "/m/a.mkv"}}
    resp = client.post("/webhooks/radarr", json=payload, auth=("peu-importe", _WEBHOOK_SECRET))
    assert resp.status_code == 200
    assert resp.json() == {"status": "queued"}
    assert calls == [("radarr", payload)]


def test_webhook_rejects_wrong_password_without_logging_it(webhook_api, caplog):
    client, calls = webhook_api
    caplog.set_level(logging.DEBUG)
    resp = client.post("/webhooks/sonarr", json={"eventType": "Test"}, auth=("nfogen", "mauvais-mdp"))
    assert resp.status_code == 401
    assert resp.headers.get("www-authenticate", "").startswith("Basic")
    assert "mauvais-mdp" not in caplog.text
    assert _WEBHOOK_SECRET not in caplog.text
    assert calls == []


def test_webhook_rejects_missing_or_garbled_auth(webhook_api):
    client, calls = webhook_api
    assert client.post("/webhooks/radarr", json={}).status_code == 401
    garbled = {"Authorization": "Basic %%%pas-du-base64"}
    assert client.post("/webhooks/radarr", json={}, headers=garbled).status_code == 401
    assert calls == []


def test_webhook_rejects_api_token_as_bearer(webhook_api):
    client, calls = webhook_api
    bearer = {"Authorization": "Bearer tok"}
    resp = client.post("/webhooks/radarr", json={"eventType": "Test"}, headers=bearer)
    assert resp.status_code == 401
    assert calls == []


def test_webhook_secret_does_not_open_other_routes(webhook_api):
    client, _ = webhook_api
    resp = client.get("/tasks", auth=("nfogen", _WEBHOOK_SECRET))
    assert resp.status_code == 401


def test_webhook_disabled_without_secret(reload_api, monkeypatch):
    from nfogen import arr_webhook

    mod = reload_api(NFOGEN_WEBHOOK_SECRET=None, NFOGEN_API_TOKEN="tok")
    calls: list = []
    monkeypatch.setattr(arr_webhook, "receive", lambda *a, **k: calls.append(a) or "queued")
    resp = TestClient(mod.app).post("/webhooks/radarr", json={"eventType": "Test"}, auth=("nfogen", ""))
    assert resp.status_code == 503
    assert "NFOGEN_WEBHOOK_SECRET" in resp.json()["detail"]
    assert calls == []


def test_webhook_unknown_source_404(webhook_api):
    client, calls = webhook_api
    resp = client.post("/webhooks/lidarr", json={"eventType": "Test"}, auth=("nfogen", _WEBHOOK_SECRET))
    assert resp.status_code == 404
    assert calls == []


def test_webhook_non_json_body_ignored(webhook_api):
    client, calls = webhook_api
    resp = client.post("/webhooks/radarr", content=b"pas du json", auth=("nfogen", _WEBHOOK_SECRET))
    assert resp.status_code == 200
    assert resp.json() == {"status": "ignored"}
    assert calls == []


def test_webhook_body_over_1mib_rejected(webhook_api):
    client, calls = webhook_api
    big = b'{"eventType": "Test", "x": "' + b"a" * (2 * 1024 * 1024) + b'"}'
    resp = client.post("/webhooks/radarr", content=big, auth=("nfogen", _WEBHOOK_SECRET),
                       headers={"Content-Type": "application/json"})
    assert resp.status_code == 413
    assert calls == []


def test_webhook_real_receive_never_500(reload_api):
    mod = reload_api(NFOGEN_WEBHOOK_SECRET=_WEBHOOK_SECRET, NFOGEN_API_TOKEN="tok")
    client = TestClient(mod.app)
    for body in ([1, 2], {"eventType": None}, {"eventType": "Download", "movieFile": [1]}):
        resp = client.post("/webhooks/sonarr", json=body, auth=("nfogen", _WEBHOOK_SECRET))
        assert resp.status_code == 200


def _slot_case(name: str, matches: list[str], *, status=None, media_type: str = "movie",
               paths: tuple[str, ...] = (), size=None, arr_quality=None, key_suffix: str = ""):
    from dataclasses import replace

    from nfogen.gapscan import GapResult, GapStatus
    from nfogen.gapscan_library import _previous_key
    from nfogen.quality import parse_release_name
    from nfogen.torznab_client import TorznabRelease

    title = f"Film{key_suffix}"
    result = GapResult(
        media_type=media_type, title=title, year=2020, season_number=1 if media_type == "series" else None,
        imdb_id=None, tmdb_id=None, tvdb_id=None, status=status or GapStatus.COVERED,
        local_quality=parse_release_name(name), checked_at=1700000500.0,
        c411_matches=[TorznabRelease(title=m, guid=m, link="l", size=s) for m, s in matches],
        error="boom" if status == GapStatus.ERROR else None,
    )
    item = replace(
        _mi_item(_previous_key(result), list(paths), media_type),
        title=title, year=2020, local_quality=parse_release_name(name), size_bytes=size,
        arr_quality=arr_quality,
    )
    return item, result


def _slot_client(reload_api, monkeypatch, cases):
    mod, client = _mi_client(reload_api, [c[0] for c in cases])
    monkeypatch.setattr(mod.gapscan_runner, "results", lambda **k: [c[1] for c in cases])
    return mod, client


_REMUX = ("F.2020.MULTI.VF2.2160p.UHD.BluRay.Remux.DV.HDR10.TrueHD.7.1.HEVC-X", None)


def test_library_status_is_slot_verdict(reload_api, monkeypatch):
    _, client = _slot_client(reload_api, monkeypatch, [
        _slot_case("F.2020.MULTI.VF2.1080p.BluRay.AAC.2.0.x264-T", [_REMUX]),
    ])
    item = client.get("/gapscan/library").json()["items"][0]
    assert item["status"] == "slot_free" and item["slot_code"] == "COMPAT-01"
    assert item["slot_main"] is True and "COMPAT-01" in item["slot_reason"]
    assert item["slot_estimated"] is False


def test_library_status_filter_uses_slot_verdict(reload_api, monkeypatch):
    _, client = _slot_client(reload_api, monkeypatch, [
        _slot_case("F.2020.MULTI.VF2.1080p.BluRay.AAC.2.0.x264-T", [_REMUX]),
    ])
    assert client.get("/gapscan/library", params={"status": "slot_free"}).json()["total"] == 1
    assert client.get("/gapscan/library", params={"status": "covered"}).json()["total"] == 0


def test_library_slot_undetermined_without_codec(reload_api, monkeypatch):
    _, client = _slot_client(reload_api, monkeypatch, [_slot_case("WEBDL-1080p", [])])
    item = client.get("/gapscan/library").json()["items"][0]
    assert item["status"] is None and item["slot_reason"].startswith("Slot indéterminable")
    assert client.get("/gapscan/library", params={"status": "not_verified"}).json()["total"] == 1


def test_library_slot_uses_facts(reload_api, monkeypatch):
    _conf_store("/m/f.mkv", _conf_facts(7_000_000))
    _, client = _slot_client(reload_api, monkeypatch, [
        _slot_case("F.2020.MULTI.VF2.1080p.WEB.EAC3.5.1-T", [], paths=("/m/f.mkv",)),
    ])
    item = client.get("/gapscan/library").json()["items"][0]
    assert item["status"] == "slot_free" and item["slot_code"] in ("OPTI-1080-SDR-WR", "OPTI-1080-SDR-BD")


def test_library_slot_reads_the_file_name(reload_api, monkeypatch):
    path = "/m/Film (2020) [WEBDL-1080p][EAC3 5.1][x265]-T.mkv"
    _conf_store(path, _conf_facts(7_000_000))
    _, client = _slot_client(reload_api, monkeypatch, [
        _slot_case("x", [], paths=(path,), arr_quality="Bluray-1080p"),
    ])
    item = client.get("/gapscan/library").json()["items"][0]
    assert item["status"] == "slot_free" and item["slot_code"]


def test_library_slot_never_guesses_from_arr_quality(reload_api, monkeypatch):
    _conf_store("/m/g.mkv", _conf_facts(7_000_000))
    _, client = _slot_client(reload_api, monkeypatch, [
        _slot_case("x", [], paths=("/m/g.mkv",), arr_quality="WEBDL-1080p"),
    ])
    item = client.get("/gapscan/library").json()["items"][0]
    assert item["status"] is None and "source" in item["slot_reason"]


def test_library_slot_file_name_keeps_local_languages(reload_api, monkeypatch):
    from dataclasses import replace

    path = "/m/Film (2020) [Bluray-1080p][EAC3 5.1][x265].mkv"
    _conf_store(path, _conf_facts(7_000_000))
    item, result = _slot_case("x", [("F.2020.VO.1080p.BluRay.EAC3.5.1.x265-X", None)],
                              paths=(path,), arr_quality="Bluray-1080p")
    item = replace(item, local_quality=replace(item.local_quality, languages=["VFF", "VO"]))
    _, client = _slot_client(reload_api, monkeypatch, [(item, result)])
    got = client.get("/gapscan/library").json()["items"][0]
    assert got["status"] == "beats_occupant", got["slot_reason"]


def test_library_error_and_unscanned_unchanged(reload_api, monkeypatch):
    from nfogen.gapscan import GapStatus

    err_item, err_result = _slot_case("F.2020.MULTI.1080p.BluRay.AAC.2.0.x264-T", [], status=GapStatus.ERROR)
    never, _ = _slot_case("F.2020.MULTI.1080p.BluRay.AAC.2.0.x264-T", [], key_suffix="2")
    mod, client = _mi_client(reload_api, [err_item, never])
    monkeypatch.setattr(mod.gapscan_runner, "results", lambda **k: [err_result])
    items = {i["title"]: i for i in client.get("/gapscan/library").json()["items"]}
    assert items["Film"]["status"] == "error" and items["Film"]["slot_reason"] is None
    assert items["Film2"]["status"] is None and items["Film2"]["slot_reason"] is None


def test_library_without_slot_rules_keeps_scan_status(reload_api, monkeypatch):
    mod, client = _slot_client(reload_api, monkeypatch, [
        _slot_case("F.2020.MULTI.VF2.1080p.BluRay.AAC.2.0.x264-T", [_REMUX]),
    ])
    monkeypatch.setattr(mod.slots, "rules_for", lambda profile: None)
    item = client.get("/gapscan/library").json()["items"][0]
    assert item["status"] == "covered" and item["slot_code"] is None


def test_series_slot_ignores_size(reload_api, monkeypatch):
    _, client = _slot_client(reload_api, monkeypatch, [
        _slot_case("F.S01.MULTI.VF2.1080p.WEBRip.AAC.2.0.x264-T",
                   [("F.S01E01.MULTI.VF2.1080p.WEB-DL.AAC.2.0.x264-X", 1_000_000)],
                   media_type="series", size=9_000_000_000),
    ])
    assert client.get("/gapscan/library").json()["items"][0]["status"] == "beats_occupant"


def test_movie_slot_applies_webrip_size(reload_api, monkeypatch):
    _, client = _slot_client(reload_api, monkeypatch, [
        _slot_case("F.2020.MULTI.VF2.1080p.WEBRip.AAC.2.0.x264-T",
                   [("F.2020.MULTI.VF2.1080p.WEB-DL.AAC.2.0.x264-X", 1_000_000)], size=9_000_000_000),
    ])
    assert client.get("/gapscan/library").json()["items"][0]["status"] == "beaten"


def test_auth_status_accounts_exist_flag(reload_api, tmp_path):
    mod = reload_api(NFOGEN_API_TOKEN="secret123", NFOGEN_ACCOUNTS_FILE=str(tmp_path / "accounts.json"))
    client = TestClient(mod.app)
    body = client.get("/auth/status").json()
    assert body["accounts_login_enabled"] is True
    assert body["accounts_exist"] is False
    mod.accounts.create_account("admin1", "motdepasse1")
    assert client.get("/auth/status").json()["accounts_exist"] is True


def test_sweep_waits_for_challenges_lock(reload_api, tmp_path, monkeypatch):
    """Le balayage ne doit pas retirer un challenge pendant qu'une verification
    TOTP le tient (sinon le code serait consomme sans session)."""
    import threading

    mod = _accounts_api(reload_api, tmp_path)
    monkeypatch.setattr(mod, "_SWEEP_INTERVAL_SECONDS", -1.0)
    monkeypatch.setattr(mod, "_last_sweep", 0.0)
    done = threading.Event()
    with mod._CHALLENGES_LOCK:
        thread = threading.Thread(target=lambda: (mod._sweep_stale_entries(), done.set()))
        thread.start()
        assert not done.wait(0.3)
    thread.join(timeout=5)
    assert done.is_set()


def test_login_totp_survives_challenge_removed_during_verification(reload_api, tmp_path, monkeypatch):
    mod = _accounts_api(reload_api, tmp_path)
    client = TestClient(mod.app)
    secret = _login(client, "admin1", "motdepasse1")
    client.post("/logout")
    body = client.post("/login", json={"username": "admin1", "password": "motdepasse1"}).json()
    real = mod.accounts.verify_second_factor

    def vanishing(*args, **kwargs):
        mod._CHALLENGES.pop(body["challenge"], None)
        return real(*args, **kwargs)

    monkeypatch.setattr(mod.accounts, "verify_second_factor", vanishing)
    resp = client.post("/login/totp", json={"challenge": body["challenge"], "code": _fresh_code(secret)})
    assert resp.status_code == 200


def test_upload_ready_counts_by_verdict_and_conformity(reload_api, monkeypatch):
    from nfogen.gapscan import GapStatus

    name = "F.2020.MULTI.VF2.1080p.BluRay.AAC.2.0.x264-T"
    _conf_store("/m/a.mkv", _conf_facts(7_000_000))
    _conf_store("/m/b.mkv", _conf_facts(980_000))
    _conf_store("/s/c.mkv", _conf_facts(7_000_000))
    _, client = _slot_client(reload_api, monkeypatch, [
        _slot_case(name, [], paths=("/m/a.mkv",), key_suffix="A"),
        _slot_case(name, [], paths=("/m/b.mkv",), key_suffix="B"),
        _slot_case(name, [], paths=(), key_suffix="D"),
        _slot_case(name, [], paths=("/s/c.mkv",), media_type="series", key_suffix="C"),
        _slot_case(name, [], status=GapStatus.ERROR, paths=("/m/a.mkv",), key_suffix="E"),
    ])
    body = client.get("/gapscan/library/upload-ready").json()
    zero = {"conforme": 0, "non_conforme": 0, "partiel": 0, "inconnu": 0}
    assert body["movie"]["slot_free"] == {**zero, "conforme": 1, "non_conforme": 1, "inconnu": 1}
    assert body["movie"]["beats_occupant"] == zero and body["movie"]["coexist"] == zero
    assert body["series"]["slot_free"] == {**zero, "conforme": 1}


def test_upload_ready_matches_library_filters(reload_api, monkeypatch):
    name = "F.2020.MULTI.VF2.1080p.BluRay.AAC.2.0.x264-T"
    _conf_store("/m/a.mkv", _conf_facts(7_000_000))
    _, client = _slot_client(reload_api, monkeypatch, [
        _slot_case(name, [], paths=("/m/a.mkv",), key_suffix="A"),
    ])
    ready = client.get("/gapscan/library/upload-ready").json()["movie"]["slot_free"]["conforme"]
    listed = client.get(
        "/gapscan/library", params={"media_type": "movie", "status": "slot_free", "conformity": "conforme"}
    ).json()["total"]
    assert ready == listed == 1


def test_library_upload_ready_status_groups_three_verdicts(reload_api, monkeypatch):
    from nfogen.gapscan import GapStatus

    name = "F.2020.MULTI.VF2.1080p.BluRay.AAC.2.0.x264-T"
    _conf_store("/m/a.mkv", _conf_facts(7_000_000))
    _, client = _slot_client(reload_api, monkeypatch, [
        _slot_case(name, [], paths=("/m/a.mkv",), key_suffix="A"),
        _slot_case(name, [], status=GapStatus.ERROR, paths=("/m/a.mkv",), key_suffix="E"),
    ])
    items = client.get("/gapscan/library", params={"status": "upload_ready"}).json()["items"]
    assert [i["status"] for i in items] == ["slot_free"]


_NAME_1080 = "F.2020.MULTI.VF2.1080p.BluRay.AAC.2.0.x264-T"


def test_library_on_tracker_replaces_slot_verdict(reload_api, monkeypatch):
    _, client = _slot_client(reload_api, monkeypatch, [
        _slot_case(_NAME_1080, [("F.2020.MULTI.VF2.1080p.BluRay.AAC.2.0.x264-T", 4_500_000_123)],
                   size=4_500_000_123),
    ])
    item = client.get("/gapscan/library").json()["items"][0]
    assert item["status"] == "on_tracker"
    assert item["on_tracker_release"]["name"] == "F.2020.MULTI.VF2.1080p.BluRay.AAC.2.0.x264-T"
    assert item["slot_code"] is None


def test_library_on_tracker_needs_exact_size(reload_api, monkeypatch):
    _, client = _slot_client(reload_api, monkeypatch, [
        _slot_case(_NAME_1080, [("F.2020.MULTI.VF2.2160p.WEB.H265-X", 4_500_000_124)], size=4_500_000_123),
    ])
    item = client.get("/gapscan/library").json()["items"][0]
    assert item["status"] != "on_tracker" and item["on_tracker_release"] is None


def test_library_filter_on_tracker(reload_api, monkeypatch):
    _, client = _slot_client(reload_api, monkeypatch, [
        _slot_case(_NAME_1080, [("Other.2020.2160p.WEB.H265-X", 99)], size=99, key_suffix="A"),
        _slot_case(_NAME_1080, [], size=50, key_suffix="B"),
    ])
    items = client.get("/gapscan/library", params={"status": "on_tracker"}).json()["items"]
    assert [i["title"] for i in items] == ["FilmA"]


def test_upload_ready_excludes_on_tracker(reload_api, monkeypatch):
    _, client = _slot_client(reload_api, monkeypatch, [
        _slot_case(_NAME_1080, [("Other.2020.2160p.WEB.H265-X", 99)], size=99, key_suffix="A"),
        _slot_case(_NAME_1080, [], size=50, key_suffix="B"),
    ])
    body = client.get("/gapscan/library/upload-ready").json()
    assert sum(body["movie"]["slot_free"].values()) == 1


def test_gapscan_config_auto_seed_roundtrip(reload_api):
    mod = reload_api(NFOGEN_API_TOKEN=None)
    client = TestClient(mod.app)
    assert client.get("/gapscan/config").json()["auto_seed"] is False
    assert client.put("/gapscan/config", json={"auto_seed": True}).json()["auto_seed"] is True
    assert client.get("/gapscan/config").json()["auto_seed"] is True


def test_staged_routes(reload_api, monkeypatch):
    from nfogen.staged_titles import StagedTitle

    mod = reload_api(NFOGEN_API_TOKEN=None)
    client = TestClient(mod.app)
    title = StagedTitle(release_name="F.2020-T", torrent_path="/st/F.2020-T.torrent", infohash="abc",
                        staged_at=1.0, error=None)
    monkeypatch.setattr(mod.staged_seed_service, "_titles", lambda: [title])
    monkeypatch.setattr(mod.staged_seed_service, "_qbittorrent", lambda: None)
    seeded = []
    monkeypatch.setattr(mod.stage_seed_job_runner, "seed_one", lambda t, auto: seeded.append(auto) or "job-1")

    body = client.get("/gapscan/staged").json()
    assert body["items"][0]["release_name"] == "F.2020-T" and body["auto_seed"] is False
    assert client.post("/gapscan/staged/abc/seed").json() == {"job_id": "job-1"}
    assert client.post("/gapscan/staged/zzz/seed").status_code == 404
    assert client.post("/gapscan/staged/seed-all").json() == {"job_ids": ["job-1"]}
    assert seeded == [False, False]


def test_staged_seed_unavailable_is_400(reload_api, monkeypatch):
    from nfogen.staged_titles import StagedTitle

    mod = reload_api(NFOGEN_API_TOKEN=None)
    client = TestClient(mod.app)
    title = StagedTitle(
        release_name="F", torrent_path="/st/F.torrent", infohash="abc", staged_at=1.0, error=None,
    )
    monkeypatch.setattr(mod.staged_seed_service, "_titles", lambda: [title])

    def unavailable(t, auto):
        raise mod.stage_seed_job_runner.SeedUnavailable("qBittorrent non configuré.")

    monkeypatch.setattr(mod.stage_seed_job_runner, "seed_one", unavailable)
    resp = client.post("/gapscan/staged/abc/seed")
    assert resp.status_code == 400 and "qBittorrent" in resp.json()["detail"]
