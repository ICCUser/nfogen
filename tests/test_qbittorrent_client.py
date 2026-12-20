"""Tests de nfogen.qbittorrent_client (transport HTTP mocke, aucun reseau
reel). L'API qBittorrent v2 renvoie le texte brut "Ok." sur succes (login
et add_torrent) -- jamais verifie par ce projet avant ce sous-projet,
voir la spec, "Points a verifier"."""
from __future__ import annotations

import httpx
import pytest

from nfogen.qbittorrent_client import QBittorrentClient, QBittorrentError


def _client(handler) -> QBittorrentClient:
    return QBittorrentClient(
        base_url="http://qbittorrent.local:8080",
        username="admin",
        password="adminadmin",
        http_client=httpx.Client(transport=httpx.MockTransport(handler)),
    )


def test_add_torrent_logs_in_then_adds():
    calls = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request.url.path)
        if request.url.path == "/api/v2/auth/login":
            assert b"username=admin" in request.content
            assert b"password=adminadmin" in request.content
            return httpx.Response(200, text="Ok.")
        assert request.url.path == "/api/v2/torrents/add"
        return httpx.Response(200, text="Ok.")

    client = _client(handler)
    client.add_torrent(b"torrent bytes", "/data/staging", filename="Release.torrent")

    assert calls == ["/api/v2/auth/login", "/api/v2/torrents/add"]


def test_add_torrent_sends_savepath_and_file_content():
    captured: dict = {}

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/v2/auth/login":
            return httpx.Response(200, text="Ok.")
        captured["content"] = request.content
        return httpx.Response(200, text="Ok.")

    client = _client(handler)
    client.add_torrent(b"torrent bytes", "/data/staging", filename="Release.torrent")

    assert b"/data/staging" in captured["content"]
    assert b"torrent bytes" in captured["content"]
    assert b"Release.torrent" in captured["content"]


def test_login_failure_raises_qbittorrent_error():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, text="Fails.")

    client = _client(handler)
    with pytest.raises(QBittorrentError, match="[Aa]uthentification"):
        client.add_torrent(b"x", "/data/staging")


def test_add_failure_raises_qbittorrent_error():
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/v2/auth/login":
            return httpx.Response(200, text="Ok.")
        return httpx.Response(200, text="Fails.")

    client = _client(handler)
    with pytest.raises(QBittorrentError, match="refus"):
        client.add_torrent(b"x", "/data/staging")


def test_wraps_http_errors():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(503, text="down")

    client = _client(handler)
    with pytest.raises(QBittorrentError, match="[ée]chou"):
        client.add_torrent(b"x", "/data/staging")


def test_requires_base_url_username_and_password():
    with pytest.raises(QBittorrentError):
        QBittorrentClient(base_url="", username="a", password="b")
    with pytest.raises(QBittorrentError):
        QBittorrentClient(base_url="http://x", username="", password="b")
    with pytest.raises(QBittorrentError):
        QBittorrentClient(base_url="http://x", username="a", password="")


def test_verify_ssl_defaults_to_true_when_building_its_own_http_client(monkeypatch):
    """Certificat auto-signe frequent sur
    un WebUI qBittorrent en HTTPS local -- verification TLS active par
    defaut, l'utilisateur doit explicitement l'assouplir pour SON
    instance (voir gapscan_config_store.effective_qbittorrent())."""
    captured: dict = {}
    real_client = httpx.Client

    def fake_client(*args, **kwargs):
        captured["verify"] = kwargs.get("verify")
        return real_client(*args, **kwargs)

    monkeypatch.setattr(httpx, "Client", fake_client)
    QBittorrentClient(base_url="http://x", username="a", password="b")
    assert captured["verify"] is True


def test_verify_ssl_false_disables_certificate_verification(monkeypatch):
    captured: dict = {}
    real_client = httpx.Client

    def fake_client(*args, **kwargs):
        captured["verify"] = kwargs.get("verify")
        return real_client(*args, **kwargs)

    monkeypatch.setattr(httpx, "Client", fake_client)
    QBittorrentClient(base_url="http://x", username="a", password="b", verify_ssl=False)
    assert captured["verify"] is False


# --------------------------------------------------------------------------- #
# list_torrents (voir ce qui est
# actuellement en seed via qBittorrent).
# --------------------------------------------------------------------------- #
TORRENTS_INFO = [
    {
        "name": "Movie.2020.1080p.x264-TEAM", "size": 4294967296, "progress": 1.0,
        "ratio": 1.42, "state": "uploading", "upspeed": 512000, "added_on": 1700000000,
    },
]


