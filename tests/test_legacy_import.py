"""Tests de nfogen.legacy_import : import unique des anciens fichiers JSON
(configuration GapScan, resultats GapScan, inventaire Bibliotheque,
historique d'upload) vers la base SQLite, a l'initialisation de la base."""
from __future__ import annotations

import json
import logging
import os
from dataclasses import asdict
from pathlib import Path

from nfogen import (
    db,
    gapscan_config_store,
    gapscan_results_store,
    library_inventory_store,
    upload_history_store,
)
from nfogen.gapscan import GapResult, GapStatus
from nfogen.gapscan_library import LibraryItem
from nfogen.quality import ReleaseQuality, build_quality
from nfogen.torznab_client import TorznabRelease

_ENV = {
    "config": "NFOGEN_GAPSCAN_CONFIG_FILE",
    "results": "NFOGEN_GAPSCAN_RESULTS_FILE",
    "inventory": "NFOGEN_LIBRARY_INVENTORY_FILE",
    "history": "NFOGEN_UPLOAD_HISTORY_FILE",
}


def _result() -> GapResult:
    return GapResult(
        media_type="movie", title="Matrix", year=1999, season_number=None,
        imdb_id="tt0133093", tmdb_id="603", tvdb_id=None,
        status=GapStatus.COVERED,
        local_quality=build_quality("Matrix.1999.MULTI.VFF.2160p.BluRay.x265-QTZ"),
        c411_matches=[
            TorznabRelease(
                title="Matrix.1999.MULTI.VFF.2160p.BluRay.x265-QTZ",
                guid="g1", link="https://c411.org/x", imdb_id="tt0133093",
                download_volume_factor=0.0,
            )
        ],
        has_freeleech_alternative=True,
    )


def _item() -> LibraryItem:
    return LibraryItem(
        media_type="movie", title="Inception", year=2010, season_number=None,
        imdb_id="tt1375666", tvdb_id=None, tmdb_id="27205",
        genres=["Science-Fiction"], added_at=1700000000.0,
        local_quality=ReleaseQuality(raw="x", resolution=1080, source="BluRay", codec="x264",
                                      languages=["fr"], multi=False, pure=False),
        radarr_movie_id=42, sonarr_series_id=None,
        already_processed=False, last_processed_at=None,
        key="[\"movie\", \"tt1375666\", \"27205\", \"Inception\", 2010]",
        status="covered", checked_at=1700000001.0,
        has_freeleech_alternative=False, has_double_upload_window=False, error=None,
        local_paths=["/media/Inception.mkv"], path_resolved=True, path_error=None,
        tracker_genre=None, team="TEAM", seed_match={"guid": "g1", "release_name": "Inception.2010.TEAM"},
        size_bytes=21474836480,
    )


_CONFIG_DOC = {
    "trackers": {"c411": {"api_key": "SECRET", "base_url": "https://c411.example"}},
    "sonarr_url": "http://sonarr.local", "sonarr_api_key": "SONARRKEY",
}
_HISTORY = {
    upload_history_store.key_str(("movie", 42)): {
        "committed": {"release_name": "Inception.2010.TEAM", "at": 1700000100.0,
                      "staged_path": "/staging/Inception"},
        "sent": {"release_name": "Inception.2010.TEAM", "at": 1700000200.0},
    }
}


def _write(path: Path, payload) -> Path:
    path.write_text(
        payload if isinstance(payload, str) else json.dumps(payload), encoding="utf-8"
    )
    return path


def _legacy_files(tmp_path: Path) -> dict[str, Path]:
    return {
        "config": _write(tmp_path / "gapscan_config.json", _CONFIG_DOC),
        "results": _write(
            tmp_path / "gapscan_results.json",
            {"saved_at": 1700000500.0, "results": [asdict(_result())]},
        ),
        "inventory": _write(
            tmp_path / "library_inventory.json",
            {"synced_at": 1700000123.0, "items": [asdict(_item())]},
        ),
        "history": _write(tmp_path / "upload_history.json", _HISTORY),
    }


def _set_env(monkeypatch, files: dict[str, Path]) -> None:
    for name, path in files.items():
        monkeypatch.setenv(_ENV[name], str(path))


def _restart() -> None:
    db.reset_for_tests()
    db.connect()


def _imported(path: Path) -> Path:
    return path.with_name(path.name + ".imported")


