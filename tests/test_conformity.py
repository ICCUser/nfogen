"""Conformite technique C411 (nfogen/conformity.py) a partir des faits MediaInfo."""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Optional

import pytest

from nfogen import conformity, rules
from nfogen.conformity import FileVerdict, aggregate, resolution_class
from nfogen.quality import ReleaseQuality

RULES = conformity.rules_for("c411")


def check_file(facts, quality, rules, **kwargs):
    """Les tests historiques ne portent pas sur le marqueur HDLight/4KLight
    (nom fictif "x") : il est controle par ses propres tests ci-dessous."""
    kwargs.setdefault("check_light_marker", False)
    return conformity.check_file(facts, quality, rules, **kwargs)


def _facts(fmt: Optional[str] = "HEVC", w: Optional[int] = 1920, h: Optional[int] = 1080,
           br: Optional[int] = 4_000_000, *, reencoded: bool = True,
           encoder: Optional[str] = "x265 - core 199",
           container: Optional[str] = "MKV", hdr: Optional[str] = None, dv: Optional[int] = None,
           audio: Optional[list[dict[str, Any]]] = None,
           subs: Optional[list[dict[str, Any]]] = None) -> dict[str, Any]:
    return {
        "video_format": fmt, "width": w, "height": h, "video_bit_rate": br, "encoder": encoder,
        "reencoded": reencoded, "container": container, "hdr_format": hdr, "dv_profile": dv,
        "audio": audio if audio is not None else [{"language": "fr", "channels": 6, "codec": "E-AC-3"}],
        "subtitles": subs if subs is not None else [],
    }


def _q(source: Optional[str], pure: bool = False) -> ReleaseQuality:
    return ReleaseQuality(raw="x", source=source, pure=pure)


def test_x265_1080p_below_minimum_refused():
    v = check_file(_facts(br=980_000), _q("BLURAY"), RULES)
    assert v.status == "non_conforme"
    assert "Débit vidéo 980 kb/s < 1 200 kb/s minimum (x265 1080p)" in v.refusals


def test_webdl_exempt_from_bitrate():
    assert check_file(_facts(br=980_000), _q("WEB-DL"), RULES).status == "conforme"
    assert check_file(_facts(br=980_000), _q("WEBDL"), RULES).status == "conforme"


def test_webrip_not_exempt():
    assert check_file(_facts(br=980_000), _q("WEBRIP"), RULES).status == "non_conforme"


def test_missing_bitrate_unverified():
    v = check_file(_facts(br=None), _q("BLURAY"), RULES)
    assert v.status == "conforme"
    assert any("débit" in u.lower() for u in v.unverified)


def test_2160p_and_av1_thresholds():
    av1 = _facts(fmt="AV1", w=3840, h=2160, br=2_000_000, encoder="SVT-AV1")
    v = check_file(av1, _q("BLURAY"), RULES)
    assert "Débit vidéo 2 000 kb/s < 2 200 kb/s minimum (AV1 2160p)" in v.refusals
    x264 = _facts(fmt="AVC", br=2_600_000, encoder="x264")
    assert check_file(x264, _q("BLURAY"), RULES).status == "conforme"


def test_cropped_resolutions():
    assert resolution_class(1920, 800) == "1080"
    assert resolution_class(3840, 1600) == "2160"
    assert resolution_class(1280, 534) == "720"
    assert resolution_class(720, 576) == "sd"
    assert resolution_class(None, None) is None


def test_720p_bitrate_not_checked():
    assert check_file(_facts(w=1280, h=720, br=300_000), _q("BLURAY"), RULES).status == "conforme"


def test_gpu_encoder_refused():
    v = check_file(_facts(encoder="NVENC H.265"), _q("BLURAY"), RULES)
    assert v.status == "non_conforme"
    assert "Encodeur matériel interdit (NVENC H.265)" in v.refusals


def test_vc1_only_pure():
    facts = _facts(fmt="VC-1", br=20_000_000, reencoded=False, encoder=None)
    assert check_file(facts, _q("REMUX", pure=True), RULES).status == "conforme"
    assert check_file(facts, _q("REMUX"), RULES).status == "conforme"  # qualite *arr "Remux-1080p"
    v = check_file(facts, _q("BLURAY"), RULES)
    assert "Codec VC-1 accepté seulement en version pure (REMUX/BDMV/ISO)" in v.refusals


def test_mpeg2_warns():
    v = check_file(_facts(fmt="MPEG Video", w=720, h=576, br=6_000_000, encoder=None), _q("DVD"), RULES)
    assert v.status == "conforme"
    assert len(v.warnings) == 1


def test_unknown_codec_refused():
    v = check_file(_facts(fmt="WMV3"), _q("BLURAY"), RULES)
    assert v.status == "non_conforme"
    assert any("WMV3" in r for r in v.refusals)


def test_container_refused():
    v = check_file(_facts(container="WMV"), _q("BLURAY"), RULES)
    assert "Conteneur WMV non accepté" in v.refusals


