"""Verdicts de mise en scene (nfogen/staging_rules.py)."""
from __future__ import annotations

from pathlib import Path

from nfogen import staging_rules

_PATH = "/media/X.2020.VFF.1080p.BluRay.AC3.x265-TEAM.mkv"
_BETTER = "X.2020.MULTI.VF2.1080p.BluRay.AC3.5.1.x265-OTHER"


def _facts(br: int = 4_000_000) -> dict:
    return {
        "video_format": "HEVC", "width": 1920, "height": 1080, "video_bit_rate": br,
        "encoder": "x265 - core 199", "reencoded": True, "container": "MKV",
        "audio": [], "subtitles": [],
    }


def _result(matches):
    from nfogen.gapscan import GapResult, GapStatus
    from nfogen.quality import parse_release_name

    return GapResult(
        media_type="movie", title="X", year=2020, season_number=None, imdb_id=None, tmdb_id=None,
        tvdb_id=None, status=GapStatus.COVERED, local_quality=parse_release_name(Path(_PATH).stem),
        c411_matches=matches, local_paths=[_PATH], path_resolved=True,
    )


def _release(title, size=None):
    from nfogen.torznab_client import TorznabRelease

    return TorznabRelease(title=title, guid="g-" + title, link="l", size=size)


def _scan(monkeypatch, matches):
    monkeypatch.setattr("nfogen.gapscan_runner.results", lambda **k: [_result(matches)])


def test_slot_block_on_tracker_same_size(monkeypatch):
    _scan(monkeypatch, [_release("X.Other.Name-GRP", size=1234)])
    block = staging_rules.slot_block([_PATH], _facts(), "c411", size_of=lambda p: 1234)
    assert block is not None and block.kind == "on_tracker"
    assert block.c411_guid == "g-X.Other.Name-GRP" and block.c411_name == "X.Other.Name-GRP"
    assert block.result_key
    assert "Déjà sur C411" in block.message


def test_slot_block_on_tracker_wins_over_beaten(monkeypatch):
    _scan(monkeypatch, [_release(_BETTER, size=99), _release("X.Same-GRP", size=1234)])
    block = staging_rules.slot_block([_PATH], _facts(), "c411", size_of=lambda p: 1234)
    assert block is not None and block.kind == "on_tracker"


def test_slot_block_beaten(monkeypatch):
    _scan(monkeypatch, [_release(_BETTER, size=99)])
    block = staging_rules.slot_block([_PATH], _facts(), "c411", size_of=lambda p: 1234)
    assert block is not None and block.kind == "beaten"
    assert block.message.startswith("Slot C411 — ")


def test_slot_block_none_without_scan(monkeypatch):
    monkeypatch.setattr("nfogen.gapscan_runner.results", lambda **k: [])
    assert staging_rules.slot_block([_PATH], _facts(), "c411", size_of=lambda p: 1234) is None


def test_slot_block_none_when_size_unreadable(monkeypatch):
    _scan(monkeypatch, [])

    def boom(path):
        raise OSError("absent")

    assert staging_rules.slot_block([_PATH], _facts(), "c411", size_of=boom) is None


def test_fix_light_marker_adds_marker_and_note():
    name, note = staging_rules.fix_light_marker(
        "X.2020.VFF.1080p.BluRay.EAC3.5.1.x265-W", _facts(4_840_000), "c411",
    )
    assert name == "X.2020.VFF.1080p.BluRay.HDLight.EAC3.5.1.x265-W"
    assert note is not None and note.startswith("Nom corrigé : HDLight ajouté")


def test_fix_light_marker_removes_superfluous():
    name, note = staging_rules.fix_light_marker(
        "X.2020.VFF.1080p.BluRay.HDLight.EAC3.5.1.x265-W", _facts(7_000_000), "c411",
    )
    assert name == "X.2020.VFF.1080p.BluRay.EAC3.5.1.x265-W"
    assert note is not None and "retiré" in note


def test_fix_light_marker_unknown_facts():
    name = "X.2020.VFF.1080p.BluRay.EAC3.5.1.x265-W"
    assert staging_rules.fix_light_marker(name, None, "c411") == (name, None)


def test_light_marker_block_after_manual_edit():
    block = staging_rules.light_marker_block(
        "X.2020.VFF.1080p.BluRay.EAC3.5.1.x265-W", _facts(4_840_000), "c411",
    )
    assert block is not None and block.kind == "light_marker" and "ajoute HDLight" in block.message
    assert staging_rules.light_marker_block(
        "X.2020.VFF.1080p.BluRay.HDLight.EAC3.5.1.x265-W", _facts(4_840_000), "c411",
    ) is None
