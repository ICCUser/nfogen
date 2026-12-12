"""Extraction video via le cache MediaInfo (nfogen.extract + nfogen.mediainfo_cache).

Les analyses sont simulees (fixture `fake_mediainfo`) sur de VRAIS fichiers
de `tmp_path`, pour que l'empreinte (nom, taille, date) soit reelle. Un test
final compare, avec libmediainfo et ffmpeg, la sortie servie par le cache a
celle d'une analyse directe."""
from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path
from typing import Any, Optional

import pytest

from nfogen import db, extract, mediainfo_cache


class _Track:
    def __init__(self, track_type: str, **attrs: Any) -> None:
        self.track_type = track_type
        for key, value in attrs.items():
            setattr(self, key, value)

    def __getattr__(self, name: str) -> Optional[Any]:
        return None


class _MI:
    def __init__(self, tracks: list[_Track]) -> None:
        self.tracks = tracks


def _complete() -> _MI:
    return _MI([
        _Track("General", duration=5400000),
        _Track("Video", bit_rate=8_000_000, frame_rate="23.976", height=1080, width=1920, format="HEVC"),
        _Track("Audio", language="fr", format="E-AC-3"),
    ])


def _missing_bit_rate() -> _MI:
    return _MI([_Track("Video", bit_rate=None, frame_rate="24.000", height=1080, width=1920, format="AVC")])


def _video(tmp_path: Path, name: str = "Film.2024.mkv") -> Path:
    p = tmp_path / "lib" / name
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_bytes(b"video-bytes")
    return p


def test_second_metadata_call_does_not_parse_again(tmp_path, fake_mediainfo):
    fake = fake_mediainfo(quick=_complete())
    mkv = _video(tmp_path)
    first = extract.extract_video_metadata(mkv)
    n = len(fake.calls)
    second = extract.extract_video_metadata(mkv)
    assert second == first
    assert len(fake.calls) == n


def test_text_then_metadata_share_one_analysis(tmp_path, fake_mediainfo):
    fake = fake_mediainfo(quick=_complete())
    mkv = _video(tmp_path)
    extract.extract_video_text(mkv)
    n = len(fake.calls)
    meta = extract.extract_video_metadata(mkv)
    assert meta["video_bit_rate"] == 8_000_000
    assert len(fake.calls) == n


def test_staged_copy_reuses_source_analysis(tmp_path, fake_mediainfo):
    fake = fake_mediainfo(quick=_complete())
    mkv = _video(tmp_path)
    extract.extract_video_metadata(mkv)
    staged = tmp_path / "staging" / mkv.name
    staged.parent.mkdir()
    shutil.copy2(mkv, staged)
    xml_before = len(fake.speeds("xml"))
    extract.extract_video_text(staged)
    extract.extract_video_metadata(staged)
    assert len(fake.speeds("xml")) == xml_before  # aucune nouvelle analyse
    assert len(fake.speeds("text")) == 1  # .nfo produit une fois, a la demande


def test_modified_file_is_reanalyzed(tmp_path, fake_mediainfo):
    fake = fake_mediainfo(quick=_complete())
    mkv = _video(tmp_path)
    extract.extract_video_metadata(mkv)
    n = len(fake.calls)
    st = os.stat(mkv)
    os.utime(mkv, ns=(st.st_atime_ns, st.st_mtime_ns + 10_000_000_000))
    extract.extract_video_metadata(mkv)
    assert len(fake.calls) > n


def test_complete_name_reduced_on_read_for_each_path(tmp_path, fake_mediainfo):
    fake_mediainfo(
        quick=_complete(), text="General\nComplete name : /secret/dir/orig.mkv\nFormat : Matroska\n"
    )
    mkv = _video(tmp_path)
    text = extract.extract_video_text(mkv)
    assert "Complete name : Film.2024.mkv" in text
    assert "/secret/dir" not in text
    again = extract.extract_video_text(mkv)
    assert again == text


def test_cache_stores_raw_text(tmp_path, fake_mediainfo):
    fake_mediainfo(quick=_complete(), text="General\r\nComplete name : /secret/orig.mkv\r\n")
    mkv = _video(tmp_path)
    extract.extract_video_text(mkv)
    entry = mediainfo_cache.lookup(str(mkv), mediainfo_cache.fingerprint_of(mkv))
    assert entry is not None
    assert "/secret/orig.mkv" in entry.text  # reduit a la lecture seulement


