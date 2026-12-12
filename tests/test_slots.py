from __future__ import annotations

from dataclasses import replace

from nfogen import slots
from nfogen.quality import parse_release_name
from nfogen.slot_features import features_from_name, local_features
from nfogen.slots import candidate_slots, evaluate, verdict_for
from nfogen.torznab_client import TorznabRelease

RULES = slots.rules_for("c411")
EDITIONS = RULES["special_editions"]


def _f(name: str):
    return features_from_name(name, EDITIONS)


def _eval(local_name: str, *remote_names: str):
    return evaluate(_f(local_name), [_f(n) for n in remote_names], RULES)


def _codes(name: str) -> list[str]:
    return [s["code"] for s in candidate_slots(_f(name), RULES, lenient=False)]


def test_1080p_x264_aac_stereo_goes_to_compat():
    codes = _codes("F.2020.MULTI.VF2.1080p.BluRay.AAC.2.0.x264-T")
    assert "COMPAT-01" in codes and "OPTI-1080-SDR-BD" in codes


def test_1080p_x264_ac3_51_accepted_in_compat():
    assert "COMPAT-01" in _codes("F.2020.MULTI.1080p.BluRay.AC3.5.1.x264-T")


def test_opti_refuses_71_and_lossless():
    codes71 = _codes("F.2020.MULTI.1080p.Bluray.HDLight.EAC3.7.1.x265-T")
    assert not any(c.startswith("OPTI") for c in codes71) and "HCOPT-1080-WR-H265" in codes71
    codes_ll = _codes("F.2020.MULTI.1080p.BluRay.TrueHD.5.1.x265-T")
    assert not any(c.startswith("OPTI") for c in codes_ll) and "HCOPT-1080-BD-H265" in codes_ll


def test_720p_has_no_slot():
    v = _eval("F.2020.MULTI.720p.WEB.AAC.2.0.x264-T")
    assert v.status == "no_slot" and "720p" in v.reason


def test_2160p_x264_has_no_slot():
    assert _eval("F.2020.MULTI.2160p.WEB.AAC.2.0.x264-T").status == "no_slot"


def test_local_without_codec_is_undetermined():
    v = evaluate(local_features(parse_release_name("WEBDL-1080p"), None, EDITIONS), [], RULES)
    assert v.status is None and v.reason.startswith("Slot indéterminable") and "codec" in v.reason


def test_free_slot_prefers_main_slot():
    v = _eval("F.2020.MULTI.VF2.1080p.Bluray.HDLight.EAC3.5.1.x265-T")
    assert (v.status, v.slot, v.main) == ("slot_free", "OPTI-1080-SDR-BD", True)
    assert v.reason.startswith("OPTI-1080-SDR-BD (slot principal)")


def test_remux_2160_does_not_cover_1080_x264():
    v = _eval("F.2020.MULTI.VF2.1080p.BluRay.AAC.2.0.x264-T",
              "F.2020.MULTI.VF2.2160p.UHD.BluRay.Remux.DV.HDR10.TrueHD.7.1.HEVC-X")
    assert v.status == "slot_free" and v.slot == "COMPAT-01"


def test_better_language_beats_occupant():
    v = _eval("F.2020.MULTI.VF2.1080p.BluRay.AAC.2.0.x264-T", "F.2020.VFF.1080p.BluRay.AAC.2.0.x264-X")
    assert v.status == "beats_occupant" and v.slot == "COMPAT-01" and "MULTI.VF2 > VFF" in v.reason


def test_vff_against_vfq_coexists():
    v = _eval("F.2020.VFQ.1080p.BluRay.AAC.2.0.x264-T", "F.2020.VFF.1080p.BluRay.AAC.2.0.x264-X")
    assert v.status == "coexist" and v.slot == "COMPAT-01"


def test_lossless_against_lossy_coexists_even_with_worse_language():
    v = _eval("F.2020.VFF.1080p.BluRay.TrueHD.7.1.x265-T", "F.2020.MULTI.VF2.1080p.BluRay.EAC3.5.1.x265-X")
    assert v.status == "coexist" and v.slot == "HCOPT-1080-BD-H265"


def test_hdr_only_against_dv_only_coexists():
    v = _eval("F.2020.MULTI.VF2.2160p.WEB.EAC3.5.1.HDR10.x265-T",
              "F.2020.MULTI.VF2.2160p.WEB.EAC3.5.1.DV.x265-X")
    assert v.status == "coexist" and v.slot == "HCOPT-2160-WR-H265-HDR"


def test_wr_source_order_hdlight_beats_webdl():
    v = _eval("F.2020.MULTI.VF2.1080p.Bluray.HDLight.AAC.2.0.x264-T",
              "F.2020.MULTI.VF2.1080p.WEB-DL.AAC.2.0.x264-X")
    assert v.status == "beats_occupant" and "Bluray.HDLight > WEB-DL" in v.reason


def test_compat_prefers_aac_over_eac3():
    v = _eval("F.2020.MULTI.VF2.1080p.BluRay.AAC.2.0.x264-T", "F.2020.MULTI.VF2.1080p.BluRay.EAC3.2.0.x264-X")
    assert v.status == "beats_occupant" and v.slot == "COMPAT-01"


def test_exact_tie_is_beaten():
    name = "F.2020.MULTI.VF2.1080p.BluRay.AAC.2.0.x264-T"
    v = _eval(name, name.replace("-T", "-X"))
    assert v.status == "beaten" and "plus ancien" in v.reason


