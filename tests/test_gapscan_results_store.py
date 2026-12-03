"""Tests de nfogen.gapscan_results_store.

Persiste le dernier scan GapScan termine dans la base SQLite de nfogen,
pour qu'un redemarrage du processus (ex. `scripts/update.sh`) ne fasse pas
perdre des heures de scan -- "a chaque MAJ
je vais devoir refaire un scan ?". La persistance est une commodite, jamais
un motif d'echec pour le scan lui-meme.
"""
from __future__ import annotations

import threading
import time
from dataclasses import replace

import pytest

from nfogen import gapscan_results_store as store
from nfogen.gapscan import GapResult, GapStatus
from nfogen.quality import build_quality
from nfogen.torznab_client import TorznabRelease


def _result(**overrides) -> GapResult:
    base = dict(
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
    base.update(overrides)
    return GapResult(**base)


def test_load_returns_none_when_never_saved():
    assert store.load() is None


def test_save_then_load_roundtrips_results():
    saved = [_result()]
    store.save(saved)

    loaded = store.load()
    assert loaded is not None
    results, saved_at = loaded
    assert saved_at > 0
    assert len(results) == 1
    r = results[0]
    assert r.title == "Matrix"
    assert r.status == GapStatus.COVERED
    assert r.local_quality.resolution == 2160
    assert r.local_quality.languages == ["VF"] or r.local_quality.languages  # extrait du nom
    assert len(r.c411_matches) == 1
    assert r.c411_matches[0].imdb_id == "tt0133093"
    assert r.c411_matches[0].is_freeleech is True  # recalculee depuis download_volume_factor
    assert r.has_freeleech_alternative is True


def test_save_overwrites_previous_content():
    store.save([_result(title="Old")])
    store.save([_result(title="New")])

    results, _ = store.load()
    assert [r.title for r in results] == ["New"]


def test_error_status_roundtrips():
    error_result = _result(status=GapStatus.ERROR, c411_matches=[], error="429 Too Many Requests")
    store.save([error_result])

    results, _ = store.load()
    assert results[0].status == GapStatus.ERROR
    assert results[0].error == "429 Too Many Requests"


def test_is_configured_true_when_db_usable():
    assert store.is_configured() is True


def test_saved_empty_is_not_never_saved():
    store.save([])
    loaded = store.load()
    assert loaded is not None
    assert loaded[0] == []


def test_duplicate_keys_round_trip():
    a = _result(imdb_id=None, tmdb_id=None, status=GapStatus.ABSENT, c411_matches=[])
    b = _result(imdb_id=None, tmdb_id=None, status=GapStatus.COVERED, c411_matches=[])
    store.save([a, b])
    results, _ = store.load()
    assert [r.status for r in results] == [GapStatus.ABSENT, GapStatus.COVERED]


def test_status_enum_restored():
    store.save([_result(status=GapStatus.ABSENT, c411_matches=[])])
    results, _ = store.load()
    assert results[0].status is GapStatus.ABSENT


def test_load_preserves_order():
    rs = [_result(title=f"T{i}", imdb_id=None, tmdb_id=None) for i in (5, 1, 3, 2, 4)]
    store.save(rs)
    results, _ = store.load()
    assert [r.title for r in results] == ["T5", "T1", "T3", "T2", "T4"]


def test_save_never_raises_on_unserializable_and_keeps_previous(monkeypatch):
    store.save([_result(title="Old")])
    monkeypatch.setattr(store.json, "dumps", lambda *a, **k: (_ for _ in ()).throw(TypeError("x")))
    store.save([_result(title="New")])  # ne doit pas lever
    monkeypatch.undo()
    results, _ = store.load()
    assert [r.title for r in results] == ["Old"]


def test_load_during_save_sees_old_or_new():
    base = _result(c411_matches=[])
    old = [replace(base, title=f"old{i}", imdb_id=None, tmdb_id=None) for i in range(10)]
    new = [replace(base, title=f"new{i}", imdb_id=None, tmdb_id=None) for i in range(3000)]
    old_titles = [r.title for r in old]
    new_titles = [r.title for r in new]
    store.save(old)
    stop = threading.Event()
    errors: list[BaseException] = []

    def writer():
        try:
            while not stop.is_set():
                store.save(new)
        except BaseException as exc:  # pragma: no cover
            errors.append(exc)

    t = threading.Thread(target=writer)
    t.start()
    seen_new = False
    deadline = time.monotonic() + 30
    try:
        while time.monotonic() < deadline:
            loaded = store.load()
            assert loaded is not None
            titles = [r.title for r in loaded[0]]
            assert titles in (old_titles, new_titles)
            if titles == new_titles:
                seen_new = True
                break
    finally:
        stop.set()
        t.join()
    assert not errors
    assert seen_new


def test_noop_when_db_unusable(monkeypatch, tmp_path):
    from nfogen import db

    blocker = tmp_path / "regular-file"
    blocker.write_text("x", encoding="utf-8")
    monkeypatch.setenv("NFOGEN_DATA_DIR", str(blocker))
    db.reset_for_tests()

    store.save([_result()])  # ne doit pas lever
    assert store.load() is None
    assert store.is_configured() is False