def test_no_french_audio_no_fr_subs_refused():
    v = check_file(_facts(audio=[{"language": "en", "channels": 6, "codec": "AC-3"}]), _q("BLURAY"), RULES)
    assert "Ni piste audio française ni sous-titres français complets (VOSTFR)" in v.refusals


def test_lone_forced_fr_subs_only_warn():
    """Seule piste FR marquee forcee : souvent des sous-titres complets mal
    marques, donc un avertissement a verifier, pas un refus."""
    v = check_file(_facts(audio=[{"language": "en", "channels": 6, "codec": "AC-3"}],
                          subs=[{"language": "fr", "forced": True}]), _q("BLURAY"), RULES)
    assert v.status == "conforme"
    assert any("marqués forcés" in w for w in v.warnings)


def test_full_fr_subs_ok():
    v = check_file(_facts(audio=[{"language": "en", "channels": 6, "codec": "AC-3"}],
                          subs=[{"language": "fre", "forced": False}]), _q("BLURAY"), RULES)
    assert v.status == "conforme"


def test_unlabelled_audio_unverified():
    v = check_file(_facts(audio=[{"language": None, "channels": 2, "codec": "AAC"}]), _q("BLURAY"), RULES)
    assert v.status == "conforme"
    assert any("langue" in u.lower() for u in v.unverified)


def test_quebec_audio_counts_as_french():
    v = check_file(_facts(audio=[{"language": "fr-ca", "channels": 6, "codec": "AC-3"}]), _q("BLURAY"), RULES)
    assert v.status == "conforme"


def test_mono_only_warns():
    v = check_file(_facts(audio=[{"language": "fr", "channels": 1, "codec": "AC-3"}]), _q("BLURAY"), RULES)
    assert v.status == "conforme"
    assert any("mono" in w.lower() for w in v.warnings)


def test_mp3_above_sd_refused():
    mp3 = [{"language": "fr", "channels": 2, "codec": "MPEG Audio"}]
    assert "MP3 accepté seulement en SD" in check_file(_facts(audio=mp3), _q("BLURAY"), RULES).refusals
    sd = _facts(fmt="MPEG-4 Visual", w=720, h=400, br=1_600_000, encoder="XviD", audio=mp3)
    assert check_file(sd, _q("DVDRIP"), RULES).status == "conforme"


def test_xvid_sd_minimum():
    xvid = _facts(fmt="MPEG-4 Visual", w=720, h=400, br=1_000_000, encoder="XviD")
    v = check_file(xvid, _q("DVDRIP"), RULES)
    assert "Débit vidéo 1 000 kb/s < 1 500 kb/s minimum (XviD SD)" in v.refusals


def test_dv_reencode_needs_profile_8():
    dv5 = _facts(hdr="Dolby Vision, Version 1.0, Profile 5", dv=5)
    v = check_file(dv5, _q("BLURAY"), RULES)
    assert "Dolby Vision réencodé : profil 5, profil 8 (base HDR10) requis" in v.refusals
    assert check_file(_facts(hdr="Dolby Vision", dv=8), _q("BLURAY"), RULES).status == "conforme"
    untouched = _facts(hdr="Dolby Vision", dv=5, reencoded=False, encoder=None)
    assert check_file(untouched, _q("WEB-DL"), RULES).status == "conforme"


def test_empty_facts_give_no_verdict_input_but_do_not_refuse():
    v = check_file({}, None, RULES)
    assert v.status == "conforme"
    assert v.refusals == []


def _v(status: str, refusals: Optional[list[str]] = None) -> FileVerdict:
    return FileVerdict(status=status, refusals=refusals or [], warnings=[], unverified=[])


def test_aggregate_states():
    ok, bad = _v("conforme"), _v("non_conforme", ["Conteneur WMV non accepté"])
    t = aggregate([ok, None])
    assert (t.state, t.ok, t.total) == ("partiel", 1, 2)
    t = aggregate([ok, bad, bad])
    assert (t.state, t.ok, t.total) == ("non_conforme", 1, 3)
    assert t.reasons == ["Conteneur WMV non accepté"]
    assert aggregate([ok, ok]).state == "conforme"
    assert aggregate([None]).state == "inconnu"
    assert aggregate([]).state == "inconnu"


def test_c411_rules_document_validates():
    path = Path(conformity.__file__).parent / "profiles" / "c411" / "rules.json"
    rules.validate_rules_document(json.loads(path.read_text(encoding="utf-8")))


def test_bad_conformity_section_rejected():
    path = Path(conformity.__file__).parent / "profiles" / "c411" / "rules.json"
    doc = json.loads(path.read_text(encoding="utf-8"))
    doc["video"]["conformity"]["containers"] = "MKV"
    with pytest.raises(ValueError):
        rules.validate_rules_document(doc)


def test_profile_without_conformity_returns_none(monkeypatch):
    from nfogen import profile_store

    monkeypatch.setattr(profile_store, "read_profile", lambda name: {"name": name, "rules": {"video": {}}})
    assert conformity.rules_for("autre") is None


