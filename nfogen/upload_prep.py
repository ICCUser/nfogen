"""Orchestration nommage -> mise en scene + `.torrent` (AUTOMATION.md,
sous-projet 4) : relie `name_proposal.py` (nommage), `file_staging.py` +
`torrent_builder.py` (sous-projet 2) sans dupliquer leur logique. Deux
etapes volontairement separees : `preview_upload()` (lecture seule --
extraction MediaInfo + calcul des noms + avertissements, AUCUNE ecriture
disque) puis `commit_upload()` (mise en scene + `.torrent`, un groupe a la
fois) -- la mise en scene cree de vrais fichiers et la generation de
`.torrent` hash tout le contenu, potentiellement lent.
"""
from __future__ import annotations

import os
import re
import threading
from dataclasses import dataclass, field, replace
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Optional

from . import (
    c411_upload_options,
    conformity,
    engine,
    extract,
    file_staging,
    gapscan_config_store,
    gapscan_runner,
    mediainfo_cache,
    original_names,
    staging_rules,
    tracker_pacer,
    tracker_profile,
    transfer_rate,
    upload_history_store,
)
from .c411_upload_client import C411UploadClient, C411UploadError
from .cancellation import OperationCancelled
from .engine import propose_release_name
from .languages import flagcdn_url, resolve_language
from .models import RenderContext
from .name_proposal import best_audio_label, extract_team_tag, propose_season_pack_name, strip_ext
from .profile_store import read_profile
from .qbittorrent_client import QBittorrentClient, QBittorrentError
from .quality import parse_release_name
from .radarr_client import RadarrClient
from .registry import get_validator
from .rules import captures as rules_captures
from .sonarr_client import SonarrClient
from .tmdb_client import TMDBClient, TMDBError
from .upload_description import render_upload_description

try:
    from . import torrent_builder

    _TORRENT_BUILDER_AVAILABLE = True
except ImportError:
    _TORRENT_BUILDER_AVAILABLE = False

# Mots-cles reperes dans le `Title` MediaInfo libre d'une piste de
# sous-titres, dans l'ordre de priorite ou ils doivent etre testes
# (exigence de moderation C411 : "0/3 pistes
# conformes" -- le flag structurel MediaInfo `Forced` s'est revele NON
# fiable sur ces fichiers reels, forge par HandBrake avec `Forced=No` alors
# que le `Title` disait "French (Forced)"/"French (Forced Narrative)"/
# "English (CC)". "forced"/"narrative" avant "sdh"/"cc" car un titre peut
# cumuler plusieurs mots-cles ("Forced Narrative") -- FORCÉ prime toujours,
# C411 n'a pas de categorie "Narrative" separee. `\b` limite chaque mot a
# ses propres frontieres : "cc" ne doit matcher que le mot "CC", jamais un
# sous-mot ("Accessible", "occitan"...).
_SUBTITLE_TYPE_KEYWORDS = (
    (re.compile(r"\bforced\b", re.IGNORECASE), "FORCÉ"),
    (re.compile(r"\bnarrative\b", re.IGNORECASE), "FORCÉ"),
    (re.compile(r"\bsdh\b", re.IGNORECASE), "SDH"),
    (re.compile(r"\bcc\b", re.IGNORECASE), "CC"),
)


def _vod_platform_from_source(source: str, vod_platform_names: dict[str, str]) -> Optional[str]:
    """Nom de plateforme VOD affichable a partir du tag `source` DEJA
    normalise par `name_proposal.source_aliases` (ex. "WEB.AMZN") -- audit
    de conformite C411, 2026-09-13 : page "Description & NFO" -- "Plateforme
    VOD source" obligatoire si la source est WEB/WEB-DL ; page "Films &
    Videos", section "Les Sources" -- absence de la mention = refus de la
    TP. Le suffixe apres le DERNIER point (ex. "AMZN") est cherche dans
    `vod_platform_names` (voir tracker_profile.vod_platform_names) ; `None`
    si `source` n'a pas de suffixe (ex. simple "WEB") ou si le suffixe n'est
    pas reconnu -- jamais devine."""
    if "." not in source:
        return None
    suffix = source.rsplit(".", 1)[-1]
    return vod_platform_names.get(suffix)


def _classify_subtitle_type(forced: bool, title: Optional[str]) -> str:
    """Type C411 d'une piste de sous-titres (FORCÉ/SDH/CC/COMPLET) --
    utilise le flag structurel MediaInfo `forced` quand il est fiable, et
    se rabat sur le `Title` libre de la piste sinon (voir
    `_SUBTITLE_TYPE_KEYWORDS` ci-dessus pour le contexte reel qui motive ce
    repli)."""
    if forced:
        return "FORCÉ"
    title = title or ""
    for pattern, label in _SUBTITLE_TYPE_KEYWORDS:
        if pattern.search(title):
            return label
    return "COMPLET"


@dataclass
class ProposedFile:
    """Un fichier source et le nom individuel propose pour sa mise en
    scene (ex: `Show.S01E01.MULTI.VFF.1080p.WEB.AC3.x264-TEAM.mkv`)."""

    source_path: str
    staged_name: str


@dataclass
class GroupProposal:
    """Une proposition d'upload pour un groupe de fichiers partageant le
    meme tag d'equipe (voir `group_by_team`). `release_name` est le nom
    de PACK (dossier + `.torrent`) ; `None` si aucune proposition n'a pu
    etre calculee. `blocked=True` : ce groupe ne peut pas etre confirme
    (nom impossible a calculer, ou nom calcule non conforme a la
    convention du profil) -- toujours accompagne d'un avertissement
    explicite dans `warnings`."""

    release_name: Optional[str]
    files: list[ProposedFile] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    blocked: bool = False


@dataclass
class SeasonPackSeasonFiles:
    """Fichiers d'UNE saison du pack -- garde l'association fichier/saison
    explicite (jamais devinee depuis le chemin), voir SeasonPackRequest."""

    season_number: int
    local_paths: list[str]


@dataclass
class SeasonPackRequest:
    """Pack multi-saisons DEJA VALIDE par l'appelant (voir gapscan_library.detect_season_packs : memes equipe
    garantie, saisons consecutives) -- transmis tel quel par l'API (voir
    api.py)."""

    title: str
    team: str
    is_full_series: bool
    seasons: list[SeasonPackSeasonFiles]  # ordonne par season_number croissant


