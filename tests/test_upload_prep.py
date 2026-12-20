"""Tests de l'orchestration nommage -> mise en scene + torrent
(`nfogen/upload_prep.py`, AUTOMATION.md sous-projet 4)."""
from __future__ import annotations

import os
import threading
from pathlib import Path as _Path
from unittest.mock import patch

import pytest

from nfogen import upload_history_store
from nfogen.cancellation import OperationCancelled
from nfogen.qbittorrent_client import QBittorrentError
from nfogen.tmdb_client import TMDBError, TMDBExtraDetails
from nfogen.upload_prep import (
    CommitResult,
    ProposedFile,
    SeasonPackRequest,
    SeasonPackSeasonFiles,
    _classify_subtitle_type,
    _language_hint_from_audio_tracks,
    commit_upload,
    group_by_team,
    preview_upload,
    resolve_staging_config,
    send_to_tracker,
)
from nfogen.upload_prep import (
    _validate_known_source_paths as _real_validate_known_source_paths,
)
from nfogen.upload_prep import (
    validate_staged_path as _real_validate_staged_path,
)


@pytest.fixture(autouse=True)
def _allow_all_paths_by_default(monkeypatch):
    """Neutralise par defaut les deux controles ajoutes lors de l'audit
    securite du 2026-09-09 (source_path doit avoir ete vu par un scan
    GapScan connu ; staged_path/nfo_path/torrent_path doivent rester sous
    staging_dir) -- ce fichier teste le COMPORTEMENT FONCTIONNEL de
    preview_upload()/commit_upload()/send_to_tracker(), pas ces deux
    controles specifiquement, deja couverts par des tests dedies plus bas
    (voir test_commit_upload_rejects_unknown_source_path et consorts, qui
    reactivent la VRAIE fonction en la re-importants avant patch)."""
    monkeypatch.setattr("nfogen.upload_prep._validate_known_source_paths", lambda paths: None)
    monkeypatch.setattr("nfogen.upload_prep.validate_staged_path", lambda path: path)


def test_files_with_same_team_form_one_group():
    filenames = ["Show.S01E01.1080p.WEB.x264-TEAM.mkv", "Show.S01E02.1080p.WEB.x264-TEAM.mkv"]
    groups = group_by_team(filenames, [None, None])
    assert groups == [[0, 1]]


def test_files_with_different_teams_form_separate_groups():
    filenames = ["Show.S01E01.1080p.WEB.x264-TeamA.mkv", "Show.S01E02.1080p.WEB.x264-TeamB.mkv"]
    groups = group_by_team(filenames, [None, None])
    assert groups == [[0], [1]]


def test_hint_takes_priority_over_filename_for_grouping():
    # Le hint donne "FromHint", different du nom de fichier -- ne doit pas
    # se retrouver mélangé avec un fichier qui, lui, n'a que "FromFilename".
    filenames = [
        "Show.S01E01.1080p.WEB.x264-FromFilename.mkv",
        "Show.S01E02.1080p.WEB.x264-FromFilename.mkv",
    ]
    hints = ["Show S01E01 1080p WebDl x264 - FromHint", None]
    groups = group_by_team(filenames, hints)
    assert groups == [[0], [1]]


def test_files_with_no_detectable_team_form_their_own_group():
    filenames = ["random_clip_one.mkv", "random_clip_two.mkv"]
    groups = group_by_team(filenames, [None, None])
    assert groups == [[0, 1]]  # les deux "None" forment un seul groupe ensemble


def test_group_order_matches_first_appearance():
    filenames = [
        "Show.S01E01.1080p.WEB.x264-TeamB.mkv",
        "Show.S01E02.1080p.WEB.x264-TeamA.mkv",
        "Show.S01E03.1080p.WEB.x264-TeamB.mkv",
    ]
    groups = group_by_team(filenames, [None, None, None])
    assert groups == [[0, 2], [1]]


def test_empty_input_returns_no_groups():
    assert group_by_team([], []) == []


def _fake_metadata(**overrides):
    base = {
        "video_height": None, "video_width": None, "video_format": None,
        "video_bit_rate": None, "frame_rate": None,
        "audio_languages": [], "subtitle_languages": [], "general_title": None,
        "hdr_format": None,
    }
    base.update(overrides)
    return base


def test_single_movie_file_proposes_a_name_and_matching_staged_file():
    with patch("nfogen.upload_prep.extract.extract_video_metadata", return_value=_fake_metadata()):
        proposals = preview_upload(["/media/Kaamelott.2005.VFF.1080p.BluRay.AC3.x264-Dam.mkv"])
    assert len(proposals) == 1
    group = proposals[0]
    assert group.blocked is False
    assert group.release_name is not None
    assert group.release_name.startswith("Kaamelott")
    assert len(group.files) == 1
    assert group.files[0].source_path == "/media/Kaamelott.2005.VFF.1080p.BluRay.AC3.x264-Dam.mkv"
    assert group.files[0].staged_name == f"{group.release_name}.mkv"


def test_hdr_from_real_mediainfo_is_added_to_the_release_name():
    """Exigence de moderation C411 :
    le nom de fichier source ne mentionne jamais le HDR (pas une
    convention de nommage scene systematique), seul le VRAI MediaInfo du
    fichier (hdr_format) le sait -- doit se retrouver dans le nom de
    release genere, jamais silencieusement perdu."""
    with patch(
        "nfogen.upload_prep.extract.extract_video_metadata",
        return_value=_fake_metadata(hdr_format="HDR10"),
    ):
        proposals = preview_upload(["/media/Madagascar.2.2008.VFF.2160p.WEB.AC3.5.1.h265-UHD.mkv"])
    assert len(proposals) == 1
    assert ".HDR10." in proposals[0].release_name


def test_season_pack_same_team_produces_one_group_with_per_file_names():
    paths = [
        "/media/One.Piece.S01E01.MULTI.VFF.1080p.WEB.AC3.x264-NOTAG.mkv",
        "/media/One.Piece.S01E02.MULTI.VFF.1080p.WEB.AC3.x264-NOTAG.mkv",
    ]
    with patch("nfogen.upload_prep.extract.extract_video_metadata", return_value=_fake_metadata()):
        proposals = preview_upload(paths)
    assert len(proposals) == 1
    group = proposals[0]
    assert group.release_name is not None
    assert ".S01." in group.release_name  # identifiant de pack, pas par-episode
    assert len(group.files) == 2
    assert "S01E01" in group.files[0].staged_name
    assert "S01E02" in group.files[1].staged_name
    # Le nom de pack sert de prefixe coherent sur chaque fichier individuel.
    assert group.files[0].staged_name.startswith("One.Piece")


def test_multi_team_pack_splits_into_separate_groups():
    paths = [
        "/media/Show.S01E01.1080p.WEB.x264-TeamA.mkv",
        "/media/Show.S01E02.1080p.WEB.x264-TeamB.mkv",
    ]
    with patch("nfogen.upload_prep.extract.extract_video_metadata", return_value=_fake_metadata()):
        proposals = preview_upload(paths)
    assert len(proposals) == 2
    release_names = {p.release_name for p in proposals}
    assert any(name and name.endswith("-TeamA") for name in release_names)
    assert any(name and name.endswith("-TeamB") for name in release_names)


def test_ambiguous_group_is_blocked_with_no_files():
    """Deux saisons differentes AVEC le meme tag d'equipe : group_by_team ne
    les separe pas (meme equipe), mais name_proposal refuse toujours ce cas
    (saisons incoherentes) -- le groupe est marque bloque plutot que de
    deviner laquelle utiliser."""
    paths = ["/media/Show.S01E01.1080p.WEB.x264-TEAM.mkv", "/media/Show.S02E01.1080p.WEB.x264-TEAM.mkv"]
    with patch("nfogen.upload_prep.extract.extract_video_metadata", return_value=_fake_metadata()):
        proposals = preview_upload(paths)
    assert len(proposals) == 1
    assert proposals[0].blocked is True
    assert proposals[0].release_name is None
    assert proposals[0].files == []
    assert any("saisons" in w for w in proposals[0].warnings)


def test_extraction_failure_for_one_file_does_not_crash():
    def fake_extract(source):
        if "corrupt" in str(source):
            raise RuntimeError("libmediainfo: fichier illisible")
        return _fake_metadata()

    paths = ["/media/corrupt.S01E01.1080p.WEB.x264-TEAM.mkv"]
    with patch("nfogen.upload_prep.extract.extract_video_metadata", side_effect=fake_extract):
        proposals = preview_upload(paths)
    assert len(proposals) == 1
    assert any("illisible" in w.lower() or "métadonnées" in w.lower() for w in proposals[0].warnings)
    assert proposals[0].release_name is not None  # l'echec d'extraction n'empeche pas le nommage


def test_upscale_warning_surfaces_through_real_c411_validator():
    """Preuve du cablage complet : preview_upload() reutilise le VRAI
    validateur du profil C411 (cross_checks + upscale_checks), sans aucune
    logique dupliquee ici."""
    meta = _fake_metadata(
        video_height=1080, video_width=1920, video_bit_rate=1_500_000, frame_rate=24.0,
    )
    paths = ["/media/Movie.2020.VFF.1080p.BluRay.AC3.x264-TEAM.mkv"]
    with patch("nfogen.upload_prep.extract.extract_video_metadata", return_value=meta):
        proposals = preview_upload(paths)
    assert len(proposals) == 1
    assert any("upscale" in w.lower() for w in proposals[0].warnings)
    assert proposals[0].blocked is False  # avertissement, jamais bloquant


def test_name_with_no_detectable_codec_is_blocked_by_real_validator():
    """Le nom propose ne respecte pas la convention C411 (codec video
    obligatoire absent) -- le vrai validateur du profil le refuse, le
    groupe est bloque plutot que mis en scene avec un nom invalide."""
    paths = ["/media/nom_totalement_generique.mkv"]
    with patch("nfogen.upload_prep.extract.extract_video_metadata", return_value=_fake_metadata()):
        proposals = preview_upload(paths)
    assert len(proposals) == 1
    assert proposals[0].blocked is True


def test_empty_local_paths_returns_empty_list():
    assert preview_upload([]) == []


def test_preview_upload_season_pack_produces_one_group_with_prefixed_staged_names():
    """Pack multi-saisons -- un seul
    GroupProposal, staged_name prefixe par saison (S05/..., S06/...) pour
    que file_staging.stage_files() mette en scene la structure imbriquee
    attendue (aucun changement necessaire a stage_files() lui-meme)."""
    season_pack = SeasonPackRequest(
        title="Lucifer", team="Frosties", is_full_series=True,
        seasons=[
            SeasonPackSeasonFiles(season_number=5, local_paths=["/media/S05/ep1.mkv", "/media/S05/ep2.mkv"]),
            SeasonPackSeasonFiles(season_number=6, local_paths=["/media/S06/ep1.mkv"]),
        ],
    )
    with patch("nfogen.upload_prep.extract.extract_video_metadata", return_value=_fake_metadata()):
        proposals = preview_upload([], profile="c411", season_pack=season_pack)

    assert len(proposals) == 1
    group = proposals[0]
    assert group.release_name is not None
    assert "INTEGRALE" in group.release_name
    assert len(group.files) == 3
    assert group.files[0].staged_name == "S05/ep1.mkv"
    assert group.files[1].staged_name == "S05/ep2.mkv"
    assert group.files[2].staged_name == "S06/ep1.mkv"
    assert group.blocked is False


def test_preview_upload_season_pack_warns_when_season_pack_not_configured(monkeypatch):
    season_pack = SeasonPackRequest(
        title="Show", team="TEAM", is_full_series=False,
        seasons=[
            SeasonPackSeasonFiles(season_number=1, local_paths=["/media/S01/ep1.mkv"]),
            SeasonPackSeasonFiles(season_number=2, local_paths=["/media/S02/ep1.mkv"]),
        ],
    )
    # Profil sans video.name_proposal.season_pack declare -- comportement
    # degrade explicite, jamais une convention devinee.
    monkeypatch.setattr(
        "nfogen.upload_prep.read_profile",
        lambda profile: {"rules": {"video": {"name_proposal": {"template": "{title}.{identifier}-{team}"}}}},
    )
    with patch("nfogen.upload_prep.extract.extract_video_metadata", return_value=_fake_metadata()):
        proposals = preview_upload([], profile="c411", season_pack=season_pack)

    assert len(proposals) == 1
    assert proposals[0].release_name is None
    assert proposals[0].blocked is True


def test_preview_upload_season_pack_extraction_failure_is_a_soft_warning():
    season_pack = SeasonPackRequest(
        title="Lucifer", team="Frosties", is_full_series=True,
        seasons=[SeasonPackSeasonFiles(season_number=5, local_paths=["/media/S05/ep1.mkv"])],
    )
    with patch("nfogen.upload_prep.extract.extract_video_metadata", side_effect=Exception("boom")):
        proposals = preview_upload([], profile="c411", season_pack=season_pack)

    assert len(proposals) == 1
    assert proposals[0].release_name is not None  # illisible = avertissement, jamais bloquant
    assert any("Métadonnées illisibles" in w for w in proposals[0].warnings)


def test_preview_upload_reports_progress_per_file():
    """"Juste Calcul de l'apercu [...] je
    me suis fait avoir" -- upload_preview_job_runner.py a besoin d'une
    vraie progression pour un pack de plusieurs fichiers (l'extraction
    d'UN SEUL fichier reste indivisible, MediaInfo.parse() ne s'interrompt
    pas en cours de route)."""
    calls: list[tuple[int, int]] = []
    with patch("nfogen.upload_prep.extract.extract_video_metadata", return_value=_fake_metadata()):
        preview_upload(
            ["/media/a.mkv", "/media/b.mkv"], profile="c411",
            on_progress=lambda done, total: calls.append((done, total)),
        )
    assert calls == [(1, 2), (2, 2)]


def test_preview_upload_cancel_event_stops_before_the_next_file():
    """L'annulation ne peut prendre effet qu'ENTRE deux fichiers, jamais au
    milieu de l'extraction d'un fichier en cours (meme limite que
    video_integrity.py -- MediaInfo.parse() est un seul appel bloquant)."""
    cancel_event = threading.Event()

    def fake_extract(path):
        if str(path).endswith("a.mkv"):
            cancel_event.set()  # simule une annulation demandee pendant l'extraction de a.mkv
        return _fake_metadata()

    with patch("nfogen.upload_prep.extract.extract_video_metadata", side_effect=fake_extract):
        with pytest.raises(OperationCancelled):
            preview_upload(["/media/a.mkv", "/media/b.mkv"], profile="c411", cancel_event=cancel_event)


def test_preview_upload_season_pack_reports_progress_per_file():
    season_pack = SeasonPackRequest(
        title="Lucifer", team="Frosties", is_full_series=True,
        seasons=[
            SeasonPackSeasonFiles(season_number=5, local_paths=["/media/S05/ep1.mkv", "/media/S05/ep2.mkv"]),
        ],
    )
    calls: list[tuple[int, int]] = []
    with patch("nfogen.upload_prep.extract.extract_video_metadata", return_value=_fake_metadata()):
        preview_upload(
            [], profile="c411", season_pack=season_pack,
            on_progress=lambda done, total: calls.append((done, total)),
        )
    assert calls == [(1, 2), (2, 2)]


def test_preview_upload_title_override_replaces_filename_derived_title():
    """Cas reel : le titre Sonarr/
    Radarr ('A Guy And A Girl') ne correspond pas au titre officiel attendu
    par C411 ('Un Gars, Une Fille'). L'override s'applique au nom de pack
    ET au nom individuel de chaque fichier."""
    paths = [
        "/media/A.Guy.And.A.Girl.S02E01.1080p.WEB.AC3.x264-Valentin.mkv",
        "/media/A.Guy.And.A.Girl.S02E02.1080p.WEB.AC3.x264-Valentin.mkv",
    ]
    with patch("nfogen.upload_prep.extract.extract_video_metadata", return_value=_fake_metadata()):
        proposals = preview_upload(paths, title_override="Un Gars, Une Fille")
    assert len(proposals) == 1
    group = proposals[0]
    assert group.release_name.startswith("Un.Gars.Une.Fille.")
    assert all(f.staged_name.startswith("Un.Gars.Une.Fille.") for f in group.files)


