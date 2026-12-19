"""Marqueur HDLight/4KLight selon le debit video (nfogen/light_marker.py)."""
from __future__ import annotations

import pytest

from nfogen import conformity
from nfogen.light_marker import issue_message, light_marker_issue, normalize_codec

CFG = conformity.rules_for("c411")

CASES = [
    ("1080", "h264", 8000, "HDLight"),
    ("1080", "h265", 6000, "HDLight"),
    ("1080", "av1", 4000, "HDLight"),
    ("2160", "h265", 12000, "4KLight"),
    ("2160", "av1", 8000, "4KLight"),
]


@pytest.mark.parametrize(("res", "codec", "threshold", "marker"), CASES)
def test_below_threshold_without_marker_is_missing(res, codec, threshold, marker):
    issue = light_marker_issue(
        f"Film.2020.{res}p.BluRay.x-T", res, codec, "BluRay", (threshold - 1) * 1000, None, CFG,
    )
    assert issue is not None
    assert issue.kind == "missing" and issue.marker == marker and issue.threshold_kbps == threshold


@pytest.mark.parametrize(("res", "codec", "threshold", "marker"), CASES)
def test_at_threshold_with_marker_is_superfluous(res, codec, threshold, marker):
    issue = light_marker_issue(
        f"Film.2020.{res}p.BluRay.{marker}.x-T", res, codec, "BluRay", threshold * 1000, None, CFG,
    )
    assert issue is not None and issue.kind == "superfluous" and issue.marker == marker


@pytest.mark.parametrize(("res", "codec", "threshold", "marker"), CASES)
def test_consistent_names_have_no_issue(res, codec, threshold, marker):
    below = light_marker_issue(
        f"Film.2020.{res}p.BluRay.{marker}.x-T", res, codec, "BluRay", (threshold - 1) * 1000, None, CFG,
    )
    above = light_marker_issue(
        f"Film.2020.{res}p.BluRay.x-T", res, codec, "BluRay", threshold * 1000, None, CFG,
    )
    assert below is None and above is None


def test_old_false_positive_1080p_x265_7000_is_fine():
    assert light_marker_issue(
        "F.2020.1080p.BluRay.x265-T", "1080", "h265", "BluRay", 7_000_000, None, CFG,
    ) is None


def test_webdl_untouched_exempt():
    assert light_marker_issue(
        "F.2020.1080p.WEB-DL.x265-T", "1080", "h265", "WEB-DL", 2_000_000, None, CFG,
    ) is None


def test_pure_source_exempt():
    assert light_marker_issue(
        "F.2020.1080p.REMUX.x264-T", "1080", "h264", "REMUX", 2_000_000, None, CFG,
    ) is None


def test_webrip_checked():
    issue = light_marker_issue("F.2020.1080p.WEBRip.x265-T", "1080", "h265", "WEBRip", 2_000_000, None, CFG)
    assert issue is not None and issue.kind == "missing"


def test_unknown_bitrate_none():
    assert light_marker_issue("F.2020.1080p.BluRay.x265-T", "1080", "h265", "BluRay", None, None, CFG) is None


def test_floor_only_superfluous():
    issue = light_marker_issue(
        "F.2020.1080p.BluRay.HDLight.x265-T", "1080", "h265", "BluRay", None, 7_000_000, CFG,
    )
    assert issue is not None and issue.kind == "superfluous" and issue.bit_rate_kbps is None


def test_floor_never_missing():
    assert light_marker_issue(
        "F.2020.1080p.BluRay.x265-T", "1080", "h265", "BluRay", None, 1_000_000, CFG,
    ) is None


def test_720p_none():
    assert light_marker_issue(
        "F.2020.720p.BluRay.x265-T", "720", "h265", "BluRay", 1_000_000, None, CFG,
    ) is None


def test_marker_token_not_substring():
    issue = light_marker_issue(
        "F.2020.1080p.BluRay.HDLightning.x265-T", "1080", "h265", "BluRay", 2_000_000, None, CFG,
    )
    assert issue is not None and issue.kind == "missing"


def test_marker_case_insensitive():
    assert light_marker_issue(
        "F.2020.1080p.BluRay.hdlight.x265-T", "1080", "h265", "BluRay", 2_000_000, None, CFG,
    ) is None


def test_normalize_codec():
    assert normalize_codec("x264") == normalize_codec("H.264") == normalize_codec("AVC") == "h264"
    assert normalize_codec("x265") == normalize_codec("HEVC") == normalize_codec("H265") == "h265"
    assert normalize_codec("AV1") == "av1"
    assert normalize_codec("VC-1") is None


def test_issue_message_texts():
    missing = light_marker_issue(
        "F.2020.1080p.BluRay.x265-T", "1080", "h265", "BluRay", 5_000_000, None, CFG,
    )
    assert issue_message(missing) == (
        "Débit vidéo 5 000 kb/s < 6 000 kb/s pour du x265 1080p : "
        "ajoute HDLight après la source dans le titre"
    )
    extra = light_marker_issue(
        "F.2020.2160p.BluRay.4KLight.x265-T", "2160", "h265", "BluRay", 13_000_000, None, CFG,
    )
    assert issue_message(extra) == (
        "Débit vidéo 13 000 kb/s ≥ 12 000 kb/s pour du x265 2160p : retire 4KLight du titre"
    )
    floor = light_marker_issue(
        "F.2020.1080p.BluRay.HDLight.x265-T", "1080", "h265", "BluRay", None, 7_000_000, CFG,
    )
    assert issue_message(floor) == "Débit vidéo ≥ 6 000 kb/s pour du x265 1080p : retire HDLight du titre"
