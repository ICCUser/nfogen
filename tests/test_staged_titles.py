"""Titres mis en scene, lus depuis le dossier de mise en scene (nfogen/staged_titles.py)."""
from __future__ import annotations

import os

import torf

from nfogen.staged_titles import list_staged


def _make_torrent(staging, release: str, content_name: str) -> str:
    content = staging / content_name
    content.write_bytes(b"x" * 40_000)
    torrent = torf.Torrent(path=str(content), trackers=["http://tracker.invalid/announce"], private=True)
    torrent.generate()
    out = staging / f"{release}.torrent"
    torrent.write(str(out))
    return torrent.infohash


def test_list_staged_reads_release_and_infohash(tmp_path):
    infohash = _make_torrent(tmp_path, "Film.2020.MULTI.1080p.BluRay.x265-T", "Original.Download.mkv")
    titles = list_staged(str(tmp_path))
    assert len(titles) == 1
    title = titles[0]
    assert title.release_name == "Film.2020.MULTI.1080p.BluRay.x265-T"
    assert title.infohash == infohash.lower() and title.error is None
    assert title.torrent_path == str(tmp_path / "Film.2020.MULTI.1080p.BluRay.x265-T.torrent")


def test_list_staged_sorted_newest_first(tmp_path):
    _make_torrent(tmp_path, "Old", "a.mkv")
    _make_torrent(tmp_path, "New", "b.mkv")
    os.utime(tmp_path / "Old.torrent", (1_000_000, 1_000_000))
    assert [t.release_name for t in list_staged(str(tmp_path))] == ["New", "Old"]


def test_list_staged_ignores_subfolders(tmp_path):
    sub = tmp_path / "Pack"
    sub.mkdir()
    _make_torrent(sub, "Inside", "c.mkv")
    assert list_staged(str(tmp_path)) == []


def test_list_staged_unreadable_torrent(tmp_path):
    (tmp_path / "Broken.torrent").write_bytes(b"not bencode")
    titles = list_staged(str(tmp_path))
    assert len(titles) == 1
    assert titles[0].release_name == "Broken" and titles[0].infohash is None
    assert titles[0].error.startswith("Torrent illisible (")


def test_list_staged_missing_dir(tmp_path):
    assert list_staged(str(tmp_path / "absent")) == []
