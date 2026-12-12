"""Tests de nfogen.mediainfo_scan_runner (analyse MediaInfo de la
bibliotheque en tache de fond). Les tests pilotent le runner pas a pas
(`step()`), sans thread : l'analyse elle-meme est simulee."""
from __future__ import annotations

import os
from pathlib import Path
from typing import Optional

import pytest

from nfogen import (
    library_inventory_store,
    library_sync_runner,
    mediainfo_cache,
    mediainfo_scan_runner,
    task_manager,
)
from nfogen.gapscan_library import LibraryItem
from nfogen.mediainfo_cache import Fingerprint
from nfogen.quality import ReleaseQuality
from nfogen.radarr_client import RadarrError

runner = mediainfo_scan_runner


def _item(key: str, paths: list[str], added_at: Optional[float] = None, resolved: bool = True) -> LibraryItem:
    return LibraryItem(
        media_type="movie", title=key, year=2000, season_number=None,
        imdb_id=None, tvdb_id=None, tmdb_id=None, genres=[], added_at=added_at,
        local_quality=ReleaseQuality(raw="x"), radarr_movie_id=1, sonarr_series_id=None,
        already_processed=False, last_processed_at=None, key=key,
        local_paths=paths, path_resolved=resolved,
    )


def _file(tmp_path: Path, name: str) -> str:
    p = tmp_path / "lib" / name
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_bytes(b"data-" + name.encode())
    return str(p)


class _Recorder:
    """Analyse simulee : enregistre (nom, force) et remplit le cache."""

    def __init__(self, fail_on: tuple[str, ...] = ()) -> None:
        self.calls: list[tuple[str, bool]] = []
        self.fail_on = fail_on

    def __call__(self, path: Path, *, force: bool = False, background: bool = False, need_text: bool = False):
        assert background is True
        assert need_text is False  # le .nfo est produit a la preparation d'un upload, pas en fond
        self.calls.append((Path(path).name, force))
        if Path(path).name in self.fail_on:
            raise RuntimeError("analyse impossible")
        fp = mediainfo_cache.fingerprint_of(Path(path))
        mediainfo_cache.store(str(path), fp, scan_mode="quick", xml="<x/>", text="T", summary={}, facts={})
        return mediainfo_cache.lookup(str(path), fp)

    @property
    def names(self) -> list[str]:
        return [n for n, _ in self.calls]


@pytest.fixture
def rec(monkeypatch):
    r = _Recorder()
    monkeypatch.setattr(runner, "_analyze", r)
    return r


def _drain(max_steps: int = 50) -> None:
    for _ in range(max_steps):
        if runner.step() in ("idle", "paused"):
            return


def test_files_from_library_skips_unresolved_items():
    items = [_item("a", ["/x/a.mkv", "/x/a2.mkv"]), _item("b", ["/x/b.mkv"], resolved=False)]
    assert [f.path for f in runner.files_from_library(items)] == ["/x/a.mkv", "/x/a2.mkv"]


def test_on_library_synced_enqueues_unanalyzed_newest_first(tmp_path, rec):
    old, new = _file(tmp_path, "old.mkv"), _file(tmp_path, "new.mkv")
    undated = _file(tmp_path, "undated.mkv")
    runner.on_library_synced([_item("o", [old], 100.0), _item("u", [undated]), _item("n", [new], 200.0)])
    _drain()
    assert rec.names == ["new.mkv", "old.mkv", "undated.mkv"]


def test_on_library_synced_skips_analyzed_and_error_entries(tmp_path, rec):
    done, failed = _file(tmp_path, "done.mkv"), _file(tmp_path, "failed.mkv")
    todo = _file(tmp_path, "todo.mkv")
    mediainfo_cache.store(done, mediainfo_cache.fingerprint_of(Path(done)), scan_mode="quick", xml="<x/>",
                          text="T", summary={})
    mediainfo_cache.mark_error(failed, mediainfo_cache.fingerprint_of(Path(failed)), "echec")
    runner.on_library_synced([_item("d", [done]), _item("f", [failed]), _item("t", [todo])])
    _drain()
    assert rec.names == ["todo.mkv"]