def _make_source(tmp_path, name: str, content: bytes = b"contenu de test") -> str:
    p = tmp_path / name
    p.write_bytes(content)
    return str(p)


def test_commit_single_file_stages_and_builds_torrent(tmp_path, monkeypatch):
    staging_dir = tmp_path / "staging"
    staging_dir.mkdir()
    monkeypatch.setattr(
        "nfogen.upload_prep.gapscan_config_store.effective_staging_dir", lambda: str(staging_dir)
    )
    monkeypatch.setattr(
        "nfogen.upload_prep.gapscan_config_store.effective_tracker_announce_url",
        lambda profile: "https://c411.example/announce/abc123",
    )
    monkeypatch.setattr(
        "nfogen.upload_prep.extract.extract_video_text", lambda path: "General\nFormat : Matroska\n"
    )
    source = _make_source(tmp_path, "source.mkv")
    files = [ProposedFile(source_path=source, staged_name="Movie.2020.1080p.x264-TEAM.mkv")]

    result = commit_upload("Movie.2020.1080p.x264-TEAM", files)

    assert isinstance(result, CommitResult)
    assert result.staged_path == str(staging_dir / "Movie.2020.1080p.x264-TEAM.mkv")
    assert _Path(result.staged_path).is_file()
    assert result.torrent_path == str(staging_dir / "Movie.2020.1080p.x264-TEAM.torrent")
    assert _Path(result.torrent_path).is_file()
    assert result.nfo_path == str(staging_dir / "Movie.2020.1080p.x264-TEAM.nfo")
    nfo_text = _Path(result.nfo_path).read_text(encoding="utf-8")
    assert "General" in nfo_text
    # Un rejet "-TEAM ou
    # -NOTAG manquant" pour l'equipe UHD s'est revele porter sur le .nfo, pas
    # le nom de fichier -- le .nfo doit donc mentionner explicitement le nom
    # de release complet (donc l'equipe), pas seulement le dump MediaInfo brut.
    assert "Movie.2020.1080p.x264-TEAM" in nfo_text


def test_commit_multi_file_group_stages_into_a_folder(tmp_path, monkeypatch):
    staging_dir = tmp_path / "staging"
    staging_dir.mkdir()
    monkeypatch.setattr(
        "nfogen.upload_prep.gapscan_config_store.effective_staging_dir", lambda: str(staging_dir)
    )
    monkeypatch.setattr(
        "nfogen.upload_prep.gapscan_config_store.effective_tracker_announce_url",
        lambda profile: "https://c411.example/announce/abc123",
    )
    monkeypatch.setattr(
        "nfogen.upload_prep.extract.extract_video_dir_text",
        lambda path: "General\nFormat : Matroska (pack)\n",
    )
    files = [
        ProposedFile(
            source_path=_make_source(tmp_path, "e01.mkv"),
            staged_name="Show.S01E01.1080p.WEB.x264-TEAM.mkv",
        ),
        ProposedFile(
            source_path=_make_source(tmp_path, "e02.mkv"),
            staged_name="Show.S01E02.1080p.WEB.x264-TEAM.mkv",
        ),
    ]

    result = commit_upload("Show.S01.1080p.WEB.x264-TEAM", files)

    pack_dir = staging_dir / "Show.S01.1080p.WEB.x264-TEAM"
    assert result.staged_path == str(pack_dir)
    assert (pack_dir / "Show.S01E01.1080p.WEB.x264-TEAM.mkv").is_file()
    assert (pack_dir / "Show.S01E02.1080p.WEB.x264-TEAM.mkv").is_file()
    assert _Path(result.torrent_path).is_file()
    # Un seul .nfo pour tout le pack, pas un par episode.
    assert result.nfo_path == str(staging_dir / "Show.S01.1080p.WEB.x264-TEAM.nfo")
    assert _Path(result.nfo_path).is_file()
    assert "pack" in _Path(result.nfo_path).read_text(encoding="utf-8")


def test_commit_without_staging_dir_configured_raises(monkeypatch):
    monkeypatch.setattr("nfogen.upload_prep.gapscan_config_store.effective_staging_dir", lambda: None)
    with pytest.raises(ValueError, match="scène"):
        commit_upload("X", [ProposedFile(source_path="/x.mkv", staged_name="X.mkv")])


def _configure_staging(monkeypatch, staging_dir, extract_text="General\nFormat : Matroska\n"):
    monkeypatch.setattr(
        "nfogen.upload_prep.gapscan_config_store.effective_staging_dir", lambda: str(staging_dir)
    )
    monkeypatch.setattr(
        "nfogen.upload_prep.gapscan_config_store.effective_tracker_announce_url",
        lambda profile: "https://c411.example/announce/abc123",
    )
    monkeypatch.setattr("nfogen.upload_prep.extract.extract_video_text", lambda path: extract_text)


def test_commit_reuses_an_already_staged_pack_without_recopying(tmp_path, monkeypatch):
    """Une saison deja entierement mise en
    scene lors d'un essai precedent se faisait integralement re-copier
    depuis le NAS (montage reseau, hardlink impossible) a chaque nouvelle
    tentative de "Confirmer" -- "il me re telecharge
    les mkv". Chaque fichier de taille identique a sa source doit rester
    intact, meme sans savoir si le titre a deja ete traite."""
    staging_dir = tmp_path / "staging"
    staging_dir.mkdir()
    _configure_staging(
        monkeypatch, staging_dir, extract_text="General\nFormat : Matroska (pack)\n",
    )
    monkeypatch.setattr(
        "nfogen.upload_prep.extract.extract_video_dir_text",
        lambda path: "General\nFormat : Matroska (pack)\n",
    )
    pack_dir = staging_dir / "Show.S01.1080p.WEB.x264-TEAM"
    pack_dir.mkdir()
    e01 = _make_source(tmp_path, "e01.mkv", b"a" * 100)
    e02 = _make_source(tmp_path, "e02.mkv", b"b" * 200)
    # Deja mis en scene lors d'un essai precedent, meme taille que la
    # source -- contenu volontairement DIFFERENT (marqueur) pour prouver
    # qu'il n'est jamais retouche.
    (pack_dir / "Show.S01E01.1080p.WEB.x264-TEAM.mkv").write_bytes(b"X" * 100)
    (pack_dir / "Show.S01E02.1080p.WEB.x264-TEAM.mkv").write_bytes(b"Y" * 200)
    files = [
        ProposedFile(source_path=e01, staged_name="Show.S01E01.1080p.WEB.x264-TEAM.mkv"),
        ProposedFile(source_path=e02, staged_name="Show.S01E02.1080p.WEB.x264-TEAM.mkv"),
    ]

    result = commit_upload("Show.S01.1080p.WEB.x264-TEAM", files)

    assert (pack_dir / "Show.S01E01.1080p.WEB.x264-TEAM.mkv").read_bytes() == b"X" * 100
    assert (pack_dir / "Show.S01E02.1080p.WEB.x264-TEAM.mkv").read_bytes() == b"Y" * 200
    assert result.staged_path == str(pack_dir)


def test_commit_regenerates_a_stale_unprocessed_staged_file(tmp_path, monkeypatch):
    """Un fichier
    laisse par un essai precedent (jamais confirme/envoye avec succes)
    faisait planter "Confirmer" avec un OSError brut ('[Errno 17] File
    exists'). Un tel dechet, jamais enregistre dans l'historique, est
    considere sur comme regenerable -- toujours DEPUIS LA SOURCE LOCALE
    deja sur le NAS, jamais un nouveau telechargement."""
    staging_dir = tmp_path / "staging"
    staging_dir.mkdir()
    _configure_staging(monkeypatch, staging_dir)
    (staging_dir / "Movie.2020.1080p.x264-TEAM.mkv").write_bytes(b"dechet d'un essai precedent")
    source = _make_source(tmp_path, "source.mkv", b"contenu reel")
    files = [ProposedFile(source_path=source, staged_name="Movie.2020.1080p.x264-TEAM.mkv")]

    result = commit_upload(
        "Movie.2020.1080p.x264-TEAM", files, media_type="movie", radarr_movie_id=42,
    )

    assert _Path(result.staged_path).read_bytes() == b"contenu reel"


def test_commit_raises_a_clear_error_when_target_exists_and_already_processed(tmp_path, monkeypatch):
    staging_dir = tmp_path / "staging"
    staging_dir.mkdir()
    _configure_staging(monkeypatch, staging_dir)
    (staging_dir / "Movie.2020.1080p.x264-TEAM.mkv").write_bytes(b"deja envoye, potentiellement en seed")
    source = _make_source(tmp_path, "source.mkv")
    files = [ProposedFile(source_path=source, staged_name="Movie.2020.1080p.x264-TEAM.mkv")]
    upload_history_store.record(
        upload_history_store.processed_key("movie", 42, None),
        kind="sent", release_name="Movie.2020.1080p.x264-TEAM",
    )

    with pytest.raises(FileExistsError, match="déjà été confirmé/envoyé"):
        commit_upload("Movie.2020.1080p.x264-TEAM", files, media_type="movie", radarr_movie_id=42)

    # Le fichier existant (potentiellement en seed) n'est jamais touche.
    staged = staging_dir / "Movie.2020.1080p.x264-TEAM.mkv"
    assert staged.read_bytes() == b"deja envoye, potentiellement en seed"


def test_commit_regenerates_a_stale_torrent_left_by_a_previous_attempt(tmp_path, monkeypatch):
    """Refaire
    'Confirmer' pour un titre pas encore traite, alors que son .torrent
    existait deja (essai precedent), faisait planter la generation avec
    un message brut ('File exists') -- torf refuse nativement d'ecraser
    un .torrent existant (torf.WriteError), jamais intercepte jusqu'ici
    (contrairement au fichier mis en scene, deja protege)."""
    staging_dir = tmp_path / "staging"
    staging_dir.mkdir()
    _configure_staging(monkeypatch, staging_dir)
    (staging_dir / "Movie.2020.1080p.x264-TEAM.torrent").write_bytes(b"dechet d'un essai precedent")
    source = _make_source(tmp_path, "source.mkv")
    files = [ProposedFile(source_path=source, staged_name="Movie.2020.1080p.x264-TEAM.mkv")]

    result = commit_upload("Movie.2020.1080p.x264-TEAM", files, media_type="movie", radarr_movie_id=42)

    assert _Path(result.torrent_path).is_file()
    assert _Path(result.torrent_path).read_bytes() != b"dechet d'un essai precedent"


def test_commit_raises_a_clear_error_when_torrent_exists_and_already_processed(tmp_path, monkeypatch):
    staging_dir = tmp_path / "staging"
    staging_dir.mkdir()
    _configure_staging(monkeypatch, staging_dir)
    # Le fichier mis en scene correspond deja (meme taille) -- seul le
    # .torrent est un "dechet" existant ici, pour isoler ce chemin de code.
    source = _make_source(tmp_path, "source.mkv", b"contenu de test")
    (staging_dir / "Movie.2020.1080p.x264-TEAM.mkv").write_bytes(b"contenu de test")
    (staging_dir / "Movie.2020.1080p.x264-TEAM.torrent").write_bytes(b"deja envoye, potentiellement en seed")
    files = [ProposedFile(source_path=source, staged_name="Movie.2020.1080p.x264-TEAM.mkv")]
    upload_history_store.record(
        upload_history_store.processed_key("movie", 42, None),
        kind="sent", release_name="Movie.2020.1080p.x264-TEAM",
    )

    with pytest.raises(FileExistsError, match="déjà été confirmé/envoyé"):
        commit_upload("Movie.2020.1080p.x264-TEAM", files, media_type="movie", radarr_movie_id=42)

    torrent_path = staging_dir / "Movie.2020.1080p.x264-TEAM.torrent"
    assert torrent_path.read_bytes() == b"deja envoye, potentiellement en seed"


def test_commit_without_identifiers_still_regenerates_a_stale_file(tmp_path, monkeypatch):
    """Sans identifiant Radarr/Sonarr (comportement historique, avant le
    sous-projet 8) : impossible de savoir si c'est deja traite -- traite
    comme "pas encore traite", donc regenerable (comportement le moins
    surprenant : ne bloque jamais un appelant qui n'a pas ces champs)."""
    staging_dir = tmp_path / "staging"
    staging_dir.mkdir()
    _configure_staging(monkeypatch, staging_dir)
    (staging_dir / "Movie.2020.1080p.x264-TEAM.mkv").write_bytes(b"dechet")
    source = _make_source(tmp_path, "source.mkv", b"reel")
    files = [ProposedFile(source_path=source, staged_name="Movie.2020.1080p.x264-TEAM.mkv")]

    result = commit_upload("Movie.2020.1080p.x264-TEAM", files)

    assert _Path(result.staged_path).read_bytes() == b"reel"


def test_commit_without_announce_url_configured_raises(tmp_path, monkeypatch):
    monkeypatch.setattr(
        "nfogen.upload_prep.gapscan_config_store.effective_staging_dir", lambda: str(tmp_path)
    )
    monkeypatch.setattr(
        "nfogen.upload_prep.gapscan_config_store.effective_tracker_announce_url", lambda profile: None
    )
    with pytest.raises(ValueError, match="annonce"):
        commit_upload("X", [ProposedFile(source_path="/x.mkv", staged_name="X.mkv")])


def test_commit_without_automation_extra_raises(monkeypatch):
    monkeypatch.setattr("nfogen.upload_prep._TORRENT_BUILDER_AVAILABLE", False)
    with pytest.raises(RuntimeError, match="automation"):
        commit_upload("X", [ProposedFile(source_path="/x.mkv", staged_name="X.mkv")])


# --------------------------------------------------------------------------- #
# resolve_staging_config / hooks on_progress/cancel_event (AUTOMATION.md,
# sous-projet 4c) : commit_upload s'execute en tache de fond, suivi et
# annulable -- voir commit_job_runner.py.
# --------------------------------------------------------------------------- #
def test_resolve_staging_config_returns_staging_dir_and_announce_url(monkeypatch):
    monkeypatch.setattr(
        "nfogen.upload_prep.gapscan_config_store.effective_staging_dir", lambda: "/staging"
    )
    monkeypatch.setattr(
        "nfogen.upload_prep.gapscan_config_store.effective_tracker_announce_url",
        lambda profile: "https://c411.example/announce/abc123",
    )
    monkeypatch.setattr(
        "nfogen.upload_prep.gapscan_config_store.effective_tracker_backup_announce_url",
        lambda profile: None,
    )
    assert resolve_staging_config("c411") == (
        "/staging", "https://c411.example/announce/abc123", None,
    )


def test_resolve_staging_config_includes_backup_announce_url_when_configured(monkeypatch):
    monkeypatch.setattr(
        "nfogen.upload_prep.gapscan_config_store.effective_staging_dir", lambda: "/staging"
    )
    monkeypatch.setattr(
        "nfogen.upload_prep.gapscan_config_store.effective_tracker_announce_url",
        lambda profile: "https://c411.example/announce/abc123",
    )
    monkeypatch.setattr(
        "nfogen.upload_prep.gapscan_config_store.effective_tracker_backup_announce_url",
        lambda profile: "https://tk.c411.example/announce/abc123",
    )
    assert resolve_staging_config("c411") == (
        "/staging", "https://c411.example/announce/abc123", "https://tk.c411.example/announce/abc123",
    )


def test_resolve_staging_config_raises_without_staging_dir(monkeypatch):
    monkeypatch.setattr("nfogen.upload_prep.gapscan_config_store.effective_staging_dir", lambda: None)
    with pytest.raises(ValueError, match="scène"):
        resolve_staging_config("c411")


