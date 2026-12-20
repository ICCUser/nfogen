"""Conformite technique d'un fichier aux regles d'un tracker.

Les regles (codecs acceptes, debits minimum, conteneurs, langue...) sont
declarees dans la section `video.conformity` du `rules.json` du profil ;
ce module ne fait que les appliquer aux faits MediaInfo d'un fichier (voir
`extract.facts_from_mediainfo`), sans acces disque.

Une donnee absente rend la regle "non verifiable", jamais un refus ; chaque
refus cite la valeur mesuree et le seuil.
"""
from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import Any, Literal, Optional

from .light_marker import LightMarkerIssue, issue_message, light_marker_issue
from .quality import ReleaseQuality, parse_release_name

logger = logging.getLogger(__name__)

FileStatus = Literal["conforme", "non_conforme"]
TitleState = Literal["conforme", "non_conforme", "partiel", "inconnu"]

_CODEC_FAMILIES = {
    "AVC": "h264",
    "HEVC": "h265",
    "AV1": "av1",
    "MPEG VIDEO": "mpeg2",
    "MPEG-4 VISUAL": "xvid",
    "VC-1": "vc1",
}
_CODEC_LABELS = {
    "h264": "x264", "h265": "x265", "av1": "AV1", "xvid": "XviD", "mpeg2": "MPEG-2", "vc1": "VC-1",
}
_RESOLUTION_LABELS = {"2160": "2160p", "1080": "1080p", "720": "720p", "sd": "SD"}
_MAX_REASONS = 5

# Plafond du debit d'une piste audio dont MediaInfo ne donne pas le debit en
# analyse rapide (codecs a debit variable, ou constant mais non lu) :
# (stereo ou moins, multicanal), en b/s. Un codec absent de la table (sans
# perte notamment) n'a pas de plafond utile : le debit video reste a mesurer.
_AUDIO_CAPS = {
    "AAC": (320_000, 768_000),
    "OPUS": (320_000, 768_000),
    "VORBIS": (320_000, 768_000),
    "MPEG AUDIO": (320_000, 320_000),
    "AC-3": (640_000, 640_000),
    "E-AC-3": (1_664_000, 1_664_000),
}
_SUBTITLE_RESERVE = 100_000  # b/s par piste de sous-titres (PGS compris)
_CONTAINER_SHARE = 0.02  # part du debit total laissee au conteneur


@dataclass(frozen=True)
class FileVerdict:
    status: FileStatus
    refusals: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    unverified: list[str] = field(default_factory=list)


@dataclass(frozen=True)
class TitleVerdict:
    state: TitleState
    ok: int = 0
    total: int = 0
    reasons: list[str] = field(default_factory=list)


def rules_for(profile: str) -> Optional[dict[str, Any]]:
    """Section `video.conformity` du profil (completee de la table des codes
    de langue du tracker), ou None si le profil n'en declare pas."""
    from . import profile_store

    try:
        document = profile_store.read_profile(profile).get("rules") or {}
    except Exception as exc:  # profil illisible : aucune verification plutot qu'un plantage
        logger.warning("Regles de conformite du profil '%s' illisibles (%s)", profile, type(exc).__name__)
        return None
    section = (document.get("video") or {}).get("conformity")
    if not section:
        return None
    codes = (document.get("tracker") or {}).get("audio_language_codes") or {}
    return {**section, "language_codes": {str(k).lower(): v for k, v in codes.items()}}


def resolution_class(width: Optional[int], height: Optional[int]) -> Optional[str]:
    """Classe de resolution, tolerante aux images recadrees (1920x800 = 1080p)."""
    if not width and not height:
        return None
    w, h = width or 0, height or 0
    if w >= 3200 or h >= 2000:
        return "2160"
    if w >= 1800 or h >= 1000:
        return "1080"
    if w >= 1200 or h >= 700:
        return "720"
    return "sd"


def codec_family(video_format: Optional[str]) -> Optional[str]:
    if not video_format:
        return None
    return _CODEC_FAMILIES.get(video_format.strip().upper())


def _kbps(n: int) -> str:
    return f"{n:,}".replace(",", " ")