def test_on_library_synced_prunes_missing_paths(tmp_path, rec):
    gone = "/disparu/ancien.mkv"
    mediainfo_cache.store(gone, Fingerprint("ancien.mkv", 1, 1), scan_mode="quick", xml="<x/>",
                          text="T", summary={})
    runner.on_library_synced([_item("a", [_file(tmp_path, "a.mkv")])])
    assert mediainfo_cache.states_for_paths([gone]) == {}


def test_failed_sync_does_not_prune(monkeypatch):
    mediainfo_cache.store("/lib/garde.mkv", Fingerprint("garde.mkv", 1, 1), scan_mode="quick", xml="<x/>",
                          text="T", summary={})

    class _FailingRadarr:
        def __init__(self, *a, **k):
            pass

        def list_movie_files(self):
            raise RadarrError("Radarr injoignable")

        def close(self):
            pass

    monkeypatch.setenv("NFOGEN_RADARR_URL", "http://radarr.local")
    monkeypatch.setenv("NFOGEN_RADARR_API_KEY", "y")
    monkeypatch.setattr(library_sync_runner, "RadarrClient", _FailingRadarr)
    assert library_sync_runner.sync_now() is None
    assert mediainfo_cache.states_for_paths(["/lib/garde.mkv"]) == {"/lib/garde.mkv": "analyzed"}


def test_successful_sync_feeds_the_runner(monkeypatch):
    seen: list = []
    monkeypatch.setattr(runner, "on_library_synced", lambda items: seen.append(items))

    class _Radarr:
        def __init__(self, *a, **k):
            pass

        def list_movie_files(self):
            return []

        def close(self):
            pass

    monkeypatch.setenv("NFOGEN_RADARR_URL", "http://radarr.local")
    monkeypatch.setenv("NFOGEN_RADARR_API_KEY", "y")
    monkeypatch.setattr(library_sync_runner, "RadarrClient", _Radarr)
    assert library_sync_runner.sync_now() is not None
    assert seen == [[]]


def test_runner_failure_never_breaks_the_sync(monkeypatch):
    def boom(items):
        raise RuntimeError("bug runner")

    monkeypatch.setattr(runner, "on_library_synced", boom)

    class _Radarr:
        def __init__(self, *a, **k):
            pass

        def list_movie_files(self):
            return []

        def close(self):
            pass

    monkeypatch.setenv("NFOGEN_RADARR_URL", "http://radarr.local")
    monkeypatch.setenv("NFOGEN_RADARR_API_KEY", "y")
    monkeypatch.setattr(library_sync_runner, "RadarrClient", _Radarr)
    assert library_sync_runner.sync_now() == []


def test_priority_requests_run_before_library_backlog(tmp_path, rec):
    a, b, c = _file(tmp_path, "a.mkv"), _file(tmp_path, "b.mkv"), _file(tmp_path, "c.mkv")
    items = [_item("ka", [a], 300.0), _item("kb", [b], 200.0), _item("kc", [c], 100.0)]
    library_inventory_store.save(items, 1.0)
    runner.on_library_synced(items)
    assert runner.request(["kc"]) == 1
    _drain()
    assert rec.names == ["c.mkv", "a.mkv", "b.mkv"]


def test_request_forces_reanalysis_of_valid_entry(tmp_path, rec):
    a = _file(tmp_path, "a.mkv")
    mediainfo_cache.store(a, mediainfo_cache.fingerprint_of(Path(a)), scan_mode="quick", xml="<x/>",
                          text="T", summary={}, facts={})
    library_inventory_store.save([_item("ka", [a])], 1.0)
    assert runner.request(["ka", "inconnue"]) == 1
    _drain()
    assert rec.calls == [("a.mkv", True)]


