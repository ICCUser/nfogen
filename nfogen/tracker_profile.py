"""Lecture des reglages TRACKER d'un profil (rules.json -> "tracker"),
separee de `gapscan_config_store.py` (identifiants/secrets, stockes a part
-- voir AUTOMATION.md, sous-projet 4b) : categories Torznab pour le filtre
genre, bareme de taille de piece torrent, codes de langue MediaInfo
reconnus pour le prefixe MULTI, delai minimal entre requetes, nom
d'affichage. Rien ici n'est specifique a un tracker en particulier -- ce
module ne fait que lire ce qu'UN profil donne a declare, avec des valeurs
par defaut qui degradent proprement (jamais de supposition) pour un profil
qui n'a pas encore de section "tracker"."""
from __future__ import annotations

import os
from typing import Any, Optional

from . import profile_store


def _tracker_section(profile: str) -> dict[str, Any]:
    try:
        rules = profile_store.read_profile(profile)["rules"]
    except profile_store.ProfileStoreError:
        # Profil qui n'existe carrement pas (ni utilisateur, ni livre) --
        # meme repli neutre que "profil existant mais sans section
        # tracker" : jamais de plantage pour un nom de profil inconnu.
        return {}
    return rules.get("tracker", {})


def _video_name_proposal_section(profile: str) -> dict[str, Any]:
    try:
        rules = profile_store.read_profile(profile)["rules"]
    except profile_store.ProfileStoreError:
        # Meme repli neutre que _tracker_section ci-dessus : jamais de
        # plantage pour un nom de profil inconnu.
        return {}
    return rules.get("video", {}).get("name_proposal", {})


def video_name_proposal_config(profile: str) -> dict[str, Any]:
    """Rules.json -> video -> name_proposal (dict vide si inconnu)."""
    return _video_name_proposal_section(profile)


def display_name(profile: str) -> str:
    """Nom lisible du tracker (affiche cote frontend) -- repli sur le nom
    du profil lui-meme si non declare."""
    return _tracker_section(profile).get("display_name") or profile


def torznab_categories(profile: str) -> dict[str, list[str]]:
    """{"anime": [...], "documentaire": [...]} : codes de categorie
    Torznab propres a CE tracker (voir gapscan.genre_of). Dictionnaire
    vide si non declare -- aucun genre n'est alors jamais classifie,
    jamais devine."""
    return _tracker_section(profile).get("torznab_categories", {})


def audio_language_codes(profile: str) -> dict[str, str]:
    """Codes de langue MediaInfo (piste audio reelle) -> code court
    reconnu par les alias de langue du profil (voir upload_prep.py).
    Dictionnaire vide si non declare -- aucun indice de langue depuis
    l'audio, jamais devine."""
    return _tracker_section(profile).get("audio_language_codes", {})


def min_request_interval_seconds(profile: str) -> float:
    """Delai minimal (secondes) entre deux requetes de recherche -- voir
    torznab_client.TorznabClient. 0.0 (aucune limite) si non declare :
    jamais de limite supposee pour un tracker dont on ne sait rien."""
    return float(_tracker_section(profile).get("min_request_interval_seconds", 0.0))


def tmdb_language(profile: str) -> str:
    """Code langue TMDB (ex. "fr-FR", "en-US") pour le synopsis recupere
    via TMDBClient (voir upload_prep.py -- "il faudrait pouvoir choisir la langue du tracker afin de recuperer
    les info TMDB [...] en FR, EN etc."). Repli sur "fr-FR" si non declare
    -- comportement historique de nfogen avant que ce reglage existe,
    jamais une regression silencieuse pour un profil qui ne l'a pas
    encore."""
    return _tracker_section(profile).get("tmdb_language") or "fr-FR"


def torrent_piece_sizes(profile: str) -> list[dict[str, int]]:
    """Bareme de taille de piece torrent (voir
    torrent_builder.piece_size_for) -- liste vide si non declare
    (torrent_builder leve alors une erreur claire plutot que de deviner
    une taille)."""
    return _tracker_section(profile).get("torrent_piece_sizes", [])


def torrent_source(profile: str) -> Optional[str]:
    """Tag `source` a inscrire dans le .torrent genere (voir
    torrent_builder.build_torrent) -- modifie le hash du torrent, c'est le
    mecanisme utilise par la plupart des trackers prives pour reconnaitre
    un torrent comme le leur (retour C411, 2026-09-07 : "le plus simple
    c'est de le generer correctement de ton cote, en precisant
    source=C411" -- plus besoin de telecharger un .torrent re-signe apres
    moderation). `None` si non declare : `build_torrent` n'ajoute alors
    aucun tag `source`, comportement inchange pour un profil qui n'en a
    pas besoin."""
    return _tracker_section(profile).get("torrent_source") or None


def upload_config(profile: str) -> dict[str, Any]:
    """Mapping catégorie/sous-catégorie/options vers l'API d'upload du
    tracker (rules.json -> tracker.upload, voir AUTOMATION.md sous-projet
    5) -- dictionnaire vide si non déclaré : aucun envoi n'est alors
    possible pour ce profil, jamais deviné."""
    return _tracker_section(profile).get("upload", {})



def draft_description_max_chars(profile: str) -> Optional[int]:
    """Longueur maximale de la description d'un brouillon (rules.json ->
    tracker.upload.draft_description_max_chars) : au-dela, le tracker la
    tronque sans prevenir. `None` si non declaree : aucune limite n'est
    alors verifiee, jamais devinee."""
    value = upload_config(profile).get("draft_description_max_chars")
    return value if isinstance(value, int) and value > 0 else None

def vod_platform_names(profile: str) -> dict[str, str]:
    """Suffixe de source normalise (rules.json -> video -> name_proposal ->
    source_aliases, ex. "AMZN"/"NF"/"DSNP") -> nom de plateforme VOD
    affichable (ex. "Amazon Prime Video") -- audit de conformite C411,
    2026-09-13 : page "Description & NFO" -- "Plateforme VOD source"
    obligatoire si la source est WEB/WEB-DL ; page "Films & Videos",
    section "Les Sources" -- absence de la mention = refus de la TP.
    Dictionnaire vide si non declare : aucune plateforme n'est alors
    jamais devinee (voir upload_prep.py, `_vod_platform_from_source`)."""
    return _video_name_proposal_section(profile).get("vod_platform_names", {})


def effective_min_request_interval(profile: str) -> float:
    """Intervalle de base effectif : valeur du profil (rules.json ->
    tracker.min_request_interval_seconds), ou, UNIQUEMENT pour le profil
    c411, l'override de deploiement NFOGEN_C411_MIN_INTERVAL_SECONDS (seul
    profil existant quand cette variable a ete introduite, voir
    AUTOMATION.md, sous-projet 4b)."""
    default = min_request_interval_seconds(profile)
    if profile == "c411":
        return float(os.environ.get("NFOGEN_C411_MIN_INTERVAL_SECONDS", str(default)))
    return default
