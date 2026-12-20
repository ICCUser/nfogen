"""Tests de nfogen.tracker_profile : lecture de la section "tracker" d'un
profil (rules.json), separee des identifiants (gapscan_config_store.py) --
voir AUTOMATION.md, sous-projet 4b."""
from __future__ import annotations

import pytest

from nfogen import profile_store as ps
from nfogen import tracker_profile
from nfogen.registry import unregister_profile

FULL_TRACKER_RULES = {
    "tracker": {
        "display_name": "Test Tracker",
        "torznab_categories": {"anime": ["2060", "5070"], "documentaire": ["2070"]},
        "audio_language_codes": {"fre": "FR", "eng": "EN", "jpn": "JA"},
        "min_request_interval_seconds": 4.5,
        "tmdb_language": "en-US",
        "torrent_piece_sizes": [
            {"max_bytes": 1073741824, "piece_size": 1048576},
            {"piece_size": 16777216},
        ],
        "torrent_source": "C411",
    }
}


@pytest.fixture(autouse=True)
def _profiles_dir(tmp_path, monkeypatch):
    monkeypatch.setenv("NFOGEN_PROFILES_DIR", str(tmp_path))
    yield tmp_path
    try:
        names = ps.list_profiles()
    except ps.ProfileStoreError:
        names = []
    for name in names:
        unregister_profile(name)


def test_reads_every_declared_field():
    ps.write_profile("full", rules=FULL_TRACKER_RULES, templates={})
    assert tracker_profile.display_name("full") == "Test Tracker"
    assert tracker_profile.torznab_categories("full") == {
        "anime": ["2060", "5070"], "documentaire": ["2070"]
    }
    assert tracker_profile.audio_language_codes("full") == {"fre": "FR", "eng": "EN", "jpn": "JA"}
    assert tracker_profile.min_request_interval_seconds("full") == 4.5
    assert tracker_profile.tmdb_language("full") == "en-US"
    assert tracker_profile.torrent_piece_sizes("full") == [
        {"max_bytes": 1073741824, "piece_size": 1048576},
        {"piece_size": 16777216},
    ]
    assert tracker_profile.torrent_source("full") == "C411"


def test_display_name_falls_back_to_the_profile_name_when_undeclared():
    ps.write_profile("bare", rules={}, templates={})
    assert tracker_profile.display_name("bare") == "bare"


def test_torznab_categories_empty_dict_when_undeclared():
    ps.write_profile("bare2", rules={}, templates={})
    assert tracker_profile.torznab_categories("bare2") == {}


def test_audio_language_codes_empty_dict_when_undeclared():
    ps.write_profile("bare3", rules={}, templates={})
    assert tracker_profile.audio_language_codes("bare3") == {}


def test_min_request_interval_seconds_zero_when_undeclared():
    ps.write_profile("bare4", rules={}, templates={})
    assert tracker_profile.min_request_interval_seconds("bare4") == 0.0


def test_tmdb_language_defaults_to_fr_fr_when_undeclared():
    """"Il faudrait pouvoir choisir la
    langue du tracker afin de recuperer les info TMDB [...] en FR, EN
    etc." -- fr-FR reste le repli par defaut (comportement historique de
    nfogen avant que ce reglage existe)."""
    ps.write_profile("bare4b", rules={}, templates={})
    assert tracker_profile.tmdb_language("bare4b") == "fr-FR"


def test_torrent_piece_sizes_empty_list_when_undeclared():
    ps.write_profile("bare5", rules={}, templates={})
    assert tracker_profile.torrent_piece_sizes("bare5") == []


def test_torrent_source_none_when_undeclared():
    ps.write_profile("bare6", rules={}, templates={})
    assert tracker_profile.torrent_source("bare6") is None


def test_vod_platform_names_reads_declared_map():
    """rules.json -> video -> name_proposal -> vod_platform_names (audit de
    conformite C411, 2026-09-13 -- page "Films & Videos" : mention obligatoire
    de la plateforme VOD source pour une release WEB/WEB-DL)."""
    vod_platform_names = {"NF": "Netflix", "AMZN": "Amazon Prime Video"}
    ps.write_profile(
        "bare7",
        rules={"video": {"name_proposal": {"vod_platform_names": vod_platform_names}}},
        templates={},
    )
    assert tracker_profile.vod_platform_names("bare7") == {
        "NF": "Netflix", "AMZN": "Amazon Prime Video"
    }