@dataclass
class SendResult:
    """Resultat de `send_to_tracker()`. Par defaut (`direct=False`), le
    brouillon cree/mis a jour n'entre JAMAIS en file de moderation tout
    seul (voir AUTOMATION.md, sous-projet 5, decision 6) -- c'est a
    l'utilisateur de le finaliser sur le site du tracker ; `draft_id`/
    `draft_url` identifient alors ce brouillon. En mode `direct=True`
    (upload direct, `POST /api/torrents`), ces memes champs identifient
    plutot le torrent uploade, deja parti en moderation. `duplicate_warning` :
    non None si la verification anti-doublon n'a pas pu avoir lieu ou a
    trouve une release existante -- jamais bloquant. `presentation_warning`
    (retour C411, 2026-09-07 -- "tous les elements doivent y figurer...
    c'est obligatoire") : non None si Pays/Createur(s)/Note TMDB/IMDB
    seront absents de la description faute de cle API TMDB configuree --
    jamais bloquant non plus, juste un signal pour ne pas se faire
    rejeter par la moderation comme deja arrive (bit rate manquant).
    `seed_warning` ("le torrent n'est
    jamais envoye a qbit !!!!") : non None si l'ajout automatique a
    qBittorrent (uniquement en mode `direct=True` -- un brouillon reste
    prive, jamais mis en seed automatiquement) n'a pas pu avoir lieu
    (qBittorrent non configure, ou echec de connexion/ajout) -- jamais
    bloquant, l'upload C411 a deja reussi a ce stade."""

    draft_id: Any
    draft_url: str
    duplicate_warning: Optional[str] = None
    presentation_warning: Optional[str] = None
    seed_warning: Optional[str] = None


@dataclass
class CommitResult:
    """Resultat de `commit_upload()` : ou le contenu a ete mis en scene
    (fichier unique ou dossier selon la taille du groupe), ou le `.torrent`
    correspondant a ete ecrit, et ou le `.nfo` (un seul, meme pour un pack
    multi-fichiers) a ete ecrit."""

    release_name: str
    staged_path: str
    torrent_path: str
    nfo_path: str


def group_by_team(filenames: list[str], hints: list[Optional[str]]) -> list[list[int]]:
    """Groupe les index de `filenames` par tag d'equipe detecte (meme
    priorite indice > nom de fichier que `name_proposal.propose_video_release_name`).
    Resout un cas reel : un pack assemble a
    partir de plusieurs releases (tags d'equipe differents) ne doit plus
    faire echouer toute la proposition en bloc -- chaque equipe devient
    son propre groupe, propose independamment. Aucun tag detecte = son
    propre groupe (jamais fusionne par supposition avec un tag reel).
    Ordre des groupes = ordre de premiere apparition du tag."""
    groups: dict[Optional[str], list[int]] = {}
    order: list[Optional[str]] = []
    for i, (filename, hint) in enumerate(zip(filenames, hints)):
        stem = strip_ext(filename)
        team = (extract_team_tag(hint) if hint else None) or extract_team_tag(stem)
        if team not in groups:
            groups[team] = []
            order.append(team)
        groups[team].append(i)
    return [groups[team] for team in order]


def _extraction_warning(filename: str) -> str:
    return f"[{filename}] Métadonnées illisibles : extraction MediaInfo échouée."


def _language_hint_from_audio_tracks(audio_languages: list[str], language_codes: dict[str, str]) -> str:
    """Construit un indice de langue a partir des VRAIES pistes audio du
    fichier (`extract_video_metadata`), jamais du nom de fichier -- comble
    un ecart reel (nom de fichier sans tag de langue, alors que le fichier
    a bien des pistes FR/EN detectees). `language_codes` (voir
    tracker_profile.audio_language_codes) : mapping code/nom MediaInfo ->
    code court reconnu par les alias de langue du profil -- vide si le
    profil n'en declare aucun, jamais de supposition au-dela. Plusieurs
    langues sont combinees avec '+' (ex. 'FR+EN') pour que le profil
    detecte le prefixe MULTI attendu sur les releases multi-langues."""
    codes: list[str] = []
    for lang in audio_languages:
        if not lang:
            continue
        code = language_codes.get(lang.strip().lower())
        if code and code not in codes:
            codes.append(code)
    return "+".join(codes)


def _known_local_paths() -> set[str]:
    """Union des `local_paths` des derniers resultats de scan connus
    (`gapscan_runner.results()`) -- l'UNIQUE source dont
    `gapscan_library.list_library()` tire les `local_paths` exposes au
    frontend (`GET /gapscan/library`) : un `source_path` absent de cet
    ensemble n'a jamais ete legitimement communique par nfogen lui-meme
    (voir audit securite 2026-09-09 -- sans ce controle, un appelant
    authentifie pouvait forger n'importe quel `source_path` pour faire
    lire/copier un fichier arbitraire du serveur)."""
    known: set[str] = set()
    for result in gapscan_runner.results():
        known.update(result.local_paths)
    return known


def _validate_known_source_paths(paths: list[str]) -> None:
    """Leve ValueError si un des `paths` n'a jamais figure dans un scan
    GapScan connu (voir `_known_local_paths`)."""
    unknown = sorted({p for p in paths if p not in _known_local_paths()})
    if unknown:
        raise ValueError(
            "Chemin(s) source non reconnu(s) (jamais retourné par un scan de la "
            f"Bibliothèque) : {', '.join(unknown)}"
        )


def _real_path_within(path: str, root: str) -> str | None:
    """Chemin reel de `path` (symlinks et '..' resolus) s'il reste STRICTEMENT
    sous `root` (reel aussi), sinon None. `realpath` neutralise '..', les
    liens symboliques ET le cas ou `path` est absolu (`Path(root) / path`
    ignorerait silencieusement `root`, voir audit securite 2026-09-09) ; la
    comparaison porte sur `root` + separateur, jamais sur un simple
    prefixe de texte ('/x/staging-evil' n'est pas sous '/x/staging')."""
    real_root = os.path.realpath(root)
    real_path = os.path.realpath(path)
    if not real_path.startswith(real_root + os.sep):
        return None
    return real_path


def _path_within(path: str, root: str) -> bool:
    """Vrai si `path` reste sous `root` -- voir `_real_path_within`."""
    return _real_path_within(path, root) is not None


def validate_staged_path(path: str) -> str:
    """Renvoie le chemin REEL verifie de `path`, ou leve ValueError s'il ne
    reste pas sous le dossier de mise en scene configure -- protege
    `send_to_tracker()`/`verify-integrity` contre un `staged_path`
    arbitraire fourni par le client (voir audit securite 2026-09-09). Les
    valeurs LEGITIMES de `staged_path` sont TOUJOURS produites par
    `commit_upload()` sous ce meme dossier.

    Les acces disque doivent utiliser la valeur RENVOYEE, pas l'entree :
    c'est elle qui a ete controlee (CodeQL py/path-injection, alertes
    #20-#24 et #26 -- la verification portait sur une variable, la
    lecture sur une autre)."""
    staging_dir = gapscan_config_store.effective_staging_dir()
    if not staging_dir:
        raise ValueError(f"Chemin hors du dossier de mise en scène : {path}")
    real_root = os.path.realpath(staging_dir)
    real_path = os.path.realpath(path)
    if not real_path.startswith(real_root + os.sep):
        raise ValueError(f"Chemin hors du dossier de mise en scène : {path}")
    return real_path


