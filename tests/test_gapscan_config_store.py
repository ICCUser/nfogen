"""Tests de nfogen.gapscan_config_store.

Identifiants Sonarr/Radarr GLOBAUX (une seule bibliotheque media,
independante du tracker cible) + identifiants de TRACKER namespaces par
PROFIL (chaque profil garde les siens -- voir AUTOMATION.md, sous-projet
4b), le tout en JSON dans la base SQLite (app_config["gapscan"]),
modifiable a chaud via PUT /gapscan/config. Repli sur les variables
d'environnement historiques si rien n'est enregistre.
"""
from __future__ import annotations

import json
import threading

import pytest

from nfogen import db
from nfogen import gapscan_config_store as store


@pytest.fixture(autouse=True)
def _config_file(monkeypatch):
    for key in (
        "NFOGEN_C411_API_KEY", "NFOGEN_C411_BASE_URL",
        "NFOGEN_SONARR_URL", "NFOGEN_SONARR_API_KEY",
        "NFOGEN_RADARR_URL", "NFOGEN_RADARR_API_KEY",
        "NFOGEN_QBITTORRENT_URL", "NFOGEN_QBITTORRENT_USERNAME", "NFOGEN_QBITTORRENT_PASSWORD",
    ):
        monkeypatch.delenv(key, raising=False)


def test_effective_tracker_none_when_nothing_configured():
    assert store.effective_tracker("c411") is None


def test_write_then_read_tracker():
    store.write(profile="c411", tracker_api_key="secret", tracker_base_url="https://c411.org")
    assert store.effective_tracker("c411") == ("secret", "https://c411.org")


def test_write_defaults_base_url_when_absent_for_c411():
    store.write(profile="c411", tracker_api_key="secret")
    assert store.effective_tracker("c411") == ("secret", "https://c411.org")


def test_no_default_base_url_for_a_non_c411_profile():
    # Aucune URL par defaut connue pour un tracker qu'on ne connait pas.
    store.write(profile="ygg", tracker_api_key="secret")
    assert store.effective_tracker("ygg") is None


def test_two_profiles_keep_separate_credentials():
    store.write(profile="c411", tracker_api_key="c411-key", tracker_base_url="https://c411.org")
    store.write(profile="ygg", tracker_api_key="ygg-key", tracker_base_url="https://ygg.example")
    assert store.effective_tracker("c411") == ("c411-key", "https://c411.org")
    assert store.effective_tracker("ygg") == ("ygg-key", "https://ygg.example")


def test_partial_write_does_not_erase_other_fields():
    store.write(
        profile="c411", tracker_api_key="secret", sonarr_url="http://sonarr.local", sonarr_api_key="sk"
    )
    store.write(radarr_url="http://radarr.local", radarr_api_key="rk")

    assert store.effective_tracker("c411") == ("secret", "https://c411.org")
    assert store.effective_sonarr() == ("http://sonarr.local", "sk")
    assert store.effective_radarr() == ("http://radarr.local", "rk")


def test_write_overwrites_existing_field():
    store.write(profile="c411", tracker_api_key="old")
    store.write(profile="c411", tracker_api_key="new")
    assert store.effective_tracker("c411") == ("new", "https://c411.org")


def test_never_exposes_secrets_in_status():
    store.write(
        profile="c411",
        tracker_api_key="TRK-KEY-9",
        sonarr_url="http://sonarr.local",
        sonarr_api_key="SNR-KEY-9",
    )
    status = store.status("c411")
    assert "TRK-KEY-9" not in str(status)
    assert "SNR-KEY-9" not in str(status)
    assert status["tracker_configured"] is True
    assert status["sonarr_configured"] is True
    assert status["sonarr_url"] == "http://sonarr.local"


def test_status_includes_the_requested_profile():
    assert store.status("c411")["profile"] == "c411"
    assert store.status("ygg")["profile"] == "ygg"


def test_falls_back_to_env_vars_when_file_not_configured_for_c411(monkeypatch):
    monkeypatch.setenv("NFOGEN_C411_API_KEY", "from-env")
    assert store.effective_tracker("c411") == ("from-env", "https://c411.org")


def test_env_var_fallback_never_applies_to_a_non_c411_profile(monkeypatch):
    monkeypatch.setenv("NFOGEN_C411_API_KEY", "from-env")
    assert store.effective_tracker("ygg") is None


