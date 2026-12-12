"""Tests de nfogen.arr_webhook (messages Radarr/Sonarr : lecture,
regroupement d'une rafale, synchro Bibliotheque puis priorite d'analyse)."""
from __future__ import annotations

import pytest

from nfogen import arr_webhook, gapscan_config_store


class _Sync:
    def __init__(self, result=("ok",)) -> None:
        self.calls: list[bool] = []
        self.result = result

    def __call__(self, *, wait: bool = False):
        self.calls.append(wait)
        return None if self.result is None else list(self.result)


@pytest.fixture
def sync(monkeypatch):
    s = _Sync()
    monkeypatch.setattr(arr_webhook, "_sync", s)
    return s


@pytest.fixture
def prioritized(monkeypatch):
    calls: list[list[str]] = []
    monkeypatch.setattr(arr_webhook, "_prioritize", lambda paths: calls.append(list(paths)) or len(paths))
    return calls


@pytest.fixture(autouse=True)
def _no_mappings(monkeypatch):
    monkeypatch.setattr(gapscan_config_store, "effective_radarr_path_mappings", lambda: {})
    monkeypatch.setattr(gapscan_config_store, "effective_sonarr_path_mappings", lambda: {})


def _episode(n: int) -> dict:
    return {"eventType": "Download", "series": {"path": "/tv/Show"},
            "episodeFile": {"path": f"/tv/Show/Season 01/Show.S01E{n:02d}.mkv"}}


def test_radarr_download_paths_mapped_and_queued(monkeypatch, sync, prioritized):
    monkeypatch.setattr(gapscan_config_store, "effective_radarr_path_mappings",
                        lambda: {"/movies": "/mnt/films"})
    payload = {"eventType": "Download", "isUpgrade": False,
               "movie": {"folderPath": "/movies/A (2020)"},
               "movieFile": {"path": "/movies/A (2020)/a.mkv", "relativePath": "a.mkv"}}
    assert arr_webhook.receive("radarr", payload, now=0.0) == "queued"
    assert arr_webhook.step(now=5.0) == "waiting"
    assert arr_webhook.step(now=10.0) == "synced"
    assert sync.calls == [True]  # attend une synchro deja en cours
    assert prioritized == [["/mnt/films/A (2020)/a.mkv"]]


def test_burst_of_ten_episodes_gives_one_sync(sync, prioritized):
    for i in range(10):
        arr_webhook.receive("sonarr", _episode(i + 1), now=i * 0.5)
    assert arr_webhook.step(now=10.0) == "waiting"  # dernier message a 4,5 s
    assert arr_webhook.step(now=14.5) == "synced"
    assert arr_webhook.step(now=100.0) == "idle"
    assert len(sync.calls) == 1
    assert len(prioritized[0]) == 10


def test_continuous_flow_syncs_at_max_delay(sync, prioritized):
    for t in range(0, 60, 5):
        arr_webhook.receive("sonarr", _episode(t), now=float(t))
        assert arr_webhook.step(now=float(t)) == "waiting"
    assert arr_webhook.step(now=60.0) == "synced"


def test_message_during_sync_arms_next_one(monkeypatch, prioritized):
    def sync_receiving(*, wait=False):
        arr_webhook.receive("sonarr", _episode(2), now=11.0)
        return ["ok"]
    monkeypatch.setattr(arr_webhook, "_sync", sync_receiving)
    arr_webhook.receive("sonarr", _episode(1), now=0.0)
    assert arr_webhook.step(now=10.0) == "synced"
    assert arr_webhook.step(now=21.0) == "synced"  # le message recu pendant la synchro n'est pas perdu
    assert [len(p) for p in prioritized] == [1, 1]


def test_test_event_recorded_without_sync(sync):
    assert arr_webhook.receive("sonarr", {"eventType": "Test"}, now=1.0) == "test"
    assert arr_webhook.step(now=100.0) == "idle"
    last = arr_webhook.last_received()
    assert last["sonarr"] == {"at": 1.0, "event": "Test"}
    assert last["radarr"] is None
    assert sync.calls == []


@pytest.mark.parametrize("payload", [None, [], "x", 3, {}, {"eventType": 5}, {"eventType": "Grab"},
                                     {"eventType": "Health", "message": "x"}])
def test_unknown_and_malformed_payloads_ignored(payload, sync):
    assert arr_webhook.receive("radarr", payload, now=0.0) == "ignored"
    assert arr_webhook.step(now=100.0) == "idle"


def test_download_without_paths_still_syncs(sync, prioritized):
    payload = {"eventType": "Download", "movieFile": None, "movie": None}
    assert arr_webhook.receive("radarr", payload, now=0.0) == "queued"
    assert arr_webhook.step(now=10.0) == "synced"
    assert prioritized == []  # rien a prioriser


def test_delete_and_rename_events_trigger_sync(sync):
    for event in ("Rename", "MovieFileDelete", "MovieDelete", "MovieAdded"):
        assert arr_webhook.receive("radarr", {"eventType": event}, now=0.0) == "queued"
    for event in ("SeriesAdd", "SeriesDelete", "EpisodeFileDelete", "ImportComplete"):
        assert arr_webhook.receive("sonarr", {"eventType": event}, now=0.0) == "queued"


def test_file_paths_variants():
    assert arr_webhook.file_paths(
        {"episodeFiles": [{"path": "/tv/S/a.mkv"}, {"path": "/tv/S/b.mkv"}, None, {"path": 3}]}
    ) == ["/tv/S/a.mkv", "/tv/S/b.mkv"]
    assert arr_webhook.file_paths(
        {"movie": {"folderPath": "/movies/A"}, "movieFile": {"relativePath": "a.mkv"}}
    ) == ["/movies/A/a.mkv"]
    assert arr_webhook.file_paths(
        {"series": {"path": "/tv/S/"}, "episodeFile": {"relativePath": "Season 01/e.mkv"}}
    ) == ["/tv/S/Season 01/e.mkv"]
    assert arr_webhook.file_paths({"movieFile": "nope", "episodeFiles": "nope"}) == []


def test_failed_sync_drops_paths_and_reports(monkeypatch, prioritized):
    monkeypatch.setattr(arr_webhook, "_sync", _Sync(result=None))
    arr_webhook.receive("radarr", {"eventType": "Download", "movieFile": {"path": "/m/a.mkv"}}, now=0.0)
    assert arr_webhook.step(now=10.0) == "failed"
    assert prioritized == []
    assert arr_webhook.step(now=100.0) == "idle"


def test_last_received_survives_memory_reset(sync):
    arr_webhook.receive("radarr", {"eventType": "Download"}, now=42.0)
    arr_webhook.reset_for_tests()
    assert arr_webhook.last_received()["radarr"] == {"at": 42.0, "event": "Download"}


def test_unknown_source_rejected():
    with pytest.raises(ValueError):
        arr_webhook.receive("lidarr", {"eventType": "Test"})