def _preview_season_pack(
    season_pack: SeasonPackRequest, profile: str,
    on_progress: Optional[Callable[[int, int], None]] = None,
    cancel_event: Optional[threading.Event] = None,
    originals: Optional[dict[str, str]] = None,
) -> GroupProposal:
    """Un pack multi-saisons DEJA VALIDE (voir SeasonPackRequest) donne
    TOUJOURS un seul GroupProposal -- jamais de group_by_team() ici (les
    fichiers de plusieurs saisons portent des tokens SxxExx differents,
    group_by_team n'a pas de sens pour ce cas). Le premier fichier de la
    premiere saison sert de representant pour extraire langue/resolution/
    codec/source (memes alias que la proposition standard, voir
    propose_season_pack_name).

    `on_progress(traites, total)` / `cancel_event` ("juste Calcul de l'apercu [...] je me suis fait avoir" --
    un fichier sans debit/frame rate embarques force une analyse COMPLETE
    par MediaInfo, potentiellement tres longue sur un gros pack) : permet
    a upload_preview_job_runner.py d'exposer une vraie progression et une
    annulation EFFECTIVE ENTRE deux fichiers (jamais au milieu de
    l'extraction d'un fichier en cours, MediaInfo.parse() ne s'interrompt
    pas en cours de route -- meme limite que video_integrity.py)."""
    all_source_paths = [source_path for season in season_pack.seasons for source_path in season.local_paths]
    _validate_known_source_paths(all_source_paths)

    warnings: list[str] = []
    files: list[ProposedFile] = []
    representative_filename: Optional[str] = None
    representative_meta: dict = {}
    total = len(all_source_paths)
    processed = 0
    for season in season_pack.seasons:
        for source_path in season.local_paths:
            if cancel_event is not None and cancel_event.is_set():
                raise OperationCancelled("Aperçu annulé.")
            filename = Path(source_path).name
            if representative_filename is None:
                representative_filename = filename
            try:
                meta = extract.extract_video_metadata(Path(source_path))
                if filename == representative_filename:
                    representative_meta = meta
            except Exception:
                warnings.append(_extraction_warning(filename))
            original = originals.get(filename) if originals is not None else None
            if originals is not None and original is None and UNKNOWN_ORIGINAL_NAME_WARNING not in warnings:
                warnings.append(UNKNOWN_ORIGINAL_NAME_WARNING)
            files.append(ProposedFile(
                source_path=source_path, staged_name=f"S{season.season_number:02d}/{original or filename}",
            ))
            processed += 1
            if on_progress is not None:
                on_progress(processed, total)

    if not files or representative_filename is None:
        return GroupProposal(
            release_name=None, files=[], warnings=["Aucun fichier fourni pour ce pack."], blocked=True
        )

    config = read_profile(profile)["rules"].get("video", {}).get("name_proposal", {})
    season_numbers = [s.season_number for s in season_pack.seasons]
    proposal = propose_season_pack_name(
        title=season_pack.title, season_numbers=season_numbers, is_full_series=season_pack.is_full_series,
        team=season_pack.team, representative_filename=representative_filename, config=config,
        audio_override=best_audio_label(
            representative_meta.get("audio_tracks") or [],
            tracker_profile.audio_language_codes(profile), config,
        ) or None,
        reencoded=bool(representative_meta.get("video_reencoded")),
    )
    warnings = warnings + list(proposal.warnings)

    if proposal.name is None:
        return GroupProposal(release_name=None, files=[], warnings=warnings, blocked=True)

    paths = [f.source_path for f in files]
    facts = _first_facts(paths)
    release_name, note = staging_rules.fix_light_marker(proposal.name, facts, profile)
    if note:
        warnings.append(note)
    refusals, conformity_warnings = _conformity_report(paths, profile)
    warnings = warnings + conformity_warnings + [_CONFORMITY_PREFIX + r for r in refusals]
    block = staging_rules.slot_block(paths, facts, profile)
    if block is not None:
        warnings.append(block.message)
    return GroupProposal(
        release_name=release_name, files=files, warnings=warnings,
        blocked=bool(refusals) or block is not None,
    )


def _tmdb_localized_title(tmdb_id: int, media_type: str, profile: str) -> Optional[str]:
    """Titre TMDB dans la langue du tracker, ou None (cle absente, erreur
    reseau, pas de traduction) -- l'apercu retombe alors sur le titre deduit
    du nom de fichier, jamais bloque."""
    api_key = gapscan_config_store.effective_tmdb_api_key()
    if not api_key:
        return None
    try:
        client = TMDBClient(api_key)
        try:
            return client.get_localized_title(
                tmdb_id, media_type, language=tracker_profile.tmdb_language(profile),
            )
        finally:
            client.close()
    except TMDBError:
        return None


def tracker_send_warnings(profile: str, media_type: Optional[str]) -> list[str]:
    """Ce qui fera refuser l'ENVOI au tracker (`send_to_tracker`), dit des
    l'apercu : la mise en scene et surtout le hachage du .torrent (long
    sur un gros pack) viennent avant l'envoi, autant ne pas les lancer
    pour decouvrir ensuite qu'il ne pourra pas partir. Avertissements,
    jamais un blocage : mise en scene et .torrent restent utiles a un
    envoi fait a la main sur le site."""
    warnings: list[str] = []
    if gapscan_config_store.effective_tracker(profile) is None:
        warnings.append(
            f"Envoi au tracker impossible : clé API du profil '{profile}' non configurée "
            "(Réglages). Mise en scène et .torrent restent possibles."
        )
    if media_type and c411_upload_options.build_category_ids(profile, media_type, None) == (None, None):
        warnings.append(
            f"Envoi au tracker impossible : catégorie non configurée pour '{media_type}' "
            "(rules.json -> tracker.upload.subcategory_id)."
        )
    return warnings


