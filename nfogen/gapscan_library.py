"""Inventaire local Radarr/Sonarr, SANS AUCUN appel tracker par defaut
(AUTOMATION.md, sous-projet 8) -- pour un rechargement quasi instantane
meme sur une grosse bibliotheque ("recharger sans faire de scan C411, car
c'est une API et une action longue").

Reutilise list_movie_files()/list_season_files() (deja utilises par
gapscan.run_gapscan) -- rien de nouveau cote Radarr/Sonarr au-dela des
champs genres/added_at ajoutes par les sous-taches precedentes.

`LibraryItem.key` (cle de SELECTION, movie_key/series_key -- voir
gapscan.py) est DIFFERENTE de `already_processed`/`last_processed_at`
(bases sur upload_history_store.processed_key, radarr_movie_id/
sonarr_series_id) : la premiere sert a retrouver l'item dans
run_gapscan(), la seconde a savoir s'il a deja ete confirme/envoye.

Fusion Bibliotheque/Scan ("ca fait
doublon" -- les deux pages se recouvraient trop pour justifier d'exister
separement) : `previous_results` (optionnel, les derniers resultats de
scan connus -- gapscan_runner.results()) enrichit chaque item du statut
tracker DEJA CONNU pour lui, retrouve via la MEME cle que la selection
(movie_key/series_key) -- jamais une nouvelle interrogation de C411 ici."""
from __future__ import annotations

from dataclasses import dataclass, field, replace
from typing import Any, Callable, Optional

from . import upload_history_store
from .gapscan import GapResult, GapStatus, genre_of, movie_key, series_key
from .name_proposal import extract_team_tag
from .path_mapping import resolve_path
from .quality import ReleaseQuality, build_quality
from .radarr_client import RadarrClient
from .seed_match import find_seed_match
from .sonarr_client import SonarrClient


