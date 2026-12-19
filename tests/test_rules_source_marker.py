"""Tests de `rules.source_marker_warnings` : avertit quand le marqueur
HDLight/4KLight du nom ne correspond pas au debit video reel (seuils C411
par resolution et codec). Jamais bloquant, silencieux des que l'info
necessaire manque."""
from __future__ import annotations

from nfogen import conformity
from nfogen import rules as rules_engine

SCHEMA = {"conformity": conformity.rules_for("c411")}


def _warn(name: str, captures: dict[str, str], bit_rate: int | None, **meta):
    metadata = {"video_bit_rate": bit_rate, **meta} if bit_rate is not None else dict(meta)
    return rules_engine.source_marker_warnings(name, captures, metadata, SCHEMA)


X264_1080 = {"source": "BluRay", "resolution": "1080", "video_codec": "x264"}
X265_1080 = {"source": "BluRay", "resolution": "1080", "video_codec": "x265"}
X265_2160 = {"source": "BluRay", "resolution": "2160", "video_codec": "x265"}


def test_warns_when_bitrate_below_threshold():
    found = _warn("Joker.2015.MULTI.VFF.1080p.BluRay.AC3.5.1.x264-NOTAG", X264_1080, 1_619_000)
    assert len(found) == 1 and "ajoute HDLight" in found[0]


def test_no_warning_once_marker_added():
    assert _warn("Joker.2015.MULTI.VFF.1080p.BluRay.HDLight.AC3.5.1.x264-NOTAG", X264_1080, 1_619_000) == []


def test_old_false_positive_x265_1080_7000_silent():
    assert _warn("F.2020.MULTI.1080p.BluRay.x265-T", X265_1080, 7_000_000) == []


def test_4klight_warned_for_2160_x265():
    found = _warn("F.2020.MULTI.2160p.BluRay.x265-T", X265_2160, 10_000_000)
    assert len(found) == 1 and "4KLight" in found[0]


def test_superfluous_marker_warned():
    found = _warn("F.2020.MULTI.1080p.BluRay.HDLight.x265-T", X265_1080, 9_000_000)
    assert len(found) == 1 and "retire HDLight" in found[0]


def test_codec_and_resolution_fall_back_to_metadata():
    found = _warn(
        "F.2020.MULTI.BluRay-T", {"source": "BluRay"}, 2_000_000, video_format="HEVC", video_height=1080,
    )
    assert len(found) == 1 and "HDLight" in found[0]


def test_webdl_exempt():
    assert _warn("F.2020.1080p.WEB-DL.x265-T", {**X265_1080, "source": "WEB-DL"}, 1_000_000) == []


def test_silent_without_bitrate_or_config():
    assert _warn("F.2020.1080p.BluRay.x265-T", X265_1080, None) == []
    assert rules_engine.source_marker_warnings("F.2020.1080p.BluRay.x265-T", X265_1080,
                                               {"video_bit_rate": 1_000_000}, {}) == []