def preview_upload(
    local_paths: list[str], profile: str = "c411", title_override: Optional[str] = None,
    season_pack: Optional[SeasonPackRequest] = None,
    on_progress: Optional[Callable[[int, int], None]] = None,
    cancel_event: Optional[threading.Event] = None,
    tmdb_id: Optional[int] = None, media_type: Optional[str] = None,
    fallback_title: Optional[str] = None,
    radarr_movie_id: Optional[int] = None, sonarr_series_id: Optional[int] = None,
) -> list[GroupProposal]:
    """Sans aucune ecriture disque : extrait les metadonnees (best-effort --
    une extraction illisible devient un avertissement, jamais un
    plantage), groupe par equipe (`group_by_team`), propose un nom de
    pack + un nom par fichier pour chaque groupe, valide via le VRAI
    validateur du profil (`registry.get_validator`) -- recupere
    gratuitement `cross_checks`/`upscale_checks`/`track_language_checks`
    sans dupliquer cette logique ici. `title_override` (AUTOMATION.md,
    sous-projet 5) : remplace le titre deduit du nom de fichier pour TOUS
    les groupes de cet appel (ex. titre officiel du tracker different du
    titre Sonarr/Radarr, "A Guy And A Girl" -> "Un Gars, Une Fille").
    `season_pack` (AUTOMATION.md) :
    court-circuite tout ce qui precede -- `local_paths` est alors ignore,
    voir `_preview_season_pack`. `on_progress`/`cancel_event` : voir
    `_preview_season_pack` -- meme role ici, pour upload_preview_job_runner.py."""
    if not (title_override and title_override.strip()):
        # "Le Titre de la
        # release doit etre en Francais" (= titre TMDB dans la langue du
        # tracker), pas le titre Radarr/Sonarr souvent anglais. Ordre :
        # titre saisi > titre TMDB localise > `fallback_title` (titre
        # Radarr/Sonarr) > titre deduit du nom de fichier.
        tmdb_title = None
        if tmdb_id and media_type:
            tmdb_title = _tmdb_localized_title(int(tmdb_id), media_type, profile)
        title_override = tmdb_title or fallback_title

    if season_pack is not None:
        if title_override:
            season_pack = replace(season_pack, title=title_override)
        group = _preview_season_pack(
            season_pack, profile, on_progress=on_progress, cancel_event=cancel_event,
            originals=_original_names(radarr_movie_id, sonarr_series_id),
        )
        if group.release_name is not None:
            group.warnings = group.warnings + tracker_send_warnings(profile, media_type or "series")
        return [group]

    if not local_paths:
        return []

    _validate_known_source_paths(local_paths)

    filenames = [Path(p).name for p in local_paths]
    metas: list[dict] = []
    extraction_warning_by_index: dict[int, str] = {}
    for i, path in enumerate(local_paths):
        if cancel_event is not None and cancel_event.is_set():
            raise OperationCancelled("Aperçu annulé.")
        try:
            meta = extract.extract_video_metadata(Path(path))
        except Exception:
            meta = {}
            extraction_warning_by_index[i] = _extraction_warning(filenames[i])
        meta["name"] = filenames[i]
        metas.append(meta)
        if on_progress is not None:
            on_progress(i + 1, len(local_paths))

    language_codes = tracker_profile.audio_language_codes(profile)
    hints: list[Optional[str]] = []
    for m in metas:
        title_tag = m.get("general_title") or ""
        audio_hint = _language_hint_from_audio_tracks(m.get("audio_languages") or [], language_codes)
        # Exigence de moderation C411 :
        # "Les details video DV/HDR detectes dans le NFO/fichier doivent
        # aussi etre presents dans le titre de release" -- le nom de
        # fichier source n'a aucune raison de mentionner le HDR (ce n'est
        # pas une convention de nommage scene systematique), seul le VRAI
        # MediaInfo du fichier (hdr_format, deja extrait pour la
        # description) le sait. Achemine ici via le hint, meme mecanisme
        # deja utilise pour combler un nom de fichier muet sur la langue.
        hdr_hint = m.get("hdr_format") or ""
        combined = " ".join(part for part in (title_tag, audio_hint, hdr_hint) if part)
        hints.append(combined or None)
    name_config = tracker_profile.video_name_proposal_config(profile)
    audio_labels: list[Optional[str]] = [
        best_audio_label(m.get("audio_tracks") or [], language_codes, name_config) or None for m in metas
    ]
    reencoded_flags: list[bool] = [bool(m.get("video_reencoded")) for m in metas]
    validator = get_validator(profile, "video")
    originals = _original_names(radarr_movie_id, sonarr_series_id)
    send_warnings = tracker_send_warnings(profile, media_type)

    proposals: list[GroupProposal] = []
    for index_group in group_by_team(filenames, hints):
        group_paths = [local_paths[i] for i in index_group]
        group_filenames = [filenames[i] for i in index_group]
        group_hints = [hints[i] for i in index_group]
        group_metas = [metas[i] for i in index_group]
        group_audio = [audio_labels[i] for i in index_group]
        group_reencoded = [reencoded_flags[i] for i in index_group]
        group_extraction_warnings = [
            extraction_warning_by_index[i] for i in index_group if i in extraction_warning_by_index
        ]

        pack = propose_release_name(
            category="video", profile=profile, filenames=group_filenames, title_hints=group_hints,
            title_override=title_override, audio_overrides=group_audio, reencoded=group_reencoded,
        )
        warnings = group_extraction_warnings + list(pack.warnings)

        if pack.name is None:
            proposals.append(GroupProposal(release_name=None, files=[], warnings=warnings, blocked=True))
            continue

        group_facts = _first_facts(group_paths)
        release_name, note = staging_rules.fix_light_marker(pack.name, group_facts, profile)
        if note:
            warnings.append(note)

        files: list[ProposedFile] = []
        unknown_original = False
        for path, filename, hint, audio, reenc in zip(
            group_paths, group_filenames, group_hints, group_audio, group_reencoded,
        ):
            single = propose_release_name(
                category="video", profile=profile, filenames=[filename], title_hints=[hint],
                title_override=title_override, audio_overrides=[audio], reencoded=[reenc],
            )
            base_name = staging_rules.fix_light_marker(
                single.name or pack.name, _file_facts(path), profile,
            )[0]
            original = originals.get(filename) if originals is not None else None
            unknown_original = unknown_original or (originals is not None and original is None)
            staged_name = original or base_name + Path(filename).suffix
            files.append(ProposedFile(source_path=path, staged_name=staged_name))
        if unknown_original:
            warnings.append(UNKNOWN_ORIGINAL_NAME_WARNING)

        blocked = False
        if validator is not None:
            ctx = RenderContext(
                profile=profile, category="video",
                data={"release_name": release_name, "video_metadata": group_metas},
            )
            try:
                warnings = warnings + validator(ctx, "")
            except ValueError as exc:
                warnings = warnings + [str(exc)]
                blocked = True

        refusals, conformity_warnings = _conformity_report(group_paths, profile)
        warnings = warnings + conformity_warnings + [_CONFORMITY_PREFIX + r for r in refusals]
        block = staging_rules.slot_block(group_paths, group_facts, profile)
        if block is not None:
            warnings.append(block.message)
        blocked = blocked or bool(refusals) or block is not None
        warnings = warnings + send_warnings

        proposals.append(
            GroupProposal(release_name=release_name, files=files, warnings=warnings, blocked=blocked)
        )
    return proposals


_CONFORMITY_PREFIX = "Non conforme C411 — "

UNKNOWN_ORIGINAL_NAME_WARNING = (
    "Nom d'origine inconnu : le fichier sera renommé au nom de la release. "
    "Si c'est un reupload, renomme-le à la main avant d'uploader."
)


def _original_names(
    radarr_movie_id: Optional[int], sonarr_series_id: Optional[int],
) -> Optional[dict[str, str]]:
    """Noms d'origine des fichiers d'un titre *arr (voir original_names.py) :
    `None` hors *arr (aucun changement de nommage), `{}` si Radarr/Sonarr ne
    repond pas (tout est alors inconnu, avec l'avertissement)."""
    if radarr_movie_id is None and sonarr_series_id is None:
        return None
    try:
        return original_names.fetch_original_names(radarr_movie_id, sonarr_series_id)
    except original_names.OriginalNamesUnavailable:
        return {}


def _file_facts(path: str) -> Optional[dict]:
    """Faits techniques du fichier : depuis le cache, sinon recalcules depuis
    l'analyse stockee, sinon analyse sur le moment (fichier jamais analyse).
    None si le fichier est illisible."""
    facts = mediainfo_cache.facts_for_paths([path]).get(path)
    if facts:
        return facts
    xml = mediainfo_cache.stored_xml(path)
    try:
        if not xml:
            xml = extract.analyze_file(Path(path)).xml
        facts = extract.facts_from_xml(xml, path)
    except Exception:  # fichier illisible : l'avertissement d'extraction existant suffit
        return None
    mediainfo_cache.set_facts(path, facts)
    return facts or None