def test_works_without_database(tmp_path, fake_mediainfo, monkeypatch):
    fake = fake_mediainfo(quick=_complete())
    monkeypatch.setattr(db, "is_available", lambda: False)
    mkv = _video(tmp_path)
    a = extract.extract_video_metadata(mkv)
    n = len(fake.calls)
    b = extract.extract_video_metadata(mkv)
    assert a == b
    assert len(fake.calls) == 2 * n


def test_force_reanalyzes(tmp_path, fake_mediainfo):
    fake = fake_mediainfo(quick=_complete())
    mkv = _video(tmp_path)
    extract.analyze_file(mkv)
    n = len(fake.calls)
    entry = extract.analyze_file(mkv, force=True)
    assert entry is not None
    assert len(fake.calls) == 2 * n


def test_escalation_is_kept_and_cached(tmp_path, fake_mediainfo):
    fake = fake_mediainfo(quick=_missing_bit_rate(), full=_complete())
    mkv = _video(tmp_path)
    meta = extract.extract_video_metadata(mkv)
    assert meta["video_bit_rate"] == 8_000_000
    assert fake.speeds("xml") == [0.5, 1.0]
    entry = mediainfo_cache.lookup(str(mkv), mediainfo_cache.fingerprint_of(mkv))
    assert entry.scan_mode == "full"


def test_parse_failure_records_error_and_raises(tmp_path, monkeypatch):
    def boom(path, parse_speed):
        raise RuntimeError("libmediainfo a echoue")

    monkeypatch.setattr(extract, "_parse_xml", boom)
    mkv = _video(tmp_path)
    with pytest.raises(RuntimeError):
        extract.extract_video_metadata(mkv)
    assert mediainfo_cache.states_for_paths([str(mkv)]) == {str(mkv): "error"}
    row = db.connect().execute("SELECT error FROM mediainfo_cache").fetchone()
    assert str(tmp_path) not in row[0]


def test_full_text_bypasses_cache(tmp_path, fake_mediainfo):
    fake = fake_mediainfo(quick=_complete())
    mkv = _video(tmp_path)
    extract.extract_video_text(mkv, full=True)
    extract.extract_video_text(mkv, full=True)
    assert len(fake.speeds("text")) == 2


def test_missing_file_bypasses_cache(tmp_path, fake_mediainfo):
    fake_mediainfo(quick=_complete())
    meta = extract.extract_video_metadata(tmp_path / "absent.mkv")
    assert meta["video_bit_rate"] == 8_000_000
    assert mediainfo_cache.states_for_paths([str(tmp_path / "absent.mkv")]) == {}


def test_foreground_analysis_is_flagged(tmp_path, fake_mediainfo, monkeypatch):
    fake_mediainfo(quick=_complete())
    seen: list[bool] = []
    real = extract._parse_xml

    def spy(path, speed):
        seen.append(mediainfo_cache.foreground_active())
        return real(path, speed)

    monkeypatch.setattr(extract, "_parse_xml", spy)
    mkv = _video(tmp_path)
    extract.analyze_file(mkv)
    assert seen and all(seen)
    seen.clear()
    extract.analyze_file(mkv, force=True, background=True)
    assert seen and not any(seen)
    assert mediainfo_cache.foreground_active() is False


def test_summary_columns_filled(tmp_path, fake_mediainfo):
    fake_mediainfo(quick=_complete())
    mkv = _video(tmp_path)
    extract.extract_video_metadata(mkv)
    row = db.connect().execute(
        "SELECT video_height, video_format, audio_formats, audio_languages, duration_ms FROM mediainfo_cache"
    ).fetchone()
    assert tuple(row) == (1080, "HEVC", '["E-AC-3"]', '["fr"]', 5400000)


HAS_FFMPEG = shutil.which("ffmpeg") is not None
try:
    from pymediainfo import MediaInfo

    HAS_MEDIAINFO = MediaInfo.can_parse()
except Exception:
    HAS_MEDIAINFO = False


