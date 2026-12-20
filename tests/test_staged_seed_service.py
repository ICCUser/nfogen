"""Etat des titres mis en scene, verification C411, rattrapage du seed automatique
(nfogen/staged_seed_service.py)."""
from __future__ import annotations

import pytest

from nfogen import gapscan_config_store, stage_seed_job_runner, staged_seed_service, staged_seed_store
from nfogen.qbittorrent_client import QBittorrentError
from nfogen.staged_titles import StagedTitle
from nfogen.torznab_client import TorznabRelease


def _t(name: str, infohash, error=None) -> StagedTitle:
    return StagedTitle(release_name=name, torrent_path=f"/st/{name}.torrent", infohash=infohash,
                       staged_at=10.0, error=error)


TITLES = [
    _t("Seeded.2020.1080p-T", "aaa"), _t("Waiting.2021.1080p-T", "bbb"),
    _t("Broken", None, "Torrent illisible (X)"),
]


class FakeQB:
    def __init__(self, hashes=(), fail=False, states=None):
        self._hashes, self._fail, self._states = hashes, fail, states or {}

    def list_torrents(self):
        if self._fail:
            raise QBittorrentError("qBittorrent injoignable")
        return [
            {"hash": h, **self._states.get(h, {"state": "uploading", "progress": 1.0})} for h in self._hashes
        ]

    def close(self):
        pass


class FakeTracker:
    def __init__(self, releases):
        self.releases, self.calls = releases, []

    def search_movie(self, query=None, imdb_id=None, tmdb_id=None):
        self.calls.append(("movie", query))
        return self.releases

    def search_tv(self, query=None, imdb_id=None, tmdb_id=None, season=None, ep=None):
        self.calls.append(("tv", query))
        return self.releases

    def close(self):
        pass


@pytest.fixture(autouse=True)
def _base(monkeypatch):
    monkeypatch.setattr(staged_seed_service, "_titles", lambda: list(TITLES))
    monkeypatch.setattr(staged_seed_service, "_qbittorrent", lambda: FakeQB(["aaa"]))


def _rel(infohash):
    return TorznabRelease(title="X", guid="g", link="l", infohash=infohash)


def test_overview_states():
    staged_seed_store.record_seeded("aaa", auto=True, at=50.0)
    overview = staged_seed_service.staged_overview()
    items = {i["release_name"]: i for i in overview["items"]}
    assert items["Seeded.2020.1080p-T"]["state"] == "seeding"
    assert items["Seeded.2020.1080p-T"]["seeded_at"] == 50.0 and items["Seeded.2020.1080p-T"]["auto"] is True
    waiting = items["Waiting.2021.1080p-T"]
    assert waiting["state"] == "to_seed" and waiting["on_c411"] is None
    assert items["Broken"]["state"] == "to_seed" and items["Broken"]["error"] == "Torrent illisible (X)"
    assert overview["qbittorrent_error"] is None


def test_overview_qbittorrent_down(monkeypatch):
    monkeypatch.setattr(staged_seed_service, "_qbittorrent", lambda: FakeQB(fail=True))
    overview = staged_seed_service.staged_overview()
    assert all(i["state"] == "to_seed" for i in overview["items"])
    assert overview["qbittorrent_error"] == "qBittorrent injoignable"


def test_overview_qbittorrent_not_configured(monkeypatch):
    monkeypatch.setattr(staged_seed_service, "_qbittorrent", lambda: None)
    assert staged_seed_service.staged_overview()["qbittorrent_error"] == "qBittorrent non configuré."


def test_recheck_marks_online_by_infohash(monkeypatch):
    tracker = FakeTracker([_rel("AAA")])
    monkeypatch.setattr(staged_seed_service, "_tracker", lambda: tracker)
    assert staged_seed_service.recheck_c411(force=True) == 1
    assert tracker.calls == [("movie", "Seeded.2020.1080p-T")]
    assert staged_seed_store.get_all()["aaa"]["on_c411"] is True


def test_recheck_uses_tv_search_for_series(monkeypatch):
    monkeypatch.setattr(staged_seed_service, "_titles", lambda: [_t("Show.S01.1080p-T", "aaa")])
    tracker = FakeTracker([])
    monkeypatch.setattr(staged_seed_service, "_tracker", lambda: tracker)
    staged_seed_service.recheck_c411(force=True)
    assert tracker.calls == [("tv", "Show.S01.1080p-T")]