def test_waits_while_preview_task_running(tmp_path, rec):
    runner.on_library_synced([_item("a", [_file(tmp_path, "a.mkv")])])
    with task_manager.track("upload_preview", "Aperçu"):
        assert runner.step() == "paused"
        assert runner.status()["pause_reason"] == "busy"
        assert rec.calls == []
    _drain()
    assert rec.names == ["a.mkv"]


def test_waits_while_foreground_analysis_active(tmp_path, rec):
    runner.on_library_synced([_item("a", [_file(tmp_path, "a.mkv")])])
    with mediainfo_cache.foreground():
        assert runner.step() == "paused"
    assert rec.calls == []


def test_manual_pause_persists_and_blocks(tmp_path, rec):
    runner.on_library_synced([_item("a", [_file(tmp_path, "a.mkv")])])
    runner.set_paused(True)
    assert runner.step() == "paused"
    st = runner.status()
    assert st["state"] == "paused"
    assert st["pause_reason"] == "manual"
    assert mediainfo_cache.is_paused() is True
    runner.set_paused(False)
    _drain()
    assert rec.names == ["a.mkv"]


def test_error_does_not_stop_the_queue(tmp_path, monkeypatch):
    r = _Recorder(fail_on=("bad.mkv",))
    monkeypatch.setattr(runner, "_analyze", r)
    runner.on_library_synced([
        _item("b", [_file(tmp_path, "bad.mkv")], 2.0), _item("g", [_file(tmp_path, "good.mkv")], 1.0),
    ])
    _drain()
    assert r.names == ["bad.mkv", "good.mkv"]


def test_missing_file_is_skipped_without_analysis(tmp_path, rec):
    runner.on_library_synced([_item("a", [str(tmp_path / "absent.mkv")])])
    _drain()
    assert rec.calls == []


def test_same_file_under_another_path_is_adopted(tmp_path, rec):
    import shutil

    a = _file(tmp_path, "a.mkv")
    twin = tmp_path / "autre" / "a.mkv"
    twin.parent.mkdir()
    shutil.copy2(a, twin)  # meme nom, taille et date : meme empreinte
    mediainfo_cache.store(str(twin), mediainfo_cache.fingerprint_of(twin), scan_mode="quick",
                          xml="<x/>", text="T", summary={})
    runner.on_library_synced([_item("a", [a]), _item("t", [str(twin)])])
    _drain()
    assert rec.calls == []
    assert mediainfo_cache.states_for_paths([a]) == {a: "analyzed"}


def test_revalidation_requeues_stale_file(tmp_path, rec, monkeypatch):
    a = _file(tmp_path, "a.mkv")
    mediainfo_cache.store(a, mediainfo_cache.fingerprint_of(Path(a)), scan_mode="quick", xml="<x/>",
                          text="T", summary={}, facts={})
    st = os.stat(a)
    os.utime(a, ns=(st.st_atime_ns, st.st_mtime_ns + 10_000_000_000))
    monkeypatch.setattr(runner, "_REVALIDATE_AFTER_SECONDS", -1.0)
    assert runner.step() == "revalidated"
    assert mediainfo_cache.states_for_paths([a]) == {a: "stale"}
    _drain()
    assert rec.names == ["a.mkv"]


def test_recently_checked_files_are_not_revalidated(tmp_path, rec):
    a = _file(tmp_path, "a.mkv")
    mediainfo_cache.store(a, mediainfo_cache.fingerprint_of(Path(a)), scan_mode="quick", xml="<x/>",
                          text="T", summary={}, facts={})
    assert runner.step() == "idle"