def test_commit_upload_reports_progress_through_all_three_steps(tmp_path, monkeypatch):
    staging_dir = tmp_path / "staging"
    staging_dir.mkdir()
    monkeypatch.setattr(
        "nfogen.upload_prep.gapscan_config_store.effective_staging_dir", lambda: str(staging_dir)
    )
    monkeypatch.setattr(
        "nfogen.upload_prep.gapscan_config_store.effective_tracker_announce_url",
        lambda profile: "https://c411.example/announce/abc123",
    )
    monkeypatch.setattr(
        "nfogen.upload_prep.extract.extract_video_text", lambda path: "General\nFormat : Matroska\n"
    )
    source = _make_source(tmp_path, "source.mkv")
    files = [ProposedFile(source_path=source, staged_name="Movie.2020.1080p.x264-TEAM.mkv")]
    calls: list[tuple[str, float]] = []

    commit_upload(
        "Movie.2020.1080p.x264-TEAM", files, on_progress=lambda step, pct: calls.append((step, pct))
    )

    steps_seen = [step for step, _ in calls]
    assert steps_seen[0] == "staging"
    assert "generating_nfo" in steps_seen
    assert steps_seen[-1] == "building_torrent"
    assert calls[-1][1] == 100.0  # 100% a la toute fin de la derniere etape


def test_commit_upload_reports_transfer_during_staging(tmp_path, monkeypatch):
    staging_dir = tmp_path / "staging"
    staging_dir.mkdir()
    monkeypatch.setattr(
        "nfogen.upload_prep.gapscan_config_store.effective_staging_dir", lambda: str(staging_dir)
    )
    monkeypatch.setattr(
        "nfogen.upload_prep.gapscan_config_store.effective_tracker_announce_url",
        lambda profile: "https://c411.example/announce/abc123",
    )
    monkeypatch.setattr(
        "nfogen.upload_prep.extract.extract_video_text", lambda path: "General\nFormat : Matroska\n"
    )
    source = _make_source(tmp_path, "source.mkv")
    size = os.path.getsize(source)
    files = [ProposedFile(source_path=source, staged_name="Movie.2020.1080p.x264-TEAM.mkv")]
    transfers: list[dict] = []

    commit_upload("Movie.2020.1080p.x264-TEAM", files, on_transfer=transfers.append)

    assert transfers, "on_transfer doit etre appele pendant la mise en scene"
    assert transfers[-1]["bytes_done"] == size and transfers[-1]["bytes_total"] == size
    assert set(transfers[-1]) == {"bytes_done", "bytes_total", "rate_bps", "eta_seconds"}


def test_commit_upload_without_hooks_behaves_exactly_as_before(tmp_path, monkeypatch):
    """Comportement 100% synchrone inchange quand on_progress/cancel_event
    sont omis -- meme scenario que
    test_commit_single_file_stages_and_builds_torrent, sans hooks."""
    staging_dir = tmp_path / "staging"
    staging_dir.mkdir()
    monkeypatch.setattr(
        "nfogen.upload_prep.gapscan_config_store.effective_staging_dir", lambda: str(staging_dir)
    )
    monkeypatch.setattr(
        "nfogen.upload_prep.gapscan_config_store.effective_tracker_announce_url",
        lambda profile: "https://c411.example/announce/abc123",
    )
    monkeypatch.setattr(
        "nfogen.upload_prep.extract.extract_video_text", lambda path: "General\nFormat : Matroska\n"
    )
    source = _make_source(tmp_path, "source.mkv")
    files = [ProposedFile(source_path=source, staged_name="Movie.2020.1080p.x264-TEAM.mkv")]

    result = commit_upload("Movie.2020.1080p.x264-TEAM", files)

    assert isinstance(result, CommitResult)
    assert _Path(result.staged_path).is_file()


def test_commit_upload_passes_backup_announce_url_to_build_torrent(tmp_path, monkeypatch):
    """Meme mecanisme que test_commit_upload_sets_torrent_source_from_profile :
    on relit le .torrent genere plutot que d'espionner l'appel, pour tester
    le comportement observable de bout en bout."""
    import torf

    staging_dir = tmp_path / "staging"
    staging_dir.mkdir()
    monkeypatch.setattr(
        "nfogen.upload_prep.gapscan_config_store.effective_staging_dir", lambda: str(staging_dir)
    )
    monkeypatch.setattr(
        "nfogen.upload_prep.gapscan_config_store.effective_tracker_announce_url",
        lambda profile: "https://c411.example/announce/abc123",
    )
    monkeypatch.setattr(
        "nfogen.upload_prep.gapscan_config_store.effective_tracker_backup_announce_url",
        lambda profile: "https://tk.c411.example/announce/abc123",
    )
    monkeypatch.setattr(
        "nfogen.upload_prep.extract.extract_video_text", lambda path: "General\nFormat : Matroska\n"
    )
    source = _make_source(tmp_path, "source.mkv")
    files = [ProposedFile(source_path=source, staged_name="Movie.2020.1080p.x264-TEAM.mkv")]

    result = commit_upload("Movie.2020.1080p.x264-TEAM", files, profile="c411")

    reloaded = torf.Torrent.read(result.torrent_path)
    assert reloaded.trackers == [
        ["https://c411.example/announce/abc123", "https://tk.c411.example/announce/abc123"]
    ]


def test_commit_upload_sets_torrent_source_from_profile(tmp_path, monkeypatch):
    """Retour C411, 2026-09-07 : "le plus simple c'est de le generer
    correctement de ton cote, en precisant source=C411" -- voir
    tracker_profile.torrent_source() et torrent_builder.build_torrent()."""
    import torf

    staging_dir = tmp_path / "staging"
    staging_dir.mkdir()
    monkeypatch.setattr(
        "nfogen.upload_prep.gapscan_config_store.effective_staging_dir", lambda: str(staging_dir)
    )
    monkeypatch.setattr(
        "nfogen.upload_prep.gapscan_config_store.effective_tracker_announce_url",
        lambda profile: "https://c411.example/announce/abc123",
    )
    monkeypatch.setattr(
        "nfogen.upload_prep.extract.extract_video_text", lambda path: "General\nFormat : Matroska\n"
    )
    source = _make_source(tmp_path, "source.mkv")
    files = [ProposedFile(source_path=source, staged_name="Movie.2020.1080p.x264-TEAM.mkv")]

    result = commit_upload("Movie.2020.1080p.x264-TEAM", files, profile="c411")

    reloaded = torf.Torrent.read(result.torrent_path)
    assert reloaded.source == "C411"


def test_commit_upload_propagates_cancellation(tmp_path, monkeypatch):
    """Force le repli COPIE (jamais hardlink, EXDEV simule -- meme
    technique que test_file_staging.py) : l'annulation y est verifiee des
    le premier bloc, contrairement au hardlink (instantane, aucun
    checkpoint) ou a un torrent a une seule piece (torf peut ne jamais
    consulter le callback pour un job qui se termine avant d'y arriver --
    verifie separement dans test_torrent_builder.py sur un job multi-pieces)."""
    import errno
    import os as os_module

    staging_dir = tmp_path / "staging"
    staging_dir.mkdir()
    monkeypatch.setattr(
        "nfogen.upload_prep.gapscan_config_store.effective_staging_dir", lambda: str(staging_dir)
    )
    monkeypatch.setattr(
        "nfogen.upload_prep.gapscan_config_store.effective_tracker_announce_url",
        lambda profile: "https://c411.example/announce/abc123",
    )

    def fake_link(src, dst):
        raise OSError(errno.EXDEV, "Invalid cross-device link")

    monkeypatch.setattr(os_module, "link", fake_link)
    source = _make_source(tmp_path, "source.mkv")
    files = [ProposedFile(source_path=source, staged_name="Movie.2020.1080p.x264-TEAM.mkv")]
    cancel_event = threading.Event()
    cancel_event.set()

    with pytest.raises(OperationCancelled):
        commit_upload("Movie.2020.1080p.x264-TEAM", files, cancel_event=cancel_event)


# --------------------------------------------------------------------------- #
# Indice de langue derive des VRAIES pistes audio du fichier (jamais du nom
# de fichier) : comble un ecart constate -- le nom de
# fichier peut ne porter aucun tag de langue alors que le fichier a bien des
# pistes FR/EN detectees par MediaInfo (donc connues de GapScan via Radarr,
# mais invisibles jusqu'ici du moteur de nommage). Point d'attention :
# plusieurs langues doivent produire un indice
# qui declenche le prefixe MULTI attendu par C411, pas juste une langue.
# --------------------------------------------------------------------------- #
_C411_AUDIO_LANGUAGE_CODES = {
    "fr": "FR", "fre": "FR", "fra": "FR", "french": "FR",
    "en": "EN", "eng": "EN", "english": "EN",
    "ja": "JA", "jpn": "JA", "japanese": "JA",
    # VFQ -- "french (ca)" confirme par un vrai dump pymediainfo (fichier reel
    # deja accepte par C411, 2026-09-13) ; les autres variantes restent des
    # replis defensifs non testes -- voir
    # tests/test_tracker_profile.py::test_c411_audio_language_codes_match_upload_prep_history.
    "french (ca)": "FRQ",
    "fr-ca": "FRQ", "fre-ca": "FRQ", "fra-ca": "FRQ",
    "french (canada)": "FRQ",
    "québécois": "FRQ", "quebecois": "FRQ",
}


def test_language_hint_single_known_track():
    assert _language_hint_from_audio_tracks(["fre"], _C411_AUDIO_LANGUAGE_CODES) == "FR"


def test_language_hint_combines_two_tracks_for_multi():
    assert _language_hint_from_audio_tracks(["fre", "eng"], _C411_AUDIO_LANGUAGE_CODES) == "FR+EN"


def test_language_hint_deduplicates_repeated_language():
    assert _language_hint_from_audio_tracks(["fre", "fre"], _C411_AUDIO_LANGUAGE_CODES) == "FR"


def test_language_hint_ignores_unrecognized_codes():
    assert _language_hint_from_audio_tracks(["fre", "klingon"], _C411_AUDIO_LANGUAGE_CODES) == "FR"


def test_language_hint_empty_when_nothing_recognized():
    assert _language_hint_from_audio_tracks([], _C411_AUDIO_LANGUAGE_CODES) == ""
    assert _language_hint_from_audio_tracks(["klingon"], _C411_AUDIO_LANGUAGE_CODES) == ""


def test_language_hint_empty_when_profile_declares_no_codes():
    # Profil sans audio_language_codes declare : jamais d'indice devine.
    assert _language_hint_from_audio_tracks(["fre", "eng"], {}) == ""


# --------------------------------------------------------------------------- #
# VFQ (Version Francaise Quebecoise) -- audit de conformite C411, 2026-09-13,
# point 4 : "Lorsque VFF et VFQ sont present alors le TAG MULTI.VF2 est
# obligatoire." AUCUN dump MediaInfo reel disponible pour une piste VFQ (voir
# test_tracker_profile.py::test_c411_audio_language_codes_match_upload_prep_history) --
# "French (CA)" est la variante testee ici car c'est l'exemple illustratif de
# l'exemple NFO officiel C411 ("Mufasa"), a ajuster si un vrai fichier VFQ
# produit une valeur `Language` pymediainfo differente.
# --------------------------------------------------------------------------- #
def test_language_hint_single_quebec_track():
    assert _language_hint_from_audio_tracks(["French (CA)"], _C411_AUDIO_LANGUAGE_CODES) == "FRQ"


def test_language_hint_france_then_quebec_keeps_track_order():
    assert (
        _language_hint_from_audio_tracks(["French", "French (CA)"], _C411_AUDIO_LANGUAGE_CODES)
        == "FR+FRQ"
    )


def test_language_hint_quebec_then_france_keeps_track_order():
    assert (
        _language_hint_from_audio_tracks(["French (CA)", "French"], _C411_AUDIO_LANGUAGE_CODES)
        == "FRQ+FR"
    )


def test_language_hint_quebec_and_english_tracks():
    # Cas reel confirme : fichier deja accepte
    # par C411 avec 2 pistes FR-Quebec + EN (une seule piste FR au total) ->
    # doit rester "FRQ+EN" (pas de VFF impliquee), le profil (language_aliases)
    # le traduit ensuite en tag MULTI.VFQ.
    assert (
        _language_hint_from_audio_tracks(["French (CA)", "English"], _C411_AUDIO_LANGUAGE_CODES)
        == "FRQ+EN"
    )


def test_preview_upload_uses_real_audio_tracks_when_filename_has_no_language_tag():
    """Cas reel : nom de fichier sans
    tag de langue, mais deux pistes audio FR/EN reellement presentes dans le
    fichier -- doit produire MULTI.VFF, pas 'LANGINCONNU'."""
    meta = _fake_metadata(audio_languages=["fre", "eng"])
    paths = ["/media/That.Awkward.Moment.2014.1080p.BluRay.AC3.5.1.x264-LOST.mkv"]
    with patch("nfogen.upload_prep.extract.extract_video_metadata", return_value=meta):
        proposals = preview_upload(paths)
    assert len(proposals) == 1
    assert "MULTI.VFF" in proposals[0].release_name
    assert not any("langue" in w.lower() for w in proposals[0].warnings)


def test_preview_upload_dts_hd_master_audio_uses_the_more_specific_token():
    """Cas reel ("Chronicle") : C411
    refusait le titre propose car son token audio "DTS-HD" ne correspondait
    a aucune piste du NFO reel ("DTS-HD MA", "DTS") -- le nom de fichier
    scene source portait "DTS-HDMA" (colle), mais l'alias generique
    "DTS-HD" (present dans le meme texte comme sous-chaine) gagnait avant
    le plus specifique, jamais declare dans rules.json. Convention C411
    confirmee : separateur point partout, y compris pour "MA"."""
    paths = ["/media/Chronicle.2012.MULTi.TRUEFRENCH.1080p.BluRay.DTS-HDMA.x264-FoX.mkv"]
    with patch("nfogen.upload_prep.extract.extract_video_metadata", return_value=_fake_metadata()):
        proposals = preview_upload(paths)
    assert len(proposals) == 1
    assert "DTS.HD.MA" in proposals[0].release_name
    assert "DTS.HD-" not in proposals[0].release_name  # jamais le generique quand le plus specifique existe


def test_preview_upload_plain_dts_hd_uses_dot_separator():
    """Le DTS-HD generique (sans "MA") suit la meme convention a points que
    le reste du nom."""
    paths = ["/media/Movie.2020.MULTI.VFF.1080p.BluRay.DTS-HD.5.1.x264-TEAM.mkv"]
    with patch("nfogen.upload_prep.extract.extract_video_metadata", return_value=_fake_metadata()):
        proposals = preview_upload(paths)
    assert len(proposals) == 1
    assert "DTS.HD" in proposals[0].release_name
    assert "DTS-HD" not in proposals[0].release_name


# --------------------------------------------------------------------------- #
# send_to_tracker (AUTOMATION.md, sous-projet 5) : cree/met a jour un
# BROUILLON C411 -- jamais une soumission reelle.
# --------------------------------------------------------------------------- #
def test_send_to_tracker_warns_when_tmdb_key_not_configured(tmp_path, monkeypatch):
    """Retour C411, 2026-09-07 : tous les elements de la presentation sont
    obligatoires -- sans cle TMDB, Pays/Createur(s)/Note/IMDB manqueront."""
    staged = tmp_path / "Movie.2020.BluRay-TEAM.mkv"
    staged.write_bytes(b"video")
    torrent = tmp_path / "Movie.2020.BluRay-TEAM.torrent"
    torrent.write_bytes(b"torrent")
    nfo = tmp_path / "Movie.2020.BluRay-TEAM.nfo"
    nfo.write_text("General\nFormat : Matroska", encoding="utf-8")

    _basic_send_to_tracker_mocks(monkeypatch)
    monkeypatch.setattr(
        "nfogen.upload_prep.gapscan_config_store.effective_tmdb_api_key", lambda: None
    )

    result = send_to_tracker(
        release_name="Movie.2020.BluRay-TEAM",
        staged_path=str(staged), torrent_path=str(torrent), nfo_path=str(nfo),
        profile="c411", media_type="movie", tmdb_id=603,
    )

    assert result.presentation_warning is not None
    assert "TMDB" in result.presentation_warning


