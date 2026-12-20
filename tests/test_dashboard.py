import json
import threading
import time
from datetime import datetime, timedelta

import httpx
import pytest

from nfogen import dashboard, db, task_manager, tracker_pacer, upload_history_store

SECRET = "sk-very-secret-123"


def _configure(monkeypatch, *, radarr=True, sonarr=False, qbit=False, tmdb=False, c411=True,
               staging=None):
    cfg = "nfogen.dashboard.gapscan_config_store."
    monkeypatch.setattr(cfg + "effective_radarr",
                        lambda: ("http://radarr.local:7878", SECRET) if radarr else None)
    monkeypatch.setattr(cfg + "effective_sonarr",
                        lambda: ("http://sonarr.local:8989", SECRET) if sonarr else None)
    monkeypatch.setattr(cfg + "effective_qbittorrent",
                        lambda: ("http://qbit.local:8080", "admin", SECRET, True) if qbit else None)
    monkeypatch.setattr(cfg + "effective_tmdb_api_key", lambda: SECRET if tmdb else None)
    monkeypatch.setattr(cfg + "effective_tracker",
                        lambda profile="c411": (SECRET, "https://c411.example") if c411 else None)
    monkeypatch.setattr(cfg + "effective_staging_dir", lambda: staging)
    monkeypatch.setattr("nfogen.dashboard.tracker_profile.effective_min_request_interval",
                        lambda profile: 4.5)


