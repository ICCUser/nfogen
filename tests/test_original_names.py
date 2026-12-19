"""Nom de fichier d'origine d'un fichier *arr (nfogen/original_names.py)."""
from __future__ import annotations

from nfogen.original_names import original_name


def test_original_name_prefers_original_file_path():
    found = original_name(
        "Film (2008) Bluray-1080p.mkv",
        "Film.2008.Dl/Film.2008.MULTI.1080p.BluRay.x264-T.mkv",
        "Scene.Name-T",
    )
    assert found == "Film.2008.MULTI.1080p.BluRay.x264-T.mkv"


def test_original_name_accepts_backslashes():
    assert original_name("a.mkv", "Dl\\Film.2008.1080p-T.MKV", None) == "Film.2008.1080p-T.MKV"


def test_original_name_scene_name_plus_ext():
    assert original_name("Film (2008).mkv", None, "Film.2008.MULTI.1080p.BluRay.x264-T") == (
        "Film.2008.MULTI.1080p.BluRay.x264-T.mkv"
    )


def test_original_name_scene_name_no_double_ext():
    assert original_name("Film (2008).mkv", None, "Film.2008.1080p-T.mkv") == "Film.2008.1080p-T.mkv"


def test_original_name_unknown():
    assert original_name("Film (2008).mkv", None, None) is None
    assert original_name("Film (2008).mkv", "", "  ") is None


def test_original_name_rejects_unsafe():
    assert original_name("a.mkv", "..", None) is None
    assert original_name("a.mkv", "dir/..", None) is None
    assert original_name("a.mkv", "Film.2008.1080p-T.mp4", None) is None
    assert original_name("a.mkv", None, "../evil") is None
    assert original_name("a.mkv", None, "a/b") is None