@dataclass
class LibraryItem:
    media_type: str  # "movie" | "series"
    title: str
    year: Optional[int]
    season_number: Optional[int]  # None pour un film
    imdb_id: Optional[str]
    tvdb_id: Optional[int]
    tmdb_id: Optional[str]
    genres: list[str]
    added_at: Optional[float]
    local_quality: ReleaseQuality
    radarr_movie_id: Optional[int]
    sonarr_series_id: Optional[int]
    already_processed: bool
    last_processed_at: Optional[float]
    # Cle de SELECTION serialisee (movie_key/series_key, voir gapscan.py) --
    # chaine opaque du point de vue du frontend, renvoyee telle quelle a
    # POST /gapscan/run pour restreindre un scan a cet item precis.
    key: str
    # Statut tracker DEJA CONNU (dernier scan bulk ou cible, voir
    # `previous_results` de list_library) -- `None` si ce titre n'a jamais
    # ete verifie sur le tracker. Jamais rafraichi ici (list_library ne
    # fait aucun appel tracker).
    status: Optional[str] = None
    checked_at: Optional[float] = None
    has_freeleech_alternative: bool = False
    has_double_upload_window: bool = False
    error: Optional[str] = None
    local_paths: list[str] = field(default_factory=list)
    path_resolved: bool = False
    path_error: Optional[str] = None
    # Categorie C411 du match trouve (voir gapscan.genre_of) -- DISTINCT de
    # `genres` (Radarr/Sonarr) : les deux classifications restent
    # volontairement independantes (voir la spec du sous-projet 8).
    tracker_genre: Optional[str] = None
    # Tag d'equipe (afficher la team par
    # ligne dans la Bibliotheque, pour reperer d'un coup d'oeil quelles
    # saisons d'une meme serie partagent la meme equipe -- ex. en vue d'un
    # pack "INTEGRALE"). Meme extraction que upload_prep.py, jamais
    # devine autrement : `None` si aucun tag detecte dans le scene_name.
    team: Optional[str] = None
    # Present uniquement si status == "covered" ET une SEULE release
    # C411 correspond exactement (taille + team + resolution/source/
    # codec/langues, voir seed_match.find_seed_match) -- permet de
    # proposer un seed sans re-upload.
    seed_match: Optional[dict[str, str]] = None
    # Taille en octets (RadarrMovieFile.size_bytes / SonarrSeasonFile.
    # size_bytes -- deja calculee pour _compute_seed_match, simplement
    # jamais exposee ici jusqu'ici) -- colonne utile pour comprendre
    # pourquoi un fichier plus petit peut prendre plus de temps a analyser
    # (MediaInfo) qu'un
    # plus gros -- la taille seule n'explique pas tout, mais reste une
    # information utile a avoir sous les yeux.
    size_bytes: Optional[int] = None
    # Release du tracker de meme taille exacte que le fichier local (statut
    # "on_tracker", voir on_tracker.py et api._apply_on_tracker) : cles
    # name, guid, infohash. Calculee a l'affichage, jamais persistee.
    on_tracker_release: Optional[dict[str, Optional[str]]] = None
    # Le torrent C411 de `on_tracker_release` tourne deja dans qBittorrent.
    cross_seeded: bool = False
    # Chemins locaux de chaque fichier d'apres Radarr/Sonarr et les tables de
    # correspondance de chemins (simple substitution de prefixe, sans acces
    # disque) -- connus meme pour un titre jamais verifie sur le tracker,
    # contrairement a `local_paths` (resultat du dernier scan). Sert a
    # l'analyse MediaInfo de fond (mediainfo_scan_runner.py).
    file_paths: list[str] = field(default_factory=list)
    # Etat de l'analyse MediaInfo (calcule a la lecture par l'API depuis le
    # cache, jamais persiste avec l'inventaire) : None | "analyzed" |
    # "pending" | "stale" | "error", et nombre de fichiers analyses / total.
    mediainfo_state: Optional[str] = None
    mediainfo_done: int = 0
    mediainfo_total: int = 0
    # Conformite aux regles techniques du profil (calculee a l'affichage
    # depuis les faits MediaInfo en base, jamais persistee) : None |
    # "conforme" | "non_conforme" | "partiel" | "inconnu", voir
    # conformity.aggregate et api._apply_conformity.
    conformity_state: Optional[str] = None
    conformity_ok: int = 0
    conformity_total: int = 0
    conformity_reasons: list[str] = field(default_factory=list)
    # Nom de qualite Radarr/Sonarr ("WEBDL-1080p"), garde tel quel : source de
    # repli pour la conformite quand le nom de release d'origine est absent.
    arr_quality: Optional[str] = None
    # Slot du tracker (calcule a l'affichage, jamais persiste, voir slots.py
    # et api._apply_slots) : code du slot retenu, slot principal ou non,
    # raison affichee au survol, et slot deduit d'un nom incomplet.
    slot_code: Optional[str] = None
    slot_main: bool = False
    slot_reason: Optional[str] = None
    slot_estimated: bool = False


@dataclass
class SeasonPackSuggestion:
    """Groupe de saisons consecutives d'UNE serie, meme equipe, propose en
    pack. Voir detect_season_packs."""

    sonarr_series_id: int
    title: str
    year: Optional[int]
    team: str
    season_numbers: list[int]  # trie, consecutif
    is_full_series: bool  # True -> INTEGRALE, False -> intervalle SxxSyy
    item_keys: list[str]  # LibraryItem.key des saisons du groupe, meme ordre