def test_send_to_tracker_no_presentation_warning_when_tmdb_key_configured(tmp_path, monkeypatch):
    staged = tmp_path / "Movie.2020.BluRay-TEAM.mkv"
    staged.write_bytes(b"video")
    torrent = tmp_path / "Movie.2020.BluRay-TEAM.torrent"
    torrent.write_bytes(b"torrent")
    nfo = tmp_path / "Movie.2020.BluRay-TEAM.nfo"
    nfo.write_text("General\nFormat : Matroska", encoding="utf-8")

    _basic_send_to_tracker_mocks(monkeypatch)
    monkeypatch.setattr(
        "nfogen.upload_prep.gapscan_config_store.effective_tmdb_api_key", lambda: "tmdb-secret"
    )
    monkeypatch.setattr(
        "nfogen.upload_prep.TMDBClient",
        lambda *a, **k: type(
            "F", (), {
                "get_movie_extra": lambda self, tmdb_id, language="fr-FR": TMDBExtraDetails(country="France"),
                "close": lambda self: None,
            },
        )(),
    )

    result = send_to_tracker(
        release_name="Movie.2020.BluRay-TEAM",
        staged_path=str(staged), torrent_path=str(torrent), nfo_path=str(nfo),
        profile="c411", media_type="movie", tmdb_id=603,
    )

    assert result.presentation_warning is None


def test_send_to_tracker_warns_when_web_source_without_detectable_platform(tmp_path, monkeypatch):
    """Audit de conformite C411, 2026-09-13 -- page "Description & NFO" :
    "Plateforme VOD source" obligatoire si la source est WEB/WEB-DL ; page
    "Films & Videos", section "Les Sources" : absence de la mention ->
    refus de la TP. Cle TMDB configuree ici pour isoler ce SEUL
    avertissement (pas melange avec celui de la cle TMDB manquante)."""
    staged = tmp_path / "Movie.2020.1080p.WEB.AC3.x264-TEAM.mkv"
    staged.write_bytes(b"video")
    torrent = tmp_path / "Movie.2020.1080p.WEB.AC3.x264-TEAM.torrent"
    torrent.write_bytes(b"torrent")
    nfo = tmp_path / "Movie.2020.1080p.WEB.AC3.x264-TEAM.nfo"
    nfo.write_text("General\nFormat : Matroska", encoding="utf-8")

    _basic_send_to_tracker_mocks(monkeypatch)
    monkeypatch.setattr(
        "nfogen.upload_prep.gapscan_config_store.effective_tmdb_api_key", lambda: "tmdb-secret"
    )
    monkeypatch.setattr(
        "nfogen.upload_prep.TMDBClient",
        lambda *a, **k: type(
            "F", (), {
                "get_movie_extra": lambda self, tmdb_id, language="fr-FR": TMDBExtraDetails(country="France"),
                "close": lambda self: None,
            },
        )(),
    )

    result = send_to_tracker(
        release_name="Movie.2020.1080p.WEB.AC3.x264-TEAM",
        staged_path=str(staged), torrent_path=str(torrent), nfo_path=str(nfo),
        profile="c411", media_type="movie", tmdb_id=603,
    )

    assert result.presentation_warning is not None
    assert "Plateforme VOD" in result.presentation_warning
    assert "TMDB" not in result.presentation_warning


def test_send_to_tracker_no_vod_warning_and_platform_in_description_when_detected(tmp_path, monkeypatch):
    """Source WEB.NF (deja normalisee par name_proposal.source_aliases,
    voir rules.json) : la plateforme est detectable -- aucun avertissement,
    et la description doit mentionner "Netflix" (vod_platform_names)."""
    staged = tmp_path / "Movie.2020.1080p.WEB.NF.AC3.x264-TEAM.mkv"
    staged.write_bytes(b"video")
    torrent = tmp_path / "Movie.2020.1080p.WEB.NF.AC3.x264-TEAM.torrent"
    torrent.write_bytes(b"torrent")
    nfo = tmp_path / "Movie.2020.1080p.WEB.NF.AC3.x264-TEAM.nfo"
    nfo.write_text("General\nFormat : Matroska", encoding="utf-8")

    _basic_send_to_tracker_mocks(monkeypatch)
    monkeypatch.setattr(
        "nfogen.upload_prep.gapscan_config_store.effective_tmdb_api_key", lambda: "tmdb-secret"
    )
    monkeypatch.setattr(
        "nfogen.upload_prep.TMDBClient",
        lambda *a, **k: type(
            "F", (), {
                "get_movie_extra": lambda self, tmdb_id, language="fr-FR": TMDBExtraDetails(country="France"),
                "close": lambda self: None,
            },
        )(),
    )
    captured = {}

    class FakeUploadClient:
        def __init__(self, *args, **kwargs):
            pass

        def check_duplicates(self, tmdb_id, tmdb_type):
            return []

        def create_draft(self, **kwargs):
            captured.update(kwargs)
            return {"id": 900, "url": "https://c411.org/user/drafts/900"}

        def close(self):
            pass

    monkeypatch.setattr("nfogen.upload_prep.C411UploadClient", FakeUploadClient)

    result = send_to_tracker(
        release_name="Movie.2020.1080p.WEB.NF.AC3.x264-TEAM",
        staged_path=str(staged), torrent_path=str(torrent), nfo_path=str(nfo),
        profile="c411", media_type="movie", tmdb_id=603,
    )

    assert result.presentation_warning is None
    assert "[b]Plateforme VOD :[/b] Netflix" in captured["description"]


def test_send_to_tracker_no_vod_warning_for_non_web_source(tmp_path, monkeypatch):
    """Non-regression : une source non-WEB (ex. BluRay) ne doit jamais
    declencher l'avertissement "Plateforme VOD", meme sans cle TMDB
    configuree (les deux avertissements sont independants)."""
    staged = tmp_path / "Movie.2020.1080p.BluRay.AC3.x264-TEAM.mkv"
    staged.write_bytes(b"video")
    torrent = tmp_path / "Movie.2020.1080p.BluRay.AC3.x264-TEAM.torrent"
    torrent.write_bytes(b"torrent")
    nfo = tmp_path / "Movie.2020.1080p.BluRay.AC3.x264-TEAM.nfo"
    nfo.write_text("General\nFormat : Matroska", encoding="utf-8")

    _basic_send_to_tracker_mocks(monkeypatch)
    monkeypatch.setattr(
        "nfogen.upload_prep.gapscan_config_store.effective_tmdb_api_key", lambda: None
    )

    result = send_to_tracker(
        release_name="Movie.2020.1080p.BluRay.AC3.x264-TEAM",
        staged_path=str(staged), torrent_path=str(torrent), nfo_path=str(nfo),
        profile="c411", media_type="movie", tmdb_id=603,
    )

    assert result.presentation_warning is not None
    assert "Plateforme VOD" not in result.presentation_warning
    assert "TMDB" in result.presentation_warning


def test_send_to_tracker_movie_creates_a_draft(tmp_path, monkeypatch):
    staged = tmp_path / "Movie.2020.MULTI.VFF.1080p.BluRay.HDLight.AC3.x264-TEAM.mkv"
    staged.write_bytes(b"video")
    torrent = tmp_path / "Movie.2020.MULTI.VFF.1080p.BluRay.HDLight.AC3.x264-TEAM.torrent"
    torrent.write_bytes(b"torrent")
    nfo = tmp_path / "Movie.2020.MULTI.VFF.1080p.BluRay.HDLight.AC3.x264-TEAM.nfo"
    nfo.write_text("General\nFormat : Matroska", encoding="utf-8")

    monkeypatch.setattr(
        "nfogen.upload_prep.gapscan_config_store.effective_tracker",
        lambda profile: ("api-key", "https://c411.org"),
    )

    class FakeRadarrClient:
        def __init__(self, *args, **kwargs):
            pass

        def get_movie_details(self, movie_id):
            from nfogen.radarr_client import RadarrMovieDetails
            assert movie_id == 42
            return RadarrMovieDetails(overview="Synopsis test.", genres=["Action"])

        def close(self):
            pass

    monkeypatch.setattr("nfogen.upload_prep.RadarrClient", FakeRadarrClient)
    monkeypatch.setattr(
        "nfogen.upload_prep.gapscan_config_store.effective_radarr",
        lambda: ("http://radarr.local", "radarr-key"),
    )

    captured: dict = {}

    class FakeUploadClient:
        def __init__(self, *args, **kwargs):
            pass

        def check_duplicates(self, tmdb_id, tmdb_type):
            captured["duplicates_checked"] = (tmdb_id, tmdb_type)
            return []

        def create_draft(self, **kwargs):
            captured["create_draft_kwargs"] = kwargs
            return {"id": 555, "url": "https://c411.org/user/drafts/555"}

        def close(self):
            pass

    monkeypatch.setattr("nfogen.upload_prep.C411UploadClient", FakeUploadClient)

    result = send_to_tracker(
        release_name="Movie.2020.MULTI.VFF.1080p.BluRay.HDLight.AC3.x264-TEAM",
        staged_path=str(staged), torrent_path=str(torrent), nfo_path=str(nfo),
        profile="c411", media_type="movie", radarr_movie_id=42, tmdb_id=603,
    )

    assert result.draft_id == 555
    assert result.draft_url == "https://c411.org/user/drafts/555"
    assert result.duplicate_warning is None
    assert captured["duplicates_checked"] == (603, "movie")
    kwargs = captured["create_draft_kwargs"]
    assert kwargs["title"] == "Movie.2020.MULTI.VFF.1080p.BluRay.HDLight.AC3.x264-TEAM"
    assert "Synopsis test." in kwargs["description"]
    assert kwargs["category_id"] == 1
    assert kwargs["subcategory_id"] == 6
    assert kwargs["options"] == {"1": [4], "2": 413}  # Multi (MULTI.VFF) + BluRay.HDLight
    # -- valeur 4 (Multi), pas 2 (VFF seul) : bug reel corrige (moderation C411,
    # 2026-09-10) -- le regex du capture "language" ignorait le prefixe "MULTI."


def test_send_to_tracker_description_includes_new_metadata_fields(tmp_path, monkeypatch):
    """`release_date`/`runtime`/
    `studio`/`certification` (confirmes disponibles via Radarr en
    conditions reelles) et `team`/`file_count`/`total_size_bytes`
    (deja connus a ce stade) doivent apparaitre dans la description --
    `audio_languages` restait meme cable en dur a [] jusqu'ici."""
    staged = tmp_path / "Movie.2020.MULTI.VFF.1080p.BluRay-TEAM.mkv"
    staged.write_bytes(b"video")
    torrent = tmp_path / "Movie.2020.MULTI.VFF.1080p.BluRay-TEAM.torrent"
    torrent.write_bytes(b"torrent")
    nfo = tmp_path / "Movie.2020.MULTI.VFF.1080p.BluRay-TEAM.nfo"
    nfo.write_text("General\nFormat : Matroska", encoding="utf-8")

    monkeypatch.setattr(
        "nfogen.upload_prep.gapscan_config_store.effective_tracker",
        lambda profile: ("api-key", "https://c411.org"),
    )

    class FakeRadarrClient:
        def __init__(self, *args, **kwargs):
            pass

        def get_movie_details(self, movie_id):
            from nfogen.radarr_client import RadarrMovieDetails
            return RadarrMovieDetails(
                overview="Synopsis test.", release_date="2020-05-01",
                runtime_minutes=108, studio="Test Studio", certification="12",
            )

        def close(self):
            pass

    monkeypatch.setattr("nfogen.upload_prep.RadarrClient", FakeRadarrClient)
    monkeypatch.setattr(
        "nfogen.upload_prep.gapscan_config_store.effective_radarr",
        lambda: ("http://radarr.local", "radarr-key"),
    )

    captured: dict = {}

    class FakeUploadClient:
        def __init__(self, *args, **kwargs):
            pass

        def create_draft(self, **kwargs):
            captured["kwargs"] = kwargs
            return {"id": 558, "url": "https://c411.org/user/drafts/558"}

        def close(self):
            pass

    monkeypatch.setattr("nfogen.upload_prep.C411UploadClient", FakeUploadClient)

    send_to_tracker(
        release_name="Movie.2020.MULTI.VFF.1080p.BluRay-TEAM",
        staged_path=str(staged), torrent_path=str(torrent), nfo_path=str(nfo),
        profile="c411", media_type="movie", radarr_movie_id=42,
    )

    description = captured["kwargs"]["description"]
    assert "2020-05-01" in description
    assert "1h48min" in description
    assert "Test Studio" in description
    assert "12" in description
    assert "TEAM" in description  # team, extrait du release_name
    assert "Movie.2020.MULTI.VFF.1080p.BluRay-TEAM" in description  # release_name
    assert "MKV" in description  # container, derive de l'extension du fichier mis en scene


def test_send_to_tracker_description_includes_hdr_format(tmp_path, monkeypatch):
    """Template C411 perso avec
    {{HDR}} : nfogen doit s'en inspirer."""
    staged = tmp_path / "Movie.2020.2160p.UHD.BluRay-TEAM.mkv"
    staged.write_bytes(b"video")
    torrent = tmp_path / "Movie.2020.2160p.UHD.BluRay-TEAM.torrent"
    torrent.write_bytes(b"torrent")
    nfo = tmp_path / "Movie.2020.2160p.UHD.BluRay-TEAM.nfo"
    nfo.write_text("General\nFormat : Matroska", encoding="utf-8")

    monkeypatch.setattr(
        "nfogen.upload_prep.gapscan_config_store.effective_tracker",
        lambda profile: ("api-key", "https://c411.org"),
    )
    monkeypatch.setattr(
        "nfogen.upload_prep.extract.extract_video_metadata",
        lambda path: {"container": "MKV", "hdr_format": "Dolby Vision"},
    )

    captured: dict = {}

    class FakeUploadClient:
        def __init__(self, *args, **kwargs):
            pass

        def create_draft(self, **kwargs):
            captured["kwargs"] = kwargs
            return {"id": 559, "url": "https://c411.org/user/drafts/559"}

        def close(self):
            pass

    monkeypatch.setattr("nfogen.upload_prep.C411UploadClient", FakeUploadClient)

    send_to_tracker(
        release_name="Movie.2020.2160p.UHD.BluRay-TEAM",
        staged_path=str(staged), torrent_path=str(torrent), nfo_path=str(nfo),
        profile="c411", media_type="movie",
    )

    assert "Dolby Vision" in captured["kwargs"]["description"]


def test_send_to_tracker_records_history_on_success(tmp_path, monkeypatch):
    staged = tmp_path / "Movie.2020.MULTI.VFF.1080p.BluRay.HDLight.AC3.x264-TEAM.mkv"
    staged.write_bytes(b"video")
    torrent = tmp_path / "Movie.2020.MULTI.VFF.1080p.BluRay.HDLight.AC3.x264-TEAM.torrent"
    torrent.write_bytes(b"torrent")
    nfo = tmp_path / "Movie.2020.MULTI.VFF.1080p.BluRay.HDLight.AC3.x264-TEAM.nfo"
    nfo.write_text("General\nFormat : Matroska", encoding="utf-8")

    monkeypatch.setattr(
        "nfogen.upload_prep.gapscan_config_store.effective_tracker",
        lambda profile: ("api-key", "https://c411.org"),
    )

    class FakeRadarrClient:
        def __init__(self, *args, **kwargs):
            pass

        def get_movie_details(self, movie_id):
            from nfogen.radarr_client import RadarrMovieDetails
            return RadarrMovieDetails(overview="Synopsis test.", genres=["Action"])

        def close(self):
            pass

    monkeypatch.setattr("nfogen.upload_prep.RadarrClient", FakeRadarrClient)
    monkeypatch.setattr(
        "nfogen.upload_prep.gapscan_config_store.effective_radarr",
        lambda: ("http://radarr.local", "radarr-key"),
    )

    class FakeUploadClient:
        def __init__(self, *args, **kwargs):
            pass

        def check_duplicates(self, tmdb_id, tmdb_type):
            return []

        def create_draft(self, **kwargs):
            return {"id": 555, "url": "https://c411.org/user/drafts/555"}

        def close(self):
            pass

    monkeypatch.setattr("nfogen.upload_prep.C411UploadClient", FakeUploadClient)

    send_to_tracker(
        release_name="Movie.2020.MULTI.VFF.1080p.BluRay.HDLight.AC3.x264-TEAM",
        staged_path=str(staged), torrent_path=str(torrent), nfo_path=str(nfo),
        profile="c411", media_type="movie", radarr_movie_id=42, tmdb_id=603,
    )

    key = upload_history_store.processed_key("movie", 42, None)
    assert upload_history_store.is_processed(key)