def test_unlabelled_subtitles_unverified():
    """Audio etranger et sous-titres sans langue indiquee : ils peuvent etre
    francais, la regle est non verifiable, jamais un refus."""
    v = check_file(_facts(audio=[{"language": "ja", "channels": 2, "codec": "AAC"}],
                          subs=[{"language": None, "forced": False}]), _q("WEB-DL"), RULES)
    assert v.status == "conforme"
    assert any("langue" in u.lower() for u in v.unverified)


def test_unlabelled_forced_subtitles_still_refused():
    v = check_file(_facts(audio=[{"language": "ja", "channels": 2, "codec": "AAC"}],
                          subs=[{"language": None, "forced": True}]), _q("WEB-DL"), RULES)
    assert v.status == "non_conforme"


def test_regional_french_subtitle_tag_counts():
    v = check_file(_facts(audio=[{"language": "ja", "channels": 2, "codec": "AAC"}],
                          subs=[{"language": "fr-FR", "forced": False}]), _q("WEB-DL"), RULES)
    assert v.status == "conforme"


def _partial(overall: int, audio: list[dict[str, Any]], subs: Optional[list[dict[str, Any]]] = None):
    facts = _facts(br=None, audio=audio, subs=subs)
    facts["overall_bit_rate"] = overall
    return facts


_AAC = {"language": "fr", "channels": 2, "codec": "AAC", "bit_rate": None}


def test_total_bitrate_below_minimum_refused_without_video_bitrate():
    v = check_file(_partial(1_000_000, [_AAC]), _q("BLURAY"), RULES)
    assert v.status == "non_conforme"
    assert "Débit vidéo < 1 200 kb/s minimum (x265 1080p) : débit total du fichier 1 000 kb/s" in v.refusals


def test_total_bitrate_well_above_minimum_passes_without_video_bitrate():
    v = check_file(_partial(4_000_000, [_AAC]), _q("BLURAY"), RULES)
    assert v.status == "conforme"
    assert not any("ébit" in u for u in v.unverified)


def test_total_bitrate_near_minimum_asks_for_full_analysis():
    v = check_file(_partial(1_500_000, [_AAC]), _q("BLURAY"), RULES)
    assert v.status == "conforme"
    assert any("Analyser" in u for u in v.unverified)


def test_lossless_audio_without_bitrate_cannot_bound_video():
    flac = {"language": "fr", "channels": 2, "codec": "FLAC", "bit_rate": None}
    v = check_file(_partial(4_000_000, [flac]), _q("BLURAY"), RULES)
    assert any("Analyser" in u for u in v.unverified)


def test_known_audio_bitrate_used_for_the_bound():
    truehd = {"language": "fr", "channels": 8, "codec": "MLP FBA", "bit_rate": 500_000}
    v = check_file(_partial(2_000_000, [truehd]), _q("BLURAY"), RULES)
    assert not any("ébit" in u for u in v.unverified)


def test_subtitle_tracks_reserved_in_the_bound():
    assert not check_file(_partial(1_700_000, [_AAC]), _q("BLURAY"), RULES).unverified
    subs = [{"language": "fr", "forced": False}, {"language": "en", "forced": False}]
    v = check_file(_partial(1_700_000, [_AAC], subs), _q("BLURAY"), RULES)
    assert any("Analyser" in u for u in v.unverified)


def test_check_file_missing_light_marker_refused():
    quality = ReleaseQuality(raw="Film.2020.1080p.BluRay.x265-T", source="BLURAY")
    verdict = conformity.check_file(_facts(br=5_000_000), quality, RULES)
    assert verdict.status == "non_conforme"
    assert any("ajoute HDLight" in r for r in verdict.refusals)


def test_check_file_superfluous_light_marker_refused():
    quality = ReleaseQuality(raw="Film.2020.1080p.BluRay.HDLight.x265-T", source="BLURAY")
    verdict = conformity.check_file(_facts(br=7_000_000), quality, RULES)
    assert any("retire HDLight" in r for r in verdict.refusals)


def test_check_file_light_marker_disabled():
    quality = ReleaseQuality(raw="Film.2020.1080p.BluRay.x265-T", source="BLURAY")
    verdict = conformity.check_file(_facts(br=5_000_000), quality, RULES, check_light_marker=False)
    assert verdict.status == "conforme"


def test_light_marker_issue_for_missing():
    issue = conformity.light_marker_issue_for(
        "Film.2020.1080p.BluRay.EAC3.x265-W", _facts(br=4_840_000), RULES,
    )
    assert issue is not None and issue.kind == "missing" and issue.marker == "HDLight"


def test_light_marker_issue_for_marker_present():
    assert conformity.light_marker_issue_for(
        "Film.2020.1080p.BluRay.HDLight.EAC3.x265-W", _facts(br=4_840_000), RULES,
    ) is None


def test_light_marker_issue_for_720p():
    assert conformity.light_marker_issue_for(
        "Film.2020.720p.BluRay.EAC3.x265-W", _facts(w=1280, h=720, br=1_000_000), RULES,
    ) is None