def test_recheck_ignores_same_name_other_hash(monkeypatch):
    monkeypatch.setattr(staged_seed_service, "_tracker", lambda: FakeTracker([_rel("zzz")]))
    staged_seed_service.recheck_c411(force=True)
    assert staged_seed_store.get_all()["aaa"]["on_c411"] is False


def test_recheck_respects_30_min(monkeypatch):
    staged_seed_store.record_c411("aaa", False, at=1000.0)
    tracker = FakeTracker([])
    monkeypatch.setattr(staged_seed_service, "_tracker", lambda: tracker)
    monkeypatch.setattr(staged_seed_service.time, "time", lambda: 1000.0 + 1799)
    assert staged_seed_service.recheck_c411(force=False) == 0
    monkeypatch.setattr(staged_seed_service.time, "time", lambda: 1000.0 + 1801)
    assert staged_seed_service.recheck_c411(force=False) == 1


def test_recheck_skips_online_and_unseeded(monkeypatch):
    staged_seed_store.record_c411("aaa", True, at=1.0)
    tracker = FakeTracker([])
    monkeypatch.setattr(staged_seed_service, "_tracker", lambda: tracker)
    assert staged_seed_service.recheck_c411(force=True) == 0 and tracker.calls == []


def test_recheck_without_tracker_config(monkeypatch):
    monkeypatch.setattr(staged_seed_service, "_tracker", lambda: None)
    assert staged_seed_service.recheck_c411(force=True) == 0


def test_catch_up_disabled_by_default(monkeypatch):
    seeded = []
    monkeypatch.setattr(stage_seed_job_runner, "seed_one", lambda t, auto: seeded.append(t.release_name))
    monkeypatch.setattr(staged_seed_service, "_tracker", lambda: None)
    staged_seed_service.catch_up()
    assert seeded == []


def test_catch_up_skips_failed_titles(monkeypatch):
    seeded = []
    monkeypatch.setattr(gapscan_config_store, "effective_auto_seed", lambda: True)
    monkeypatch.setattr(
        stage_seed_job_runner, "seed_one", lambda t, auto: seeded.append((t.release_name, auto)),
    )
    monkeypatch.setattr(staged_seed_service, "_tracker", lambda: None)
    monkeypatch.setattr(staged_seed_service, "_titles", lambda: list(TITLES) + [_t("Failed", "ccc")])
    staged_seed_store.record_failure("ccc", "Vérification incomplète")
    staged_seed_service.catch_up()
    assert seeded == [("Waiting.2021.1080p-T", True)]


def test_catch_up_never_raises(monkeypatch):
    monkeypatch.setattr(staged_seed_service, "_titles", lambda: (_ for _ in ()).throw(RuntimeError("x")))
    staged_seed_service.catch_up()


def test_seed_after_commit_finds_title(monkeypatch):
    seeded = []
    monkeypatch.setattr(gapscan_config_store, "effective_auto_seed", lambda: True)
    monkeypatch.setattr(
        stage_seed_job_runner, "seed_one", lambda t, auto: seeded.append((t.release_name, auto)),
    )
    staged_seed_service.seed_after_commit("/st/Waiting.2021.1080p-T.torrent")
    assert seeded == [("Waiting.2021.1080p-T", True)]


def test_seed_after_commit_disabled(monkeypatch):
    seeded = []
    monkeypatch.setattr(stage_seed_job_runner, "seed_one", lambda t, auto: seeded.append(t))
    staged_seed_service.seed_after_commit("/st/Waiting.2021.1080p-T.torrent")
    assert seeded == []


def test_overview_failed_title_stays_to_seed_even_if_paused_in_client(monkeypatch):
    monkeypatch.setattr(staged_seed_service, "_qbittorrent", lambda: FakeQB(["aaa", "bbb"]))
    staged_seed_store.record_failure("bbb", "Vérification qBittorrent incomplète")
    items = {i["release_name"]: i for i in staged_seed_service.staged_overview()["items"]}
    assert items["Waiting.2021.1080p-T"]["state"] == "to_seed"
    assert items["Waiting.2021.1080p-T"]["reason"] == "Vérification qBittorrent incomplète"


def test_seed_after_commit_matches_by_file_name(monkeypatch):
    seeded = []
    monkeypatch.setattr(gapscan_config_store, "effective_auto_seed", lambda: True)
    monkeypatch.setattr(stage_seed_job_runner, "seed_one", lambda t, auto: seeded.append(t.release_name))
    staged_seed_service.seed_after_commit("/st/sub/../Waiting.2021.1080p-T.torrent")
    assert seeded == ["Waiting.2021.1080p-T"]