def _conformity_report(paths: list[str], profile: str) -> tuple[list[str], list[str]]:
    """(refus, avertissements) des regles techniques du profil, chaque ligne
    prefixee du nom du fichier. Aucun refus si le profil n'a pas de regles."""
    rules = conformity.rules_for(profile)
    if rules is None:
        return [], []
    refusals: list[str] = []
    warnings: list[str] = []
    for path in paths:
        facts = _file_facts(path)
        if not facts:
            continue
        name = Path(path).name
        verdict = conformity.check_file(facts, parse_release_name(name), rules, check_light_marker=False)
        refusals += [f"{name} : {r}" for r in verdict.refusals]
        warnings += [f"{name} : {w}" for w in verdict.warnings]
    return refusals, warnings


def _first_facts(paths: list[str]) -> Optional[dict]:
    """Faits techniques du premier fichier lisible du groupe (None : aucun)."""
    return next((f for f in (_file_facts(p) for p in paths) if f), None)


def conformity_refusals(paths: list[str], profile: str) -> list[str]:
    """Refus de conformite (`"<fichier> : <raison>"`) ; vide = envoi possible."""
    return _conformity_report(paths, profile)[0]


def resolve_staging_config(profile: str = "c411") -> tuple[str, str, Optional[str]]:
    """Verifications rapides (config uniquement, aucune I/O lourde) --
    faites AVANT de demarrer une tache de fond (voir
    commit_job_runner.start(), sous-projet 4c), pour que les erreurs de
    configuration restent visibles IMMEDIATEMENT (comme avant sous-projet
    4c), pas seulement apres coup dans l'etat d'une tache. Renvoie
    `(staging_dir, announce_url, backup_announce_url)` -- ce dernier `None`
    si non configure, JAMAIS une erreur (adresse de secours optionnelle,
    voir torrent_builder.build_torrent, contrairement a `announce_url` qui
    reste obligatoire)."""
    if not _TORRENT_BUILDER_AVAILABLE:
        raise RuntimeError(
            "Génération de .torrent indisponible : pip install nfogen[automation]"
        )
    staging_dir = gapscan_config_store.effective_staging_dir()
    if not staging_dir:
        raise ValueError(
            "Dossier de mise en scène non configuré (PUT /gapscan/config, champ staging_dir)."
        )
    announce_url = gapscan_config_store.effective_tracker_announce_url(profile)
    if not announce_url:
        raise ValueError(
            f"Adresse d'annonce non configurée pour le profil '{profile}' "
            "(PUT /gapscan/config, champ tracker_announce_url)."
        )
    backup_announce_url = gapscan_config_store.effective_tracker_backup_announce_url(profile)
    return staging_dir, announce_url, backup_announce_url


def commit_upload(
    release_name: str,
    files: list[ProposedFile],
    profile: str = "c411",
    on_progress: Optional[Callable[[str, float], None]] = None,
    cancel_event: Optional[threading.Event] = None,
    media_type: str = "movie",
    radarr_movie_id: Optional[int] = None,
    sonarr_series_id: Optional[int] = None,
    season_number: Optional[int] = None,
    on_transfer: Optional[Callable[[dict[str, Any]], None]] = None,
) -> CommitResult:
    """Met en scene (hardlink/copie, `file_staging.py`) et genere le
    `.torrent` (`torrent_builder.py`) pour UN groupe deja propose par
    `preview_upload()` -- le frontend renvoie exactement ce qu'il a recu
    pour ce groupe, aucun etat serveur entre les deux appels. Fichier
    unique mis en scene directement (`<release_name><ext>`), groupe
    multi-fichiers dans un dossier (`<release_name>/<nom par fichier>`).

    `on_progress`/`cancel_event` (AUTOMATION.md, sous-projet 4c,
    optionnels) : role d'ADAPTATEUR -- convertit les callbacks bruts de
    file_staging.py (bytes_done, bytes_total) et torrent_builder.py
    (pieces_done, pieces_total) en pourcentages 0-100 relayes a
    on_progress(step_name, percent). Omis : comportement 100% synchrone
    inchange (aucun test existant ne casse).

    `on_transfer` (optionnel) : recoit pendant l'etape `staging` les octets
    copies, le total, le debit et le temps restant (voir transfer_rate.py).

    `media_type`/`radarr_movie_id`/`sonarr_series_id`/`season_number`
    (AUTOMATION.md, sous-projet 8, tous optionnels) : decident si un
    fichier deja present dans le dossier de mise en scene peut etre
    regenere sans risque ("[Errno 17] File
    exists" sur un dechet d'un essai precedent). Un titre JAMAIS enregistre
    comme confirme/envoye (voir upload_history_store.py) est considere
    comme un dechet sur a regenerer (toujours depuis la source locale,
    jamais un nouveau telechargement). Un titre DEJA confirme/envoye
    -- potentiellement en cours de seed -- fait lever une erreur claire
    plutot que d'ecraser silencieusement (l'integration qBittorrent/
    Transmission, sous-projet 6, n'existe pas encore pour verifier
    reellement l'etat de seed)."""
    staging_dir, announce_url, backup_announce_url = resolve_staging_config(profile)
    _validate_known_source_paths([f.source_path for f in files])
    refusals = conformity_refusals([f.source_path for f in files], profile)
    if refusals:
        raise ValueError(f"Envoi refusé, fichier non conforme aux règles du tracker : {refusals[0]}")
    source_paths = [f.source_path for f in files]
    facts = _first_facts(source_paths)
    block = (
        staging_rules.slot_block(source_paths, facts, profile)
        or staging_rules.light_marker_block(release_name, facts, profile)
    )
    if block is not None:
        raise ValueError(f"Mise en scène refusée : {block.message}")

    history_key = upload_history_store.processed_key(
        media_type, radarr_movie_id, sonarr_series_id, season_number
    )
    already_processed = history_key is not None and upload_history_store.is_processed(history_key)
    overwrite = not already_processed

    meter = transfer_rate.TransferMeter()

    def _staging_progress(done: int, total: int) -> None:
        if on_transfer:
            on_transfer(meter.update(done, total))
        if on_progress:
            pct = (done / total * 100) if total else 100.0
            on_progress("staging", pct)

    staging_hook = _staging_progress if (on_progress or on_transfer) else None

    try:
        if len(files) == 1:
            staged_path = str(Path(staging_dir) / files[0].staged_name)
            validate_staged_path(staged_path)
            file_staging.stage_file(
                files[0].source_path, staged_path,
                on_progress=staging_hook, cancel_event=cancel_event,
                overwrite=overwrite, manifest_dir=staging_dir,
            )
            raw_text = extract.extract_video_text(Path(staged_path))
        else:
            target_dir = str(Path(staging_dir) / release_name)
            validate_staged_path(target_dir)
            for f in files:
                validate_staged_path(str(Path(target_dir) / f.staged_name))
            file_staging.stage_files(
                [f.source_path for f in files], target_dir, [f.staged_name for f in files],
                on_progress=staging_hook, cancel_event=cancel_event,
                overwrite=overwrite, manifest_dir=staging_dir,
            )
            staged_path = target_dir
            # Un seul .nfo pour tout le pack (pas un par episode) : coherent
            # avec un seul release_name / .torrent par groupe.
            raw_text = extract.extract_video_dir_text(Path(staged_path))

        if on_progress:
            on_progress("generating_nfo", 0.0)
        # Lu depuis le chemin MIS EN SCENE (pas l'original) : "Complete name"
        # dans le .nfo reflete alors le nom de release final, pas le nom de
        # telechargement d'origine.
        nfo_filename: list[str] = []
        nfo = engine.generate(
            category="video", profile=profile,
            data={"release_name": release_name, "raw_text": raw_text},
            filename=nfo_filename,
        )
        nfo_path = str(Path(staging_dir) / (nfo_filename[0] if nfo_filename else f"{release_name}.nfo"))
        validate_staged_path(nfo_path)
        # Un titre DEJA traite dont le .nfo existe encore n'est jamais
        # retouche (meme prudence que le fichier mis en scene/le .torrent) --
        # un titre pas encore traite (ou sans .nfo existant) est toujours
        # (re)ecrit normalement.
        if overwrite or not Path(nfo_path).exists():
            Path(nfo_path).write_text(nfo, encoding="utf-8")
        if on_progress:
            on_progress("generating_nfo", 100.0)

        torrent_path = str(Path(staging_dir) / f"{release_name}.torrent")
        validate_staged_path(torrent_path)
        piece_sizes = tracker_profile.torrent_piece_sizes(profile)

        def _torrent_progress(pieces_done: int, pieces_total: int) -> None:
            if on_progress:
                pct = (pieces_done / pieces_total * 100) if pieces_total else 100.0
                on_progress("building_torrent", pct)

        torrent_builder.build_torrent(
            staged_path, announce_url, torrent_path, piece_sizes,
            on_progress=_torrent_progress if on_progress else None, cancel_event=cancel_event,
            overwrite=overwrite, source=tracker_profile.torrent_source(profile),
            backup_announce_url=backup_announce_url,
        )
    except FileExistsError as exc:
        when = ""
        last_at = upload_history_store.last_processed_at(history_key) if history_key else None
        if last_at is not None:
            when = f" le {datetime.fromtimestamp(last_at).strftime('%Y-%m-%d %H:%M')}"
        raise FileExistsError(
            f"Un fichier de mise en scène (média, .torrent ou .nfo) existe déjà pour « {release_name} » "
            f"et ce titre a déjà été confirmé/envoyé{when} — vérifie qu'il n'est pas en cours de seed "
            "avant de le supprimer manuellement, puis relance Confirmer."
        ) from exc

    return CommitResult(
        release_name=release_name, staged_path=staged_path, torrent_path=torrent_path, nfo_path=nfo_path
    )