def test_beaten_when_occupant_better_in_every_slot():
    v = _eval("F.2020.VFF.1080p.WEB.AAC.2.0.x264-T",
              "F.2020.MULTI.VF2.1080p.BluRay.AAC.2.0.x264-X",
              "F.2020.MULTI.VF2.1080p.WEB.AAC.2.0.x264-Y")
    assert v.status == "beaten" and "battu par" in v.reason


def test_unparsed_remote_counts_as_occupant():
    v = _eval("F.2020.MULTI.VF2.1080p.BluRay.AAC.2.0.x264-T", "F.2020.MULTI.VF2.1080p-X")
    assert v.status != "slot_free" and v.estimated and "slot estimé" in v.reason


def test_special_edition_has_own_slots():
    v = _eval("F.2020.DIRECTORS.CUT.MULTI.VF2.1080p.BluRay.AAC.2.0.x264-T",
              "F.2020.MULTI.VF2.1080p.BluRay.AAC.2.0.x264-X")
    assert v.status == "slot_free"


def test_heavier_webrip_loses_to_webdl():
    local = replace(_f("F.2020.MULTI.VF2.1080p.WEBRip.AAC.2.0.x264-T"), size=5_000_000_000)
    remote = replace(_f("F.2020.MULTI.VF2.1080p.WEB-DL.AAC.2.0.x264-X"), size=4_000_000_000)
    v = evaluate(local, [remote], RULES)
    assert v.status == "beaten" and "WEBRip plus lourd" in v.reason


def test_webrip_size_rule_skipped_without_size():
    v = evaluate(_f("F.2020.MULTI.VF2.1080p.WEBRip.AAC.2.0.x264-T"),
                 [replace(_f("F.2020.MULTI.VF2.1080p.WEB-DL.AAC.2.0.x264-X"), size=1)], RULES)
    assert v.status == "beats_occupant"


def test_verdict_for_uses_torznab_matches_and_facts():
    quality = parse_release_name("Film.2020.MULTI.VF2.1080p.WEB.EAC3.5.1-T")
    facts = {"video_format": "HEVC", "width": 1920, "height": 1080, "hdr_format": None,
             "audio": [{"codec": "E-AC-3", "channels": 6}]}
    match = TorznabRelease(title="Film.2020.VFF.1080p.WEB.EAC3.5.1.x265-X", guid="g", link="l")
    v = verdict_for(quality, facts, [match], RULES)
    assert v.status == "beats_occupant" and "MULTI.VF2 > VFF" in v.reason


def test_rules_for_profile_without_slots_is_none(monkeypatch):
    from nfogen import profile_store

    monkeypatch.setattr(profile_store, "read_profile", lambda name: {"name": name, "rules": {"video": {}}})
    assert slots.rules_for("autre") is None


def test_truefrench_is_vff_not_a_coexistence():
    v = _eval("F.2020.TRUEFRENCH.1080p.BluRay.AAC.2.0.x264-T", "F.2020.VFF.1080p.BluRay.AAC.2.0.x264-X")
    assert v.status == "beaten"


def test_generic_french_never_claims_coexistence():
    v = _eval("F.2020.FRENCH.1080p.BluRay.AAC.2.0.x264-T", "F.2020.VFF.1080p.BluRay.AAC.2.0.x264-X")
    assert v.status == "beaten"
    v = _eval("F.2020.VFQ.1080p.BluRay.AAC.2.0.x264-T", "F.2020.FRENCH.1080p.BluRay.AAC.2.0.x264-X")
    assert v.status == "beaten"


def test_repeated_library_verdicts_are_fast():
    import time

    names = [
        "F.2020.MULTI.VF2.1080p.BluRay.AAC.2.0.x264-A", "F.2020.VFF.2160p.WEB.EAC3.5.1.HDR10.x265-B",
        "F.2020.MULTI.VF2.1080p.Bluray.HDLight.EAC3.5.1.x265-C",
        "F.2020.MULTI.VF2.2160p.UHD.BluRay.Remux.DV.HDR10.TrueHD.7.1.HEVC-D",
    ] * 5
    matches = [TorznabRelease(title=n, guid=n, link="l") for n in names]
    quality = parse_release_name("F.2020.MULTI.VF2.1080p.WEB.EAC3.5.1.x265-T")
    verdict_for(quality, None, matches, slots.rules_for("c411"))  # premier affichage
    rules = slots.rules_for("c411")  # requete suivante : regles relues, nouvel objet
    start = time.perf_counter()
    for _ in range(1265):  # une bibliotheque entiere
        verdict_for(quality, None, matches, rules)
    assert time.perf_counter() - start < 0.5


def test_dts_hd_ma_spellings_are_lossless():
    for audio in ("DTS-HDMA", "DTS-HD.MA", "DTS-HD-MA", "DTSHDMA", "DTS.HD.MA"):
        quality = parse_release_name(f"F.2012.MULTi.TRUEFRENCH.1080p.BluRay.{audio}.x264-FoX")
        assert quality.audio_type_rank == 1, audio


def test_lossless_x264_1080p_has_no_slot():
    v = _eval("Chronicle.2012.MULTi.TRUEFRENCH.1080p.BluRay.DTS-HDMA.x264-FoX",
              "Chronicle.2012.MULTI.VFF.1080p.BluRay.DTS.HD.MA.5.1.x264-FoX")
    assert v.status == "no_slot"