def test_list_torrents_logs_in_then_lists():
    calls = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request.url.path)
        if request.url.path == "/api/v2/auth/login":
            return httpx.Response(200, text="Ok.")
        assert request.url.path == "/api/v2/torrents/info"
        return httpx.Response(200, json=TORRENTS_INFO)

    client = _client(handler)
    torrents = client.list_torrents()

    assert calls == ["/api/v2/auth/login", "/api/v2/torrents/info"]
    assert torrents == TORRENTS_INFO


def test_list_torrents_login_failure_raises_qbittorrent_error():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, text="Fails.")

    client = _client(handler)
    with pytest.raises(QBittorrentError, match="[Aa]uthentification"):
        client.list_torrents()


def test_list_torrents_wraps_http_errors():
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/v2/auth/login":
            return httpx.Response(200, text="Ok.")
        return httpx.Response(503, text="down")

    client = _client(handler)
    with pytest.raises(QBittorrentError, match="[ée]chou"):
        client.list_torrents()


# --------------------------------------------------------------------------- #
# paused/tags sur add_torrent, resume() (seed d'une release C411 deja possedee, sans re-upload)
# --------------------------------------------------------------------------- #
def test_add_torrent_sends_paused_and_tags_when_given():
    captured: dict = {}

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/v2/auth/login":
            return httpx.Response(200, text="Ok.")
        captured["content"] = request.content
        return httpx.Response(200, text="Ok.")

    client = _client(handler)
    client.add_torrent(b"x", "/data/staging", paused=True, tags="NFOGEN")

    assert b'name="paused"' in captured["content"]
    assert b'name="stopped"' in captured["content"]  # qBittorrent >= 5 ignore "paused"
    assert b"true" in captured["content"]
    assert b"NFOGEN" in captured["content"]


def test_add_torrent_omits_paused_and_tags_by_default():
    captured: dict = {}

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/v2/auth/login":
            return httpx.Response(200, text="Ok.")
        captured["content"] = request.content
        return httpx.Response(200, text="Ok.")

    client = _client(handler)
    client.add_torrent(b"x", "/data/staging")

    assert b"paused" not in captured["content"]
    assert b"stopped" not in captured["content"]
    assert b"tags" not in captured["content"]


def test_resume_logs_in_then_posts_hash():
    calls = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append((request.url.path, request.content))
        if request.url.path == "/api/v2/auth/login":
            return httpx.Response(200, text="Ok.")
        return httpx.Response(200, text="")

    client = _client(handler)
    client.resume("abc123")

    assert calls[0][0] == "/api/v2/auth/login"
    assert calls[1][0] == "/api/v2/torrents/start"  # qBittorrent >= 5
    assert b"abc123" in calls[1][1]


def test_resume_falls_back_to_v4_endpoint():
    calls = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request.url.path)
        if request.url.path == "/api/v2/auth/login":
            return httpx.Response(200, text="Ok.")
        if request.url.path == "/api/v2/torrents/start":
            return httpx.Response(404)
        return httpx.Response(200, text="")

    _client(handler).resume("abc123")
    assert calls[1:] == ["/api/v2/torrents/start", "/api/v2/torrents/resume"]


def test_resume_wraps_http_errors():
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/v2/auth/login":
            return httpx.Response(200, text="Ok.")
        return httpx.Response(500, text="boom")

    client = _client(handler)
    with pytest.raises(QBittorrentError, match="[Rr]eprise"):
        client.resume("abc123")


def test_delete_keeps_files():
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/v2/auth/login":
            return httpx.Response(200, text="Ok.")
        seen["path"], seen["body"] = request.url.path, request.content
        return httpx.Response(200, text="")

    _client(handler).delete("abc123")
    assert seen["path"] == "/api/v2/torrents/delete"
    assert b"hashes=abc123" in seen["body"] and b"deleteFiles=false" in seen["body"]


def test_recheck_posts_hash():
    calls = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append((request.url.path, request.content))
        if request.url.path == "/api/v2/auth/login":
            return httpx.Response(200, text="Ok.")
        return httpx.Response(200, text="")

    _client(handler).recheck("abc123")
    assert calls[1][0] == "/api/v2/torrents/recheck" and b"abc123" in calls[1][1]
