"""Tests de nfogen.c411_upload_client (AUTOMATION.md, sous-projet 5).
Client DELIBEREMENT specifique a C411 (pas de standard partage comme
Torznab, voir decision 4) -- verification anti-doublon dans cette tache,
creation/mise a jour de brouillon dans la Tache 10."""
from __future__ import annotations

import base64
import json

import httpx
import pytest

from nfogen.c411_upload_client import C411UploadClient, C411UploadError


def _client_with_handler(handler) -> C411UploadClient:
    return C411UploadClient(
        api_key="test-key", http_client=httpx.Client(transport=httpx.MockTransport(handler))
    )


def test_check_duplicates_returns_existing_releases():
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/api/torrents/by-tmdb"
        assert request.url.params.get("tmdbId") == "27205"
        assert request.url.params.get("tmdbType") == "movie"
        assert request.headers.get("authorization") == "Bearer test-key"
        return httpx.Response(200, json={
            "tmdbId": 27205, "tmdbType": "movie", "count": 1,
            "releases": [{"id": 48213, "name": "Inception", "infoHash": "abc123"}],
        })

    client = _client_with_handler(handler)
    releases = client.check_duplicates(27205, "movie")

    assert len(releases) == 1
    assert releases[0]["name"] == "Inception"


def test_check_duplicates_empty_when_no_release_exists():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"tmdbId": 1, "tmdbType": "tv", "count": 0, "releases": []})

    client = _client_with_handler(handler)
    assert client.check_duplicates(1, "tv") == []


def test_check_duplicates_raises_on_http_error():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(500, text="boom")

    client = _client_with_handler(handler)
    with pytest.raises(C411UploadError, match="[Dd]oublon"):
        client.check_duplicates(1, "movie")


def test_error_message_never_contains_the_api_key():
    secret_key = "25a31a6e545d4f8bf244ce44f717aac2064bfa26895297df1e5e430bf9b1c203"

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(520, text="")

    client = C411UploadClient(
        api_key=secret_key, http_client=httpx.Client(transport=httpx.MockTransport(handler))
    )
    with pytest.raises(C411UploadError) as excinfo:
        client.check_duplicates(1, "movie")

    assert secret_key not in str(excinfo.value)


def test_client_requires_api_key():
    with pytest.raises(C411UploadError, match="[Cc]l[eé]"):
        C411UploadClient(api_key="")


def test_create_draft_sends_flat_filename_and_data_fields():
    """Format confirme en conditions reelles (2026-09-06) : le corps
    ENVOYE utilise des champs plats `torrentFileName`/`torrentFileData`
    et `nfoFileName`/`nfoFileData` (chaine de nom + chaine base64
    separement, pas un objet imbrique) -- verifie en creant un vrai
    brouillon avec exactement ce format et en constatant `torrentFile`
    bien rempli a la relecture (`GET /api/user/drafts/{id}`, qui
    restructure ces champs plats en objet `{name, data}` -- asymetrie
    lecture/ecriture jamais documentee)."""
    captured: dict = {}

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/api/user/drafts"
        assert request.method == "POST"
        captured["body"] = json.loads(request.content)
        return httpx.Response(201, json={"id": 555, "url": "https://c411.org/user/drafts/555"})

    client = _client_with_handler(handler)
    result = client.create_draft(
        torrent_bytes=b"torrent-bytes",
        nfo_bytes=b"nfo-bytes",
        torrent_filename="Inception.2010.MULTI.VFF.2160p.BluRay.x265-TEAM.torrent",
        nfo_filename="Inception.2010.MULTI.VFF.2160p.BluRay.x265-TEAM.nfo",
        title="Inception.2010.MULTI.VFF.2160p.BluRay.x265-TEAM",
        description="[h2]Synopsis[/h2]...",
        category_id=1,
        subcategory_id=6,
        options={"1": [4], "2": 10},
    )

    assert result == {"id": 555, "url": "https://c411.org/user/drafts/555"}
    body = captured["body"]
    assert body["name"] == "Inception.2010.MULTI.VFF.2160p.BluRay.x265-TEAM"
    assert body["title"] == "Inception.2010.MULTI.VFF.2160p.BluRay.x265-TEAM"
    assert body["categoryId"] == 1
    assert body["subcategoryId"] == 6
    assert body["options"] == {"1": [4], "2": 10}
    assert body["descriptionFormat"] == "standard"
    assert body["torrentFileName"] == "Inception.2010.MULTI.VFF.2160p.BluRay.x265-TEAM.torrent"
    assert base64.b64decode(body["torrentFileData"]) == b"torrent-bytes"
    assert body["nfoFileName"] == "Inception.2010.MULTI.VFF.2160p.BluRay.x265-TEAM.nfo"
    assert base64.b64decode(body["nfoFileData"]) == b"nfo-bytes"
    assert "torrent" not in body
    assert "nfo" not in body
    assert "torrentFile" not in body
    assert "nfoFile" not in body