def test_imports_each_legacy_file(tmp_path, monkeypatch):
    files = _legacy_files(tmp_path)
    _set_env(monkeypatch, files)
    _restart()

    assert gapscan_config_store.effective_tracker() == ("SECRET", "https://c411.example")
    assert gapscan_config_store.effective_sonarr() == ("http://sonarr.local", "SONARRKEY")

    loaded = gapscan_results_store.load()
    assert loaded is not None
    results, saved_at = loaded
    assert saved_at == 1700000500.0
    assert results == [_result()]

    inv = library_inventory_store.load()
    assert inv == ([_item()], 1700000123.0)

    assert upload_history_store.is_processed(("movie", 42))
    assert upload_history_store.last_processed_at(("movie", 42)) == 1700000200.0
    rows = upload_history_store._rows()
    assert [e["committed"]["staged_path"] for _k, e in rows if "committed" in e] == ["/staging/Inception"]

    for path in files.values():
        assert not path.exists()
        assert _imported(path).is_file()
    for name in ("gapscan_config", "gapscan_results", "library_inventory", "upload_history"):
        assert db.get_meta(f"import.{name}") is not None


def test_corrupt_file_is_skipped_and_kept(tmp_path, monkeypatch, caplog):
    bad_results = _write(tmp_path / "gapscan_results.json", "{not json")
    bad_shape = _write(tmp_path / "library_inventory.json", {"synced_at": 1.0, "items": [{"x": 1}]})
    monkeypatch.setenv(_ENV["results"], str(bad_results))
    monkeypatch.setenv(_ENV["inventory"], str(bad_shape))
    caplog.set_level(logging.WARNING, logger="nfogen.legacy_import")

    _restart()  # demarrage OK malgre les fichiers corrompus

    assert bad_results.is_file() and not _imported(bad_results).exists()
    assert bad_shape.is_file() and not _imported(bad_shape).exists()
    assert gapscan_results_store.load() is None
    assert library_inventory_store.load() is None
    assert db.get_meta("import.gapscan_results") is None
    assert db.get_meta("import.library_inventory") is None
    assert "gapscan_results" in caplog.text
    assert "library_inventory" in caplog.text


def test_fixed_file_is_imported_on_next_start(tmp_path, monkeypatch):
    path = _write(tmp_path / "gapscan_results.json", "{not json")
    monkeypatch.setenv(_ENV["results"], str(path))
    _restart()
    assert gapscan_results_store.load() is None

    _write(path, {"saved_at": 1700000500.0, "results": [asdict(_result())]})
    _restart()
    loaded = gapscan_results_store.load()
    assert loaded is not None and loaded[0] == [_result()]
    assert _imported(path).is_file()


def test_missing_file_is_ignored(tmp_path, monkeypatch, caplog):
    for name in _ENV:
        monkeypatch.setenv(_ENV[name], str(tmp_path / f"absent-{name}.json"))
    caplog.set_level(logging.WARNING)

    _restart()

    assert gapscan_results_store.load() is None
    assert library_inventory_store.load() is None
    assert gapscan_config_store.effective_tracker_announce_url() is None
    assert "nfogen.legacy_import" not in [r.name for r in caplog.records]
    assert "Import legacy en echec" not in caplog.text
    assert not list(tmp_path.glob("*.imported"))


def test_no_import_when_table_not_empty(tmp_path, monkeypatch):
    # Donnees deja en base avant que les variables historiques soient posees.
    gapscan_config_store.write(sonarr_url="http://current", sonarr_api_key="CURRENT")
    gapscan_results_store.save([])
    library_inventory_store.save([_item()], synced_at=42.0)
    upload_history_store.record(("series", 7, 1), kind="sent", release_name="Show.S01", at=5.0)

    files = _legacy_files(tmp_path)
    _set_env(monkeypatch, files)
    _restart()

    assert gapscan_config_store.effective_sonarr() == ("http://current", "CURRENT")
    assert gapscan_results_store.load()[0] == []
    assert library_inventory_store.load() == ([_item()], 42.0)
    assert not upload_history_store.is_processed(("movie", 42))
    for path in files.values():
        assert path.is_file()
        assert not _imported(path).exists()