def test_send_to_tracker_without_identifiers_does_not_record_history(tmp_path, monkeypatch):
    staged = tmp_path / "Movie.2020.MULTI.VFF.1080p.BluRay.HDLight.AC3.x264-TEAM.mkv"
    staged.write_bytes(b"video")
    torrent = tmp_path / "Movie.2020.MULTI.VFF.1080p.BluRay.HDLight.AC3.x264-TEAM.torrent"
    torrent.write_bytes(b"torrent")
    nfo = tmp_path / "Movie.2020.MULTI.VFF.1080p.BluRay.HDLight.AC3.x264-TEAM.nfo"
    nfo.write_text("General\nFormat : Matroska", encoding="utf-8")

    monkeypatch.setattr(
        "nfogen.upload_prep.gapscan_config_store.effective_tracker",
        lambda profile: ("api-key", "https://c411.org"),
    )

    class FakeUploadClient:
        def __init__(self, *args, **kwargs):
            pass

        def check_duplicates(self, tmdb_id, tmdb_type):
            return []

        def create_draft(self, **kwargs):
            return {"id": 555, "url": "https://c411.org/user/drafts/555"}

        def close(self):
            pass

    monkeypatch.setattr("nfogen.upload_prep.C411UploadClient", FakeUploadClient)

    send_to_tracker(
        release_name="Movie.2020.MULTI.VFF.1080p.BluRay.HDLight.AC3.x264-TEAM",
        staged_path=str(staged), torrent_path=str(torrent), nfo_path=str(nfo),
        profile="c411",  # aucun identifiant Radarr/Sonarr fourni
    )

    assert not upload_history_store.is_processed(("movie", 42))


def test_send_to_tracker_series_without_tmdb_id_skips_duplicate_check_with_a_warning(tmp_path, monkeypatch):
    """`tmdb_id` absent reste possible mais anormal cote serie aussi : Sonarr
    expose bien un `tmdbId` (confirme en conditions reelles, 2026-09-06 --
    voir gapscan.py:scan_series_season), donc ce n'est PAS une limitation
    permanente. Seul un cas rare (Sonarr n'a pas trouve de correspondance
    TMDB pour cette serie precise) laisserait tmdb_id absent ici."""
    staged = tmp_path / "Show.S01.MULTI.VFF.1080p.WEB.AC3.x264-TEAM"
    staged.mkdir()
    torrent = tmp_path / "Show.S01.MULTI.VFF.1080p.WEB.AC3.x264-TEAM.torrent"
    torrent.write_bytes(b"torrent")
    nfo = tmp_path / "Show.S01.MULTI.VFF.1080p.WEB.AC3.x264-TEAM.nfo"
    nfo.write_text("General\nFormat : Matroska", encoding="utf-8")

    monkeypatch.setattr(
        "nfogen.upload_prep.gapscan_config_store.effective_tracker",
        lambda profile: ("api-key", "https://c411.org"),
    )

    class FakeSonarrClient:
        def __init__(self, *args, **kwargs):
            pass

        def get_series_details(self, series_id):
            from nfogen.sonarr_client import SonarrSeriesDetails
            return SonarrSeriesDetails(overview="Synopsis serie.")

        def close(self):
            pass

    monkeypatch.setattr("nfogen.upload_prep.SonarrClient", FakeSonarrClient)
    monkeypatch.setattr(
        "nfogen.upload_prep.gapscan_config_store.effective_sonarr",
        lambda: ("http://sonarr.local", "sonarr-key"),
    )

    class FakeUploadClient:
        def __init__(self, *args, **kwargs):
            pass

        def create_draft(self, **kwargs):
            return {"id": 556, "url": "https://c411.org/user/drafts/556"}

        def close(self):
            pass

    monkeypatch.setattr("nfogen.upload_prep.C411UploadClient", FakeUploadClient)

    result = send_to_tracker(
        release_name="Show.S01.MULTI.VFF.1080p.WEB.AC3.x264-TEAM",
        staged_path=str(staged), torrent_path=str(torrent), nfo_path=str(nfo),
        profile="c411", media_type="series", sonarr_series_id=99, season_number=1,
        # tmdb_id absent : cas desormais rare cote serie (voir docstring)
    )

    assert result.draft_id == 556
    assert result.duplicate_warning is not None
    assert "TMDB" in result.duplicate_warning


def test_send_to_tracker_movie_without_tmdb_id_warns(tmp_path, monkeypatch):
    """Contrairement a une serie (voir le test precedent), un film sans
    tmdb_id est anormal -- Radarr est TMDB-natif -- donc toujours signale."""
    staged = tmp_path / "Movie.2020.MULTI.VFF.1080p.BluRay-TEAM.mkv"
    staged.write_bytes(b"video")
    torrent = tmp_path / "Movie.2020.MULTI.VFF.1080p.BluRay-TEAM.torrent"
    torrent.write_bytes(b"torrent")
    nfo = tmp_path / "Movie.2020.MULTI.VFF.1080p.BluRay-TEAM.nfo"
    nfo.write_text("General\nFormat : Matroska", encoding="utf-8")

    monkeypatch.setattr(
        "nfogen.upload_prep.gapscan_config_store.effective_tracker",
        lambda profile: ("api-key", "https://c411.org"),
    )

    class FakeUploadClient:
        def __init__(self, *args, **kwargs):
            pass

        def create_draft(self, **kwargs):
            return {"id": 557, "url": "https://c411.org/user/drafts/557"}

        def close(self):
            pass

    monkeypatch.setattr("nfogen.upload_prep.C411UploadClient", FakeUploadClient)

    result = send_to_tracker(
        release_name="Movie.2020.MULTI.VFF.1080p.BluRay-TEAM",
        staged_path=str(staged), torrent_path=str(torrent), nfo_path=str(nfo),
        profile="c411", media_type="movie", radarr_movie_id=42,
        # tmdb_id absent : anormal cote film, doit rester signale
    )

    assert result.draft_id == 557
    assert result.duplicate_warning is not None
    assert "TMDB" in result.duplicate_warning


def test_send_to_tracker_updates_an_existing_draft_when_draft_id_given(tmp_path, monkeypatch):
    staged = tmp_path / "Movie.2020.BluRay-TEAM.mkv"
    staged.write_bytes(b"video")
    torrent = tmp_path / "Movie.2020.BluRay-TEAM.torrent"
    torrent.write_bytes(b"torrent")
    nfo = tmp_path / "Movie.2020.BluRay-TEAM.nfo"
    nfo.write_text("General\nFormat : Matroska", encoding="utf-8")

    monkeypatch.setattr(
        "nfogen.upload_prep.gapscan_config_store.effective_tracker",
        lambda profile: ("api-key", "https://c411.org"),
    )

    class FakeRadarrClient:
        def __init__(self, *args, **kwargs):
            pass

        def get_movie_details(self, movie_id):
            from nfogen.radarr_client import RadarrMovieDetails
            return RadarrMovieDetails()

        def close(self):
            pass

    monkeypatch.setattr("nfogen.upload_prep.RadarrClient", FakeRadarrClient)
    monkeypatch.setattr(
        "nfogen.upload_prep.gapscan_config_store.effective_radarr",
        lambda: ("http://radarr.local", "radarr-key"),
    )

    captured: dict = {}

    class FakeUploadClient:
        def __init__(self, *args, **kwargs):
            pass

        def check_duplicates(self, tmdb_id, tmdb_type):
            return []

        def update_draft(self, draft_id, **kwargs):
            captured["draft_id"] = draft_id
            return {"id": draft_id, "url": f"https://c411.org/user/drafts/{draft_id}"}

        def close(self):
            pass

    monkeypatch.setattr("nfogen.upload_prep.C411UploadClient", FakeUploadClient)

    result = send_to_tracker(
        release_name="Movie.2020.BluRay-TEAM",
        staged_path=str(staged), torrent_path=str(torrent), nfo_path=str(nfo),
        profile="c411", media_type="movie", radarr_movie_id=1, tmdb_id=1, draft_id=555,
    )

    assert captured["draft_id"] == 555
    assert result.draft_id == 555


def _basic_send_to_tracker_mocks(monkeypatch) -> None:
    """Setup minimal partage par les tests TMDB ci-dessous : tracker
    configure, brouillon accepte, aucun Radarr/Sonarr (non pertinent pour
    ces tests -- seul l'appel TMDB nous interesse)."""
    monkeypatch.setattr(
        "nfogen.upload_prep.gapscan_config_store.effective_tracker",
        lambda profile: ("api-key", "https://c411.org"),
    )

    class FakeUploadClient:
        def __init__(self, *args, **kwargs):
            pass

        def check_duplicates(self, tmdb_id, tmdb_type):
            return []

        def create_draft(self, **kwargs):
            return {"id": 900, "url": "https://c411.org/user/drafts/900"}

        def close(self):
            pass

    monkeypatch.setattr("nfogen.upload_prep.C411UploadClient", FakeUploadClient)


def test_send_to_tracker_calls_tmdb_when_key_configured_and_tmdb_id_present(tmp_path, monkeypatch):
    staged = tmp_path / "Movie.2020.BluRay-TEAM.mkv"
    staged.write_bytes(b"video")
    torrent = tmp_path / "Movie.2020.BluRay-TEAM.torrent"
    torrent.write_bytes(b"torrent")
    nfo = tmp_path / "Movie.2020.BluRay-TEAM.nfo"
    nfo.write_text("General\nFormat : Matroska", encoding="utf-8")

    _basic_send_to_tracker_mocks(monkeypatch)
    monkeypatch.setattr(
        "nfogen.upload_prep.gapscan_config_store.effective_tmdb_api_key", lambda: "tmdb-secret"
    )
    calls: list[str] = []

    class FakeTMDBClient:
        def __init__(self, api_key, **kwargs):
            calls.append(api_key)

        def get_movie_extra(self, tmdb_id, language="fr-FR"):
            return TMDBExtraDetails(country="France", vote_average=7.8, creators=[])

        def close(self):
            pass

    monkeypatch.setattr("nfogen.upload_prep.TMDBClient", FakeTMDBClient)

    send_to_tracker(
        release_name="Movie.2020.BluRay-TEAM",
        staged_path=str(staged), torrent_path=str(torrent), nfo_path=str(nfo),
        profile="c411", media_type="movie", tmdb_id=603,
    )

    assert calls == ["tmdb-secret"]


def test_send_to_tracker_prefers_tmdb_french_overview_over_radarr(tmp_path, monkeypatch):
    """"Le synopsis est en
    anglais" -- l'overview de Radarr peut etre dans n'importe quelle langue
    (config metadata Radarr, jamais controlee par nfogen). Des qu'une
    traduction francaise existe cote TMDB, elle doit gagner sur l'overview
    Radarr dans la description finale."""
    staged = tmp_path / "Movie.2020.BluRay-TEAM.mkv"
    staged.write_bytes(b"video")
    torrent = tmp_path / "Movie.2020.BluRay-TEAM.torrent"
    torrent.write_bytes(b"torrent")
    nfo = tmp_path / "Movie.2020.BluRay-TEAM.nfo"
    nfo.write_text("General\nFormat : Matroska", encoding="utf-8")

    monkeypatch.setattr(
        "nfogen.upload_prep.gapscan_config_store.effective_tracker",
        lambda profile: ("api-key", "https://c411.org"),
    )
    monkeypatch.setattr(
        "nfogen.upload_prep.gapscan_config_store.effective_radarr",
        lambda: ("http://radarr.local", "radarr-key"),
    )
    monkeypatch.setattr(
        "nfogen.upload_prep.gapscan_config_store.effective_tmdb_api_key", lambda: "tmdb-secret"
    )

    class FakeRadarrClient:
        def __init__(self, *args, **kwargs):
            pass

        def get_movie_details(self, movie_id):
            from nfogen.radarr_client import RadarrMovieDetails
            return RadarrMovieDetails(overview="English synopsis from Radarr.", genres=["Action"])

        def close(self):
            pass

    monkeypatch.setattr("nfogen.upload_prep.RadarrClient", FakeRadarrClient)

    class FakeTMDBClient:
        def __init__(self, api_key, **kwargs):
            pass

        def get_movie_extra(self, tmdb_id, language="fr-FR"):
            return TMDBExtraDetails(overview_localized="Synopsis français depuis TMDB.")

        def close(self):
            pass

    monkeypatch.setattr("nfogen.upload_prep.TMDBClient", FakeTMDBClient)

    captured: dict = {}

    class FakeUploadClient:
        def __init__(self, *args, **kwargs):
            pass

        def check_duplicates(self, tmdb_id, tmdb_type):
            return []

        def create_draft(self, **kwargs):
            captured["create_draft_kwargs"] = kwargs
            return {"id": 555, "url": "https://c411.org/user/drafts/555"}

        def close(self):
            pass

    monkeypatch.setattr("nfogen.upload_prep.C411UploadClient", FakeUploadClient)

    send_to_tracker(
        release_name="Movie.2020.BluRay-TEAM",
        staged_path=str(staged), torrent_path=str(torrent), nfo_path=str(nfo),
        profile="c411", media_type="movie", radarr_movie_id=42, tmdb_id=603,
    )

    description = captured["create_draft_kwargs"]["description"]
    assert "Synopsis français depuis TMDB." in description
    assert "English synopsis from Radarr." not in description


def test_send_to_tracker_keeps_radarr_overview_when_tmdb_has_no_french_translation(tmp_path, monkeypatch):
    """Repli explicite : si TMDB n'a pas de traduction francaise
    (`overview_localized=None`), le synopsis Radarr/Sonarr reste affiche -- jamais
    de section vide a la place."""
    staged = tmp_path / "Movie.2020.BluRay-TEAM.mkv"
    staged.write_bytes(b"video")
    torrent = tmp_path / "Movie.2020.BluRay-TEAM.torrent"
    torrent.write_bytes(b"torrent")
    nfo = tmp_path / "Movie.2020.BluRay-TEAM.nfo"
    nfo.write_text("General\nFormat : Matroska", encoding="utf-8")

    monkeypatch.setattr(
        "nfogen.upload_prep.gapscan_config_store.effective_tracker",
        lambda profile: ("api-key", "https://c411.org"),
    )
    monkeypatch.setattr(
        "nfogen.upload_prep.gapscan_config_store.effective_radarr",
        lambda: ("http://radarr.local", "radarr-key"),
    )
    monkeypatch.setattr(
        "nfogen.upload_prep.gapscan_config_store.effective_tmdb_api_key", lambda: "tmdb-secret"
    )

    class FakeRadarrClient:
        def __init__(self, *args, **kwargs):
            pass

        def get_movie_details(self, movie_id):
            from nfogen.radarr_client import RadarrMovieDetails
            return RadarrMovieDetails(overview="English synopsis from Radarr.", genres=["Action"])

        def close(self):
            pass

    monkeypatch.setattr("nfogen.upload_prep.RadarrClient", FakeRadarrClient)

    class FakeTMDBClient:
        def __init__(self, api_key, **kwargs):
            pass

        def get_movie_extra(self, tmdb_id, language="fr-FR"):
            return TMDBExtraDetails(overview_localized=None)

        def close(self):
            pass

    monkeypatch.setattr("nfogen.upload_prep.TMDBClient", FakeTMDBClient)

    captured: dict = {}

    class FakeUploadClient:
        def __init__(self, *args, **kwargs):
            pass

        def check_duplicates(self, tmdb_id, tmdb_type):
            return []

        def create_draft(self, **kwargs):
            captured["create_draft_kwargs"] = kwargs
            return {"id": 555, "url": "https://c411.org/user/drafts/555"}

        def close(self):
            pass

    monkeypatch.setattr("nfogen.upload_prep.C411UploadClient", FakeUploadClient)

    send_to_tracker(
        release_name="Movie.2020.BluRay-TEAM",
        staged_path=str(staged), torrent_path=str(torrent), nfo_path=str(nfo),
        profile="c411", media_type="movie", radarr_movie_id=42, tmdb_id=603,
    )

    assert "English synopsis from Radarr." in captured["create_draft_kwargs"]["description"]