def test_create_draft_includes_optional_fields_when_given():
    captured: dict = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured["body"] = json.loads(request.content)
        return httpx.Response(201, json={"id": 555, "url": "https://c411.org/user/drafts/555"})

    client = _client_with_handler(handler)
    client.create_draft(
        torrent_bytes=b"t", nfo_bytes=b"n", torrent_filename="X.torrent", nfo_filename="X.nfo",
        title="X", description="X" * 20, category_id=1, subcategory_id=6, options={},
        uploader_note="Note test", tmdb_data={"id": 27205, "type": "movie"},
    )

    assert captured["body"]["uploaderNote"] == "Note test"
    assert captured["body"]["tmdbData"] == {"id": 27205, "type": "movie"}


def test_create_draft_raises_a_clear_message_on_401():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(401, json={"message": "Invalid token"})

    client = _client_with_handler(handler)
    with pytest.raises(C411UploadError, match="scope"):
        client.create_draft(
            torrent_bytes=b"t", nfo_bytes=b"n", torrent_filename="X.torrent", nfo_filename="X.nfo",
            title="X", description="X" * 20, category_id=1, subcategory_id=6, options={},
        )


def test_update_draft_patches_the_existing_draft():
    captured: dict = {}

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/api/user/drafts/555"
        assert request.method == "PATCH"
        captured["body"] = json.loads(request.content)
        return httpx.Response(200, json={"id": 555, "url": "https://c411.org/user/drafts/555"})

    client = _client_with_handler(handler)
    result = client.update_draft(
        555, torrent_bytes=b"t", nfo_bytes=b"n", torrent_filename="X.torrent", nfo_filename="X.nfo",
        title="X updated", description="X" * 20, category_id=1, subcategory_id=6, options={},
    )

    assert result == {"id": 555, "url": "https://c411.org/user/drafts/555"}
    assert captured["body"]["title"] == "X updated"


def test_upload_torrent_posts_multipart_with_expected_fields():
    """`POST /api/torrents` (retour d'un membre de l'equipe C411,
    2026-09-07) : upload direct, distinct des brouillons -- multipart/form-data
    avec les fichiers reels (pas de base64), `options`/`tmdbData` en
    chaines JSON dans le formulaire (voir la doc "API Upload" collee par
    l'utilisateur, exemples curl)."""
    captured: dict = {}

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/api/torrents"
        assert request.method == "POST"
        assert request.headers.get("authorization") == "Bearer test-key"
        captured["content_type"] = request.headers.get("content-type", "")
        captured["body"] = request.content
        return httpx.Response(201, json={"id": 999, "infoHash": "abc123", "url": "/torrents/abc123"})

    client = _client_with_handler(handler)
    result = client.upload_torrent(
        torrent_bytes=b"torrent-bytes",
        nfo_bytes=b"nfo-bytes",
        torrent_filename="Inception.2010.MULTI.VFF.2160p.BluRay.x265-TEAM.torrent",
        nfo_filename="Inception.2010.MULTI.VFF.2160p.BluRay.x265-TEAM.nfo",
        title="Inception.2010.MULTI.VFF.2160p.BluRay.x265-TEAM",
        description="[h2]Synopsis[/h2]" + "x" * 20,
        category_id=1,
        subcategory_id=6,
        options={"1": [4], "2": 10},
    )

    assert result == {"id": 999, "infoHash": "abc123", "url": "/torrents/abc123"}
    assert captured["content_type"].startswith("multipart/form-data")
    body = captured["body"]
    assert b'name="torrent"' in body
    assert b'filename="Inception.2010.MULTI.VFF.2160p.BluRay.x265-TEAM.torrent"' in body
    assert b"torrent-bytes" in body
    assert b'name="nfo"' in body
    assert b'filename="Inception.2010.MULTI.VFF.2160p.BluRay.x265-TEAM.nfo"' in body
    assert b"nfo-bytes" in body
    assert b'name="title"' in body
    assert b"Inception.2010.MULTI.VFF.2160p.BluRay.x265-TEAM" in body
    assert b'name="categoryId"' in body and b"1" in body
    assert b'name="subcategoryId"' in body
    assert b'name="descriptionFormat"' in body and b"standard" in body
    assert b'name="options"' in body
    assert json.dumps({"1": [4], "2": 10}).encode() in body
    # Jamais les champs plats/base64 des brouillons sur cet endpoint.
    assert b"torrentFileData" not in body
    assert b"nfoFileData" not in body


