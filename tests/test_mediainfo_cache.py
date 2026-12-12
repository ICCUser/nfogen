"""Tests de nfogen.mediainfo_cache (stockage persistant des analyses MediaInfo)."""
from __future__ import annotations

import os

from nfogen import db, mediainfo_cache
from nfogen.mediainfo_cache import Fingerprint

FP = Fingerprint("Film.mkv", 1000, 123)
FP2 = Fingerprint("Film.mkv", 2000, 456)
SUMMARY = {"video_width": 1920, "video_height": 1080, "audio_languages": ["fr", "en"]}


def _store(path: str, fp: Fingerprint = FP, text: str = "T", xml: str = "<x/>") -> None:
    mediainfo_cache.store(path, fp, scan_mode="quick", xml=xml, text=text, summary=SUMMARY)


def test_fingerprint_of_existing_file(tmp_path):
    f = tmp_path / "a.mkv"
    f.write_bytes(b"12345")
    fp = mediainfo_cache.fingerprint_of(f)
    assert fp == Fingerprint("a.mkv", 5, os.stat(f).st_mtime_ns)


def test_fingerprint_of_missing_file_is_none(tmp_path):
    assert mediainfo_cache.fingerprint_of(tmp_path / "nope.mkv") is None


def test_store_then_lookup_same_path():
    _store("/lib/Film.mkv")
    entry = mediainfo_cache.lookup("/lib/Film.mkv", FP)
    assert entry is not None
    assert entry.text == "T"
    assert entry.xml == "<x/>"
    assert entry.scan_mode == "quick"
    assert entry.stale is False


def test_lookup_other_path_same_fingerprint():
    _store("/lib/Film.mkv", xml="<source/>")
    entry = mediainfo_cache.lookup("/staging/Film.mkv", FP)
    assert entry is not None
    assert entry.xml == "<source/>"


def test_lookup_changed_fingerprint_marks_stale():
    _store("/lib/Film.mkv")
    assert mediainfo_cache.lookup("/lib/Film.mkv", FP2) is None
    assert mediainfo_cache.states_for_paths(["/lib/Film.mkv"]) == {"/lib/Film.mkv": "stale"}


def test_store_clears_stale_and_error():
    _store("/lib/Film.mkv")
    mediainfo_cache.lookup("/lib/Film.mkv", FP2)
    _store("/lib/Film.mkv", fp=FP2)
    assert mediainfo_cache.states_for_paths(["/lib/Film.mkv"]) == {"/lib/Film.mkv": "analyzed"}


def test_error_row_never_served():
    mediainfo_cache.mark_error("/lib/Film.mkv", FP, "Analyse impossible : Film.mkv")
    assert mediainfo_cache.lookup("/lib/Film.mkv", FP) is None
    assert mediainfo_cache.states_for_paths(["/lib/Film.mkv"]) == {"/lib/Film.mkv": "error"}


def test_error_on_previously_analyzed_path_is_not_served():
    _store("/lib/Film.mkv")
    mediainfo_cache.mark_error("/lib/Film.mkv", FP, "echec")
    assert mediainfo_cache.lookup("/lib/Film.mkv", FP) is None


def test_states_absent_means_pending():
    assert mediainfo_cache.states_for_paths(["/nope.mkv"]) == {}


def test_states_handle_large_batches():
    paths = [f"/lib/{i}.mkv" for i in range(1200)]
    for p in paths[:3]:
        _store(p, fp=Fingerprint(p.rsplit("/", 1)[1], 1, 1))
    states = mediainfo_cache.states_for_paths(paths)
    assert len(states) == 3


def test_summary_columns_are_stored():
    _store("/lib/Film.mkv")
    row = db.connect().execute(
        "SELECT video_width, video_height, audio_languages FROM mediainfo_cache WHERE path = ?",
        ("/lib/Film.mkv",),
    ).fetchone()
    assert row[0] == 1920
    assert row[1] == 1080
    assert row[2] == '["fr", "en"]'


def test_prune_keeps_only_given_paths():
    _store("/a.mkv", fp=Fingerprint("a.mkv", 1, 1))
    _store("/b.mkv", fp=Fingerprint("b.mkv", 1, 1))
    assert mediainfo_cache.prune({"/a.mkv"}) == 1
    assert set(mediainfo_cache.states_for_paths(["/a.mkv", "/b.mkv"])) == {"/a.mkv"}


def test_mark_checked_and_paths_needing_check_order():
    _store("/a.mkv", fp=Fingerprint("a.mkv", 1, 1))
    _store("/b.mkv", fp=Fingerprint("b.mkv", 1, 1))
    mediainfo_cache.mark_checked("/a.mkv", stale=False)
    assert mediainfo_cache.paths_needing_check(1) == ["/b.mkv"]
    mediainfo_cache.mark_checked("/b.mkv", stale=True)
    assert mediainfo_cache.states_for_paths(["/b.mkv"]) == {"/b.mkv": "stale"}


def test_paused_flag_persists():
    assert mediainfo_cache.is_paused() is False
    mediainfo_cache.set_paused(True)
    db.reset_for_tests()
    assert mediainfo_cache.is_paused() is True
    mediainfo_cache.set_paused(False)
    assert mediainfo_cache.is_paused() is False


def test_db_unavailable_is_noop(monkeypatch):
    monkeypatch.setattr(db, "is_available", lambda: False)
    _store("/lib/Film.mkv")
    assert mediainfo_cache.lookup("/lib/Film.mkv", FP) is None
    assert mediainfo_cache.states_for_paths(["/lib/Film.mkv"]) == {}
    assert mediainfo_cache.prune(set()) == 0
    assert mediainfo_cache.paths_needing_check(5) == []
    assert mediainfo_cache.is_paused() is False
    mediainfo_cache.set_paused(True)
    mediainfo_cache.mark_error("/x", None, "e")
    mediainfo_cache.mark_checked("/x", stale=True)


def test_paths_needing_check_respects_checked_before():
    _store("/a.mkv", fp=Fingerprint("a.mkv", 1, 1))
    assert mediainfo_cache.paths_needing_check(5, checked_before=0.0) == []
    assert mediainfo_cache.paths_needing_check(5, checked_before=2e9) == ["/a.mkv"]


def test_stored_fingerprint():
    _store("/a.mkv", fp=FP)
    assert mediainfo_cache.stored_fingerprint("/a.mkv") == FP
    assert mediainfo_cache.stored_fingerprint("/nope.mkv") is None


def test_adopt_copies_analysis_to_another_path():
    _store("/staging/Film.mkv", fp=FP, text="SRC")
    assert mediainfo_cache.adopt("/staging/Film.mkv", "/lib/Film.mkv") is True
    entry = mediainfo_cache.lookup("/lib/Film.mkv", FP)
    assert entry.path == "/lib/Film.mkv"
    assert entry.text == "SRC"
    assert mediainfo_cache.adopt("/absent.mkv", "/lib/x.mkv") is False