def _video_bit_rate_floor(facts: dict[str, Any]) -> Optional[float]:
    """Borne basse du debit video quand MediaInfo ne le donne pas : debit
    total du fichier, moins le conteneur, les sous-titres et l'audio (debit
    lu, sinon plafond du codec). None si une piste audio n'a ni debit ni
    plafond."""
    overall = facts.get("overall_bit_rate")
    if not overall:
        return None
    floor = overall * (1 - _CONTAINER_SHARE) - _SUBTITLE_RESERVE * len(facts.get("subtitles") or [])
    for track in facts.get("audio") or []:
        if track.get("bit_rate"):
            floor -= track["bit_rate"]
            continue
        caps = _AUDIO_CAPS.get(str(track.get("codec") or "").strip().upper())
        if caps is None:
            return None
        floor -= caps[0] if (track.get("channels") or 2) <= 2 else caps[1]
    return floor


def _check_bit_rate(facts: dict[str, Any], minimum: int, label: str, out: dict[str, list[str]]) -> None:
    bit_rate = facts.get("video_bit_rate")
    if bit_rate:
        if round(bit_rate / 1000) < minimum:
            out["refusals"].append(
                f"Débit vidéo {_kbps(round(bit_rate / 1000))} kb/s < {_kbps(minimum)} kb/s minimum ({label})"
            )
        return
    # Analyse rapide sans debit video : encadre par le debit total du fichier.
    overall = facts.get("overall_bit_rate")
    if not overall:
        out["unverified"].append("Débit vidéo absent de MediaInfo")
        return
    if round(overall / 1000) < minimum:
        out["refusals"].append(
            f"Débit vidéo < {_kbps(minimum)} kb/s minimum ({label}) : "
            f"débit total du fichier {_kbps(round(overall / 1000))} kb/s"
        )
        return
    floor = _video_bit_rate_floor(facts)
    if floor is None or floor / 1000 < minimum:
        out["unverified"].append(
            "Débit vidéo non mesuré par l'analyse rapide : « Analyser » le mesure"
        )


def _language_tag(language: Optional[str], codes: dict[str, str]) -> Optional[str]:
    if not language:
        return None
    key = language.strip().lower()
    return codes.get(key) or codes.get(key.split("-")[0]) or key.upper()


def _light_marker_issue(
    quality: ReleaseQuality, facts: dict[str, Any], rules: dict[str, Any],
) -> Optional[LightMarkerIssue]:
    res = resolution_class(facts.get("width"), facts.get("height"))
    if res not in ("1080", "2160"):
        return None
    source = (quality.source or "").upper()
    pure = bool(quality.pure or source == "REMUX")
    return light_marker_issue(
        quality.raw, res, codec_family(facts.get("video_format")), "REMUX" if pure else source,
        facts.get("video_bit_rate"), _video_bit_rate_floor(facts), rules,
    )


def light_marker_issue_for(
    name: str, facts: dict[str, Any], rules: dict[str, Any],
) -> Optional[LightMarkerIssue]:
    """Verdict du marqueur HDLight/4KLight pour un nom de release donne et
    les faits techniques de son fichier (None : rien a corriger ou pas
    assez d'informations)."""
    return _light_marker_issue(parse_release_name(name), facts, rules)


def _check_video(facts: dict[str, Any], quality: Optional[ReleaseQuality], rules: dict[str, Any],
                 out: dict[str, list[str]], check_light_marker: bool = True) -> None:
    fmt = facts.get("video_format")
    family = codec_family(fmt)
    codecs = rules.get("video_codecs") or {}
    source = (quality.source or "").upper() if quality else ""
    pure = bool(quality and (quality.pure or source == "REMUX"))
    if not fmt:
        out["unverified"].append("Codec vidéo inconnu")
    elif family in codecs.get("accepted", []):
        pass
    elif family in codecs.get("exceptional", []):
        out["warnings"].append(
            f"Codec {_CODEC_LABELS.get(family, fmt)} accepté seulement à titre exceptionnel "
            "(média très ancien)"
        )
    elif family in codecs.get("pure_only", []):
        if not pure:
            out["refusals"].append(f"Codec {fmt} accepté seulement en version pure (REMUX/BDMV/ISO)")
    else:
        out["refusals"].append(f"Codec vidéo {fmt} non accepté")

    encoder = facts.get("encoder")
    if encoder:
        upper = str(encoder).upper()
        if any(token.upper() in upper for token in rules.get("forbidden_encoders", [])):
            out["refusals"].append(f"Encodeur matériel interdit ({encoder})")

    res = resolution_class(facts.get("width"), facts.get("height"))
    minimum = ((rules.get("min_video_bitrate_kbps") or {}).get(res or "") or {}).get(family or "")
    if minimum and source not in {s.upper() for s in rules.get("bitrate_exempt_sources", [])}:
        label = f"{_CODEC_LABELS.get(family or '', fmt)} {_RESOLUTION_LABELS[res or 'sd']}"
        _check_bit_rate(facts, minimum, label, out)

    if check_light_marker and quality is not None:
        issue = _light_marker_issue(quality, facts, rules)
        if issue is not None:
            out["refusals"].append(issue_message(issue))

    hdr = str(facts.get("hdr_format") or "")
    if "DOLBY VISION" in hdr.upper() and facts.get("reencoded"):
        profile = facts.get("dv_profile")
        allowed = rules.get("dv_reencode_profiles", [])
        if profile is None:
            out["unverified"].append("Profil Dolby Vision inconnu")
        elif allowed and profile not in allowed:
            out["refusals"].append(f"Dolby Vision réencodé : profil {profile}, profil 8 (base HDR10) requis")

    container = facts.get("container")
    accepted = {c.upper() for c in rules.get("containers", [])}
    if container and accepted and str(container).upper() not in accepted:
        out["refusals"].append(f"Conteneur {container} non accepté")