def test_batch_task_opens_and_closes(tmp_path, rec):
    runner.on_library_synced([_item("a", [_file(tmp_path, "a.mkv")]), _item("b", [_file(tmp_path, "b.mkv")])])
    runner.step()
    active = task_manager.list_tasks()["active"]
    assert [t["kind"] for t in active] == ["mediainfo_scan"]
    assert runner.status()["batch_total"] == 2
    _drain()
    tasks = task_manager.list_tasks()
    assert tasks["active"] == []
    assert [t["kind"] for t in tasks["recent"]] == ["mediainfo_scan"]
    assert tasks["recent"][0]["state"] == "done"


def test_status_idle_by_default():
    st = runner.status()
    assert st["state"] == "idle"
    assert st["queued"] == 0
    assert st["current"] is None


def test_files_from_library_uses_mapped_paths_of_unscanned_items():
    item = _item("a", [], resolved=False)
    item.file_paths = ["/mnt/films/a.mkv"]
    assert [f.path for f in runner.files_from_library([item])] == ["/mnt/films/a.mkv"]


def test_prioritize_moves_backlog_paths_to_front_unforced(tmp_path):
    a, b, c = (_file(tmp_path, n) for n in ("a.mkv", "b.mkv", "c.mkv"))
    runner.on_library_synced([_item("a", [a], 3.0), _item("b", [b], 2.0), _item("c", [c], 1.0)])
    assert runner.prioritize([c, "/absent.mkv"]) == 1
    assert runner._pop() == (c, False)  # en tete, sans forcer
    assert runner._pop() == (a, False)


def test_prioritize_ignores_already_analyzed(tmp_path):
    c = _file(tmp_path, "c.mkv")
    fp = mediainfo_cache.fingerprint_of(Path(c))
    mediainfo_cache.store(c, fp, scan_mode="quick", xml="<x/>", text="T", summary={})
    runner.on_library_synced([_item("c", [c])])
    assert runner.prioritize([c]) == 0
    assert runner._pop() is None


def test_runner_backfills_facts_from_xml_without_reading_file(tmp_path, monkeypatch):
    from nfogen import extract

    c = _file(tmp_path, "c.mkv")
    fp = mediainfo_cache.fingerprint_of(Path(c))
    mediainfo_cache.store(c, fp, scan_mode="quick", xml="<stored/>", text="T", summary={})
    os.remove(c)  # aucune lecture du fichier n'est possible
    seen: list[str] = []
    monkeypatch.setattr(extract, "facts_from_xml", lambda xml, path: seen.append(xml) or {"from": xml})
    assert runner.step() == "facts"
    assert seen == ["<stored/>"]
    assert mediainfo_cache.facts_for_paths([c]) == {c: {"from": "<stored/>"}}
    assert runner.step() == "idle"


def test_facts_backfill_does_not_wait_between_batches():
    """Le rattrapage des faits (XML seulement, sans lecture de fichier) enchaine
    ses lots sans l'attente d'inactivite d'une minute."""
    assert runner._wait_after("facts") is None
    assert runner._wait_after("analyzed") is None
    assert runner._wait_after("idle") == runner._IDLE_WAIT_SECONDS


def _restart() -> None:
    """Comme un redemarrage du service : la memoire du runner est perdue."""
    runner.reset_for_tests()
    runner.restore_requests()


def test_analyse_requests_survive_a_restart(tmp_path, rec):
    a, c = _file(tmp_path, "a.mkv"), _file(tmp_path, "c.mkv")
    items = [_item("ka", [a], 300.0), _item("kc", [c], 100.0)]
    library_inventory_store.save(items, 1.0)
    assert runner.request(["kc"]) == 1
    _restart()
    runner.on_library_synced(items)
    _drain()
    assert rec.calls[0] == ("c.mkv", True)


def test_finished_requests_are_not_replayed_after_a_restart(tmp_path, rec):
    c = _file(tmp_path, "c.mkv")
    items = [_item("kc", [c], 100.0)]
    library_inventory_store.save(items, 1.0)
    runner.request(["kc"])
    _drain()
    _restart()
    _drain()
    assert rec.calls == [("c.mkv", True)]