def test_import_runs_once_even_if_rename_failed(tmp_path, monkeypatch, caplog):
    files = _legacy_files(tmp_path)
    _set_env(monkeypatch, files)

    def _fail_rename(self, target):
        raise OSError("rename refuse")

    def _fail_link(src, dst):
        raise OSError("link refuse")

    monkeypatch.setattr(Path, "rename", _fail_rename)
    monkeypatch.setattr(os, "link", _fail_link)
    caplog.set_level(logging.WARNING, logger="nfogen.legacy_import")
    _restart()

    for path in files.values():
        assert path.is_file()  # renommage en echec : fichier toujours la
    assert db.get_meta("import.gapscan_results") is not None
    assert gapscan_results_store.load()[0] == [_result()]
    assert "rename refuse" not in caplog.text and "link refuse" not in caplog.text

    # On vide la base : sans marqueur, l'import recommencerait.
    conn = db.connect()
    with conn:
        conn.execute("DELETE FROM gapscan_results")
        conn.execute("DELETE FROM library_inventory")
        conn.execute("DELETE FROM upload_history")
        conn.execute("DELETE FROM app_config")
        conn.execute("DELETE FROM meta WHERE key NOT LIKE 'import.%'")
    _restart()

    assert gapscan_results_store.load() is None
    assert library_inventory_store.load() is None
    assert not upload_history_store.is_processed(("movie", 42))
    assert gapscan_config_store.effective_tracker_announce_url() is None
    assert db.connect().execute("SELECT COUNT(*) FROM app_config").fetchone()[0] == 0


def test_history_with_non_numeric_at_is_imported(tmp_path, monkeypatch):
    history = {
        upload_history_store.key_str(("movie", 1)): {
            "committed": {"release_name": "A", "at": "hier"},
            "sent": {"release_name": "A", "at": 10.0},
        },
        upload_history_store.key_str(("movie", 2)): {
            "committed": {"release_name": "B", "at": None},
        },
    }
    path = _write(tmp_path / "upload_history.json", history)
    monkeypatch.setenv(_ENV["history"], str(path))
    _restart()

    assert upload_history_store.is_processed(("movie", 1))
    assert upload_history_store.last_processed_at(("movie", 1)) == 10.0
    assert upload_history_store.is_processed(("movie", 2))
    assert upload_history_store.last_processed_at(("movie", 2)) is None
    assert _imported(path).is_file()


def test_import_log_never_contains_secrets(tmp_path, monkeypatch, caplog):
    caplog.set_level(logging.DEBUG)
    # Config valide (contient la cle) + config au mauvais format contenant la
    # cle aussi : ni l'import reussi, ni l'echec ne journalisent son contenu.
    good = _write(tmp_path / "gapscan_config.json", _CONFIG_DOC)
    monkeypatch.setenv(_ENV["config"], str(good))

    def _fail_rename(self, target):
        raise OSError("SECRET dans le message")

    with monkeypatch.context() as m:
        m.setattr(Path, "rename", _fail_rename)
        _restart()
    assert gapscan_config_store.effective_tracker()[0] == "SECRET"

    bad = _write(tmp_path / "bad_config.json", ["SECRET", {"api_key": "SECRET"}])
    monkeypatch.setenv(_ENV["config"], str(bad))
    conn = db.connect()
    with conn:
        conn.execute("DELETE FROM app_config")
        conn.execute("DELETE FROM meta")
    _restart()

    assert bad.is_file()
    assert "gapscan_config" in caplog.text
    assert "SECRET" not in caplog.text


def test_rename_never_overwrites_existing_backup(tmp_path, monkeypatch):
    files = _legacy_files(tmp_path)
    old_backup = _imported(files["config"])
    old_backup.write_bytes(b"ANCIENNE SAUVEGARDE \x00\xff")
    _set_env(monkeypatch, files)
    _restart()

    assert old_backup.read_bytes() == b"ANCIENNE SAUVEGARDE \x00\xff"
    assert not files["config"].exists()
    fresh = files["config"].with_name(files["config"].name + ".imported.1")
    assert fresh.is_file()
    assert json.loads(fresh.read_text(encoding="utf-8")) == _CONFIG_DOC


def test_skipped_import_is_logged_when_db_already_has_data(tmp_path, monkeypatch, caplog):
    gapscan_config_store.write(sonarr_url="http://current", sonarr_api_key="CURRENT")
    files = _legacy_files(tmp_path)
    _set_env(monkeypatch, files)
    caplog.set_level(logging.INFO, logger="nfogen.legacy_import")
    _restart()

    lines = [r.getMessage() for r in caplog.records if "gapscan_config" in r.getMessage()]
    assert len(lines) == 1
    assert "laisse en place" in lines[0]
    assert "CURRENT" not in caplog.text and "SECRET" not in caplog.text