def detect_season_packs(items: list[LibraryItem]) -> list[SeasonPackSuggestion]:
    """Sur la bibliotheque COMPLETE (non filtree/non paginee) : groupe les
    items serie par sonarr_series_id, repere les runs MAXIMAUX de saisons
    CONSECUTIVES partageant la MEME equipe (jamais None, jamais mixte).
    Un run de longueur 1 n'est jamais propose. `is_full_series` : True si
    le run couvre TOUTES les saisons CONNUES LOCALEMENT pour cette serie
    (y compris celles sans equipe detectee/chemin non resolu -- une
    saison "vue" mais pas eligible au regroupement bloque quand meme
    INTEGRALE, elle n'est simplement pas dans le run).

    Une saison deja `already_processed` (deja envoyee au tracker) n'est
    JAMAIS eligible -- bug reel :
    sans cette exclusion, un pack deja traite restait suggere
    indefiniment dans "Packs disponibles", incapable de jamais
    disparaitre. Un pack partiellement traite continue de proposer
    seulement les saisons RESTANTES."""
    all_seasons_by_series: dict[int, set[int]] = {}
    eligible_by_series: dict[int, list[LibraryItem]] = {}
    for item in items:
        if item.media_type != "series" or item.sonarr_series_id is None or item.season_number is None:
            continue
        all_seasons_by_series.setdefault(item.sonarr_series_id, set()).add(item.season_number)
        if item.team and item.path_resolved and item.local_paths and not item.already_processed:
            eligible_by_series.setdefault(item.sonarr_series_id, []).append(item)

    suggestions: list[SeasonPackSuggestion] = []
    for series_id, series_items in eligible_by_series.items():
        series_items.sort(key=lambda i: i.season_number)  # type: ignore[arg-type,return-value]
        all_seasons = all_seasons_by_series.get(series_id, set())

        def flush(run: list[LibraryItem]) -> None:
            if len(run) < 2:
                return
            season_numbers = [i.season_number for i in run]  # type: ignore[misc]
            suggestions.append(
                SeasonPackSuggestion(
                    sonarr_series_id=series_id,
                    title=run[0].title,
                    year=run[0].year,
                    team=run[0].team,  # type: ignore[arg-type]
                    season_numbers=season_numbers,
                    is_full_series=set(season_numbers) == all_seasons,
                    item_keys=[i.key for i in run],
                )
            )

        run: list[LibraryItem] = []
        for item in series_items:
            if run and item.team == run[-1].team and item.season_number == (run[-1].season_number or 0) + 1:
                run.append(item)
            else:
                flush(run)
                run = [item]
        flush(run)

    return suggestions


def result_key(r: GapResult) -> str:
    """Meme calcul que gapscan._result_key (prive), duplique ici en chaine
    (voir upload_history_store.key_str) pour matcher directement
    LibraryItem.key -- reutilise movie_key/series_key (deja publiques,
    extraites pour precisement cet usage), plutot que d'importer un nom
    prive d'un autre module."""
    if r.media_type == "movie":
        return upload_history_store.key_str(movie_key(r.imdb_id, r.tmdb_id, r.title, r.year))
    return upload_history_store.key_str(series_key(r.tvdb_id, r.imdb_id, r.title, r.season_number))


_previous_key = result_key

# Ordre du tri par statut : verdicts de slot du plus au moins interessant,
# puis statuts bruts du scan (profil sans slots), erreur, jamais verifie.
_STATUS_SORT_RANK = {
    "slot_free": 0, "beats_occupant": 1, "coexist": 2, "beaten": 3, "no_slot": 4,
    "absent": 5, "quality_gap": 6, "language_gap": 7, "covered": 8, "error": 9,
}


def find_result_by_key(key: str, results: list[GapResult]) -> Optional[GapResult]:
    """Retrouve le GapResult correspondant a `key` (LibraryItem.key)
    parmi des resultats de scan connus -- reutilise le meme calcul que
    list_library() (_previous_key), pour que le serveur puisse
    revalider un `key`/`guid` fournis par le client contre un scan
    reellement effectue (voir seed_match_job_runner.py, audit securite
    2026-09-09)."""
    return next((r for r in results if _previous_key(r) == key), None)


def sort_library_items(
    items: list[LibraryItem], sort: Optional[str], order: str,
) -> list[LibraryItem]:
    """Trie `items` (deja filtres par l'appelant) selon `sort` -- AVANT
    troncature de pagination, pour que le tri porte sur toute la liste
    filtree, pas seulement la page affichee ("j'avais en tete du dynamique [...] datatable"). `sort`
    absent ou non reconnu : ordre d'origine (list_library()) inchange,
    jamais une exception. `order` : `"desc"` -> decroissant, toute autre
    valeur (dont `"asc"`) -> croissant."""
    key_funcs: dict[str, Callable[[LibraryItem], Any]] = {
        "title": lambda i: (i.title.lower(), i.year or 0),
        "media_type": lambda i: i.media_type,
        "status": lambda i: _STATUS_SORT_RANK.get(i.status, 10) if i.status else 10,
        "team": lambda i: i.team or "",
        "quality": lambda i: i.local_quality.resolution or 0,
        "added_at": lambda i: i.added_at or 0.0,
        "size_bytes": lambda i: i.size_bytes or 0,
    }
    key_func = key_funcs.get(sort) if sort is not None else None
    if key_func is None:
        return items
    return sorted(items, key=key_func, reverse=(order == "desc"))