def test_send_to_tracker_skips_tmdb_when_key_not_configured(tmp_path, monkeypatch):
    staged = tmp_path / "Movie.2020.BluRay-TEAM.mkv"
    staged.write_bytes(b"video")
    torrent = tmp_path / "Movie.2020.BluRay-TEAM.torrent"
    torrent.write_bytes(b"torrent")
    nfo = tmp_path / "Movie.2020.BluRay-TEAM.nfo"
    nfo.write_text("General\nFormat : Matroska", encoding="utf-8")

    _basic_send_to_tracker_mocks(monkeypatch)
    monkeypatch.setattr(
        "nfogen.upload_prep.gapscan_config_store.effective_tmdb_api_key", lambda: None
    )
    instantiated: list[bool] = []
    monkeypatch.setattr(
        "nfogen.upload_prep.TMDBClient",
        lambda *a, **k: instantiated.append(True),
    )

    send_to_tracker(
        release_name="Movie.2020.BluRay-TEAM",
        staged_path=str(staged), torrent_path=str(torrent), nfo_path=str(nfo),
        profile="c411", media_type="movie", tmdb_id=603,
    )

    assert instantiated == []


def test_send_to_tracker_tmdb_failure_does_not_block_send(tmp_path, monkeypatch):
    staged = tmp_path / "Movie.2020.BluRay-TEAM.mkv"
    staged.write_bytes(b"video")
    torrent = tmp_path / "Movie.2020.BluRay-TEAM.torrent"
    torrent.write_bytes(b"torrent")
    nfo = tmp_path / "Movie.2020.BluRay-TEAM.nfo"
    nfo.write_text("General\nFormat : Matroska", encoding="utf-8")

    _basic_send_to_tracker_mocks(monkeypatch)
    monkeypatch.setattr(
        "nfogen.upload_prep.gapscan_config_store.effective_tmdb_api_key", lambda: "tmdb-secret"
    )

    class FailingTMDBClient:
        def __init__(self, api_key, **kwargs):
            pass

        def get_movie_extra(self, tmdb_id, language="fr-FR"):
            raise TMDBError("boom")

        def close(self):
            pass

    monkeypatch.setattr("nfogen.upload_prep.TMDBClient", FailingTMDBClient)

    result = send_to_tracker(
        release_name="Movie.2020.BluRay-TEAM",
        staged_path=str(staged), torrent_path=str(torrent), nfo_path=str(nfo),
        profile="c411", media_type="movie", tmdb_id=603,
    )

    assert result.draft_id == 900  # n'a pas leve, la description s'est generee sans TMDB


def test_send_to_tracker_direct_adds_torrent_to_qbittorrent_on_success(tmp_path, monkeypatch):
    """Le torrent uploade directement
    (source=C411 deja inscrit, voir torrent_builder.py) n'etait jamais
    ajoute a qBittorrent -- deux etapes deliberement separees jusqu'ici
    (voir seed-queue), mais desormais automatique pour l'upload direct
    seulement (jamais pour un brouillon, qui reste prive tant que
    l'utilisateur ne le finalise pas lui-meme)."""
    staged = tmp_path / "Movie.2020.BluRay-TEAM.mkv"
    staged.write_bytes(b"video")
    torrent = tmp_path / "Movie.2020.BluRay-TEAM.torrent"
    torrent.write_bytes(b"torrent-bytes")
    nfo = tmp_path / "Movie.2020.BluRay-TEAM.nfo"
    nfo.write_text("General\nFormat : Matroska", encoding="utf-8")

    monkeypatch.setattr(
        "nfogen.upload_prep.gapscan_config_store.effective_tracker",
        lambda profile: ("api-key", "https://c411.org"),
    )
    monkeypatch.setattr(
        "nfogen.upload_prep.gapscan_config_store.effective_qbittorrent",
        lambda: ("http://qbittorrent.local:8080", "admin", "secret", True),
    )

    class FakeUploadClient:
        def __init__(self, *args, **kwargs):
            pass

        def check_duplicates(self, tmdb_id, tmdb_type):
            return []

        def upload_torrent(self, **kwargs):
            return {"id": 777, "url": "/torrents/abc123"}

        def close(self):
            pass

    monkeypatch.setattr("nfogen.upload_prep.C411UploadClient", FakeUploadClient)

    added: dict = {}

    class FakeQBittorrentClient:
        def __init__(self, *args, **kwargs):
            pass

        def add_torrent(self, torrent_bytes, save_path, filename, **kwargs):
            added["torrent_bytes"] = torrent_bytes
            added["save_path"] = save_path
            added["filename"] = filename

        def close(self):
            pass

    monkeypatch.setattr("nfogen.upload_prep.QBittorrentClient", FakeQBittorrentClient)

    result = send_to_tracker(
        release_name="Movie.2020.BluRay-TEAM",
        staged_path=str(staged), torrent_path=str(torrent), nfo_path=str(nfo),
        profile="c411", media_type="movie", tmdb_id=603, direct=True,
    )

    assert added["torrent_bytes"] == b"torrent-bytes"
    assert added["save_path"] == str(tmp_path)
    assert added["filename"] == "Movie.2020.BluRay-TEAM.torrent"
    assert result.seed_warning is None


def test_send_to_tracker_draft_never_adds_to_qbittorrent(tmp_path, monkeypatch):
    staged = tmp_path / "Movie.2020.BluRay-TEAM.mkv"
    staged.write_bytes(b"video")
    torrent = tmp_path / "Movie.2020.BluRay-TEAM.torrent"
    torrent.write_bytes(b"torrent-bytes")
    nfo = tmp_path / "Movie.2020.BluRay-TEAM.nfo"
    nfo.write_text("General\nFormat : Matroska", encoding="utf-8")

    monkeypatch.setattr(
        "nfogen.upload_prep.gapscan_config_store.effective_tracker",
        lambda profile: ("api-key", "https://c411.org"),
    )
    monkeypatch.setattr(
        "nfogen.upload_prep.gapscan_config_store.effective_qbittorrent",
        lambda: ("http://qbittorrent.local:8080", "admin", "secret", True),
    )

    class FakeUploadClient:
        def __init__(self, *args, **kwargs):
            pass

        def check_duplicates(self, tmdb_id, tmdb_type):
            return []

        def create_draft(self, **kwargs):
            return {"id": 555, "url": "https://c411.org/user/drafts/555"}

        def close(self):
            pass

    monkeypatch.setattr("nfogen.upload_prep.C411UploadClient", FakeUploadClient)

    called = []
    monkeypatch.setattr(
        "nfogen.upload_prep.QBittorrentClient", lambda *a, **k: called.append(True)
    )

    send_to_tracker(
        release_name="Movie.2020.BluRay-TEAM",
        staged_path=str(staged), torrent_path=str(torrent), nfo_path=str(nfo),
        profile="c411", media_type="movie", tmdb_id=603, direct=False,
    )

    assert called == []


def test_send_to_tracker_direct_seed_failure_does_not_block_upload_but_warns(tmp_path, monkeypatch):
    staged = tmp_path / "Movie.2020.BluRay-TEAM.mkv"
    staged.write_bytes(b"video")
    torrent = tmp_path / "Movie.2020.BluRay-TEAM.torrent"
    torrent.write_bytes(b"torrent-bytes")
    nfo = tmp_path / "Movie.2020.BluRay-TEAM.nfo"
    nfo.write_text("General\nFormat : Matroska", encoding="utf-8")

    monkeypatch.setattr(
        "nfogen.upload_prep.gapscan_config_store.effective_tracker",
        lambda profile: ("api-key", "https://c411.org"),
    )
    monkeypatch.setattr(
        "nfogen.upload_prep.gapscan_config_store.effective_qbittorrent",
        lambda: ("http://qbittorrent.local:8080", "admin", "secret", True),
    )

    class FakeUploadClient:
        def __init__(self, *args, **kwargs):
            pass

        def check_duplicates(self, tmdb_id, tmdb_type):
            return []

        def upload_torrent(self, **kwargs):
            return {"id": 777, "url": "/torrents/abc123"}

        def close(self):
            pass

    monkeypatch.setattr("nfogen.upload_prep.C411UploadClient", FakeUploadClient)

    class FailingQBittorrentClient:
        def __init__(self, *args, **kwargs):
            pass

        def add_torrent(self, torrent_bytes, save_path, filename, **kwargs):
            raise QBittorrentError("Connexion échouée")

        def close(self):
            pass

    monkeypatch.setattr("nfogen.upload_prep.QBittorrentClient", FailingQBittorrentClient)

    result = send_to_tracker(
        release_name="Movie.2020.BluRay-TEAM",
        staged_path=str(staged), torrent_path=str(torrent), nfo_path=str(nfo),
        profile="c411", media_type="movie", tmdb_id=603, direct=True,
    )

    assert result.draft_id == 777  # l'upload a quand meme reussi
    assert result.seed_warning is not None
    assert "qBittorrent" in result.seed_warning


def test_send_to_tracker_direct_seed_warns_when_qbittorrent_not_configured(tmp_path, monkeypatch):
    staged = tmp_path / "Movie.2020.BluRay-TEAM.mkv"
    staged.write_bytes(b"video")
    torrent = tmp_path / "Movie.2020.BluRay-TEAM.torrent"
    torrent.write_bytes(b"torrent-bytes")
    nfo = tmp_path / "Movie.2020.BluRay-TEAM.nfo"
    nfo.write_text("General\nFormat : Matroska", encoding="utf-8")

    monkeypatch.setattr(
        "nfogen.upload_prep.gapscan_config_store.effective_tracker",
        lambda profile: ("api-key", "https://c411.org"),
    )
    monkeypatch.setattr(
        "nfogen.upload_prep.gapscan_config_store.effective_qbittorrent", lambda: None
    )

    class FakeUploadClient:
        def __init__(self, *args, **kwargs):
            pass

        def check_duplicates(self, tmdb_id, tmdb_type):
            return []

        def upload_torrent(self, **kwargs):
            return {"id": 777, "url": "/torrents/abc123"}

        def close(self):
            pass

    monkeypatch.setattr("nfogen.upload_prep.C411UploadClient", FakeUploadClient)

    result = send_to_tracker(
        release_name="Movie.2020.BluRay-TEAM",
        staged_path=str(staged), torrent_path=str(torrent), nfo_path=str(nfo),
        profile="c411", media_type="movie", tmdb_id=603, direct=True,
    )

    assert result.seed_warning is not None


def test_send_to_tracker_direct_calls_upload_torrent_not_drafts(tmp_path, monkeypatch):
    """Retour d'un membre de l'equipe C411, 2026-09-07 : vrai endpoint
    d'upload direct (POST /api/torrents), distinct des brouillons."""
    staged = tmp_path / "Movie.2020.BluRay-TEAM.mkv"
    staged.write_bytes(b"video")
    torrent = tmp_path / "Movie.2020.BluRay-TEAM.torrent"
    torrent.write_bytes(b"torrent")
    nfo = tmp_path / "Movie.2020.BluRay-TEAM.nfo"
    nfo.write_text("General\nFormat : Matroska", encoding="utf-8")

    monkeypatch.setattr(
        "nfogen.upload_prep.gapscan_config_store.effective_tracker",
        lambda profile: ("api-key", "https://c411.org"),
    )
    calls: list[str] = []

    class FakeUploadClient:
        def __init__(self, *args, **kwargs):
            pass

        def check_duplicates(self, tmdb_id, tmdb_type):
            return []

        def upload_torrent(self, **kwargs):
            calls.append("upload_torrent")
            return {"id": 777, "url": "/torrents/abc123"}

        def create_draft(self, **kwargs):
            calls.append("create_draft")
            return {"id": 555, "url": "https://c411.org/user/drafts/555"}

        def update_draft(self, draft_id, **kwargs):
            calls.append("update_draft")
            return {"id": draft_id, "url": "https://c411.org/user/drafts/555"}

        def close(self):
            pass

    monkeypatch.setattr("nfogen.upload_prep.C411UploadClient", FakeUploadClient)

    result = send_to_tracker(
        release_name="Movie.2020.BluRay-TEAM",
        staged_path=str(staged), torrent_path=str(torrent), nfo_path=str(nfo),
        profile="c411", media_type="movie", tmdb_id=603, direct=True,
        draft_id=999,  # ignore en mode direct -- ne doit jamais declencher update_draft
    )

    assert calls == ["upload_torrent"]
    assert result.draft_id == 777


def test_send_to_tracker_direct_prefixes_relative_url_with_tracker_domain(tmp_path, monkeypatch):
    staged = tmp_path / "Movie.2020.BluRay-TEAM.mkv"
    staged.write_bytes(b"video")
    torrent = tmp_path / "Movie.2020.BluRay-TEAM.torrent"
    torrent.write_bytes(b"torrent")
    nfo = tmp_path / "Movie.2020.BluRay-TEAM.nfo"
    nfo.write_text("General\nFormat : Matroska", encoding="utf-8")

    monkeypatch.setattr(
        "nfogen.upload_prep.gapscan_config_store.effective_tracker",
        lambda profile: ("api-key", "https://c411.org"),
    )

    class FakeUploadClient:
        def __init__(self, *args, **kwargs):
            pass

        def check_duplicates(self, tmdb_id, tmdb_type):
            return []

        def upload_torrent(self, **kwargs):
            return {"id": 777, "url": "/torrents/abc123"}

        def close(self):
            pass

    monkeypatch.setattr("nfogen.upload_prep.C411UploadClient", FakeUploadClient)

    result = send_to_tracker(
        release_name="Movie.2020.BluRay-TEAM",
        staged_path=str(staged), torrent_path=str(torrent), nfo_path=str(nfo),
        profile="c411", media_type="movie", tmdb_id=603, direct=True,
    )

    assert result.draft_url == "https://c411.org/torrents/abc123"


def test_send_to_tracker_requires_tracker_credentials(tmp_path, monkeypatch):
    monkeypatch.setattr(
        "nfogen.upload_prep.gapscan_config_store.effective_tracker", lambda profile: None
    )
    with pytest.raises(ValueError, match="[Cc]l[eé]"):
        send_to_tracker(
            release_name="X", staged_path="/x.mkv", torrent_path="/x.torrent", nfo_path="/x.nfo",
            profile="c411", media_type="movie",
        )


# --------------------------------------------------------------------------- #
# Audit securite, 2026-09-09 : source_path/staged_path/staged_name doivent
# etre valides -- avant ce correctif, un appelant authentifie pouvait forger
# n'importe quel chemin pour faire lire/copier/decoder un fichier arbitraire
# du serveur (voir AUTOMATION.md). Les tests ci-dessus restent inchanges
# (neutralises par la fixture autouse _allow_all_paths_by_default) ; ceux-ci
# reactivent les VRAIES fonctions pour prouver l'application reelle du
# controle.
# --------------------------------------------------------------------------- #
class _FakeGapResult:
    def __init__(self, local_paths):
        self.local_paths = local_paths


def test_path_within_accepts_a_path_under_root(tmp_path):
    from nfogen.upload_prep import _path_within

    root = tmp_path / "staging"
    root.mkdir()
    child = root / "sub" / "file.mkv"
    assert _path_within(str(child), str(root)) is True


def test_path_within_rejects_dot_dot_traversal(tmp_path):
    from nfogen.upload_prep import _path_within

    root = tmp_path / "staging"
    root.mkdir()
    escaped = root / ".." / "outside.mkv"
    assert _path_within(str(escaped), str(root)) is False


def test_path_within_rejects_absolute_override(tmp_path):
    """Cas reel de l'audit : pathlib.Path(root) / '/etc/x' renvoie
    directement Path('/etc/x') -- _path_within doit quand meme le
    detecter via .resolve(), pas via l'operateur '/' seul."""
    from nfogen.upload_prep import _path_within

    root = tmp_path / "staging"
    root.mkdir()
    outside = tmp_path / "elsewhere" / "evil.mkv"
    assert _path_within(str(outside), str(root)) is False


def test_validate_staged_path_raises_when_staging_dir_not_configured(monkeypatch):
    monkeypatch.setattr("nfogen.upload_prep.gapscan_config_store.effective_staging_dir", lambda: None)
    with pytest.raises(ValueError, match="dossier de mise en scène"):
        _real_validate_staged_path("/anything.mkv")


