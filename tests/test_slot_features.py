from __future__ import annotations

import json
from pathlib import Path

from nfogen import slot_features
from nfogen.quality import parse_release_name
from nfogen.slot_features import features_from_name, language_label, local_features

_RULES = json.loads(
    (Path(slot_features.__file__).parent / "profiles" / "c411" / "rules.json").read_text(encoding="utf-8")
)
EDITIONS = _RULES["video"]["slots"]["special_editions"]


def test_name_hdlight_x265_multi():
    f = features_from_name("Film.2021.MULTI.VF2.1080p.Bluray.HDLight.EAC3.5.1.x265-TEAM", EDITIONS)
    assert (f.resolution, f.family, f.codec, f.hdr) == ("1080", "hdlight", "h265", "sdr")
    assert (f.lossless, f.channels, f.audio_codec) == (False, 5.1, "eac3")
    assert f.language_tier == 4 and language_label(f) == "MULTI.VF2"


def test_name_uhd_remux_dv_hdr_truehd():
    f = features_from_name(
        "Dune.Premiere.Partie.2021.MULTI.VF2.2160p.UHD.BluRay.Remux.DV.HDR10Plus.TrueHD.Atmos.7.1.HEVC-HYPERION",
        EDITIONS,
    )
    assert (f.resolution, f.family, f.codec, f.hdr, f.lossless, f.channels) == (
        "2160", "remux", "h265", "dv_hdr", True, 7.1)


def test_name_webdl_and_webrip_families():
    assert features_from_name("X.2020.VFF.1080p.WEB-DL.AAC.2.0.x264-T", EDITIONS).family == "webdl"
    assert features_from_name("X.2020.VFF.1080p.WEBRip.AAC.2.0.x264-T", EDITIONS).family == "webrip"
    assert features_from_name("X.2020.VFF.1080p.WEB.AAC.2.0.x264-T", EDITIONS).family == "webdl"


def test_name_without_tags_leaves_unknowns():
    f = features_from_name("Film.2020.FRENCH.1080p-TEAM", EDITIONS)
    assert (f.family, f.codec, f.lossless, f.channels, f.audio_codec) == (None, None, None, None, None)


def test_name_special_edition():
    name = "Film.2019.DIRECTORS.CUT.MULTI.1080p.BluRay.x264-T"
    assert features_from_name(name, EDITIONS).edition == "DIRECTOR'S CUT"
    assert features_from_name("Film.2019.MULTI.1080p.BluRay.x264-T", EDITIONS).edition is None
    assert features_from_name("Ad.Astra.2019.MULTI.1080p.BluRay.x264-T", EDITIONS).edition is None


def test_language_labels():
    assert language_label(features_from_name("F.2020.VFF.1080p.WEB.x264-T", EDITIONS)) == "VFF"
    assert language_label(features_from_name("F.2020.VF2.1080p.WEB.x264-T", EDITIONS)) == "VF2"
    assert language_label(features_from_name("F.2020.VOSTFR.1080p.WEB.x264-T", EDITIONS)) == "VOSTFR"
    assert language_label(features_from_name("F.2020.1080p.WEB.x264-T", EDITIONS)) == "VO"


def test_local_facts_override_name():
    q = parse_release_name("Film.2021.MULTI.VFF.1080p.WEB.x264-T")
    facts = {"width": 3840, "height": 2160, "video_format": "HEVC",
             "hdr_format": "Dolby Vision, Version 1.0, dvhe.08.06, BL+RPU, HDR10 compatible / SMPTE ST 2086",
             "audio": [{"codec": "E-AC-3", "channels": 6}, {"codec": "AAC", "channels": 2}]}
    f = local_features(q, facts, EDITIONS)
    assert (f.resolution, f.codec, f.hdr, f.lossless, f.channels, f.audio_codec) == (
        "2160", "h265", "dv_hdr", False, 5.1, "eac3")
    assert f.family == "webdl" and "VFF" in f.language_tags


def test_local_facts_sdr_and_dv_only():
    q = parse_release_name("Film.2021.MULTI.1080p.WEB.x265-T")
    assert local_features(q, {"video_format": "HEVC", "hdr_format": None}, EDITIONS).hdr == "sdr"
    dv = {"video_format": "HEVC", "hdr_format": "Dolby Vision, Version 1.0, dvhe.05.06, BL+RPU"}
    assert local_features(q, dv, EDITIONS).hdr == "dv"


def test_local_dts_keeps_name_losslessness():
    q = parse_release_name("Film.2021.MULTI.1080p.BluRay.DTS.HD.MA.5.1.x264-T")
    f = local_features(q, {"audio": [{"codec": "DTS", "channels": 6}]}, EDITIONS)
    assert f.lossless is True


def test_local_without_facts_uses_name():
    q = parse_release_name("Film.2021.MULTI.VFF.1080p.WEB.AAC.2.0.x264-T")
    assert local_features(q, None, EDITIONS) == features_from_name(q.raw, EDITIONS)
