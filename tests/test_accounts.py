"""Tests de la persistance des comptes administrateurs (`nfogen/accounts.py`)."""
from __future__ import annotations

import os
import stat

import pytest

from nfogen import accounts


@pytest.fixture(autouse=True)
def _accounts_file(tmp_path, monkeypatch):
    monkeypatch.setenv("NFOGEN_ACCOUNTS_FILE", str(tmp_path / "accounts.json"))


def test_not_configured_without_env_var(monkeypatch):
    monkeypatch.delenv("NFOGEN_ACCOUNTS_FILE", raising=False)
    assert accounts.is_configured() is False
    assert accounts.authenticate("admin", "x") is False
    with pytest.raises(accounts.AccountsError):
        accounts.list_accounts()


@pytest.mark.skipif(os.name != "posix", reason="permissions POSIX")
def test_accounts_file_readable_by_owner_only(tmp_path):
    target = tmp_path / "accounts.json"
    target.write_text("{}", encoding="utf-8")
    target.chmod(0o644)
    accounts.create_account("admin1", "secret123")
    assert stat.S_IMODE(target.stat().st_mode) == 0o600
    assert not (tmp_path / "accounts.json.tmp").exists()


def test_create_then_authenticate():
    accounts.create_account("admin1", "secret123")
    assert accounts.authenticate("admin1", "secret123") is True
    assert accounts.authenticate("admin1", "mauvais") is False
    assert accounts.authenticate("inconnu", "secret123") is False


def test_password_never_stored_in_clear(tmp_path):
    accounts.create_account("admin1", "secret123")
    raw = (tmp_path / "accounts.json").read_text(encoding="utf-8")
    assert "secret123" not in raw
    assert "pbkdf2_sha256$" in raw


def test_list_accounts_never_exposes_hash():
    accounts.create_account("admin1", "secret123")
    accounts.create_account("admin2", "autresecret")
    assert accounts.list_accounts() == ["admin1", "admin2"]


def test_create_rejects_duplicate_username():
    accounts.create_account("admin1", "secret123")
    with pytest.raises(accounts.AccountsError):
        accounts.create_account("admin1", "autre")


def test_create_rejects_invalid_username():
    with pytest.raises(accounts.AccountsError):
        accounts.create_account("../escape", "secret123")


def test_create_rejects_empty_password():
    with pytest.raises(accounts.AccountsError):
        accounts.create_account("admin1", "")


def test_create_rejects_short_password():
    with pytest.raises(accounts.AccountsError):
        accounts.create_account("admin1", "short1")


def test_create_accepts_password_at_minimum_length():
    accounts.create_account("admin1", "secret12")  # 8 caracteres : minimum accepte
    assert accounts.authenticate("admin1", "secret12") is True


def test_delete_removes_account():
    accounts.create_account("admin1", "secret123")
    accounts.create_account("admin2", "autresecret")
    accounts.delete_account("admin1")
    assert accounts.list_accounts() == ["admin2"]
    assert accounts.authenticate("admin1", "secret123") is False


def test_delete_unknown_account_raises():
    accounts.create_account("admin1", "secret123")
    with pytest.raises(accounts.AccountsError):
        accounts.delete_account("inconnu")


def test_delete_last_account_refused():
    accounts.create_account("admin1", "secret123")
    with pytest.raises(accounts.AccountsError):
        accounts.delete_account("admin1")
    assert accounts.list_accounts() == ["admin1"]  # toujours present


def test_verify_password_rejects_malformed_hash():
    assert accounts.verify_password("x", "pas-un-hash-valide") is False
    assert accounts.verify_password("x", "") is False


def test_authenticate_runs_pbkdf2_even_for_unknown_username(monkeypatch):
    """Un identifiant inconnu doit quand meme declencher un calcul PBKDF2
    complet (cout constant), pour ne pas laisser un ecart de temps de reponse
    reveler quels comptes existent (cf. audit -- authenticate() court-circuitait
    avant sur `hashed is None`)."""
    accounts.create_account("admin1", "secret123")
    calls: list[object] = []
    real_pbkdf2 = accounts.hashlib.pbkdf2_hmac

    def _counting_pbkdf2(*args, **kwargs):
        calls.append(None)
        return real_pbkdf2(*args, **kwargs)

    monkeypatch.setattr(accounts.hashlib, "pbkdf2_hmac", _counting_pbkdf2)
    assert accounts.authenticate("inconnu", "peu-importe") is False
    assert len(calls) == 1


# --- second facteur (TOTP + codes de secours) ---------------------------------

import json  # noqa: E402
import re  # noqa: E402

import pyotp  # noqa: E402

_NOW = 1_800_000_000.0


@pytest.fixture
def clock(monkeypatch):
    state = {"now": _NOW}
    monkeypatch.setattr(accounts.time, "time", lambda: state["now"])
    return state


def _code(secret: str, at: float) -> str:
    return pyotp.TOTP(secret).at(at)


def _enrolled(clock, username="alice"):
    accounts.create_account(username, "motdepasse1")
    secret = accounts.new_totp_secret()
    codes = accounts.enroll_totp(username, secret, _code(secret, clock["now"]))
    assert codes is not None
    return secret, codes


