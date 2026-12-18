import hashlib
import json
import os
import stat

import pytest

from nfogen import api_keys


@pytest.fixture
def keys_file(tmp_path, monkeypatch):
    path = tmp_path / "keys.json"
    monkeypatch.setenv("NFOGEN_API_KEYS_FILE", str(path))
    monkeypatch.delenv("NFOGEN_ACCOUNTS_FILE", raising=False)
    return path


def test_not_configured_without_env(monkeypatch):
    monkeypatch.delenv("NFOGEN_API_KEYS_FILE", raising=False)
    monkeypatch.delenv("NFOGEN_ACCOUNTS_FILE", raising=False)
    assert api_keys.is_configured() is False
    with pytest.raises(api_keys.ApiKeysError):
        api_keys.create_key("a", "admin")


def test_default_path_next_to_accounts_file(tmp_path, monkeypatch):
    monkeypatch.delenv("NFOGEN_API_KEYS_FILE", raising=False)
    monkeypatch.setenv("NFOGEN_ACCOUNTS_FILE", str(tmp_path / "a" / "accounts.json"))
    assert api_keys.is_configured() is True
    api_keys.create_key("a", "admin")
    assert (tmp_path / "a" / "api_keys.json").is_file()


def test_create_returns_secret_once_and_stores_hash(keys_file):
    info, secret = api_keys.create_key("backup", "admin")
    assert secret.startswith("nfogen_") and len(secret) > 40
    assert info["prefix"] == secret[:12]
    raw = keys_file.read_text(encoding="utf-8")
    assert secret not in raw
    assert hashlib.sha256(secret.encode()).hexdigest() in raw
    assert "hash" not in info


@pytest.mark.skipif(os.name == "nt", reason="modes POSIX")
def test_file_mode_0600(keys_file):
    api_keys.create_key("a", "admin")
    assert stat.S_IMODE(keys_file.stat().st_mode) == 0o600


def test_name_rules(keys_file):
    for bad in ("", "   ", "x" * 65):
        with pytest.raises(api_keys.ApiKeysError):
            api_keys.create_key(bad, "admin")
    api_keys.create_key("x" * 64, "admin")
    api_keys.create_key("Backup", "admin")
    with pytest.raises(api_keys.ApiKeysError):
        api_keys.create_key("backup", "admin")
    info, _ = api_keys.create_key("  trimmed  ", "admin")
    assert info["name"] == "trimmed"


def test_limit_50(keys_file):
    for i in range(50):
        api_keys.create_key(f"k{i}", "admin")
    with pytest.raises(api_keys.ApiKeysError):
        api_keys.create_key("k50", "admin")


def test_verify_key(keys_file):
    info, secret = api_keys.create_key("a", "admin")
    assert api_keys.verify_key(secret) == info["id"]
    assert api_keys.verify_key(secret + "x") is None
    assert api_keys.verify_key("") is None
    assert api_keys.verify_key("nfogen_x") is None


def test_revoke_and_manual_removal(keys_file):
    info, secret = api_keys.create_key("a", "admin")
    revoked = api_keys.revoke_key(info["id"])
    assert revoked["id"] == info["id"] and "hash" not in revoked
    assert api_keys.verify_key(secret) is None
    with pytest.raises(KeyError):
        api_keys.revoke_key("inconnu")

    info2, secret2 = api_keys.create_key("b", "admin")
    assert api_keys.verify_key(secret2) == info2["id"]
    keys_file.write_text("{}", encoding="utf-8")
    assert api_keys.verify_key(secret2) is None


def test_revoke_keys_created_by(keys_file):
    api_keys.create_key("a", "Admin")
    api_keys.create_key("b", "Admin")
    _, secret = api_keys.create_key("c", "bob")
    assert api_keys.revoke_keys_created_by("admin") == 0
    assert api_keys.revoke_keys_created_by("Admin") == 2
    assert api_keys.verify_key(secret) is not None
    assert [k["name"] for k in api_keys.list_keys()] == ["c"]


def _stored(path, key_id):
    return json.loads(path.read_text(encoding="utf-8"))[key_id]


def test_mark_used_throttled(keys_file, monkeypatch):
    info, _ = api_keys.create_key("a", "admin")
    monkeypatch.setattr(api_keys, "_clock", lambda: 1000.0)
    api_keys.mark_used(info["id"])
    first = _stored(keys_file, info["id"])["last_used_at"]
    assert first
    monkeypatch.setattr(api_keys, "_clock", lambda: 1300.0)
    api_keys.mark_used(info["id"])
    assert _stored(keys_file, info["id"])["last_used_at"] == first
    monkeypatch.setattr(api_keys, "_clock", lambda: 1700.0)
    api_keys.mark_used(info["id"])
    assert _stored(keys_file, info["id"])["last_used_at"] != first


def test_mark_used_never_resurrects_revoked_key(keys_file, monkeypatch):
    info, _ = api_keys.create_key("a", "admin")
    api_keys.revoke_key(info["id"])
    monkeypatch.setattr(api_keys, "_clock", lambda: 5000.0)
    api_keys.mark_used(info["id"])
    assert api_keys.list_keys() == []
    assert info["id"] not in keys_file.read_text(encoding="utf-8")


def test_missing_or_empty_file_lists_nothing(keys_file):
    assert api_keys.list_keys() == []
    keys_file.write_text("{}", encoding="utf-8")
    assert api_keys.list_keys() == []


@pytest.mark.parametrize("content", ["", "  \n\t\n"])
def test_blank_file_lists_nothing_and_accepts_create(keys_file, content):
    keys_file.write_text(content, encoding="utf-8")
    assert api_keys.list_keys() == []
    api_keys.create_key("apres-touch", "admin")
    assert [k["name"] for k in api_keys.list_keys()] == ["apres-touch"]


def test_reads_flat_file_written_by_hand(keys_file):
    secret = "nfogen_" + "a" * 43
    keys_file.write_text(json.dumps({"ab12cd34": {
        "name": "manuelle", "prefix": secret[:12],
        "hash": hashlib.sha256(secret.encode()).hexdigest(),
        "created_at": "2026-01-01T00:00:00+00:00", "created_by": "admin",
        "last_used_at": None,
    }}), encoding="utf-8")
    assert api_keys.verify_key(secret) == "ab12cd34"
    assert [k["id"] for k in api_keys.list_keys()] == ["ab12cd34"]