@pytest.mark.skipif(not (HAS_FFMPEG and HAS_MEDIAINFO), reason="ffmpeg/libmediainfo requis")
def test_cached_output_identical_to_direct_analysis(tmp_path):
    from pymediainfo import MediaInfo

    src = tmp_path / "lib" / "Clip.2024.mkv"
    src.parent.mkdir()
    subprocess.run(
        ["ffmpeg", "-hide_banner", "-loglevel", "error", "-f", "lavfi",
         "-i", "testsrc=duration=1:size=320x240:rate=24", "-f", "lavfi",
         "-i", "sine=frequency=440:duration=1", "-c:v", "libx264", "-pix_fmt", "yuv420p",
         "-c:a", "aac", "-metadata:s:a:0", "language=fre", str(src)], check=True,
    )
    quick = MediaInfo.parse(str(src), parse_speed=0.5)
    speed = 1.0 if extract._needs_full_scan(quick) else 0.5
    direct_mi = quick if speed == 0.5 else MediaInfo.parse(str(src), parse_speed=1.0)
    direct_text = MediaInfo.parse(str(src), output="", full=False, parse_speed=speed)
    direct_text = direct_text.replace("\r\n", "\n").strip("\n") + "\n"
    direct_text = extract._COMPLETE_NAME_RE.sub(lambda m: f"{m.group(1)}{src.name}", direct_text, count=1)
    direct_meta = extract._metadata_from_mediainfo(direct_mi, src)

    for _ in range(2):  # 1er appel : analyse ; 2e : cache
        assert extract.extract_video_text(src) == direct_text
        assert extract.extract_video_metadata(src) == direct_meta

    staged = tmp_path / "staging" / src.name
    staged.parent.mkdir()
    shutil.copy2(src, staged)
    assert extract.extract_video_text(staged) == direct_text


def test_metadata_alone_does_not_produce_text(tmp_path, fake_mediainfo):
    fake = fake_mediainfo(quick=_missing_bit_rate(), full=_complete())
    mkv = _video(tmp_path)
    extract.extract_video_metadata(mkv)
    assert fake.speeds("xml") == [0.5, 1.0]
    assert fake.speeds("text") == []  # une seule lecture complete, comme avant le cache


def test_text_after_metadata_parses_text_only_once(tmp_path, fake_mediainfo):
    fake = fake_mediainfo(quick=_missing_bit_rate(), full=_complete())
    mkv = _video(tmp_path)
    extract.extract_video_metadata(mkv)
    extract.extract_video_text(mkv)
    extract.extract_video_text(mkv)
    assert fake.speeds("xml") == [0.5, 1.0]  # pas de nouvelle analyse XML
    assert fake.speeds("text") == [1.0]  # meme vitesse que l'analyse retenue


def test_staged_copy_text_completes_source_entry(tmp_path, fake_mediainfo):
    fake = fake_mediainfo(quick=_complete())
    mkv = _video(tmp_path)
    extract.extract_video_metadata(mkv)
    staged = tmp_path / "staging" / mkv.name
    staged.parent.mkdir()
    shutil.copy2(mkv, staged)
    extract.extract_video_text(staged)
    extract.extract_video_text(mkv)
    assert fake.speeds("text") == [0.5]


def test_background_analysis_includes_text(tmp_path, fake_mediainfo):
    fake = fake_mediainfo(quick=_complete())
    mkv = _video(tmp_path)
    extract.analyze_file(mkv, background=True, need_text=True)
    extract.extract_video_text(mkv)
    assert fake.speeds("text") == [0.5]


def _rich() -> _MI:
    return _MI([
        _Track("General", duration=5400000),
        _Track("Video", bit_rate=4_500_000, frame_rate="23.976", height=800, width=1920, format="HEVC",
               writing_library="x265 - core 199", encoding_settings="crf=20",
               hdr_format="Dolby Vision, Version 1.0, Profile 8.1", hdr_format_profile="dvhe.08.06"),
        _Track("Audio", language="fr", format="E-AC-3", channel_s=6),
        _Track("Audio", language=None, format="AAC", channel_s="2"),
        _Track("Text", language="fr", forced="Yes"),
        _Track("Text", language="en", forced="No"),
    ])


def test_analyze_file_stores_facts(tmp_path, fake_mediainfo):
    fake_mediainfo(quick=_rich())
    mkv = _video(tmp_path)
    extract.extract_video_metadata(mkv)
    facts = mediainfo_cache.facts_for_paths([str(mkv)])[str(mkv)]
    assert facts == {
        "video_format": "HEVC", "width": 1920, "height": 800, "video_bit_rate": 4_500_000,
        "encoder": "x265 - core 199", "reencoded": True, "container": "MKV",
        "hdr_format": "Dolby Vision, Version 1.0, Profile 8.1", "dv_profile": 8,
        "overall_bit_rate": None,
        "audio": [{"language": "fr", "channels": 6, "codec": "E-AC-3", "bit_rate": None},
                  {"language": None, "channels": 2, "codec": "AAC", "bit_rate": None}],
        "subtitles": [{"language": "fr", "forced": True}, {"language": "en", "forced": False}],
    }