def _compute_seed_match(
    previous: Optional[GapResult], local_quality: ReleaseQuality, team: Optional[str],
    local_paths: list[str], path_resolved: bool, local_size_bytes: Optional[int],
) -> Optional[dict[str, str]]:
    """`local_size_bytes` : taille rapportee directement par Radarr/Sonarr
    (RadarrMovieFile.size_bytes / SonarrSeasonFile.size_bytes) -- jamais un
    `os.path.getsize()` sur le fichier local ici : probleme de
    performance constate sur une bibliotheque dont
    les fichiers sont sur un NAS distant, chaque `stat()` bloquant coutait
    plusieurs dizaines de ms, multiplie par le nombre d'items COVERED a
    CHAQUE affichage de la Bibliotheque. `path_resolved`/`local_paths`
    restent verifies (aucun cout I/O, deja calcules par un scan precedent) :
    inutile de proposer un seed sur un chemin local qu'on n'a jamais pu
    resoudre."""
    if previous is None or previous.status != GapStatus.COVERED:
        return None
    if not path_resolved or not local_paths or local_size_bytes is None:
        return None
    candidate = find_seed_match(local_quality, team, local_size_bytes, previous.c411_matches)
    if candidate is None:
        return None
    return {"guid": candidate.guid, "release_name": candidate.release_name}


def _scan_fields(
    previous: Optional[GapResult], profile: str, local_quality: ReleaseQuality,
    team: Optional[str], size_bytes: Optional[int],
) -> dict[str, Any]:
    """Champs d'un LibraryItem qui viennent du DERNIER scan connu (`previous`,
    `None` si jamais scanne) -- un seul calcul, partage par list_library()
    (construction de l'inventaire) et apply_scan_results() (lecture)."""
    local_paths = previous.local_paths if previous else []
    path_resolved = previous.path_resolved if previous else False
    return {
        "status": previous.status.value if previous else None,
        "checked_at": previous.checked_at if previous else None,
        "has_freeleech_alternative": previous.has_freeleech_alternative if previous else False,
        "has_double_upload_window": previous.has_double_upload_window if previous else False,
        "error": previous.error if previous else None,
        "local_paths": local_paths,
        "path_resolved": path_resolved,
        "path_error": previous.path_error if previous else None,
        "tracker_genre": genre_of(previous, profile) if previous else None,
        "seed_match": _compute_seed_match(
            previous, local_quality, team, local_paths, path_resolved, size_bytes,
        ),
    }


def apply_scan_results(
    items: list[LibraryItem], results: list[GapResult], profile: str = "c411",
) -> list[LibraryItem]:
    """Recalcule les champs issus du scan (statut, chemins, seed_match...)
    de `items` a partir des resultats de scan COURANTS (`results`, voir
    gapscan_runner.results()) -- sans aucun appel Radarr/Sonarr.

    Necessaire parce que l'inventaire en cache (library_inventory_store)
    fige ces champs au moment de la derniere synchro : un scan termine
    ensuite restait invisible ("Non verifie") jusqu'a la synchro suivante
    (bug reel). Le cache ne doit servir que
    pour les donnees Radarr/Sonarr ; le statut tracker vient toujours du
    scan."""
    by_key = {_previous_key(r): r for r in results}
    return [
        replace(
            item,
            **_scan_fields(by_key.get(item.key), profile, item.local_quality, item.team, item.size_bytes),
        )
        for item in items
    ]