def _transport(monkeypatch, handler):
    calls: list[httpx.Request] = []

    def wrapped(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        return handler(request)

    def factory(**kwargs):
        kwargs.pop("verify", None)
        return httpx.Client(transport=httpx.MockTransport(wrapped), **kwargs)

    monkeypatch.setattr(dashboard, "_client_factory", factory)
    return calls


def _by_id(services):
    return {s["id"]: s for s in services}


def test_services_order_and_unconfigured(monkeypatch):
    _configure(monkeypatch, radarr=False, c411=False)
    _transport(monkeypatch, lambda r: httpx.Response(200))
    services = dashboard.services()
    assert [s["id"] for s in services] == ["radarr", "sonarr", "qbittorrent", "c411", "tmdb"]
    assert all(s["state"] == "unconfigured" and s["detail"] == "Non configuré" for s in services)


def test_radarr_ok_sends_key_header_and_never_contacts_c411(monkeypatch):
    _configure(monkeypatch)
    calls = _transport(monkeypatch, lambda r: httpx.Response(200, json={"version": "5"}))
    services = _by_id(dashboard.services())
    assert services["radarr"]["state"] == "ok"
    assert [str(c.url) for c in calls] == ["http://radarr.local:7878/api/v3/system/status"]
    assert calls[0].headers["X-Api-Key"] == SECRET
    assert services["c411"]["state"] == "ok"
    assert services["c411"]["detail"] == "1 requête / 4,5 s"


@pytest.mark.parametrize(
    ("handler", "expected"),
    [
        (lambda r: httpx.Response(401), "Clé refusée (HTTP 401)"),
        (lambda r: httpx.Response(403), "Accès refusé (HTTP 403)"),
        (lambda r: httpx.Response(502), "Erreur HTTP 502"),
        (lambda r: (_ for _ in ()).throw(httpx.ConnectError("refused", request=r)), "Injoignable"),
        (lambda r: (_ for _ in ()).throw(httpx.ReadTimeout("slow", request=r)), "Délai dépassé"),
    ],
)
def test_errors_become_short_sentences_without_secrets(monkeypatch, handler, expected):
    _configure(monkeypatch)
    _transport(monkeypatch, handler)
    radarr = _by_id(dashboard.services())["radarr"]
    assert radarr["state"] == "error"
    assert radarr["detail"] == expected
    dumped = json.dumps(radarr)
    assert SECRET not in dumped and "radarr.local" not in dumped


def test_qbittorrent_refused_credentials(monkeypatch):
    _configure(monkeypatch, radarr=False, qbit=True)
    _transport(monkeypatch, lambda r: httpx.Response(200, text="Fails."))
    assert _by_id(dashboard.services())["qbittorrent"]["detail"] == "Identifiants refusés"


def test_qbittorrent_ok_shows_version(monkeypatch):
    _configure(monkeypatch, radarr=False, qbit=True)

    def handler(r):
        if r.url.path.endswith("/auth/login"):
            return httpx.Response(200, text="Ok.")
        return httpx.Response(200, text="v4.6.5")

    _transport(monkeypatch, handler)
    qbit = _by_id(dashboard.services())["qbittorrent"]
    assert (qbit["state"], qbit["detail"]) == ("ok", "OK · v4.6.5")


def test_network_checks_are_cached_for_a_minute(monkeypatch):
    _configure(monkeypatch)
    calls = _transport(monkeypatch, lambda r: httpx.Response(200))
    dashboard.services()
    dashboard.services()
    assert len(calls) == 1
    monkeypatch.setattr(dashboard, "CACHE_SECONDS", 0.0)
    dashboard.services()
    assert len(calls) == 2


def test_concurrent_requests_share_one_check(monkeypatch):
    _configure(monkeypatch)
    gate = threading.Event()

    def slow(r):
        gate.wait(timeout=5)
        return httpx.Response(200)

    calls = _transport(monkeypatch, slow)
    threads = [threading.Thread(target=dashboard.services) for _ in range(3)]
    for t in threads:
        t.start()
    time.sleep(0.2)
    gate.set()
    for t in threads:
        t.join(timeout=5)
    assert len(calls) == 1


def test_c411_paused_and_slowed(monkeypatch):
    _configure(monkeypatch, radarr=False)
    _transport(monkeypatch, lambda r: httpx.Response(200))
    pacer = tracker_pacer.for_profile("c411", 4.5)
    pacer.report("rate_limited", 120)
    c411 = _by_id(dashboard.services())["c411"]
    assert c411["state"] == "degraded"
    assert c411["detail"].startswith("En pause jusqu'à ") and c411["detail"].endswith("(limite atteinte)")


def test_stats_counts_history_and_tasks(monkeypatch):
    _configure(monkeypatch, radarr=False)
    now = time.time()
    day = 86400
    upload_history_store.record(("movie", 1), kind="sent", release_name="A", at=now - 1 * day)
    upload_history_store.record(("movie", 1), kind="committed", release_name="A", at=now - 1 * day)
    upload_history_store.record(("movie", 2), kind="sent", release_name="B", at=now - 2 * day)
    upload_history_store.record(("movie", 3), kind="sent", release_name="C", at=now - 9 * day)
    upload_history_store.record(("movie", 4), kind="sent", release_name="D", at=now - 30 * day)
    upload_history_store.record(("movie", 4), kind="seeding", release_name="D", at=now - 30 * day)

    with task_manager.track("commit", "ok"):
        pass
    with pytest.raises(RuntimeError):
        with task_manager.track("commit", "ko"):
            raise RuntimeError("boom")

    monkeypatch.setattr(
        "nfogen.staged_seed_service.staged_overview",
        lambda: {"items": [{"state": "to_seed"}, {"state": "to_seed"}, {"state": "seeding"}],
                 "qbittorrent_error": None},
    )
    st = dashboard.stats(now=now)
    assert st["sent_7d"] == 2
    assert st["sent_prev_7d"] == 1
    assert st["committed_7d"] == 1
    assert st["commit_success_7d"] == {"done": 1, "failed": 1}
    assert st["seed_queue"] == 2  # titres mis en scene "A seeder"
    assert st["gapscan_missing"] is None and st["gapscan_saved_at"] is None
    per_day = st["sent_per_day"]
    assert len(per_day) == 14
    assert per_day[-1]["date"] == datetime.fromtimestamp(now).date().isoformat()
    assert per_day[0]["date"] == (datetime.fromtimestamp(now).date() - timedelta(days=13)).isoformat()
    assert sum(d["count"] for d in per_day) == 3


def test_storage_reports_disk_and_db(monkeypatch, tmp_path):
    staging = tmp_path / "staging"
    staging.mkdir()
    _configure(monkeypatch, staging=str(staging))
    db.connect()
    st = dashboard.storage()
    assert st["staging_dir_configured"] and st["staging_dir_exists"]
    assert st["staging_free"] > 0 and st["staging_total"] >= st["staging_free"]
    assert st["db_bytes"] > 0


def test_storage_without_staging(monkeypatch, tmp_path):
    _configure(monkeypatch, staging=str(tmp_path / "missing"))
    st = dashboard.storage()
    assert st["staging_dir_configured"] and not st["staging_dir_exists"]
    assert st["staging_free"] is None


def test_recent_errors_and_task_counts():
    for i in range(7):
        with pytest.raises(RuntimeError):
            with task_manager.track("commit", f"err{i}"):
                raise RuntimeError(f"echec {i} apikey={SECRET}")
    with task_manager.track("integrity", "fine"):
        pass
    gate = threading.Event()
    task_manager.submit("commit", "running", lambda h: gate.wait(5), queue="commit")
    task_manager.submit("commit", "waiting", lambda h: None, queue="commit")
    try:
        tasks, errors = dashboard.tasks_and_errors()
        assert tasks == {"running": 1, "queued": 1}
        assert len(errors) == 5
        assert errors[0]["title"] == "err6"
        assert SECRET not in json.dumps(errors)
    finally:
        gate.set()


def test_dashboard_route(monkeypatch):
    from fastapi.testclient import TestClient

    from nfogen.api import app

    _configure(monkeypatch, radarr=False, c411=False)
    body = TestClient(app).get("/dashboard").json()
    assert set(body) == {"version", "started_at", "generated_at", "services", "stats",
                         "storage", "tasks", "recent_errors", "webhooks"}
    assert body["version"] == "3.3.1"


def test_http_client_request_lines_are_never_logged():
    """httpx ecrit l'URL complete (cles en parametre) en INFO."""
    import logging

    import nfogen.api  # noqa: F401 -- configure la journalisation

    assert logging.getLogger("httpx").getEffectiveLevel() >= logging.WARNING


def test_library_count_uses_french_thousands_separator(monkeypatch):
    _configure(monkeypatch)
    _transport(monkeypatch, lambda r: httpx.Response(200))
    monkeypatch.setattr(dashboard, "_library_counts", lambda: {"movie": 1240, "series": 3})
    assert _by_id(dashboard.services())["radarr"]["detail"] == "OK · 1 240 films"


def test_tmdb_read_token_checked_with_bearer_header(monkeypatch):
    token = "eyJhbGciOiJIUzI1NiJ9.eyJhdWQiOiJ4In0.c2ln"
    _configure(monkeypatch, radarr=False, tmdb=True)
    monkeypatch.setattr("nfogen.dashboard.gapscan_config_store.effective_tmdb_api_key", lambda: token)
    calls = _transport(monkeypatch, lambda r: httpx.Response(200))
    assert _by_id(dashboard.services())["tmdb"]["state"] == "ok"
    assert calls[0].headers["Authorization"] == f"Bearer {token}"
    assert "api_key" not in calls[0].url.params


def test_build_includes_last_webhook_per_source(monkeypatch):
    from nfogen import arr_webhook

    monkeypatch.setattr(dashboard, "services", lambda: [])
    arr_webhook.receive("radarr", {"eventType": "Test"}, now=1_700_000_000.0)
    out = dashboard.build()
    assert out["webhooks"]["radarr"] == {"at": 1_700_000_000.0, "event": "Test"}
    assert out["webhooks"]["sonarr"] is None


def _gap(title, status, name, matches=(), media_type="movie"):
    from nfogen.gapscan import GapResult
    from nfogen.quality import parse_release_name
    from nfogen.torznab_client import TorznabRelease

    return GapResult(
        media_type=media_type, title=title, year=2020, season_number=None, imdb_id=None, tmdb_id=None,
        tvdb_id=None, status=status, local_quality=parse_release_name(name),
        c411_matches=[TorznabRelease(title=m, guid=m, link="l") for m in matches],
    )


def test_gapscan_missing_counts_upload_verdicts(monkeypatch):
    from nfogen import gapscan_results_store
    from nfogen.gapscan import GapStatus

    _configure(monkeypatch, radarr=False)
    x264 = "F.2020.MULTI.VF2.1080p.BluRay.AAC.2.0.x264-T"
    remux = "F.2020.MULTI.VF2.2160p.UHD.BluRay.Remux.DV.HDR10.TrueHD.7.1.HEVC-X"
    gapscan_results_store.save([
        _gap("free", GapStatus.COVERED, x264, [remux]),
        _gap("free2", GapStatus.COVERED, x264.replace("F.", "G."), [remux]),
        _gap("same", GapStatus.COVERED, x264, [x264.replace("-T", "-Y")]),
        _gap("720", GapStatus.ABSENT, "F.2020.MULTI.720p.WEB.AAC.2.0.x264-T"),
        _gap("err", GapStatus.ERROR, x264),
    ])
    assert dashboard.stats()["gapscan_missing"] == 2


def test_gapscan_missing_music_keeps_raw_rule(monkeypatch):
    from nfogen import gapscan_results_store
    from nfogen.gapscan import GapStatus

    _configure(monkeypatch, radarr=False)
    gapscan_results_store.save([_gap("album", GapStatus.ABSENT, "Artist.Album.2020", media_type="music")])
    assert dashboard.stats()["gapscan_missing"] == 1