def test_env_fallback_still_works(monkeypatch):
    monkeypatch.setenv("NFOGEN_C411_API_KEY", "from-env")
    monkeypatch.setenv("NFOGEN_QBITTORRENT_URL", "http://from-env:8080")
    monkeypatch.setenv("NFOGEN_QBITTORRENT_USERNAME", "admin")
    monkeypatch.setenv("NFOGEN_QBITTORRENT_PASSWORD", "pw")
    assert store.effective_tracker("c411") == ("from-env", "https://c411.org")
    assert store.effective_qbittorrent() == ("http://from-env:8080", "admin", "pw", True)


def test_falls_back_to_env_vars_when_stored_document_empty(monkeypatch):
    _insert_document({})
    monkeypatch.setenv("NFOGEN_SONARR_URL", "http://from-env.local")
    monkeypatch.setenv("NFOGEN_SONARR_API_KEY", "from-env-key")
    assert store.effective_sonarr() == ("http://from-env.local", "from-env-key")


def test_stored_value_takes_precedence_over_env_var(monkeypatch):
    monkeypatch.setenv("NFOGEN_C411_API_KEY", "from-env")
    store.write(profile="c411", tracker_api_key="from-file")
    assert store.effective_tracker("c411") == ("from-file", "https://c411.org")


def _insert_document(doc):
    """Insere directement le document (comme l'ancien fichier JSON) dans la base."""
    conn = db.connect()
    with conn:
        store._put_document(conn, doc)


def test_legacy_flat_c411_fields_still_read_when_no_namespaced_entry_exists():
    # Retrocompat sans script de migration (AUTOMATION.md, sous-projet 4b) :
    # un fichier ecrit par l'ANCIEN code (avant le namespacage par profil)
    # doit continuer a fonctionner tel quel.
    _insert_document({
        "c411_api_key": "legacy-key", "c411_base_url": "https://c411.org",
        "c411_announce_url": "https://c411.org/announce/LEGACY",
    })
    assert store.effective_tracker("c411") == ("legacy-key", "https://c411.org")
    assert store.effective_tracker_announce_url("c411") == "https://c411.org/announce/LEGACY"


def test_namespaced_entry_takes_precedence_over_legacy_flat_fields():
    _insert_document({
        "c411_api_key": "legacy-key",
        "trackers": {"c411": {"api_key": "new-key", "base_url": "https://c411.org"}},
    })
    assert store.effective_tracker("c411") == ("new-key", "https://c411.org")


def _break_db(monkeypatch, tmp_path):
    bogus = tmp_path / "not_a_dir"
    bogus.write_text("x", encoding="utf-8")
    monkeypatch.setenv("NFOGEN_DATA_DIR", str(bogus))
    db.reset_for_tests()


def test_write_raises_when_db_unusable(monkeypatch, tmp_path):
    _break_db(monkeypatch, tmp_path)
    with pytest.raises(store.GapscanConfigStoreError) as excinfo:
        store.write(sonarr_url="http://sonarr.local", sonarr_api_key="very-secret")
    message = str(excinfo.value)
    assert "very-secret" not in message
    assert "NFOGEN_GAPSCAN_CONFIG_FILE" not in message


def test_reads_never_raise_when_db_unusable(monkeypatch, tmp_path):
    _break_db(monkeypatch, tmp_path)
    assert store.is_configured() is False
    assert store.effective_sonarr() is None
    assert store.effective_staging_dir() is None
    assert store.status("c411")["tracker_configured"] is False


def test_unparsable_stored_document_reads_as_empty():
    conn = db.connect()
    with conn:
        conn.execute("INSERT INTO app_config(key, value) VALUES('gapscan', '{pas du json')")
    assert store.effective_sonarr() is None
    store.write(sonarr_url="http://sonarr.local", sonarr_api_key="sk")
    assert store.effective_sonarr() == ("http://sonarr.local", "sk")


def test_write_rolls_back_stray_open_transaction():
    conn = db.connect()
    conn.execute("BEGIN")
    conn.execute("INSERT INTO meta(key, value) VALUES('stray', '1')")
    store.write(sonarr_url="http://sonarr.local")
    assert store.effective_sonarr_path_mappings() == {}
    assert not conn.in_transaction


def test_document_stored_as_json_under_gapscan_key():
    store.write(profile="c411", tracker_api_key="secret", sonarr_url="http://sonarr.local")
    row = db.connect().execute("SELECT value FROM app_config WHERE key = 'gapscan'").fetchone()
    doc = json.loads(row[0])
    assert doc["sonarr_url"] == "http://sonarr.local"
    assert doc["trackers"]["c411"]["api_key"] == "secret"