def test_catch_up_heals_failed_title_running_complete(monkeypatch):
    monkeypatch.setattr(staged_seed_service, "_qbittorrent", lambda: FakeQB(["aaa", "bbb"]))
    monkeypatch.setattr(staged_seed_service, "_tracker", lambda: None)
    staged_seed_store.record_failure("bbb", "Vérification qBittorrent trop longue")
    staged_seed_service.catch_up()
    entry = staged_seed_store.get_all()["bbb"]
    assert entry["reason"] is None and entry["seeded_at"] is not None and entry["auto"] is False
    items = {i["release_name"]: i for i in staged_seed_service.staged_overview()["items"]}
    assert items["Waiting.2021.1080p-T"]["state"] == "seeding"


def test_catch_up_keeps_failure_when_incomplete(monkeypatch):
    qb = FakeQB(["aaa", "bbb"], states={"bbb": {"state": "stoppedDL", "progress": 0.4}})
    monkeypatch.setattr(staged_seed_service, "_qbittorrent", lambda: qb)
    monkeypatch.setattr(staged_seed_service, "_tracker", lambda: None)
    staged_seed_store.record_failure("bbb", "Vérification qBittorrent incomplète")
    staged_seed_service.catch_up()
    assert staged_seed_store.get_all()["bbb"]["reason"] == "Vérification qBittorrent incomplète"


# --------------------------------------------------------------------------- #
# Verdict des titres mis en scene, remplacer, retirer
# --------------------------------------------------------------------------- #
def _gap_result(local_paths, matches, radarr_id=7):
    from nfogen.gapscan import GapResult, GapStatus
    from nfogen.quality import parse_release_name

    return GapResult(
        media_type="movie", title="X", year=2020, season_number=None, imdb_id=None, tmdb_id="1",
        tvdb_id=None, status=GapStatus.COVERED, local_quality=parse_release_name("X.2020.1080p.BluRay-T"),
        c411_matches=matches, local_paths=local_paths, path_resolved=True, radarr_movie_id=radarr_id,
    )


def _sized(name, size, infohash=None):
    return TorznabRelease(title="X.C411.Name-GRP", guid="g1", link="l", size=size, infohash=infohash)


def test_overview_flags_exact_duplicate(monkeypatch):
    titles = [StagedTitle(release_name="Dup.2020-T", torrent_path="/st/Dup.2020-T.torrent", infohash="ddd",
                          staged_at=1.0, error=None, size=4242)]
    monkeypatch.setattr(staged_seed_service, "_titles", lambda: titles)
    monkeypatch.setattr("nfogen.gapscan_runner.results",
                        lambda **k: [_gap_result(["/m/a.mkv"], [_sized("x", 4242)])])
    item = staged_seed_service.staged_overview()["items"][0]
    assert item["block"]["kind"] == "on_tracker"
    assert item["block"]["c411_name"] == "X.C411.Name-GRP"


def test_overview_no_block_when_our_upload_is_online(monkeypatch):
    titles = [StagedTitle(release_name="Mine.2020-T", torrent_path="/st/Mine.2020-T.torrent", infohash="mmm",
                          staged_at=1.0, error=None, size=4242)]
    monkeypatch.setattr(staged_seed_service, "_titles", lambda: titles)
    monkeypatch.setattr("nfogen.gapscan_runner.results",
                        lambda **k: [_gap_result(["/m/a.mkv"], [_sized("x", 4242)])])
    staged_seed_store.record_c411("mmm", True)
    assert staged_seed_service.staged_overview()["items"][0]["block"] is None


def test_seed_all_skips_blocked(monkeypatch):
    titles = [
        StagedTitle(release_name="Dup", torrent_path="/st/Dup.torrent", infohash="ddd", staged_at=1.0,
                    error=None, size=4242),
        StagedTitle(release_name="Ok", torrent_path="/st/Ok.torrent", infohash="ooo", staged_at=1.0,
                    error=None, size=1),
    ]
    monkeypatch.setattr(staged_seed_service, "_titles", lambda: titles)
    monkeypatch.setattr(staged_seed_service, "_qbittorrent", lambda: FakeQB([]))
    monkeypatch.setattr("nfogen.gapscan_runner.results",
                        lambda **k: [_gap_result(["/m/a.mkv"], [_sized("x", 4242)])])
    seeded = []
    monkeypatch.setattr(
        stage_seed_job_runner, "seed_one", lambda t, auto: seeded.append(t.release_name) or "j",
    )
    staged_seed_service.seed_all()
    assert seeded == ["Ok"]