def test_facts_without_dv_or_video(tmp_path):
    facts = extract.facts_from_mediainfo(_MI([_Track("Audio", language="en", format="AAC")]), Path("x.mp4"))
    assert facts["dv_profile"] is None
    assert facts["video_format"] is None and facts["width"] is None
    assert facts["container"] == "MP4"
    assert facts["audio"] == [{"language": "en", "channels": None, "codec": "AAC", "bit_rate": None}]


def test_facts_for_paths_skips_error_and_stale(tmp_path):
    fp = mediainfo_cache.Fingerprint("a.mkv", 1, 1)
    for p in ("/ok.mkv", "/err.mkv", "/stale.mkv"):
        mediainfo_cache.store(p, fp, scan_mode="quick", xml="<x/>", text=None, summary={}, facts={"k": p})
    mediainfo_cache.mark_error("/err.mkv", fp, "boom")
    mediainfo_cache.mark_checked("/stale.mkv", stale=True)
    out = mediainfo_cache.facts_for_paths(["/ok.mkv", "/err.mkv", "/stale.mkv", "/absent.mkv"])
    assert out == {"/ok.mkv": {"k": "/ok.mkv"}}


def test_facts_missing_listed_and_set():
    fp = mediainfo_cache.Fingerprint("a.mkv", 1, 1)
    mediainfo_cache.store("/old.mkv", fp, scan_mode="quick", xml="<x/>", text=None, summary={})
    assert mediainfo_cache.facts_for_paths(["/old.mkv"]) == {"/old.mkv": None}
    assert mediainfo_cache.paths_missing_facts(10) == ["/old.mkv"]
    mediainfo_cache.set_facts("/old.mkv", {"k": 1})
    assert mediainfo_cache.paths_missing_facts(10) == []
    assert mediainfo_cache.facts_for_paths(["/old.mkv"]) == {"/old.mkv": {"k": 1}}


def _partial_quick() -> _MI:
    return _MI([
        _Track("General", duration=2_575_978, overall_bit_rate=3_901_434),
        _Track("Video", bit_rate=None, frame_rate="23.976", height=1080, width=1920, format="HEVC"),
        _Track("Audio", language="fr", format="AAC", channel_s=2, bit_rate=None),
        _Track("Audio", language="en", format="AC-3", channel_s=6, bit_rate=384_000),
    ])


def test_background_never_reads_the_whole_file(tmp_path, fake_mediainfo):
    fake = fake_mediainfo(quick=_partial_quick(), full=_complete())
    mkv = _video(tmp_path)
    entry = extract.analyze_file(mkv, background=True)
    assert fake.speeds("xml") == [0.5]
    assert entry.scan_mode == "partial"
    extract.analyze_file(mkv, background=True)
    assert fake.speeds("xml") == [0.5]  # deja en cache


def test_requested_background_analysis_still_reads_the_whole_file(tmp_path, fake_mediainfo):
    fake = fake_mediainfo(quick=_partial_quick(), full=_complete())
    mkv = _video(tmp_path)
    entry = extract.analyze_file(mkv, force=True, background=True)
    assert fake.speeds("xml") == [0.5, 1.0]
    assert entry.scan_mode == "full"


def test_foreground_completes_a_partial_analysis(tmp_path, fake_mediainfo):
    fake = fake_mediainfo(quick=_partial_quick(), full=_complete())
    mkv = _video(tmp_path)
    extract.analyze_file(mkv, background=True)
    meta = extract.extract_video_metadata(mkv)
    assert meta["video_bit_rate"] == 8_000_000
    assert fake.speeds("xml") == [0.5, 1.0]  # directement l'analyse complete
    entry = mediainfo_cache.lookup(str(mkv), mediainfo_cache.fingerprint_of(mkv))
    assert entry.scan_mode == "full"
    text = extract.extract_video_text(mkv)
    assert text and fake.speeds("text") == [1.0]


def test_partial_facts_keep_total_and_audio_bit_rates(tmp_path, fake_mediainfo):
    fake_mediainfo(quick=_partial_quick(), full=_complete())
    mkv = _video(tmp_path)
    extract.analyze_file(mkv, background=True)
    facts = mediainfo_cache.facts_for_paths([str(mkv)])[str(mkv)]
    assert facts["video_bit_rate"] is None
    assert facts["overall_bit_rate"] == 3_901_434
    assert [a["bit_rate"] for a in facts["audio"]] == [None, 384_000]