def test_vod_platform_names_empty_dict_when_undeclared():
    ps.write_profile("bare8", rules={}, templates={})
    assert tracker_profile.vod_platform_names("bare8") == {}


def test_degrades_gracefully_for_a_profile_that_does_not_exist_at_all():
    # Pas juste "sans section tracker" (cas ci-dessus) -- un nom de profil
    # qui n'existe carrement pas (ni utilisateur, ni livre) ne doit jamais
    # faire planter (ProfileStoreError non geree) : meme repli neutre.
    assert tracker_profile.torznab_categories("does-not-exist") == {}
    assert tracker_profile.audio_language_codes("does-not-exist") == {}
    assert tracker_profile.min_request_interval_seconds("does-not-exist") == 0.0
    assert tracker_profile.tmdb_language("does-not-exist") == "fr-FR"
    assert tracker_profile.torrent_piece_sizes("does-not-exist") == []
    assert tracker_profile.torrent_source("does-not-exist") is None
    assert tracker_profile.display_name("does-not-exist") == "does-not-exist"


# --------------------------------------------------------------------------- #
# Profil c411 livre avec le paquet : verifie les VRAIES valeurs, pas un profil
# de test synthetique. Pas de NFOGEN_PROFILES_DIR necessaire (profile_store
# retombe sur le profil livre, voir sa docstring).
# --------------------------------------------------------------------------- #
def test_c411_display_name():
    assert tracker_profile.display_name("c411") == "C411"


def test_c411_torznab_categories_match_gapscan_md():
    # Verifiees en direct le 2026-08-28 via GET https://c411.org/api?t=caps
    # (voir GAPSCAN.md) -- memes valeurs que l'ancien gapscan._ANIME_CATEGORIES
    # / _DOCUMENTARY_CATEGORIES, deplacees ici. Correction du 2026-09-13
    # (audit de conformite C411) : "5080" a ete retire de "documentaire" --
    # re-verifie en direct (dump complet, non tronque, de /api?t=caps) et
    # sa description reelle est "Emission TV", pas "Documentaire" (le nom
    # technique Torznab "TV/Documentary" est trompeur). Aucun id Torznab
    # distinct et utilisable n'existe pour "documentaire serie" cote C411
    # aujourd'hui -- la seule entree candidate ("Serie Documentaire")
    # reutilise l'id de la categorie parente ("Movies", 2000), qui
    # matcherait tous les films si on l'utilisait comme filtre.
    assert tracker_profile.torznab_categories("c411") == {
        "anime": ["2060", "5070"],
        "documentaire": ["2070"],
    }


def test_c411_audio_language_codes_match_upload_prep_history():
    assert tracker_profile.audio_language_codes("c411") == {
        "fr": "FR", "fre": "FR", "fra": "FR", "french": "FR",
        "en": "EN", "eng": "EN", "english": "EN",
        "ja": "JA", "jpn": "JA", "japanese": "JA",
        # VFQ (Version Francaise Quebecoise, C411 "Le Nommage de l'upload") --
        # "french (ca)" est CONFIRME par un vrai dump pymediainfo fourni par
        # l'utilisateur le 2026-09-13 (fichier reel deja accepte par C411,
        # piste `Language: French (CA)`) : pymediainfo renvoie bien cette
        # chaine exacte pour `t.language` sur une piste VFQ. Les autres
        # variantes minuscules restent des replis DEFENSIFS NON testes sur
        # un fichier reel (jamais rencontres, a ajuster/retirer si un futur
        # fichier reel montre une valeur differente).
        "french (ca)": "FRQ",
        "fr-ca": "FRQ", "fre-ca": "FRQ", "fra-ca": "FRQ",
        "french (canada)": "FRQ",
        "québécois": "FRQ", "quebecois": "FRQ",
    }


def test_c411_min_request_interval_seconds():
    # Limite confirmee par les admins C411 (2026-08-27) : 15 requetes/min
    # -> 4.5s par defaut (marge de securite), voir GAPSCAN.md.
    assert tracker_profile.min_request_interval_seconds("c411") == 4.5