class DeletingQB(FakeQB):
    def __init__(self, hashes):
        super().__init__(hashes)
        self.deleted = []

    def delete(self, torrent_hash):
        self.deleted.append(torrent_hash)


def _stage_real(tmp_path, release):
    import torf

    staging = tmp_path / "staging"
    staging.mkdir(exist_ok=True)
    media = staging / f"{release}.mkv"
    media.write_bytes(b"video")
    t = torf.Torrent(path=str(media), trackers=["http://t/a"], private=True)
    t.generate()
    torrent_path = staging / f"{release}.torrent"
    t.write(str(torrent_path))
    (staging / f"{release}.nfo").write_text("nfo", encoding="utf-8")
    title = StagedTitle(release_name=release, torrent_path=str(torrent_path), infohash=t.infohash.lower(),
                        staged_at=1.0, error=None, size=t.size)
    return staging, media, title


def test_remove_staged_deletes_only_staging_entries(tmp_path, monkeypatch):
    staging, media, title = _stage_real(tmp_path, "Rel.2020-T")
    outside = tmp_path / "library.mkv"
    outside.write_bytes(b"video")
    monkeypatch.setattr(gapscan_config_store, "effective_staging_dir", lambda: str(staging))
    monkeypatch.setattr(staged_seed_service, "_titles", lambda: [title])
    qb = DeletingQB([title.infohash])
    monkeypatch.setattr(staged_seed_service, "_qbittorrent", lambda: qb)

    staged_seed_service.remove_staged(title.infohash)

    assert qb.deleted == [title.infohash]
    assert list(staging.iterdir()) == []
    assert outside.exists()


def test_remove_staged_keeps_files_used_by_c411_torrent(tmp_path, monkeypatch):
    staging, media, title = _stage_real(tmp_path, "Rel.2020-T")
    monkeypatch.setattr(gapscan_config_store, "effective_staging_dir", lambda: str(staging))
    monkeypatch.setattr(staged_seed_service, "_titles", lambda: [title])
    monkeypatch.setattr(staged_seed_service, "_qbittorrent", lambda: DeletingQB([]))

    staged_seed_service.remove_staged(title.infohash, keep=[str(media)])

    assert media.exists()
    assert not (staging / "Rel.2020-T.torrent").exists()


def test_remove_staged_rejects_path_escape(tmp_path, monkeypatch):
    staging = tmp_path / "staging"
    staging.mkdir()
    title = StagedTitle(release_name="../outside", torrent_path=str(staging / "x.torrent"), infohash="eee",
                        staged_at=1.0, error=None)
    monkeypatch.setattr(gapscan_config_store, "effective_staging_dir", lambda: str(staging))
    monkeypatch.setattr(staged_seed_service, "_titles", lambda: [title])
    with pytest.raises(ValueError):
        staged_seed_service.remove_staged("eee")


def test_replace_requires_on_tracker_block(monkeypatch):
    monkeypatch.setattr("nfogen.gapscan_runner.results", lambda **k: [])
    with pytest.raises(ValueError):
        staged_seed_service.replace_with_c411("bbb")


def test_replace_starts_cross_seed(monkeypatch):
    titles = [StagedTitle(release_name="Dup", torrent_path="/st/Dup.torrent", infohash="ddd", staged_at=1.0,
                          error=None, size=4242)]
    monkeypatch.setattr(staged_seed_service, "_titles", lambda: titles)
    monkeypatch.setattr(gapscan_config_store, "effective_staging_dir", lambda: "/staging")
    monkeypatch.setattr(staged_seed_service, "_tracker", lambda: object())
    monkeypatch.setattr("nfogen.gapscan_runner.results",
                        lambda **k: [_gap_result(["/m/a.mkv"], [_sized("x", 4242)])])
    seen = {}

    def fake_start(tracker, qb, guid, local_paths, staging_dir, release_name, on_done=None):
        seen.update(guid=guid, local_paths=local_paths, staging_dir=staging_dir, release_name=release_name)
        return "job-x"

    monkeypatch.setattr("nfogen.seed_match_job_runner.start", fake_start)
    assert staged_seed_service.replace_with_c411("ddd") == "job-x"
    assert seen == {"guid": "g1", "local_paths": ["/m/a.mkv"], "staging_dir": "/staging",
                    "release_name": "X.C411.Name-GRP"}