def _check_audio(facts: dict[str, Any], rules: dict[str, Any], out: dict[str, list[str]]) -> None:
    codes = rules.get("language_codes") or {}
    french = {t.upper() for t in rules.get("french_language_tags", [])}
    audio = facts.get("audio") or []
    subtitles = facts.get("subtitles") or []
    if french and audio:
        tags = [_language_tag(t.get("language"), codes) for t in audio]
        full_fr_subs = any(
            _language_tag(s.get("language"), codes) in french and not s.get("forced") for s in subtitles
        )
        if any(tag in french for tag in tags) or full_fr_subs:
            pass
        elif any(tag is None for tag in tags):
            out["unverified"].append("Langue d'une piste audio non indiquée")
        elif any(not s.get("language") and not s.get("forced") for s in subtitles):
            out["unverified"].append("Langue d'une piste de sous-titres non indiquée")
        elif any(_language_tag(s.get("language"), codes) in french for s in subtitles):
            out["warnings"].append(
                "Seuls des sous-titres français marqués forcés : à vérifier, ils doivent être "
                "complets (VOSTFR)"
            )
        else:
            out["refusals"].append("Ni piste audio française ni sous-titres français complets (VOSTFR)")

    channels = [t.get("channels") for t in audio]
    minimum = rules.get("min_audio_channels")
    if minimum and channels and None not in channels and max(channels) < minimum:
        out["warnings"].append("Son mono uniquement (toléré seulement pour un film ancien)")

    res = resolution_class(facts.get("width"), facts.get("height"))
    mp3_ok = set(rules.get("mp3_resolutions", []))
    if res and mp3_ok and res not in mp3_ok:
        if any(str(t.get("codec") or "").upper() == "MPEG AUDIO" for t in audio):
            out["refusals"].append("MP3 accepté seulement en SD")


def check_file(
    facts: dict[str, Any], quality: Optional[ReleaseQuality], rules: dict[str, Any],
    *, check_light_marker: bool = True,
) -> FileVerdict:
    """`check_light_marker` : controle du marqueur HDLight/4KLight sur
    `quality.raw` (refus). Desactive a la preparation d'upload, ou le nom
    controle est celui de la release (avertissement du validateur du profil),
    pas celui du fichier local."""
    out: dict[str, list[str]] = {"refusals": [], "warnings": [], "unverified": []}
    _check_video(facts, quality, rules, out, check_light_marker)
    _check_audio(facts, rules, out)
    return FileVerdict(
        status="non_conforme" if out["refusals"] else "conforme",
        refusals=out["refusals"], warnings=out["warnings"], unverified=out["unverified"],
    )


def aggregate(verdicts: list[Optional[FileVerdict]]) -> TitleVerdict:
    """Verdict d'un titre a partir de ceux de ses fichiers (None = pas encore
    de faits). Raisons dedoublonnees, refus d'abord."""
    known = [v for v in verdicts if v is not None]
    total = len(verdicts)
    ok = sum(1 for v in known if v.status == "conforme")
    reasons: list[str] = []
    for v in known:
        for reason in v.refusals:
            if reason not in reasons:
                reasons.append(reason)
    if not known:
        state: TitleState = "inconnu"
    elif any(v.status == "non_conforme" for v in known):
        state = "non_conforme"
    elif ok == total:
        state = "conforme"
    else:
        state = "partiel"
    return TitleVerdict(state=state, ok=ok, total=total, reasons=reasons[:_MAX_REASONS])