def test_legacy_format_still_authenticates(tmp_path):
    target = tmp_path / "accounts.json"
    target.write_text(json.dumps({"a": accounts.hash_password("motdepasse1")}), encoding="utf-8")
    assert accounts.authenticate("a", "motdepasse1") is True
    assert accounts.has_totp("a") is False
    accounts.reset_totp("a")
    assert isinstance(json.loads(target.read_text(encoding="utf-8"))["a"], dict)
    assert accounts.authenticate("a", "motdepasse1") is True


def test_new_account_has_no_totp():
    accounts.create_account("alice", "motdepasse1")
    assert accounts.has_totp("alice") is False
    with pytest.raises(accounts.AccountsError):
        accounts.has_totp("inconnu")


def test_list_accounts_info_reports_totp(clock):
    accounts.create_account("bob", "motdepasse1")
    _enrolled(clock, "alice")
    assert accounts.list_accounts_info() == [
        {"username": "alice", "totp_enabled": True},
        {"username": "bob", "totp_enabled": False},
    ]
    assert accounts.list_accounts() == ["alice", "bob"]


def test_enroll_requires_valid_code(clock, tmp_path):
    accounts.create_account("alice", "motdepasse1")
    secret = accounts.new_totp_secret()
    assert accounts.enroll_totp("alice", secret, "000000") is None
    assert accounts.has_totp("alice") is False
    codes = accounts.enroll_totp("alice", secret, _code(secret, clock["now"]))
    assert len(codes) == 8
    assert all(re.match(r"^[A-Z2-9]{5}-[A-Z2-9]{5}$", c) for c in codes)
    assert accounts.has_totp("alice") is True
    raw = (tmp_path / "accounts.json").read_text(encoding="utf-8")
    assert not any(c in raw for c in codes)


def test_totp_accepts_previous_window(clock):
    secret, _ = _enrolled(clock)
    clock["now"] += 30
    # code du pas precedent : l'enrolement a consomme le pas courant, on avance
    # donc de 2 pas avant de presenter le code du pas -1
    clock["now"] += 30
    assert accounts.verify_second_factor("alice", _code(secret, clock["now"] - 30)) is True


def test_totp_rejects_two_windows_old(clock):
    secret, _ = _enrolled(clock)
    clock["now"] += 120
    # pas base-2, jamais consomme : seul le rejet de fenetre doit le refuser
    stale = _code(secret, clock["now"] - 60)
    assert accounts.verify_second_factor("alice", stale, allow_recovery=False) is False


def test_totp_accepts_next_window(clock):
    secret, _ = _enrolled(clock)
    clock["now"] += 30
    assert accounts.verify_second_factor("alice", _code(secret, clock["now"] + 30)) is True


def test_non_ascii_codes_are_refused_without_raising(clock):
    _enrolled(clock)
    assert accounts.verify_second_factor("alice", "\u00e923456") is False
    assert accounts.verify_second_factor("alice", "\u00c9BCDE-FGHJK") is False
    assert accounts.verify_second_factor("alice", "\u0663\u0663\u0663\u0663\u0663\u0663") is False


def test_totp_code_cannot_be_replayed(clock):
    secret, _ = _enrolled(clock)
    clock["now"] += 30
    code = _code(secret, clock["now"])
    assert accounts.verify_second_factor("alice", code) is True
    assert accounts.verify_second_factor("alice", code) is False


def test_empty_code_never_verifies(clock):
    _enrolled(clock)
    assert accounts.verify_second_factor("alice", "") is False
    assert accounts.verify_second_factor("alice", "   ") is False


def test_recovery_code_normalized_and_single_use(clock):
    _, codes = _enrolled(clock)
    typed = codes[0].lower().replace("-", " ")
    assert accounts.verify_second_factor("alice", typed, allow_recovery=False) is False
    assert accounts.verify_second_factor("alice", typed) is True
    assert accounts.verify_second_factor("alice", typed) is False
    assert accounts.verify_second_factor("alice", codes[1]) is True


def test_reset_totp_clears_secret_and_codes(clock):
    secret, codes = _enrolled(clock)
    accounts.reset_totp("alice")
    assert accounts.has_totp("alice") is False
    clock["now"] += 30
    assert accounts.verify_second_factor("alice", _code(secret, clock["now"])) is False
    assert accounts.verify_second_factor("alice", codes[0]) is False


def test_regenerate_recovery_codes_invalidates_old(clock):
    _, old = _enrolled(clock)
    new = accounts.regenerate_recovery_codes("alice")
    assert len(new) == 8 and not set(new) & set(old)
    assert accounts.verify_second_factor("alice", old[0]) is False
    assert accounts.verify_second_factor("alice", new[0]) is True


def test_provisioning_uri_and_qr():
    accounts.create_account("alice", "motdepasse1")
    uri, qr = accounts.totp_provisioning("alice", accounts.new_totp_secret())
    assert uri.startswith("otpauth://totp/NFOGen.nfo:alice?")
    assert "issuer=NFOGen.nfo" in uri
    assert qr.startswith("data:image/svg+xml")


def test_totp_code_with_spaces_is_accepted(clock):
    secret, _ = _enrolled(clock)
    clock["now"] += 30
    code = _code(secret, clock["now"])
    assert accounts.verify_second_factor("alice", f" {code[:3]} {code[3:]} ") is True