def test_validate_staged_path_accepts_a_path_under_staging_dir(tmp_path, monkeypatch):
    staging_dir = tmp_path / "staging"
    staging_dir.mkdir()
    monkeypatch.setattr(
        "nfogen.upload_prep.gapscan_config_store.effective_staging_dir", lambda: str(staging_dir)
    )
    _real_validate_staged_path(str(staging_dir / "Movie.2020.mkv"))  # ne leve pas


def test_validate_staged_path_rejects_a_path_outside_staging_dir(tmp_path, monkeypatch):
    staging_dir = tmp_path / "staging"
    staging_dir.mkdir()
    monkeypatch.setattr(
        "nfogen.upload_prep.gapscan_config_store.effective_staging_dir", lambda: str(staging_dir)
    )
    with pytest.raises(ValueError, match="dossier de mise en scène"):
        _real_validate_staged_path(str(tmp_path / "outside.mkv"))


def test_validate_known_source_paths_accepts_a_path_seen_in_a_scan(monkeypatch):
    monkeypatch.setattr(
        "nfogen.upload_prep.gapscan_runner.results", lambda **k: [_FakeGapResult(["/nas/movie.mkv"])]
    )
    _real_validate_known_source_paths(["/nas/movie.mkv"])  # ne leve pas


def test_validate_known_source_paths_rejects_a_path_never_seen_in_a_scan(monkeypatch):
    monkeypatch.setattr("nfogen.upload_prep.gapscan_runner.results", lambda **k: [])
    with pytest.raises(ValueError, match="non reconnu"):
        _real_validate_known_source_paths(["/etc/shadow"])


def test_commit_upload_rejects_a_source_path_never_seen_in_a_scan(tmp_path, monkeypatch):
    staging_dir = tmp_path / "staging"
    staging_dir.mkdir()
    _configure_staging(monkeypatch, staging_dir)
    monkeypatch.setattr("nfogen.upload_prep._validate_known_source_paths", _real_validate_known_source_paths)
    monkeypatch.setattr("nfogen.upload_prep.gapscan_runner.results", lambda **k: [])
    files = [ProposedFile(source_path=str(tmp_path / "forged.mkv"), staged_name="X.mkv")]

    with pytest.raises(ValueError, match="non reconnu"):
        commit_upload("X", files)


def test_commit_upload_rejects_a_staged_name_escaping_staging_dir(tmp_path, monkeypatch):
    """Cas de l'audit : staged_name='/etc/cron.d/evil' (ou '../../evil')
    ne doit jamais aboutir a une ecriture hors de staging_dir."""
    staging_dir = tmp_path / "staging"
    staging_dir.mkdir()
    _configure_staging(monkeypatch, staging_dir)
    monkeypatch.setattr("nfogen.upload_prep.validate_staged_path", _real_validate_staged_path)
    source = _make_source(tmp_path, "source.mkv")
    files = [ProposedFile(source_path=source, staged_name=str(tmp_path / "outside" / "evil.mkv"))]

    with pytest.raises(ValueError, match="dossier de mise en scène"):
        commit_upload("X", files)
    assert not (tmp_path / "outside" / "evil.mkv").exists()


def test_preview_upload_rejects_local_paths_never_seen_in_a_scan(monkeypatch):
    monkeypatch.setattr("nfogen.upload_prep._validate_known_source_paths", _real_validate_known_source_paths)
    monkeypatch.setattr("nfogen.upload_prep.gapscan_runner.results", lambda **k: [])

    with pytest.raises(ValueError, match="non reconnu"):
        preview_upload(["/nas/forged.mkv"])


def test_preview_upload_season_pack_rejects_local_paths_never_seen_in_a_scan(monkeypatch):
    monkeypatch.setattr("nfogen.upload_prep._validate_known_source_paths", _real_validate_known_source_paths)
    monkeypatch.setattr("nfogen.upload_prep.gapscan_runner.results", lambda **k: [])
    season_pack = SeasonPackRequest(
        title="Lucifer", team="Frosties", is_full_series=True,
        seasons=[SeasonPackSeasonFiles(season_number=5, local_paths=["/nas/forged.mkv"])],
    )

    with pytest.raises(ValueError, match="non reconnu"):
        preview_upload([], season_pack=season_pack)


def test_send_to_tracker_rejects_a_staged_path_outside_staging_dir(tmp_path, monkeypatch):
    monkeypatch.setattr("nfogen.upload_prep.validate_staged_path", _real_validate_staged_path)
    staging_dir = tmp_path / "staging"
    staging_dir.mkdir()
    monkeypatch.setattr(
        "nfogen.upload_prep.gapscan_config_store.effective_staging_dir", lambda: str(staging_dir)
    )

    with pytest.raises(ValueError, match="dossier de mise en scène"):
        send_to_tracker(
            release_name="X",
            staged_path=str(tmp_path / "etc" / "shadow"),
            torrent_path=str(staging_dir / "X.torrent"),
            nfo_path=str(staging_dir / "X.nfo"),
            profile="c411", media_type="movie",
        )


# _classify_subtitle_type -- exigence de moderation C411 : "0/3 pistes conformes". Les 3
# pistes du pack reel valaient toutes `Forced=No` (flag structurel
# MediaInfo, forge par HandBrake) tout en portant "French (Forced)" /
# "French (Forced Narrative)" / "English (CC)" dans leur `Title` libre --
# les cas ci-dessous reproduisent exactement ces 3 pistes reelles, plus le
# cas nominal (flag fiable) et les cas limites (aucun indice, mot-cle a
# l'interieur d'un autre mot).
def test_classify_subtitle_type_uses_reliable_forced_flag():
    assert _classify_subtitle_type(True, None) == "FORCÉ"


def test_classify_subtitle_type_defaults_to_complet_with_no_hint():
    assert _classify_subtitle_type(False, None) == "COMPLET"
    assert _classify_subtitle_type(False, "French") == "COMPLET"


def test_classify_subtitle_type_real_lucifer_s05_forced_track():
    """Piste #1 reelle (episode 1) : Forced=No mais Title="French
    (Forced) / French (Forced)"."""
    assert _classify_subtitle_type(False, "French (Forced) / French (Forced)") == "FORCÉ"


def test_classify_subtitle_type_real_lucifer_s05_forced_narrative_track():
    """Piste #2 reelle (episode 2) : Forced=No mais Title="French (Forced
    Narrative) / French (Forced Narrative)" -- C411 n'a pas de categorie
    Narrative separee, FORCÉ reste le bon classement."""
    text = "French (Forced Narrative) / French (Forced Narrative)"
    assert _classify_subtitle_type(False, text) == "FORCÉ"


def test_classify_subtitle_type_real_lucifer_s05_cc_track():
    """Piste #3 reelle (episode 2) : Forced=No, Title="English (CC) /
    English (CC)"."""
    assert _classify_subtitle_type(False, "English (CC) / English (CC)") == "CC"


def test_classify_subtitle_type_sdh_hint():
    assert _classify_subtitle_type(False, "English (SDH)") == "SDH"


def test_classify_subtitle_type_keyword_inside_another_word_is_not_a_false_positive():
    """"Cc" ne doit matcher que le mot "CC", jamais un sous-mot -- voir
    _SUBTITLE_TYPE_KEYWORDS (limites `\\b`)."""
    assert _classify_subtitle_type(False, "Accessible") == "COMPLET"


def test_audio_in_release_name_comes_from_best_real_french_track():
    """Rejet reel C411 (White Collar, 2026-09-19) : le titre disait AAC.2.0
    alors que la meilleure piste FR du NFO etait EAC3 5.1."""
    meta = _fake_metadata(
        audio_languages=["fr", "fr"],
        audio_tracks=[
            {"language": "fr", "channels": 2, "codec": "AAC", "commercial": None},
            {"language": "fr", "channels": 6, "codec": "E-AC-3", "commercial": "Dolby Digital Plus"},
        ],
    )
    with patch("nfogen.upload_prep.extract.extract_video_metadata", return_value=meta):
        proposals = preview_upload(["/media/White.Collar.S01E01.1080p.WEBDL.AAC.2.0.x264-TEAM.mkv"])
    name = proposals[0].release_name
    assert ".EAC3.5.1." in name
    assert "AAC" not in name
    assert proposals[0].files[0].staged_name.startswith(name)


def test_preview_uses_tmdb_localized_title_when_not_overridden(monkeypatch):
    """Rejet reel C411 : le titre doit etre le titre TMDB en francais
    (White Collar -> Fbi Duo Tres Special)."""
    monkeypatch.setattr(
        "nfogen.upload_prep._tmdb_localized_title", lambda *a, **k: "FBI : Duo tr\u00e8s sp\u00e9cial"
    )
    with patch("nfogen.upload_prep.extract.extract_video_metadata", return_value=_fake_metadata()):
        proposals = preview_upload(
            ["/media/White.Collar.S01E01.1080p.WEBDL.AAC.x264-TEAM.mkv"], tmdb_id=1, media_type="tv",
        )
    # "FBI" garde sa casse (acronyme, voir _capitalize_each_word) ; le
    # moderateur C411 ecrit "Fbi" dans sa suggestion automatique.
    assert proposals[0].release_name.startswith("FBI.Duo.Tres.Special.")


def test_explicit_title_override_beats_tmdb_title(monkeypatch):
    monkeypatch.setattr("nfogen.upload_prep._tmdb_localized_title", lambda *a, **k: "Titre TMDB")
    with patch("nfogen.upload_prep.extract.extract_video_metadata", return_value=_fake_metadata()):
        proposals = preview_upload(
            ["/media/White.Collar.S01E01.1080p.WEBDL.AAC.x264-TEAM.mkv"],
            title_override="Mon Titre", tmdb_id=1, media_type="tv",
        )
    assert proposals[0].release_name.startswith("Mon.Titre.")


def test_fallback_title_used_when_tmdb_has_no_title(monkeypatch):
    monkeypatch.setattr("nfogen.upload_prep._tmdb_localized_title", lambda *a, **k: None)
    with patch("nfogen.upload_prep.extract.extract_video_metadata", return_value=_fake_metadata()):
        proposals = preview_upload(
            ["/media/White.Collar.S01E01.1080p.WEBDL.AAC.x264-TEAM.mkv"],
            tmdb_id=1, media_type="tv", fallback_title="Titre Sonarr",
        )
    assert proposals[0].release_name.startswith("Titre.Sonarr.")


def test_reencoded_web_file_is_named_webrip_x264():
    """Rejet reel C411 (2026-09-19) : Encoding settings + source WEB."""
    meta = _fake_metadata(video_reencoded=True)
    with patch("nfogen.upload_prep.extract.extract_video_metadata", return_value=meta):
        proposals = preview_upload(["/media/Show.S01E01.1080p.WEBDL.AC3.x264-TEAM.mkv"])
    name = proposals[0].release_name
    assert ".WEBRip." in name
    assert ".x264-TEAM" in name


def test_validate_staged_path_returns_the_checked_real_path(tmp_path, monkeypatch):
    """CodeQL py/path-injection (alertes #20-#24, #26) : la valeur verifiee
    doit etre CELLE qu'on utilise ensuite -- validate_staged_path renvoie le
    chemin reel controle, que send_to_tracker lit a la place de l'entree brute."""
    import os

    staging_dir = tmp_path / "staging"
    staging_dir.mkdir()
    monkeypatch.setattr(
        "nfogen.upload_prep.gapscan_config_store.effective_staging_dir", lambda: str(staging_dir)
    )
    checked = _real_validate_staged_path(str(staging_dir / "sub" / ".." / "Movie.2020.mkv"))
    assert checked == os.path.realpath(staging_dir / "Movie.2020.mkv")


def test_validate_staged_path_rejects_a_sibling_sharing_the_prefix(tmp_path, monkeypatch):
    """'/x/staging-evil/f' commence par '/x/staging' : la comparaison doit
    porter sur 'staging' + separateur, pas sur un simple prefixe de texte."""
    staging_dir = tmp_path / "staging"
    staging_dir.mkdir()
    (tmp_path / "staging-evil").mkdir()
    monkeypatch.setattr(
        "nfogen.upload_prep.gapscan_config_store.effective_staging_dir", lambda: str(staging_dir)
    )
    with pytest.raises(ValueError, match="dossier de mise en scène"):
        _real_validate_staged_path(str(tmp_path / "staging-evil" / "f.mkv"))


def test_validate_staged_path_rejects_a_symlink_escaping_staging_dir(tmp_path, monkeypatch):
    import os

    staging_dir = tmp_path / "staging"
    staging_dir.mkdir()
    secret = tmp_path / "secret.txt"
    secret.write_text("x")
    link = staging_dir / "innocent.mkv"
    try:
        os.symlink(secret, link)
    except (OSError, NotImplementedError):
        pytest.skip("creation de lien symbolique non autorisee sur cette machine")
    monkeypatch.setattr(
        "nfogen.upload_prep.gapscan_config_store.effective_staging_dir", lambda: str(staging_dir)
    )
    with pytest.raises(ValueError, match="dossier de mise en scène"):
        _real_validate_staged_path(str(link))


# --------------------------------------------------------------------------- #
# Conformite C411 : l'apercu et l'envoi refusent un fichier non conforme
# --------------------------------------------------------------------------- #
def _conf_facts(bit_rate: int) -> dict:
    return {
        "video_format": "HEVC", "width": 1920, "height": 1080, "video_bit_rate": bit_rate,
        "encoder": "x265", "reencoded": True, "container": "MKV", "hdr_format": None, "dv_profile": None,
        "audio": [{"language": "fr", "channels": 6, "codec": "E-AC-3"}], "subtitles": [],
    }


def _conf_store(path: str, bit_rate: int) -> None:
    from nfogen import mediainfo_cache
    from nfogen.mediainfo_cache import Fingerprint

    mediainfo_cache.store(
        path, Fingerprint(_Path(path).name, 1, 1), scan_mode="quick", xml="<x/>", text="T", summary={},
        facts=_conf_facts(bit_rate),
    )


def test_preview_blocks_non_conforming_group():
    path = "/media/X.2020.VFF.1080p.BluRay.AC3.x265-TEAM.mkv"
    _conf_store(path, 900_000)
    with patch("nfogen.upload_prep.extract.extract_video_metadata", return_value=_fake_metadata()):
        group = preview_upload([path])[0]
    assert group.blocked is True
    assert any(
        w.startswith("Non conforme C411 — X.2020.VFF.1080p.BluRay.AC3.x265-TEAM.mkv : Débit vidéo 900 kb/s")
        for w in group.warnings
    )


def test_preview_conforming_not_blocked():
    path = "/media/X.2020.VFF.1080p.BluRay.AC3.x265-TEAM.mkv"
    _conf_store(path, 4_000_000)
    with patch("nfogen.upload_prep.extract.extract_video_metadata", return_value=_fake_metadata()):
        group = preview_upload([path])[0]
    assert group.blocked is False
    assert not any(w.startswith("Non conforme C411") for w in group.warnings)


def test_preview_webdl_name_exempts_bitrate():
    path = "/media/X.2020.VFF.1080p.WEB-DL.AC3.x265-TEAM.mkv"
    _conf_store(path, 900_000)
    with patch("nfogen.upload_prep.extract.extract_video_metadata", return_value=_fake_metadata()):
        group = preview_upload([path])[0]
    assert not any(w.startswith("Non conforme C411") for w in group.warnings)


def test_preview_season_pack_one_bad_episode_blocks_pack():
    good = "/media/S05/Lucifer.S05E01.1080p.BluRay.x265-Frosties.mkv"
    bad = "/media/S05/Lucifer.S05E02.1080p.BluRay.x265-Frosties.mkv"
    _conf_store(good, 4_000_000)
    _conf_store(bad, 900_000)
    season_pack = SeasonPackRequest(
        title="Lucifer", team="Frosties", is_full_series=False,
        seasons=[SeasonPackSeasonFiles(season_number=5, local_paths=[good, bad])],
    )
    with patch("nfogen.upload_prep.extract.extract_video_metadata", return_value=_fake_metadata()):
        group = preview_upload([], profile="c411", season_pack=season_pack)[0]
    assert group.blocked is True
    assert any("Lucifer.S05E02" in w and w.startswith("Non conforme C411") for w in group.warnings)


