"""Description d'une release pour le rangement en slots (voir slots.py).

Une release C411 n'est connue que par son nom ; le fichier local l'est aussi
par ses faits MediaInfo (voir extract.facts_from_mediainfo), qui priment sur
le nom quand ils existent. Une valeur introuvable reste None, jamais devinee.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, replace
from functools import lru_cache
from typing import Any, Optional

from .conformity import codec_family, resolution_class
from .quality import ReleaseQuality, parse_release_name


@dataclass(frozen=True)
class ReleaseFeatures:
    name: str
    resolution: Optional[str]  # "2160" | "1080" | "720" | "sd"
    family: Optional[str]  # remux|bdmv|iso|4kl|hdlight|webrip|webdl|bd|hdtv|dvdrip
    codec: Optional[str]  # h264|h265|av1|vc1|mpeg2|xvid
    hdr: Optional[str]  # dv_hdr|hdr|dv|sdr
    lossless: Optional[bool]
    channels: Optional[float]
    audio_codec: Optional[str]  # aac|eac3|ac3|dts|truehd|flac|opus|mp3
    language_tier: int
    language_tags: frozenset[str]
    edition: Optional[str]
    size: Optional[int] = None
    group: Optional[str] = None  # groupe de release en minuscules, None si absent ou generique


def _token(pattern: str) -> re.Pattern[str]:
    return re.compile(rf"(?<![A-Za-z0-9])(?:{pattern})(?![A-Za-z0-9])", re.IGNORECASE)


# Ordre significatif : la premiere famille trouvee l'emporte (un
# "UHD.BluRay.Remux" est un REMUX, un "Bluray.HDLight" un HDLight).
_FAMILIES = [
    ("remux", _token("REMUX")),
    ("bdmv", _token("BDMV")),
    ("iso", _token("ISO")),
    ("4kl", _token("4KLIGHT")),
    ("hdlight", _token("HDLIGHT")),
    ("webrip", _token("WEBRIP")),
    ("webdl", _token("WEB-?DL|WEB")),
    ("bd", _token("BLU-?RAY|BDRIP")),
    ("hdtv", _token("HDTV")),
    ("dvdrip", _token("DVDRIP|DVD")),
]

# Un chiffre peut suivre le codec audio ("DDP5.1").
_AUDIO_CODECS = [
    ("truehd", r"TRUEHD"),
    ("dts", r"DTS(?:[-.]?HD|X)?"),
    ("eac3", r"E-?AC-?3|DDP|DD\+"),
    ("ac3", r"AC-?3|DD"),
    ("aac", r"AAC"),
    ("flac", r"FLAC"),
    ("opus", r"OPUS"),
    ("mp3", r"MP3"),
]
_AUDIO_RES = [
    (k, re.compile(rf"(?<![A-Za-z0-9])(?:{p})(?![A-Za-z])", re.IGNORECASE)) for k, p in _AUDIO_CODECS
]

_NAME_CODECS = {
    "X265": "h265", "H265": "h265", "HEVC": "h265",
    "X264": "h264", "H264": "h264", "AVC": "h264",
    "AV1": "av1", "VC1": "vc1", "MPEG2": "mpeg2", "XVID": "xvid",
}
_HDR_BY_RANK = {2: "dv_hdr", 1: "hdr", 0: "dv"}

# Le titre precede l'annee ou le numero de saison : les editions ne sont
# cherchees qu'apres, pour qu'un titre comme "Ad Astra" ne passe pas pour AD.
_TITLE_END = re.compile(
    r"(?<![A-Za-z0-9])(?:19|20)\d{2}(?![A-Za-z0-9])|(?<![A-Za-z0-9])S\d{2}", re.IGNORECASE
)

# TRUEFRENCH designe la VFF ; FRENCH ne dit pas laquelle des VF : traite
# comme le marqueur generique VF, qui ne coexiste avec aucune variante.
_LANGUAGE_ALIASES = {"TRUEFRENCH": "VFF", "FRENCH": "VF"}

_CHANNELS = {1: 1.0, 2: 2.0, 3: 2.1, 6: 5.1, 7: 6.1, 8: 7.1}
_LOSSLESS_FACTS = ("MLP FA", "TRUEHD", "FLAC", "PCM")
_LOSSY_FACTS = ("AAC", "E-AC-3", "AC-3", "OPUS", "MPEG AUDIO", "VORBIS")
_FACT_AUDIO_CODECS = [
    ("E-AC-3", "eac3"), ("AC-3", "ac3"), ("AAC", "aac"), ("MLP FA", "truehd"), ("TRUEHD", "truehd"),
    ("DTS", "dts"), ("FLAC", "flac"), ("OPUS", "opus"), ("MPEG AUDIO", "mp3"),
]


def _resolution(value: Optional[int]) -> Optional[str]:
    if value is None:
        return None
    if value >= 2000:
        return "2160"
    if value >= 1000:
        return "1080"
    if value >= 700:
        return "720"
    return "sd"


# Groupe : dernier "-XXX" du nom. NoTag et consorts ne designent personne.
_GROUP_RE = re.compile(r"-([A-Za-z0-9]+)$")
_GENERIC_GROUPS = {"notag", "nogrp", "nogroup"}


def _group(name: str) -> Optional[str]:
    match = _GROUP_RE.search(name.strip())
    group = match.group(1).lower() if match else None
    return None if group in _GENERIC_GROUPS else group


def _family(name: str) -> Optional[str]:
    return next((family for family, regex in _FAMILIES if regex.search(name)), None)


def _audio_codec(name: str) -> Optional[str]:
    return next((codec for codec, regex in _AUDIO_RES if regex.search(name)), None)


@lru_cache(maxsize=8)
def _edition_patterns(editions: tuple[tuple[str, str], ...]) -> list[tuple[str, re.Pattern[str]]]:
    return [(key, _token(pattern)) for key, pattern in editions]


def _edition(name: str, editions: tuple[tuple[str, str], ...]) -> Optional[str]:
    end = _TITLE_END.search(name)
    tail = name[end.end():] if end else name
    return next((key for key, regex in _edition_patterns(editions) if regex.search(tail)), None)


def _features(quality: ReleaseQuality, editions: tuple[tuple[str, str], ...],
              size: Optional[int]) -> ReleaseFeatures:
    name = quality.raw
    codec = quality.codec.upper().replace(".", "").replace("-", "") if quality.codec else None
    lossless = None if quality.audio_type_rank is None else quality.audio_type_rank == 1
    return ReleaseFeatures(
        name=name,
        resolution=_resolution(quality.resolution),
        family=_family(name),
        codec=_NAME_CODECS.get(codec) if codec else None,
        hdr=_HDR_BY_RANK.get(quality.hdr_rank, "sdr"),
        lossless=lossless,
        channels=quality.audio_channels,
        audio_codec=_audio_codec(name),
        language_tier=quality.language_tier,
        language_tags=frozenset(
            _LANGUAGE_ALIASES.get(lang.upper(), lang.upper()) for lang in quality.languages
        ),
        edition=_edition(name, editions),
        size=size,
        group=_group(name),
    )


def features_from_name(name: str, editions: dict[str, str], size: Optional[int] = None) -> ReleaseFeatures:
    return _name_features(name, size, tuple(editions.items()))


# Les memes noms de torrents reviennent a chaque affichage de la Bibliotheque.
@lru_cache(maxsize=65536)
def _name_features(name: str, size: Optional[int], editions: tuple[tuple[str, str], ...]) -> ReleaseFeatures:
    return _features(parse_release_name(name), editions, size)


def _hdr_from_facts(hdr_format: Optional[str]) -> str:
    text = (hdr_format or "").upper()
    hdr10 = any(tag in text for tag in ("HDR10", "SMPTE ST 2086", "SMPTE ST 2094"))
    if "DOLBY VISION" in text:
        return "dv_hdr" if hdr10 else "dv"
    if hdr10 or "HLG" in text:
        return "hdr"
    return "sdr"


def _fact_audio_codec(codec: str) -> Optional[str]:
    return next((key for prefix, key in _FACT_AUDIO_CODECS if codec.startswith(prefix)), None)


def local_features(quality: ReleaseQuality, facts: Optional[dict[str, Any]], editions: dict[str, str],
                   size: Optional[int] = None) -> ReleaseFeatures:
    base = _features(quality, tuple(editions.items()), size)
    if not facts:
        return base
    changes: dict[str, Any] = {}
    resolution = resolution_class(facts.get("width"), facts.get("height"))
    if resolution is not None:
        changes["resolution"] = resolution
    codec = codec_family(facts.get("video_format"))
    if codec is not None:
        changes["codec"] = codec
    if facts.get("video_format") or facts.get("width"):
        changes["hdr"] = _hdr_from_facts(facts.get("hdr_format"))
    tracks = [t for t in facts.get("audio") or [] if isinstance(t, dict)]
    codecs = [str(t.get("codec") or "").strip().upper() for t in tracks]
    if any(c.startswith(_LOSSLESS_FACTS) for c in codecs):
        changes["lossless"] = True
    elif codecs and all(c.startswith(_LOSSY_FACTS) for c in codecs):
        changes["lossless"] = False
    channels = [_CHANNELS.get(t.get("channels")) for t in tracks if isinstance(t.get("channels"), int)]
    channels = [c for c in channels if c is not None]
    if channels:
        changes["channels"] = max(channels)
    first = _fact_audio_codec(codecs[0]) if codecs else None
    if first is not None:
        changes["audio_codec"] = first
    return replace(base, **changes)


def language_label(f: ReleaseFeatures) -> str:
    if f.language_tier >= 4:
        return "MULTI.VF2"
    if f.language_tier == 3:
        return "VF2"
    if f.language_tier == 2:
        return "+".join(sorted(t for t in f.language_tags if t not in ("VO", "VOSTFR"))) or "VF"
    if f.language_tier == 1:
        return "VOSTFR"
    return "VO"