def list_library(
    radarr: Optional[RadarrClient] = None,
    sonarr: Optional[SonarrClient] = None,
    previous_results: Optional[list[GapResult]] = None,
    profile: str = "c411",
    radarr_path_mappings: Optional[dict[str, str]] = None,
    sonarr_path_mappings: Optional[dict[str, str]] = None,
) -> list[LibraryItem]:
    """Inventaire local complet (`radarr`/`sonarr` optionnels, l'un ou
    l'autre ou les deux) -- synchrone, jamais de tache de fond : uniquement
    des appels Radarr/Sonarr locaux/rapides, pas de rate-limit connu cote
    nfogen (contrairement a run_gapscan).

    `previous_results` (optionnel) : derniers resultats de scan connus
    (bulk ou cible, voir gapscan_runner.results()) -- chaque item reprend
    le statut tracker DEJA CONNU pour lui (retrouve via la meme cle que la
    selection), sans jamais reinterroger C411 ici. `None`/absent : aucun
    item n'a de statut connu (comportement d'origine, avant la fusion
    Bibliotheque/Scan).

    `profile` : quel profil de tracker pour classer `tracker_genre`
    (gapscan.genre_of, categories Torznab namespacees par profil).

    `radarr_path_mappings`/`sonarr_path_mappings` : correspondances de
    chemins (voir path_mapping.py) pour `LibraryItem.file_paths`."""
    previous_by_key = {_previous_key(r): r for r in (previous_results or [])}

    items: list[LibraryItem] = []
    if radarr is not None:
        for movie in radarr.list_movie_files():
            tmdb_id = str(movie.tmdb_id) if movie.tmdb_id else None
            proc_key = upload_history_store.processed_key("movie", movie.movie_id, None)
            key = upload_history_store.key_str(movie_key(movie.imdb_id, tmdb_id, movie.title, movie.year))
            previous = previous_by_key.get(key)
            movie_quality = build_quality(
                movie.scene_name or movie.title,
                fallback_resolution=movie.best_resolution,
                fallback_language_names=movie.language_names,
            )
            movie_team = extract_team_tag(movie.scene_name or movie.title)
            items.append(
                LibraryItem(
                    media_type="movie", title=movie.title, year=movie.year, season_number=None,
                    imdb_id=movie.imdb_id, tvdb_id=None, tmdb_id=tmdb_id,
                    genres=movie.genres, added_at=movie.added_at,
                    local_quality=movie_quality, arr_quality=movie.quality_name,
                    radarr_movie_id=movie.movie_id, sonarr_series_id=None,
                    already_processed=proc_key is not None and upload_history_store.is_processed(proc_key),
                    last_processed_at=upload_history_store.last_processed_at(proc_key) if proc_key else None,
                    key=key,
                    team=movie_team,
                    size_bytes=movie.size_bytes,
                    file_paths=[resolve_path(movie.remote_path, radarr_path_mappings or {})]
                    if movie.remote_path else [],
                    **_scan_fields(previous, profile, movie_quality, movie_team, movie.size_bytes),
                )
            )
    if sonarr is not None:
        for season in sonarr.list_season_files():
            proc_key = upload_history_store.processed_key(
                "series", None, season.series_id, season.season_number
            )
            key = upload_history_store.key_str(
                series_key(season.tvdb_id, season.imdb_id, season.title, season.season_number)
            )
            previous = previous_by_key.get(key)
            season_quality = build_quality(
                season.scene_name or season.title,
                fallback_resolution=season.best_resolution,
                fallback_language_names=season.language_names,
            )
            season_team = extract_team_tag(season.scene_name or season.title)
            items.append(
                LibraryItem(
                    media_type="series", title=season.title, year=season.year,
                    season_number=season.season_number, imdb_id=season.imdb_id,
                    tvdb_id=season.tvdb_id,
                    tmdb_id=str(season.tmdb_id) if season.tmdb_id else None,
                    genres=season.genres, added_at=season.added_at,
                    local_quality=season_quality, arr_quality=season.quality_name,
                    radarr_movie_id=None, sonarr_series_id=season.series_id,
                    already_processed=proc_key is not None and upload_history_store.is_processed(proc_key),
                    last_processed_at=upload_history_store.last_processed_at(proc_key) if proc_key else None,
                    key=key,
                    team=season_team,
                    size_bytes=season.size_bytes,
                    file_paths=[resolve_path(p, sonarr_path_mappings or {}) for p in season.remote_paths],
                    **_scan_fields(previous, profile, season_quality, season_team, season.size_bytes),
                )
            )
    return items