def test_commit_refuses_non_conforming_file(tmp_path, monkeypatch):
    staging_dir = tmp_path / "staging"
    staging_dir.mkdir()
    _configure_staging(monkeypatch, staging_dir)
    source = _make_source(tmp_path, "X.2020.1080p.BluRay.x265-TEAM.mkv")
    _conf_store(source, 900_000)
    files = [ProposedFile(source_path=source, staged_name="X.2020.1080p.BluRay.x265-TEAM.mkv")]
    with pytest.raises(ValueError, match="Débit vidéo 900 kb/s"):
        commit_upload("X.2020.1080p.BluRay.x265-TEAM", files)
    assert list(staging_dir.iterdir()) == []


# --------------------------------------------------------------------------- #
# Slots C411 : l'apercu signale un slot deja mieux occupe, sans bloquer
# --------------------------------------------------------------------------- #
_SLOT_PATH = "/media/X.2020.VFF.1080p.BluRay.AC3.x265-TEAM.mkv"


def _slot_result(matches: list[str]):
    from nfogen.gapscan import GapResult, GapStatus
    from nfogen.quality import parse_release_name
    from nfogen.torznab_client import TorznabRelease

    return GapResult(
        media_type="movie", title="X", year=2020, season_number=None, imdb_id=None, tmdb_id=None,
        tvdb_id=None, status=GapStatus.COVERED, local_quality=parse_release_name(_Path(_SLOT_PATH).stem),
        c411_matches=[TorznabRelease(title=m, guid=m, link="l") for m in matches],
        local_paths=[_SLOT_PATH], path_resolved=True,
    )


def test_preview_blocks_when_slot_beaten(monkeypatch):
    _conf_store(_SLOT_PATH, 7_000_000)
    better = "X.2020.MULTI.VF2.1080p.BluRay.AC3.5.1.x265-OTHER"
    monkeypatch.setattr("nfogen.gapscan_runner.results", lambda **k: [_slot_result([better])])
    with patch("nfogen.upload_prep.extract.extract_video_metadata", return_value=_fake_metadata()):
        group = preview_upload([_SLOT_PATH])[0]
    slot = [w for w in group.warnings if w.startswith("Slot C411 — ")]
    assert len(slot) == 1 and "battu par" in slot[0]
    assert group.blocked is True


def test_preview_no_slot_warning_when_free(monkeypatch):
    _conf_store(_SLOT_PATH, 7_000_000)
    monkeypatch.setattr("nfogen.gapscan_runner.results", lambda **k: [_slot_result([])])
    with patch("nfogen.upload_prep.extract.extract_video_metadata", return_value=_fake_metadata()):
        group = preview_upload([_SLOT_PATH])[0]
    assert not any(w.startswith("Slot C411") for w in group.warnings)
    assert group.blocked is False


def test_preview_no_block_without_scan_result(monkeypatch):
    _conf_store(_SLOT_PATH, 7_000_000)
    monkeypatch.setattr("nfogen.gapscan_runner.results", lambda **k: [])
    with patch("nfogen.upload_prep.extract.extract_video_metadata", return_value=_fake_metadata()):
        group = preview_upload([_SLOT_PATH])[0]
    assert group.blocked is False


def _duplicate_result(path: str, size: int):
    from nfogen.gapscan import GapResult, GapStatus
    from nfogen.quality import parse_release_name
    from nfogen.torznab_client import TorznabRelease

    return GapResult(
        media_type="movie", title="X", year=2020, season_number=None, imdb_id=None, tmdb_id=None,
        tvdb_id=None, status=GapStatus.COVERED, local_quality=parse_release_name(_Path(path).stem),
        c411_matches=[TorznabRelease(title="X.Renamed-GRP", guid="g1", link="l", size=size)],
        local_paths=[path], path_resolved=True,
    )


def test_preview_blocks_exact_duplicate(tmp_path, monkeypatch):
    source = _make_source(tmp_path, "X.2020.VFF.1080p.BluRay.AC3.x265-TEAM.mkv")
    _conf_store(source, 7_000_000)
    size = _Path(source).stat().st_size
    monkeypatch.setattr("nfogen.gapscan_runner.results", lambda **k: [_duplicate_result(source, size)])
    with patch("nfogen.upload_prep.extract.extract_video_metadata", return_value=_fake_metadata()):
        group = preview_upload([source])[0]
    assert group.blocked is True
    assert any("Déjà sur C411" in w and "X.Renamed-GRP" in w for w in group.warnings)


def test_preview_fixes_missing_hdlight(monkeypatch):
    path = "/media/X.2020.VFF.1080p.BluRay.EAC3.5.1.x265-W.mkv"
    _conf_store(path, 4_840_000)
    monkeypatch.setattr("nfogen.gapscan_runner.results", lambda **k: [])
    with patch("nfogen.upload_prep.extract.extract_video_metadata", return_value=_fake_metadata()):
        group = preview_upload([path])[0]
    assert group.release_name is not None and "BluRay.HDLight." in group.release_name
    assert any(w.startswith("Nom corrigé : HDLight ajouté") for w in group.warnings)
    assert "BluRay.HDLight." in group.files[0].staged_name


def test_commit_refuses_beaten_slot(tmp_path, monkeypatch):
    staging_dir = tmp_path / "staging"
    staging_dir.mkdir()
    _configure_staging(monkeypatch, staging_dir)
    source = _make_source(tmp_path, "X.2020.VFF.1080p.BluRay.AC3.x265-TEAM.mkv")
    _conf_store(source, 7_000_000)
    better = "X.2020.MULTI.VF2.1080p.BluRay.AC3.5.1.x265-OTHER"
    result = _slot_result([better])
    result.local_paths = [source]
    monkeypatch.setattr("nfogen.gapscan_runner.results", lambda **k: [result])
    files = [ProposedFile(source_path=source, staged_name="X.2020.VFF.1080p.BluRay.AC3.x265-TEAM.mkv")]
    with pytest.raises(ValueError, match="Mise en scène refusée"):
        commit_upload("X.2020.VFF.1080p.BluRay.AC3.x265-TEAM", files)
    assert list(staging_dir.iterdir()) == []


def test_commit_refuses_missing_marker_after_manual_edit(tmp_path, monkeypatch):
    staging_dir = tmp_path / "staging"
    staging_dir.mkdir()
    _configure_staging(monkeypatch, staging_dir)
    monkeypatch.setattr("nfogen.gapscan_runner.results", lambda **k: [])
    source = _make_source(tmp_path, "X.2020.VFF.1080p.BluRay.EAC3.5.1.x265-W.mkv")
    _conf_store(source, 4_840_000)
    files = [ProposedFile(source_path=source, staged_name="X.2020.VFF.1080p.BluRay.EAC3.5.1.x265-W.mkv")]
    with pytest.raises(ValueError, match="Mise en scène refusée.*ajoute HDLight"):
        commit_upload("X.2020.VFF.1080p.BluRay.EAC3.5.1.x265-W", files)
    assert list(staging_dir.iterdir()) == []


_KAAMELOTT = "/media/Kaamelott.2005.VFF.1080p.BluRay.AC3.x264-Dam.mkv"
_UNKNOWN_ORIGINAL = (
    "Nom d'origine inconnu : le fichier sera renommé au nom de la release. "
    "Si c'est un reupload, renomme-le à la main avant d'uploader."
)


def test_preview_keeps_original_name_for_arr_file(monkeypatch):
    from nfogen import original_names

    monkeypatch.setattr(original_names, "fetch_original_names", lambda movie_id, series_id: {
        "Kaamelott.2005.VFF.1080p.BluRay.AC3.x264-Dam.mkv": "Kaamelott.Original.Download-Dam.mkv",
    })
    with patch("nfogen.upload_prep.extract.extract_video_metadata", return_value=_fake_metadata()):
        group = preview_upload([_KAAMELOTT], radarr_movie_id=7)[0]
    assert group.files[0].staged_name == "Kaamelott.Original.Download-Dam.mkv"
    assert group.release_name.startswith("Kaamelott.")
    assert _UNKNOWN_ORIGINAL not in group.warnings


def test_preview_unknown_original_warns(monkeypatch):
    from nfogen import original_names

    monkeypatch.setattr(original_names, "fetch_original_names", lambda movie_id, series_id: {})
    with patch("nfogen.upload_prep.extract.extract_video_metadata", return_value=_fake_metadata()):
        group = preview_upload([_KAAMELOTT], radarr_movie_id=7)[0]
    assert group.files[0].staged_name == group.release_name + ".mkv"
    assert group.warnings.count(_UNKNOWN_ORIGINAL) == 1


def test_preview_arr_unreachable_warns(monkeypatch):
    from nfogen import original_names

    def boom(movie_id, series_id):
        raise original_names.OriginalNamesUnavailable("Radarr injoignable")

    monkeypatch.setattr(original_names, "fetch_original_names", boom)
    with patch("nfogen.upload_prep.extract.extract_video_metadata", return_value=_fake_metadata()):
        group = preview_upload([_KAAMELOTT], radarr_movie_id=7)[0]
    assert _UNKNOWN_ORIGINAL in group.warnings and group.blocked is False


def test_preview_without_arr_ids_unchanged(monkeypatch):
    from nfogen import original_names

    def never(movie_id, series_id):
        raise AssertionError("ne doit pas etre appele")

    monkeypatch.setattr(original_names, "fetch_original_names", never)
    with patch("nfogen.upload_prep.extract.extract_video_metadata", return_value=_fake_metadata()):
        group = preview_upload([_KAAMELOTT])[0]
    assert group.files[0].staged_name == group.release_name + ".mkv"
    assert _UNKNOWN_ORIGINAL not in group.warnings


def test_season_pack_episode_original_names(monkeypatch):
    from nfogen import original_names

    monkeypatch.setattr(original_names, "fetch_original_names", lambda movie_id, series_id: {
        "ep1.mkv": "Lucifer.S05E01.MULTI.1080p.WEB.x265-Frosties.mkv",
    })
    season_pack = SeasonPackRequest(
        title="Lucifer", team="Frosties", is_full_series=True,
        seasons=[SeasonPackSeasonFiles(
            season_number=5, local_paths=["/media/S05/ep1.mkv", "/media/S05/ep2.mkv"],
        )],
    )
    with patch("nfogen.upload_prep.extract.extract_video_metadata", return_value=_fake_metadata()):
        group = preview_upload([], profile="c411", season_pack=season_pack, sonarr_series_id=3)[0]
    assert group.files[0].staged_name == "S05/Lucifer.S05E01.MULTI.1080p.WEB.x265-Frosties.mkv"
    assert group.files[1].staged_name == "S05/ep2.mkv"
    assert group.warnings.count(_UNKNOWN_ORIGINAL) == 1


def _send_fixture(tmp_path, monkeypatch):
    """Fichiers mis en scene + faux client d'upload qui note chaque appel."""
    staged = tmp_path / "Movie.2020.BluRay-TEAM.mkv"
    staged.write_bytes(b"video")
    torrent = tmp_path / "Movie.2020.BluRay-TEAM.torrent"
    torrent.write_bytes(b"torrent")
    nfo = tmp_path / "Movie.2020.BluRay-TEAM.nfo"
    nfo.write_text("General\nFormat : Matroska", encoding="utf-8")
    monkeypatch.setattr(
        "nfogen.upload_prep.gapscan_config_store.effective_tracker",
        lambda profile: ("api-key", "https://c411.org"),
    )
    calls: list = []

    class FakeUploadClient:
        def __init__(self, *args, **kwargs):
            pass

        def check_duplicates(self, tmdb_id, tmdb_type):
            return []

        def upload_torrent(self, **kwargs):
            calls.append(("upload_torrent", kwargs))
            return {"id": 777, "url": "/torrents/abc123"}

        def create_draft(self, **kwargs):
            calls.append(("create_draft", kwargs))
            return {"id": 555, "url": "https://c411.org/user/drafts/555"}

        def close(self):
            pass

    monkeypatch.setattr("nfogen.upload_prep.C411UploadClient", FakeUploadClient)
    paths = dict(staged_path=str(staged), torrent_path=str(torrent), nfo_path=str(nfo))
    return paths, calls


def test_send_to_tracker_refuses_draft_longer_than_profile_limit(tmp_path, monkeypatch):
    paths, calls = _send_fixture(tmp_path, monkeypatch)
    monkeypatch.setattr("nfogen.upload_prep.render_upload_description", lambda profile, ctx: "x" * 10_001)

    with pytest.raises(ValueError, match="10001 caractères"):
        send_to_tracker(release_name="Movie.2020.BluRay-TEAM", profile="c411", media_type="movie",
                        tmdb_id=603, **paths)
    assert calls == []  # rien n'est parti vers le tracker


def test_send_to_tracker_draft_at_limit_is_sent(tmp_path, monkeypatch):
    paths, calls = _send_fixture(tmp_path, monkeypatch)
    monkeypatch.setattr("nfogen.upload_prep.render_upload_description", lambda profile, ctx: "x" * 10_000)

    send_to_tracker(release_name="Movie.2020.BluRay-TEAM", profile="c411", media_type="movie",
                    tmdb_id=603, **paths)
    assert [name for name, _ in calls] == ["create_draft"]


def test_send_to_tracker_direct_upload_ignores_draft_limit(tmp_path, monkeypatch):
    paths, calls = _send_fixture(tmp_path, monkeypatch)
    monkeypatch.setattr("nfogen.upload_prep.gapscan_config_store.effective_qbittorrent", lambda: None)
    monkeypatch.setattr("nfogen.upload_prep.render_upload_description", lambda profile, ctx: "x" * 20_000)

    send_to_tracker(release_name="Movie.2020.BluRay-TEAM", profile="c411", media_type="movie",
                    tmdb_id=603, direct=True, **paths)
    assert [name for name, _ in calls] == ["upload_torrent"]


def test_send_to_tracker_passes_exclusive_to_direct_upload(tmp_path, monkeypatch):
    paths, calls = _send_fixture(tmp_path, monkeypatch)
    monkeypatch.setattr("nfogen.upload_prep.gapscan_config_store.effective_qbittorrent", lambda: None)

    send_to_tracker(release_name="Movie.2020.BluRay-TEAM", profile="c411", media_type="movie",
                    tmdb_id=603, direct=True, exclusive=True, **paths)
    assert calls[0][1]["exclusive"] is True


def test_send_to_tracker_refuses_exclusive_draft(tmp_path, monkeypatch):
    paths, calls = _send_fixture(tmp_path, monkeypatch)

    with pytest.raises(ValueError, match="upload direct"):
        send_to_tracker(release_name="Movie.2020.BluRay-TEAM", profile="c411", media_type="movie",
                        tmdb_id=603, exclusive=True, **paths)
    assert calls == []


def test_tracker_send_warnings_empty_when_send_is_possible(monkeypatch):
    from nfogen.upload_prep import tracker_send_warnings

    monkeypatch.setattr(
        "nfogen.upload_prep.gapscan_config_store.effective_tracker",
        lambda profile: ("api-key", "https://c411.org"),
    )
    assert tracker_send_warnings("c411", "movie") == []
    assert tracker_send_warnings("c411", None) == []


def test_tracker_send_warnings_flags_missing_api_key(monkeypatch):
    from nfogen.upload_prep import tracker_send_warnings

    monkeypatch.setattr("nfogen.upload_prep.gapscan_config_store.effective_tracker", lambda profile: None)
    warnings = tracker_send_warnings("c411", "movie")
    assert len(warnings) == 1
    assert "clé API" in warnings[0]


def test_tracker_send_warnings_flags_unmapped_media_type(monkeypatch):
    from nfogen.upload_prep import tracker_send_warnings

    monkeypatch.setattr(
        "nfogen.upload_prep.gapscan_config_store.effective_tracker",
        lambda profile: ("api-key", "https://c411.org"),
    )
    monkeypatch.setattr(
        "nfogen.upload_prep.c411_upload_options.build_category_ids",
        lambda profile, media_type, genre: (None, None),
    )
    warnings = tracker_send_warnings("c411", "movie")
    assert len(warnings) == 1
    assert "catégorie non configurée" in warnings[0]