def send_to_tracker(
    *,
    release_name: str,
    staged_path: str,
    torrent_path: str,
    nfo_path: str,
    profile: str = "c411",
    media_type: str = "movie",
    radarr_movie_id: Optional[int] = None,
    sonarr_series_id: Optional[int] = None,
    tmdb_id: Optional[int] = None,
    tvdb_id: Optional[int] = None,
    genre: Optional[str] = None,
    season_number: Optional[int] = None,
    draft_id: Optional[Any] = None,
    direct: bool = False,
    exclusive: bool = False,
) -> SendResult:
    """Cree (ou met a jour si `draft_id` deja connu) un BROUILLON C411 par
    defaut -- jamais une soumission reelle (voir AUTOMATION.md, sous-projet
    5, decision 6). `direct=True` (retour d'un membre de l'equipe C411,
    2026-09-07 : un vrai endpoint d'upload direct existe, decouvert apres
    coup -- voir `C411UploadClient.upload_torrent`) : part reellement en
    moderation (`POST /api/torrents`), jamais de notion de mise a jour
    (`draft_id` ignore dans ce mode -- un upload direct est un one-shot).
    Recupere les metadonnees de presentation (synopsis/affiche/genres) A
    LA DEMANDE aupres de Radarr/Sonarr (jamais pendant le scan GapScan),
    rend la description BBCode, calcule categorie/sous-categorie/options
    depuis le release_name deja confirme, verifie les doublons (best
    effort, jamais bloquant), puis appelle l'API.

    `exclusive=True` : marque l'upload direct comme exclusif au tracker.
    Sans effet sur un brouillon (l'exclusivite se coche alors sur le site,
    au moment de le finaliser) -- refuse plutot qu'ignore en silence.

    Brouillon dont la description depasse
    `tracker_profile.draft_description_max_chars` : refuse AVANT l'appel,
    le tracker la tronquerait sans prevenir."""
    if exclusive and not direct:
        raise ValueError(
            "L'exclusivité ne s'applique qu'à un upload direct : pour un brouillon, "
            "coche-la sur le site au moment de le finaliser."
        )
    # Chemins VERIFIES, seuls utilises pour lire le disque ci-dessous ;
    # `staged_path` brut reste celui transmis a qBittorrent (meme chaine
    # que celle produite par commit_upload, voir plus bas).
    checked_staged = validate_staged_path(staged_path)
    checked_torrent = validate_staged_path(torrent_path)
    checked_nfo = validate_staged_path(nfo_path)
    tracker_config = gapscan_config_store.effective_tracker(profile)
    if tracker_config is None:
        raise ValueError(
            f"Clé API du tracker '{profile}' non configurée (PUT /gapscan/config)."
        )
    api_key, base_url = tracker_config

    # Metadonnees de presentation : a la demande, jamais pendant le scan
    # (voir AUTOMATION.md, decision 1). `release_date`/`runtime_minutes`/
    # `distributor`/`certification` confirmes disponibles en conditions
    # reelles le 2026-09-06 -- pas de "pays de
    # production", absent des deux API, jamais devine.
    overview, poster_url, genres, directors, cast = "", None, [], [], []
    release_date, runtime_minutes, distributor, certification = None, None, None, None
    imdb_id: Optional[str] = None
    if media_type == "movie" and radarr_movie_id is not None:
        radarr_config = gapscan_config_store.effective_radarr()
        if radarr_config:
            radarr = RadarrClient(*radarr_config)
            try:
                details = radarr.get_movie_details(radarr_movie_id)
                overview, poster_url = details.overview, details.poster_url
                genres, directors, cast = details.genres, details.directors, details.cast
                release_date, runtime_minutes = details.release_date, details.runtime_minutes
                distributor, certification = details.studio, details.certification
                imdb_id = details.imdb_id
            finally:
                radarr.close()
    elif media_type == "series" and sonarr_series_id is not None:
        sonarr_config = gapscan_config_store.effective_sonarr()
        if sonarr_config:
            sonarr = SonarrClient(*sonarr_config)
            try:
                details = sonarr.get_series_details(sonarr_series_id)
                overview, poster_url = details.overview, details.poster_url
                genres, directors, cast = details.genres, details.directors, details.cast
                release_date, runtime_minutes = details.release_date, details.runtime_minutes
                distributor, certification = details.network, details.certification
                imdb_id = details.imdb_id
            finally:
                sonarr.close()

    # Enrichissement TMDB best-effort (Pays/Createur(s)/Note) -- absent des
    # deux API Radarr/Sonarr, confirme par des dumps reels.
    # Silencieux sur toute erreur : ne bloque jamais l'envoi.
    country, tmdb_rating, creators = None, None, []
    tmdb_api_key = gapscan_config_store.effective_tmdb_api_key()
    # Retour C411, 2026-09-07 : tous les elements de la presentation
    # doivent y figurer ("c'est obligatoire") -- sans cle TMDB, Pays/
    # Createur(s)/Note/IMDB seront absents de la description generee.
    # Liste d'avertissements individuels (audit de conformite C411,
    # 2026-09-13 : un second avertissement, independant de celui-ci, peut
    # s'y ajouter pour la plateforme VOD manquante -- voir plus bas) --
    # jointe en une seule chaine a la fin, `presentation_warning` reste un
    # simple `Optional[str]` (forme inchangee de `SendResult`).
    presentation_warnings: list[str] = []
    if not tmdb_api_key:
        presentation_warnings.append(
            "Description incomplète : clé API TMDB non configurée — Pays, "
            "créateur(s), note TMDB et lien IMDB seront absents (voir Réglages)."
        )
    if tmdb_api_key and tmdb_id:
        try:
            tmdb_client = TMDBClient(tmdb_api_key)
            # Langue du synopsis TMDB configurable PAR PROFIL ("il faudrait pouvoir choisir la
            # langue du tracker afin de recuperer les info TMDB [...] en
            # FR, EN etc.") -- voir tracker_profile.tmdb_language(),
            # "fr-FR" par defaut (comportement historique).
            tmdb_language = tracker_profile.tmdb_language(profile)
            try:
                extra = (
                    tmdb_client.get_movie_extra(int(tmdb_id), language=tmdb_language) if media_type == "movie"
                    else tmdb_client.get_series_extra(int(tmdb_id), language=tmdb_language)
                )
            finally:
                tmdb_client.close()
            country, tmdb_rating, creators = extra.country, extra.vote_average, extra.creators
            # "Le synopsis est
            # en anglais" -- `overview` ci-dessus vient de Radarr/Sonarr,
            # dans la langue de LEUR propre config metadata (souvent
            # l'anglais par defaut), jamais controlee par nfogen. TMDB sait
            # renvoyer une version localisee (voir tmdb_client.py) -- on la
            # prefere des qu'elle existe, sans jamais perdre le synopsis
            # Radarr/Sonarr si TMDB n'a pas de traduction (`overview_localized`
            # reste alors `None`, voir TMDBClient._overview_localized).
            if extra.overview_localized:
                overview = extra.overview_localized
        except TMDBError:
            pass

    imdb_url = f"https://www.imdb.com/title/{imdb_id}/" if imdb_id else None

    # Infos qualite (source/langue/codec/resolution) : extraites du
    # release_name DEJA CONFIRME via les memes tokens que la validation
    # (sous-projet 4b), pas redemandees au moteur de nommage. `team` :
    # meme extraction que `name_proposal.py` (evite de dupliquer une
    # regex, voir extract_team_tag).
    schema = read_profile(profile)["rules"].get("video", {})
    capture_values = rules_captures(release_name, schema)
    team = extract_team_tag(release_name)

    # Langues audio/sous-titres + debit video : extraits du VRAI fichier
    # mis en scene (MediaInfo), jamais devines -- `audio_languages`
    # restait cable en dur a [] jusqu'ici.
    # Pour un pack (dossier), le premier episode reste representatif
    # (codec/langues identiques d'un episode a l'autre dans l'ecrasante
    # majorite des cas).
    staged = Path(checked_staged)
    if staged.is_dir():
        per_file_metadata = extract.extract_video_dir_metadata(staged)
        first_metadata = per_file_metadata[0] if per_file_metadata else {}
        file_count = len(per_file_metadata)
        total_size_bytes = sum(f.stat().st_size for f in staged.rglob("*") if f.is_file())
    else:
        first_metadata = extract.extract_video_metadata(staged)
        file_count = 1
        total_size_bytes = staged.stat().st_size
    audio_languages = [lang for lang in first_metadata.get("audio_languages", []) if lang]
    subtitle_languages = [lang for lang in first_metadata.get("subtitle_languages", []) if lang]
    video_bit_rate = first_metadata.get("video_bit_rate")
    container = first_metadata.get("container")
    hdr_format = first_metadata.get("hdr_format")
    # Formatage fait ici (pas en Jinja) : plus simple a tester, evite
    # l'arithmetique fragile dans le gabarit.
    runtime_display = (
        f"{runtime_minutes // 60}h{runtime_minutes % 60:02d}min" if runtime_minutes else None
    )
    video_bit_rate_kbps = round(video_bit_rate / 1000) if video_bit_rate else None

    # Tableau BBCode par piste (drapeaux +
    # canaux/codec/debit/sample rate, inspire de la description
    # auto-generee de C411 elle-meme) -- construit ici (noms affiches +
    # drapeaux deja resolus), le template reste simple.
    audio_rows = []
    for t in first_metadata.get("audio_tracks", []):
        name, flag_code = resolve_language(t.get("language"))
        audio_rows.append({
            "flag": flagcdn_url(flag_code) if flag_code else None,
            "language": name, "channels": t.get("channels"),
            "codec": t.get("codec"), "bit_rate_kbps": t.get("bit_rate_kbps"),
            "sampling_khz": t.get("sampling_khz"),
        })
    subtitle_rows = []
    for t in first_metadata.get("subtitle_tracks", []):
        # Exigence de moderation C411 : certains fichiers ne renseignent JAMAIS le
        # champ Language formel d'une piste de sous-titres -- seul le
        # `title` libre porte la langue (ex. "French forced"). Repli geree
        # par resolve_language() lui-meme (voir languages.py).
        name, flag_code = resolve_language(t.get("language"), t.get("title"))
        subtitle_rows.append({
            "flag": flagcdn_url(flag_code) if flag_code else None,
            "language": name, "format": t.get("format"),
            "type": _classify_subtitle_type(t.get("forced", False), t.get("title")),
        })

    # Plateforme VOD source (audit de conformite C411, 2026-09-13 -- page
    # "Description & NFO" : "Plateforme VOD source" obligatoire si la
    # source est WEB/WEB-DL ; page "Films & Videos", section "Les Sources" :
    # absence de la mention = refus de la TP). Extraite du tag `source` DEJA
    # normalise (ex. "WEB.AMZN" -> "Amazon Prime Video", voir
    # name_proposal.source_aliases) -- jamais devinee autrement, aucune
    # saisie manuelle ici (suivi separe, volontairement hors perimetre).
    source_value = capture_values.get("source", "")
    vod_platform = _vod_platform_from_source(source_value, tracker_profile.vod_platform_names(profile))
    if source_value.startswith("WEB") and not vod_platform:
        presentation_warnings.append(
            "Plateforme VOD non détectée dans le nom de fichier — mention "
            "obligatoire dans la présentation pour une source WEB/WEB-DL "
            "(voir Films & Vidéos, règle 'Les Sources') : à compléter manuellement."
        )
    presentation_warning = "\n".join(presentation_warnings) or None

    # "L'hebergeur que tu
    # utilises pour la banniere n'est pas accepte" (poster TMDB) puis
    # "enleve les bannieres, github n'est pas accepte non plus" (les 4
    # bannieres de section, hebergees sur raw.githubusercontent.com) --
    # le template C411 (upload_description.j2) n'affiche plus d'image
    # nulle part : titres de section en texte simple ([b][size=...]),
    # decision volontaire ("quelque chose de classique sans image"),
    # jamais une image sur un hebergeur non accepte par le tracker.
    description = render_upload_description(
        profile,
        {
            "title": release_name, "overview": overview, "poster_url": poster_url,
            "genres": genres, "directors": directors, "cast": cast,
            "country": country, "creators": creators, "tmdb_rating": tmdb_rating,
            "imdb_url": imdb_url,
            "resolution": capture_values.get("resolution", ""),
            "source": source_value,
            "vod_platform": vod_platform,
            "video_codec": capture_values.get("video_codec", ""),
            "audio_languages": audio_languages,
            "subtitle_languages": subtitle_languages,
            "audio_rows": audio_rows, "subtitle_rows": subtitle_rows,
            "video_bit_rate_kbps": video_bit_rate_kbps,
            "container": container, "hdr_format": hdr_format,
            "release_date": release_date, "runtime_display": runtime_display,
            "distributor": distributor, "certification": certification,
            "release_name": release_name, "team": team,
            "file_count": file_count, "total_size_bytes": total_size_bytes,
        },
    )

    category_id, subcategory_id = c411_upload_options.build_category_ids(profile, media_type, genre)
    if category_id is None or subcategory_id is None:
        raise ValueError(
            f"Catégorie/sous-catégorie non configurées pour le profil '{profile}' "
            f"(rules.json -> tracker.upload.subcategory_id, media_type='{media_type}')."
        )
    options = c411_upload_options.build_options(profile, capture_values, release_name, season_number)

    max_chars = tracker_profile.draft_description_max_chars(profile)
    if not direct and max_chars is not None and len(description) > max_chars:
        raise ValueError(
            f"Description trop longue pour un brouillon : {len(description)} caractères, "
            f"le tracker la tronque sans prévenir au-delà de {max_chars}. Raccourcis le gabarit "
            "upload_description.j2 du profil, ou utilise l'upload direct."
        )

    torrent_bytes = Path(checked_torrent).read_bytes()
    nfo_bytes = Path(checked_nfo).read_bytes()

    upload_client = C411UploadClient(
        api_key, base_url=base_url.rstrip("/") + "/api",
        pacer=tracker_pacer.for_profile(profile, tracker_profile.effective_min_request_interval(profile)),
    )
    try:
        duplicate_warning = None
        if tmdb_id is not None:
            tmdb_type = "movie" if media_type == "movie" else "tv"
            try:
                releases = upload_client.check_duplicates(tmdb_id, tmdb_type)
                if releases:
                    duplicate_warning = (
                        f"{len(releases)} release(s) déjà approuvée(s) pour cet identifiant TMDB "
                        "sur le tracker — vérifie qu'il ne s'agit pas d'un doublon avant de finaliser."
                    )
            except C411UploadError as exc:
                duplicate_warning = f"Vérification des doublons impossible : {exc}"
        else:
            # tmdb_id manquant reste anormal pour un FILM (Radarr est
            # TMDB-natif) comme pour une SERIE (Sonarr expose bien un
            # tmdbId, confirme en conditions reelles le 2026-09-06 --
            # gapscan.py le recupere desormais, voir scan_series_season) :
            # signale dans les deux cas.
            duplicate_warning = (
                "Vérification des doublons non effectuée : identifiant TMDB inconnu pour ce média."
            )

        tmdb_data = {"id": tmdb_id, "type": "movie" if media_type == "movie" else "tv"} if tmdb_id else None

        if direct:
            # Upload direct : jamais de notion de mise a jour (draft_id
            # ignore), un seul appel, part reellement en moderation.
            response = upload_client.upload_torrent(
                torrent_bytes=torrent_bytes, nfo_bytes=nfo_bytes,
                torrent_filename=f"{release_name}.torrent", nfo_filename=f"{release_name}.nfo",
                title=release_name, description=description, category_id=category_id,
                subcategory_id=subcategory_id, options=options, tmdb_data=tmdb_data,
                exclusive=exclusive,
            )
        elif draft_id is not None:
            response = upload_client.update_draft(
                draft_id, torrent_bytes=torrent_bytes, nfo_bytes=nfo_bytes,
                torrent_filename=f"{release_name}.torrent", nfo_filename=f"{release_name}.nfo",
                title=release_name, description=description, category_id=category_id,
                subcategory_id=subcategory_id, options=options, tmdb_data=tmdb_data,
            )
        else:
            response = upload_client.create_draft(
                torrent_bytes=torrent_bytes, nfo_bytes=nfo_bytes,
                torrent_filename=f"{release_name}.torrent", nfo_filename=f"{release_name}.nfo",
                title=release_name, description=description, category_id=category_id,
                subcategory_id=subcategory_id, options=options, tmdb_data=tmdb_data,
            )
    finally:
        upload_client.close()

    # `POST /api/torrents` peut renvoyer une URL relative (voir l'exemple
    # `by-tmdb` de la doc C411, "url": "/torrents/{infoHash}") -- jamais
    # confirme en conditions reelles pour CET endpoint precis (contrairement
    # au format des brouillons, deja verifie), donc reste defensif : prefixe
    # avec le domaine du tracker si l'URL renvoyee n'en a pas deja un.
    draft_url = response.get("url", "")
    if direct and draft_url and not draft_url.startswith("http"):
        draft_url = base_url.rstrip("/") + draft_url

    # Ajout automatique a qBittorrent -- UNIQUEMENT pour l'upload direct
    # ("le torrent n'est jamais envoye a
    # qbit" -- le .torrent local porte deja source=C411, voir
    # torrent_builder.py, donc plus besoin du depot manuel une fois
    # reellement parti en moderation). Un brouillon reste prive tant que
    # l'utilisateur ne le finalise pas lui-meme : jamais mis en seed ici.
    # Best-effort, jamais bloquant -- l'upload C411 a deja reussi.
    seed_warning = None
    if direct:
        qbittorrent_config = gapscan_config_store.effective_qbittorrent()
        if qbittorrent_config is None:
            seed_warning = (
                "Torrent envoyé à C411, mais pas ajouté à qBittorrent : non configuré (voir Réglages)."
            )
        else:
            qb = QBittorrentClient(*qbittorrent_config)
            try:
                qb.add_torrent(
                    torrent_bytes, str(Path(staged_path).parent), filename=f"{release_name}.torrent",
                    tags="NFOGEN",
                )
            except QBittorrentError as exc:
                seed_warning = f"Torrent envoyé à C411, mais échec de l'ajout à qBittorrent : {exc}"
            finally:
                qb.close()

    result = SendResult(
        draft_id=response.get("id"), draft_url=draft_url,
        duplicate_warning=duplicate_warning, presentation_warning=presentation_warning,
        seed_warning=seed_warning,
    )
    key = upload_history_store.processed_key(media_type, radarr_movie_id, sonarr_series_id, season_number)
    if key is not None:
        upload_history_store.record(key, kind="sent", release_name=release_name)
    return result