def test_catch_up_skips_blocked(monkeypatch):
    titles = [
        StagedTitle(release_name="Dup", torrent_path="/st/Dup.torrent", infohash="ddd", staged_at=1.0,
                    error=None, size=4242),
        StagedTitle(release_name="Ok", torrent_path="/st/Ok.torrent", infohash="ooo", staged_at=1.0,
                    error=None, size=1),
    ]
    monkeypatch.setattr(staged_seed_service, "_titles", lambda: titles)
    monkeypatch.setattr(staged_seed_service, "_qbittorrent", lambda: FakeQB([]))
    monkeypatch.setattr(staged_seed_service, "_tracker", lambda: None)
    monkeypatch.setattr(gapscan_config_store, "effective_auto_seed", lambda: True)
    monkeypatch.setattr("nfogen.gapscan_runner.results",
                        lambda **k: [_gap_result(["/m/a.mkv"], [_sized("x", 4242)])])
    seeded = []
    monkeypatch.setattr(stage_seed_job_runner, "seed_one", lambda t, auto: seeded.append(t.release_name))
    staged_seed_service.catch_up()
    assert seeded == ["Ok"]


def test_replace_cleanup_never_removes_when_c411_torrent_is_ours(monkeypatch):
    titles = [StagedTitle(release_name="Dup", torrent_path="/st/Dup.torrent", infohash="ddd", staged_at=1.0,
                          error=None, size=4242)]
    monkeypatch.setattr(staged_seed_service, "_titles", lambda: titles)
    monkeypatch.setattr(gapscan_config_store, "effective_staging_dir", lambda: "/staging")
    monkeypatch.setattr(staged_seed_service, "_tracker", lambda: object())
    monkeypatch.setattr("nfogen.gapscan_runner.results",
                        lambda **k: [_gap_result(["/m/a.mkv"], [_sized("x", 4242)])])
    captured = {}
    monkeypatch.setattr(
        "nfogen.seed_match_job_runner.start",
        lambda *a, on_done=None, **k: captured.setdefault("on_done", on_done) and "job",
    )
    removed = []
    monkeypatch.setattr(staged_seed_service, "remove_staged", lambda h, keep=(): removed.append(h))
    staged_seed_service.replace_with_c411("ddd")

    class SameTorrent:
        infohash = "DDD"
        files = ()

    captured["on_done"](SameTorrent())
    assert removed == []


def _named_result(media_type, title, year=None, season=None):
    from nfogen.gapscan import GapResult, GapStatus
    from nfogen.quality import parse_release_name

    return GapResult(
        media_type=media_type, title=title, year=year, season_number=season, imdb_id=None, tmdb_id=None,
        tvdb_id=None, status=GapStatus.COVERED, local_quality=parse_release_name("X.1080p-T"),
        c411_matches=[], local_paths=[f"/m/{title}.mkv"], path_resolved=True,
    )


def test_result_found_by_name_for_series_without_history():
    results = [
        _named_result("series", "The Last Man on Earth", 2015, 1),
        _named_result("series", "The Last Man on Earth", 2015, 2),
    ]
    found = staged_seed_service._result_for_title(
        "The.Last.Man.On.Earth.S02.VFF.1080p.HDTV.AC3.2.0.x265-SN2P", results,
    )
    assert found is results[1]


def test_result_found_by_name_for_movie_with_accents_and_punctuation():
    results = [_named_result("movie", "FBI : Duo très spécial", 2020), _named_result("movie", "Avatar", 2009)]
    assert staged_seed_service._result_for_title(
        "Avatar.2009.MULTI.VFF.1080p.BluRay.DTS.5.1.x264-LOST", results,
    ) is results[1]
    series = [_named_result("series", "FBI : Duo très spécial", 2019, 1)]
    assert staged_seed_service._result_for_title(
        "FBI.Duo.Tres.Special.S01.MULTI.VFF.1080p.WEB.AC3.5.1.H264-CiELOS", series,
    ) is series[0]


def test_result_by_name_ambiguous_is_none():
    results = [_named_result("movie", "Avatar", 2009), _named_result("movie", "Avatar", 2009)]
    assert staged_seed_service._result_for_title("Avatar.2009.1080p.BluRay-T", results) is None