def test_write_is_atomic_under_concurrency():
    errors = []

    def worker(prefix):
        try:
            for i in range(50):
                store.write(**{
                    "sonarr_url": f"http://sonarr/{i}" if prefix == "a" else None,
                    "radarr_url": f"http://radarr/{i}" if prefix == "b" else None,
                    "tmdb_api_key": "tmdb" if prefix == "a" else None,
                    "qbittorrent_username": "user" if prefix == "b" else None,
                })
        except Exception as exc:  # pragma: no cover
            errors.append(exc)

    threads = [threading.Thread(target=worker, args=(p,)) for p in ("a", "b")]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert not errors
    doc = json.loads(
        db.connect().execute("SELECT value FROM app_config WHERE key = 'gapscan'").fetchone()[0]
    )
    assert doc["sonarr_url"] == "http://sonarr/49"
    assert doc["radarr_url"] == "http://radarr/49"
    assert doc["tmdb_api_key"] == "tmdb"
    assert doc["qbittorrent_username"] == "user"


def test_path_mappings_default_to_empty_dict():
    assert store.effective_sonarr_path_mappings() == {}
    assert store.effective_radarr_path_mappings() == {}


def test_write_then_read_sonarr_path_mappings():
    store.write(sonarr_path_mappings={"/data/tv": "/mnt/nas/tv"})
    assert store.effective_sonarr_path_mappings() == {"/data/tv": "/mnt/nas/tv"}


def test_write_then_read_radarr_path_mappings():
    store.write(radarr_path_mappings={"/data/movies": "/mnt/nas/movies"})
    assert store.effective_radarr_path_mappings() == {"/data/movies": "/mnt/nas/movies"}


def test_write_path_mappings_does_not_erase_other_fields():
    store.write(profile="c411", tracker_api_key="secret")
    store.write(radarr_path_mappings={"/data/movies": "/mnt/nas/movies"})
    assert store.effective_tracker("c411") == ("secret", "https://c411.org")
    assert store.effective_radarr_path_mappings() == {"/data/movies": "/mnt/nas/movies"}


def test_status_includes_path_mappings():
    store.write(
        sonarr_path_mappings={"/data/tv": "/mnt/nas/tv"},
        radarr_path_mappings={"/data/movies": "/mnt/nas/movies"},
    )
    status = store.status("c411")
    assert status["sonarr_path_mappings"] == {"/data/tv": "/mnt/nas/tv"}
    assert status["radarr_path_mappings"] == {"/data/movies": "/mnt/nas/movies"}


def test_status_path_mappings_empty_by_default():
    status = store.status("c411")
    assert status["sonarr_path_mappings"] == {}
    assert status["radarr_path_mappings"] == {}


def test_tracker_announce_url_defaults_to_none():
    assert store.effective_tracker_announce_url("c411") is None


def test_write_then_read_tracker_announce_url():
    store.write(profile="c411", tracker_announce_url="https://c411.org/announce/SECRET")
    assert store.effective_tracker_announce_url("c411") == "https://c411.org/announce/SECRET"


def test_staging_dir_defaults_to_data_dir():
    expected = db.data_dir() / "staging"
    assert store.effective_staging_dir() == str(expected)
    assert expected.is_dir()


def test_stored_staging_dir_wins():
    store.write(staging_dir="/x")
    assert store.effective_staging_dir() == "/x"


def test_write_then_read_staging_dir():
    store.write(staging_dir="/data/staging")
    assert store.effective_staging_dir() == "/data/staging"


def test_status_exposes_announce_url_as_a_flag_not_the_secret_itself():
    store.write(profile="c411", tracker_announce_url="https://c411.org/announce/SECRET")
    status = store.status("c411")
    assert status["tracker_announce_url_configured"] is True
    assert "SECRET" not in str(status)


def test_status_announce_url_flag_false_by_default():
    assert store.status("c411")["tracker_announce_url_configured"] is False


def test_tracker_backup_announce_url_defaults_to_none():
    assert store.effective_tracker_backup_announce_url("c411") is None


def test_write_then_read_tracker_backup_announce_url():
    store.write(profile="c411", tracker_backup_announce_url="https://tk.c411.tw/announce/SECRET")
    assert store.effective_tracker_backup_announce_url("c411") == "https://tk.c411.tw/announce/SECRET"


def test_tracker_backup_announce_url_namespaced_by_profile():
    # Meme namespacage que tracker_announce_url : un profil ne voit jamais
    # l'adresse de secours d'un autre.
    store.write(profile="c411", tracker_backup_announce_url="https://tk.c411.tw/announce/SECRET")
    assert store.effective_tracker_backup_announce_url("ygg") is None


def test_status_exposes_backup_announce_url_as_a_flag_not_the_secret_itself():
    store.write(profile="c411", tracker_backup_announce_url="https://tk.c411.tw/announce/SECRET")
    status = store.status("c411")
    assert status["tracker_backup_announce_url_configured"] is True
    assert "SECRET" not in str(status)