def test_upload_torrent_includes_optional_fields_when_given():
    captured: dict = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured["body"] = request.content
        return httpx.Response(201, json={"id": 999, "url": "/torrents/abc123"})

    client = _client_with_handler(handler)
    client.upload_torrent(
        torrent_bytes=b"t", nfo_bytes=b"n", torrent_filename="X.torrent", nfo_filename="X.nfo",
        title="X", description="X" * 20, category_id=1, subcategory_id=6, options={},
        uploader_note="Note test", tmdb_data={"id": 27205, "type": "movie"},
    )

    body = captured["body"]
    assert b'name="uploaderNote"' in body and b"Note test" in body
    assert b'name="tmdbData"' in body
    assert json.dumps({"id": 27205, "type": "movie"}).encode() in body


def test_upload_torrent_raises_a_clear_message_on_401():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(401, json={"message": "Invalid token"})

    client = _client_with_handler(handler)
    with pytest.raises(C411UploadError, match="scope"):
        client.upload_torrent(
            torrent_bytes=b"t", nfo_bytes=b"n", torrent_filename="X.torrent", nfo_filename="X.nfo",
            title="X", description="X" * 20, category_id=1, subcategory_id=6, options={},
        )


# --------------------------------------------------------------------------- #
# Regulateur partage (tracker_pacer)
# --------------------------------------------------------------------------- #
class _FakePacer:
    def __init__(self, busy=None) -> None:
        self.calls: list[tuple] = []
        self._busy = busy

    def acquire(self, **kwargs):
        self.calls.append(("acquire", kwargs))
        if self._busy is not None:
            raise self._busy

    def report(self, outcome, retry_after=None):
        self.calls.append(("report", outcome, retry_after))


_DRAFT_KWARGS = dict(
    torrent_bytes=b"t", nfo_bytes=b"n", torrent_filename="a.torrent", nfo_filename="a.nfo",
    title="T", description="D", category_id=1, subcategory_id=2, options={},
)


def test_upload_client_acquires_interactive_with_timeout():
    pacer = _FakePacer()
    client = C411UploadClient(
        api_key="test-key", pacer=pacer,
        http_client=httpx.Client(
            transport=httpx.MockTransport(lambda r: httpx.Response(200, json={"id": 1}))
        ),
    )
    client.create_draft(**_DRAFT_KWARGS)
    assert pacer.calls[0] == ("acquire", {"interactive": True, "timeout": 30.0})
    assert pacer.calls[1] == ("report", "ok", None)


def test_upload_client_reports_429_and_5xx():
    pacer = _FakePacer()
    statuses = iter([429, 503])

    def handler(request):
        status = next(statuses)
        return httpx.Response(status, headers={"Retry-After": "4"} if status == 429 else {}, json={})

    client = C411UploadClient(
        api_key="test-key", pacer=pacer, http_client=httpx.Client(transport=httpx.MockTransport(handler)),
    )
    with pytest.raises(C411UploadError):
        client.check_duplicates(1, "movie")
    with pytest.raises(C411UploadError):
        client.create_draft(**_DRAFT_KWARGS)
    assert [c for c in pacer.calls if c[0] == "report"] == [
        ("report", "rate_limited", 4.0), ("report", "server_error", None),
    ]


def test_upload_client_tracker_busy_propagates():
    from nfogen.tracker_pacer import TrackerBusy

    busy = TrackerBusy(12)
    client = C411UploadClient(
        api_key="test-key", pacer=_FakePacer(busy=busy),
        http_client=httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(200, json={}))),
    )
    with pytest.raises(TrackerBusy) as info:
        client.create_draft(**_DRAFT_KWARGS)
    assert info.value is busy
    with pytest.raises(TrackerBusy):
        client.check_duplicates(1, "movie")


def test_upload_torrent_marks_exclusive_only_when_asked():
    bodies: list = []

    def handler(request: httpx.Request) -> httpx.Response:
        bodies.append(request.content)
        return httpx.Response(201, json={"id": 1, "url": "/torrents/a"})

    client = _client_with_handler(handler)
    common = dict(
        torrent_bytes=b"t", nfo_bytes=b"n", torrent_filename="X.torrent", nfo_filename="X.nfo",
        title="X", description="X" * 20, category_id=1, subcategory_id=6, options={},
    )
    client.upload_torrent(**common)
    client.upload_torrent(**common, exclusive=True)

    assert b'name="isExclusive"' not in bodies[0]
    assert b'name="isExclusive"' in bodies[1]
    assert b"true" in bodies[1].split(b'name="isExclusive"', 1)[1][:40]
