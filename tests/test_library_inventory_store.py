"""Tests de nfogen.library_inventory_store (persistance de l'inventaire
Bibliotheque -- meme patron que gapscan_results_store.py, mais un fichier
separe : voir docs/superpowers/specs/2026-09-12-library-inventory-cache-design.md)."""
from __future__ import annotations

import threading
from dataclasses import replace

from nfogen.gapscan_library import LibraryItem
from nfogen.quality import ReleaseQuality


def _sample_item() -> LibraryItem:
    return LibraryItem(
        media_type="movie", title="Inception", year=2010, season_number=None,
        imdb_id="tt1375666", tvdb_id=None, tmdb_id="27205",
        genres=["Science-Fiction"], added_at=1700000000.0,
        local_quality=ReleaseQuality(raw="x", resolution=1080, source="BluRay", codec="x264",
                                      languages=["fr"], multi=False, pure=False),
        radarr_movie_id=42, sonarr_series_id=None,
        already_processed=False, last_processed_at=None,
        key="[\"movie\", \"tt1375666\", \"27205\", \"Inception\", 2010]",
        status="covered", checked_at=1700000001.0,
        has_freeleech_alternative=False, has_double_upload_window=False, error=None,
        local_paths=["/media/Inception.mkv"], path_resolved=True, path_error=None,
        tracker_genre=None, team="TEAM", seed_match={"guid": "g1", "release_name": "Inception.2010.TEAM"},
        size_bytes=21474836480,
    )


def test_save_then_load_round_trips():
    from nfogen import library_inventory_store

    item = _sample_item()
    library_inventory_store.save([item], synced_at=1700000123.0)

    loaded = library_inventory_store.load()
    assert loaded is not None
    items, synced_at = loaded
    assert synced_at == 1700000123.0
    assert items == [item]


def test_is_configured_true_when_db_usable():
    from nfogen import library_inventory_store

    assert library_inventory_store.is_configured() is True


def test_load_none_when_never_saved():
    from nfogen import library_inventory_store

    assert library_inventory_store.load() is None


def test_saved_empty_is_not_never_saved():
    from nfogen import library_inventory_store

    library_inventory_store.save([], 12.0)
    assert library_inventory_store.load() == ([], 12.0)


def test_save_replaces_previous_content():
    from nfogen import library_inventory_store

    a = _sample_item()
    b = replace(_sample_item(), title="Autre", key="k2")
    library_inventory_store.save([a], 1.0)
    library_inventory_store.save([b], 2.0)
    assert library_inventory_store.load() == ([b], 2.0)


def test_load_preserves_order():
    from nfogen import library_inventory_store

    items = [replace(_sample_item(), title=f"T{i}", key=f"k{i}") for i in (5, 1, 3, 2, 4)]
    library_inventory_store.save(items, 1.0)
    loaded, _ = library_inventory_store.load()
    assert [i.title for i in loaded] == ["T5", "T1", "T3", "T2", "T4"]


def test_load_during_save_sees_old_or_new():
    from nfogen import library_inventory_store

    base = _sample_item()
    old = [replace(base, title=f"old{i}", key=f"o{i}") for i in range(10)]
    new = [replace(base, title=f"new{i}", key=f"n{i}") for i in range(5000)]
    library_inventory_store.save(old, 1.0)
    stop = threading.Event()
    errors: list[BaseException] = []

    def writer():
        try:
            while not stop.is_set():
                library_inventory_store.save(new, 2.0)
        except BaseException as exc:  # pragma: no cover
            errors.append(exc)

    t = threading.Thread(target=writer)
    t.start()
    try:
        for _ in range(50):
            loaded = library_inventory_store.load()
            assert loaded is not None
            items, ts = loaded
            if ts == 1.0:
                assert [i.title for i in items] == [i.title for i in old]
            else:
                assert ts == 2.0
                assert len(items) == 5000 and items[0].title == "new0"
    finally:
        stop.set()
        t.join()
    assert not errors


def test_noop_when_db_unusable(monkeypatch, tmp_path):
    from nfogen import db, library_inventory_store

    blocker = tmp_path / "regular-file"
    blocker.write_text("x", encoding="utf-8")
    monkeypatch.setenv("NFOGEN_DATA_DIR", str(blocker))
    db.reset_for_tests()

    library_inventory_store.save([_sample_item()], synced_at=1.0)  # ne doit pas lever
    assert library_inventory_store.load() is None
    assert library_inventory_store.is_configured() is False