def test_status_backup_announce_url_flag_false_by_default():
    assert store.status("c411")["tracker_backup_announce_url_configured"] is False


def test_status_includes_staging_dir():
    store.write(staging_dir="/data/staging")
    assert store.status("c411")["staging_dir"] == "/data/staging"


def test_status_staging_dir_defaults_to_data_dir():
    assert store.status("c411")["staging_dir"] == str(db.data_dir() / "staging")


# --------------------------------------------------------------------------- #
# qBittorrent (AUTOMATION.md, sous-projet 6) : configuration globale, comme
# Sonarr/Radarr -- un seul client de seed, independant du tracker cible.
# --------------------------------------------------------------------------- #
def test_effective_qbittorrent_none_when_nothing_configured():
    assert store.effective_qbittorrent() is None


def test_write_then_read_qbittorrent():
    store.write(
        qbittorrent_url="http://qbittorrent.local:8080",
        qbittorrent_username="admin", qbittorrent_password="secret",
    )
    assert store.effective_qbittorrent() == ("http://qbittorrent.local:8080", "admin", "secret", True)


def test_effective_qbittorrent_none_if_any_field_missing():
    store.write(qbittorrent_url="http://qbittorrent.local:8080", qbittorrent_username="admin")
    assert store.effective_qbittorrent() is None


def test_qbittorrent_falls_back_to_env_vars(monkeypatch):
    monkeypatch.setenv("NFOGEN_QBITTORRENT_URL", "http://from-env:8080")
    monkeypatch.setenv("NFOGEN_QBITTORRENT_USERNAME", "admin")
    monkeypatch.setenv("NFOGEN_QBITTORRENT_PASSWORD", "secret")
    assert store.effective_qbittorrent() == ("http://from-env:8080", "admin", "secret", True)


def test_status_includes_qbittorrent_configured_and_url():
    assert store.status()["qbittorrent_configured"] is False
    assert store.status()["qbittorrent_url"] is None
    store.write(
        qbittorrent_url="http://qbittorrent.local:8080",
        qbittorrent_username="admin", qbittorrent_password="secret",
    )
    status = store.status()
    assert status["qbittorrent_configured"] is True
    assert status["qbittorrent_url"] == "http://qbittorrent.local:8080"


def test_qbittorrent_verify_ssl_defaults_to_true():
    """certificat auto-signe frequent sur
    un WebUI qBittorrent en HTTPS local -- la verification TLS reste
    active par defaut, l'utilisateur doit explicitement l'assouplir."""
    store.write(
        qbittorrent_url="http://qbittorrent.local:8080",
        qbittorrent_username="admin", qbittorrent_password="secret",
    )
    assert store.effective_qbittorrent()[3] is True
    assert store.status()["qbittorrent_verify_ssl"] is True


def test_qbittorrent_verify_ssl_can_be_disabled():
    store.write(
        qbittorrent_url="http://qbittorrent.local:8080",
        qbittorrent_username="admin", qbittorrent_password="secret",
        qbittorrent_verify_ssl=False,
    )
    assert store.effective_qbittorrent()[3] is False
    assert store.status()["qbittorrent_verify_ssl"] is False


def test_qbittorrent_verify_ssl_falls_back_to_env_var(monkeypatch):
    monkeypatch.setenv("NFOGEN_QBITTORRENT_URL", "http://from-env:8080")
    monkeypatch.setenv("NFOGEN_QBITTORRENT_USERNAME", "admin")
    monkeypatch.setenv("NFOGEN_QBITTORRENT_PASSWORD", "secret")
    monkeypatch.setenv("NFOGEN_QBITTORRENT_VERIFY_SSL", "false")
    assert store.effective_qbittorrent()[3] is False


def test_write_and_read_tmdb_api_key():
    store.write(tmdb_api_key="tmdb-secret-key")
    assert store.effective_tmdb_api_key() == "tmdb-secret-key"


def test_effective_tmdb_api_key_none_by_default():
    assert store.effective_tmdb_api_key() is None


def test_effective_tmdb_api_key_falls_back_to_env_var(monkeypatch):
    monkeypatch.setenv("NFOGEN_TMDB_API_KEY", "env-tmdb-key")
    assert store.effective_tmdb_api_key() == "env-tmdb-key"


def test_status_reports_tmdb_configured_without_leaking_key():
    assert store.status()["tmdb_configured"] is False
    store.write(tmdb_api_key="tmdb-secret-key")
    status = store.status()
    assert status["tmdb_configured"] is True
    assert "tmdb-secret-key" not in str(status)