def test_c411_tmdb_language_is_french():
    assert tracker_profile.tmdb_language("c411") == "fr-FR"


def test_c411_torrent_piece_sizes():
    assert tracker_profile.torrent_piece_sizes("c411") == [
        {"max_bytes": 1073741824, "piece_size": 1048576},
        {"max_bytes": 2147483648, "piece_size": 2097152},
        {"max_bytes": 3221225472, "piece_size": 4194304},
        {"max_bytes": 8589934592, "piece_size": 8388608},
        {"piece_size": 16777216},
    ]


# --------------------------------------------------------------------------- #
# tracker.upload (AUTOMATION.md, sous-projet 5) -- valeurs reelles C411,
# donnees par l'utilisateur le 2026-09-04.
# --------------------------------------------------------------------------- #
def test_c411_upload_category_and_subcategory_ids():
    upload = tracker_profile.upload_config("c411")
    assert upload["category_id"] == 1
    assert upload["subcategory_id"] == {
        "movie": 6, "movie:anime": 1, "movie:documentaire": 4,
        "series": 7, "series:anime": 2, "series:documentaire": 4,
    }


def test_c411_upload_language_values():
    upload = tracker_profile.upload_config("c411")
    assert upload["language_option_id"] == 1
    # VFQ=6 (Quebecois) / MULTI.VF2=422 (Multi VF2 (FR+QC)) -- table C411_reference
    # "Type 1 : Langue" ; voir aussi test_c411_audio_language_codes_match_upload_prep_history
    # pour la limite honnete sur le mapping audio_language_codes correspondant.
    assert upload["language_values"] == {
        "VFF": 2, "MULTI.VFF": 4, "VO": 1, "VOSTFR": 8, "VFQ": 6, "MULTI.VF2": 422,
    }


def test_c411_upload_quality_values():
    upload = tracker_profile.upload_config("c411")
    assert upload["quality_option_id"] == 2
    assert upload["quality_values"] == {
        "BluRay.HDLight": 413, "BluRay": 11, "BluRay.4K": 10, "BluRay.REMUX": 12,
        "WEB": 25, "WEB.4K": 26,
    }


def test_c411_upload_season_values_cover_s01_to_s30():
    upload = tracker_profile.upload_config("c411")
    assert upload["season_option_id"] == 7
    assert upload["season_values"]["INTEGRALE"] == 118
    assert upload["season_values"]["S01"] == 121
    assert upload["season_values"]["S02"] == 122
    assert upload["season_values"]["S30"] == 150
    assert len(upload["season_values"]) == 31  # INTEGRALE + S01..S30


def test_c411_upload_episode_values():
    upload = tracker_profile.upload_config("c411")
    assert upload["episode_option_id"] == 6
    assert upload["full_season_episode_value"] == 96


def test_upload_config_empty_when_not_declared():
    assert tracker_profile.upload_config("does-not-exist") == {}


def test_effective_min_request_interval_env_override(monkeypatch):
    monkeypatch.setenv("NFOGEN_C411_MIN_INTERVAL_SECONDS", "9")
    assert tracker_profile.effective_min_request_interval("c411") == 9.0
    monkeypatch.setattr(tracker_profile, "min_request_interval_seconds", lambda p: 2.5)
    assert tracker_profile.effective_min_request_interval("autre") == 2.5
    monkeypatch.delenv("NFOGEN_C411_MIN_INTERVAL_SECONDS")
    assert tracker_profile.effective_min_request_interval("c411") == 2.5


def test_draft_description_max_chars_from_c411_profile():
    from nfogen import tracker_profile

    assert tracker_profile.draft_description_max_chars("c411") == 10000


def test_draft_description_max_chars_absent_or_invalid_is_none(monkeypatch):
    from nfogen import tracker_profile

    monkeypatch.setattr(tracker_profile, "upload_config", lambda profile: {})
    assert tracker_profile.draft_description_max_chars("x") is None
    monkeypatch.setattr(tracker_profile, "upload_config", lambda profile: {"draft_description_max_chars": 0})
    assert tracker_profile.draft_description_max_chars("x") is None
