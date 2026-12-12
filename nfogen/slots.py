"""Slots du tracker : dans quel emplacement un fichier entrerait, et s'il bat
la version deja en place.

Les slots, les ordres de source et la chaine de priorite sont declares dans
`video.slots` du profil (voir profiles/c411/rules.json). Le fichier local est
decrit par son nom et ses faits MediaInfo, chaque torrent du tracker par son
seul nom (voir slot_features.py). Une valeur inconnue d'un torrent ne
l'exclut d'aucun slot : il y compte comme occupant, et le verdict est alors
marque "slot estime". Le doute joue toujours contre l'upload.
"""
from __future__ import annotations

import json
import logging
import os
import re
from dataclasses import dataclass, replace
from functools import lru_cache
from typing import Any, Literal, Optional

from .quality import ReleaseQuality, build_quality
from .slot_features import ReleaseFeatures, features_from_name, language_label, local_features
from .torznab_client import TorznabRelease

logger = logging.getLogger("nfogen.slots")

SlotStatus = Literal["slot_free", "beats_occupant", "coexist", "beaten", "no_slot"]

_STATUS_RANK = {"slot_free": 0, "beats_occupant": 1, "coexist": 2, "beaten": 3}
_BLURAY_FAMILIES = {"remux", "bdmv", "iso", "bd", "4kl", "hdlight"}
_HDR_ANY = {"dv_hdr", "hdr", "dv"}
_FAMILY_LABELS = {
    "remux": "REMUX", "bdmv": "BDMV", "iso": "ISO", "bd": "BluRay", "4kl": "Bluray.4KLight",
    "hdlight": "Bluray.HDLight", "webrip": "WEBRip", "webdl": "WEB-DL", "hdtv": "HDTV", "dvdrip": "DVDRip",
}
_CODEC_LABELS = {
    "h264": "x264", "h265": "x265", "av1": "AV1", "vc1": "VC-1", "mpeg2": "MPEG-2", "xvid": "XviD",
}
_HDR_LABELS = {"dv_hdr": "DV.HDR10", "hdr": "HDR10", "dv": "DV", "sdr": "SDR"}
_AUDIO_LABELS = {"aac": "AAC", "eac3": "EAC3", "ac3": "AC3", "dts": "DTS", "truehd": "TrueHD", "flac": "FLAC"}
_RESOLUTION_LABELS = {"2160": "2160p", "1080": "1080p", "720": "720p", "sd": "SD"}


@dataclass(frozen=True)
class SlotVerdict:
    status: Optional[SlotStatus]  # None : slot indeterminable (infos locales insuffisantes)
    slot: Optional[str] = None
    main: bool = False
    reason: str = ""
    estimated: bool = False


def rules_for(profile: str) -> Optional[dict[str, Any]]:
    """Section `video.slots` du profil, ou None s'il n'en declare pas."""
    from . import profile_store

    try:
        document = profile_store.read_profile(profile).get("rules") or {}
    except Exception as exc:  # profil illisible : pas de slots plutot qu'un plantage
        logger.warning("Slots du profil '%s' illisibles (%s)", profile, type(exc).__name__)
        return None
    section = (document.get("video") or {}).get("slots")
    return section or None


def _fits(
    f: ReleaseFeatures, slot: dict[str, Any], rules: dict[str, Any], lenient: bool,
) -> tuple[bool, bool]:
    """(le slot convient, seulement grace a une valeur inconnue)."""
    estimated = False

    def allowed(value: Any, ok: bool, core: bool) -> bool:
        nonlocal estimated
        if value is None:
            if lenient:
                estimated = True
                return True
            return not core
        return ok

    profile = rules["profiles"][slot["profile"]]
    max_channels = profile.get("max_channels")
    checks = [
        allowed(f.resolution, f.resolution == slot["resolution"], True),
        allowed(f.family, f.family in slot["families"], True),
        allowed(f.codec, f.codec in slot["codecs"], True),
        slot["hdr"] == "any" or allowed(
            f.hdr, f.hdr in _HDR_ANY if slot["hdr"] == "hdr" else f.hdr == "sdr", False),
        profile.get("audio") != "lossy" or allowed(f.lossless, f.lossless is False, False),
        max_channels is None or allowed(f.channels, (f.channels or 0) <= max_channels, False),
    ]
    return all(checks), estimated


def candidate_slots(f: ReleaseFeatures, rules: dict[str, Any], *, lenient: bool) -> list[dict[str, Any]]:
    return [slot for slot in rules["slots"] if _fits(f, slot, rules, lenient)[0]]


def _source_key(family: Optional[str], order_name: str) -> Optional[str]:
    if family is None or order_name == "wr":
        return family
    return "bluray" if family in _BLURAY_FAMILIES else family


def _by_order(a: Any, b: Any, order: list[str]) -> int:
    """1 si `a` passe avant `b` dans `order`, -1 si apres, 0 si egal ou inconnu."""
    if a is None or b is None or a not in order or b not in order or a == b:
        return 0
    return 1 if order.index(a) < order.index(b) else -1


def _fr_tags(f: ReleaseFeatures) -> set[str]:
    return {t for t in f.language_tags if t not in ("VO", "VOSTFR")}


def _compare(local: ReleaseFeatures, remote: ReleaseFeatures, slot: dict[str, Any],
             rules: dict[str, Any]) -> tuple[str, str]:
    """("win" | "lose" | "tie" | "coexist", raison) pour le fichier local."""
    if local.lossless is not None and remote.lossless is not None and local.lossless != remote.lossless:
        return "coexist", "son lossless et lossy coexistent"
    l_tags, r_tags = _fr_tags(local), _fr_tags(remote)
    if (local.language_tier == remote.language_tier == 2 and l_tags.isdisjoint(r_tags)
            and "VF" not in l_tags | r_tags):
        return "coexist", f"{language_label(local)} et {language_label(remote)} coexistent"
    if local.language_tier != remote.language_tier:
        win = local.language_tier > remote.language_tier
        best, worst = (local, remote) if win else (remote, local)
        return ("win" if win else "lose"), f"langue {language_label(best)} > {language_label(worst)}"
    if {local.hdr, remote.hdr} == {"hdr", "dv"}:
        return "coexist", "HDR seul et DV seul coexistent"

    order_name = slot["source_order"]
    profile = rules["profiles"][slot["profile"]]
    criteria = [
        ("source", _by_order(_source_key(local.family, order_name), _source_key(remote.family, order_name),
                             rules["source_orders"][order_name]),
         local.family, remote.family, _FAMILY_LABELS),
        ("codec", _by_order(local.codec, remote.codec, slot["codecs"]),
         local.codec, remote.codec, _CODEC_LABELS),
        ("canaux", _numeric(local.channels, remote.channels), local.channels, remote.channels, None),
        ("audio", _by_order(local.audio_codec, remote.audio_codec, profile["audio_codec_order"]),
         local.audio_codec, remote.audio_codec, _AUDIO_LABELS),
        ("HDR", _by_order(local.hdr, remote.hdr, rules.get("hdr_order") or []), local.hdr, remote.hdr,
         _HDR_LABELS),
    ]
    for label, outcome, l_value, r_value, labels in criteria:
        if outcome == 0:
            continue
        best, worst = (l_value, r_value) if outcome > 0 else (r_value, l_value)
        text = f"{label} {_label(best, labels)} > {_label(worst, labels)}"
        return ("win" if outcome > 0 else "lose"), text
    return "tie", ""


def _numeric(a: Optional[float], b: Optional[float]) -> int:
    if a is None or b is None or a == b:
        return 0
    return 1 if a > b else -1


def _label(value: Any, labels: Optional[dict[str, str]]) -> str:
    if labels is None:
        return f"{value:.1f}" if isinstance(value, float) else str(value)
    return labels.get(value, str(value))


def _webrip_too_heavy(local: ReleaseFeatures, remote: ReleaseFeatures) -> bool:
    return (
        local.family == "webrip" and remote.family in ("webdl", "bd", "hdlight")
        and local.size is not None and remote.size is not None and local.size >= remote.size
        and local.language_tier <= remote.language_tier
    )


def _slot_verdict(local: ReleaseFeatures, occupants: list[tuple[ReleaseFeatures, bool]],
                  slot: dict[str, Any], rules: dict[str, Any]) -> tuple[str, str, bool]:
    if not occupants:
        return "slot_free", "libre", False
    estimated = any(est for _, est in occupants)
    results = []
    for remote, _ in occupants:
        outcome, reason = _compare(local, remote, slot, rules)
        if outcome == "win" and _webrip_too_heavy(local, remote):
            outcome = "lose"
            reason = f"WEBRip plus lourd que le {_FAMILY_LABELS.get(remote.family, remote.family)} en place"
        results.append((remote, outcome, reason))
    for remote, outcome, reason in results:
        if outcome == "lose":
            return "beaten", f"battu par {remote.name} : {reason}", estimated
        if outcome == "tie":
            return "beaten", f"à égalité avec {remote.name} : le plus ancien reste", estimated
    for remote, outcome, reason in results:
        if outcome == "win":
            return "beats_occupant", f"bat {remote.name} : {reason}", estimated
    return "coexist", results[0][2], estimated


# Regles deja vues, par empreinte : un verdict ne depend que du fichier
# local, des torrents et des regles, et la Bibliotheque le redemande a
# chaque affichage pour tous les titres.
_RULES_BY_KEY: dict[str, dict[str, Any]] = {}
_last_rules: tuple[Optional[dict[str, Any]], str] = (None, "")


def _rules_key(rules: dict[str, Any]) -> str:
    global _last_rules
    if _last_rules[0] is rules:
        return _last_rules[1]
    key = json.dumps(rules, sort_keys=True)
    _RULES_BY_KEY.setdefault(key, rules)
    _last_rules = (rules, key)
    return key


def evaluate(local: ReleaseFeatures, remotes: list[ReleaseFeatures], rules: dict[str, Any]) -> SlotVerdict:
    return _evaluate_cached(local, tuple(remotes), _rules_key(rules))


@lru_cache(maxsize=32768)
def _evaluate_cached(
    local: ReleaseFeatures, remotes: tuple[ReleaseFeatures, ...], rules_key: str,
) -> SlotVerdict:
    return _evaluate(local, list(remotes), _RULES_BY_KEY[rules_key])


# Une meme release peut changer de famille en passant sur le tracker (un
# "WEB x264" y devient souvent "WEBRip") : seules ces familles se confondent.
_SAME_RELEASE_KIND = {"webdl": "web", "webrip": "web", "bd": "bluray", "hdlight": "bluray", "4kl": "bluray"}


def _same_release(local: ReleaseFeatures, remote: ReleaseFeatures) -> bool:
    """Meme groupe, meme resolution, meme type de source, meme edition, et
    meme codec quand les deux sont connus : c'est la release elle-meme."""
    if local.group is None or remote.group != local.group or local.family is None:
        return False
    return (
        remote.resolution == local.resolution
        and _SAME_RELEASE_KIND.get(remote.family or "", remote.family)
        == _SAME_RELEASE_KIND.get(local.family, local.family)
        and remote.edition == local.edition
        and (remote.codec is None or local.codec is None or remote.codec == local.codec)
    )


def _evaluate(local: ReleaseFeatures, remotes: list[ReleaseFeatures], rules: dict[str, Any]) -> SlotVerdict:
    twin = next((r for r in remotes if _same_release(local, r)), None)
    if twin is not None:
        return SlotVerdict("beaten", reason=f"Même release que {twin.name} : déjà sur C411")
    missing = [label for label, value in (("résolution", local.resolution), ("source", local.family),
                                          ("codec", local.codec)) if value is None]
    if missing:
        plural = "s" if len(missing) > 1 else ""
        return SlotVerdict(None, reason=f"Slot indéterminable : {', '.join(missing)} inconnu{plural}")
    candidates = candidate_slots(local, rules, lenient=False)
    if not candidates:
        parts = [
            _RESOLUTION_LABELS.get(local.resolution, local.resolution),
            _FAMILY_LABELS.get(local.family, local.family),
            _CODEC_LABELS.get(local.codec, local.codec),
        ]
        return SlotVerdict("no_slot", reason=f"Aucun slot C411 pour {' · '.join(parts)}")
    same_edition = [r for r in remotes if r.edition == local.edition]
    main_slots = set(rules.get("main_slots") or [])
    best: Optional[tuple[tuple, SlotVerdict]] = None
    for index, slot in enumerate(candidates):
        occupants = []
        for remote in same_edition:
            fits, estimated = _fits(remote, slot, rules, lenient=True)
            if fits:
                occupants.append((remote, estimated))
        status, text, estimated = _slot_verdict(local, occupants, slot, rules)
        main = slot["code"] in main_slots
        reason = f"{slot['code']}{' (slot principal)' if main else ''} · {text}"
        if estimated:
            reason += " · slot estimé d'après le nom"
        key = (_STATUS_RANK[status], not main, local.codec != slot["codecs"][0], index)
        if best is None or key < best[0]:
            best = (key, SlotVerdict(status, slot["code"], main, reason, estimated))  # type: ignore[arg-type]
    assert best is not None
    return best[1]


_FILE_NAME_NOISE = re.compile(r"[\[\]\s]+")


def local_quality(quality: ReleaseQuality, paths: list[str]) -> ReleaseQuality:
    """Qualite locale a juger. Sans source dans le nom connu (une saison
    Sonarr n'a souvent que son titre), lit le nom du premier fichier, ou
    Sonarr/Radarr ecrivent source, codec et groupe ("[WEBDL-1080p][x264]-FW").
    Les langues deja connues sont gardees. Rien de lisible : inchangee."""
    if quality.source or not paths:
        return quality
    stem = os.path.splitext(os.path.basename(paths[0]))[0]
    named = build_quality(_FILE_NAME_NOISE.sub(".", stem).strip("."), fallback_resolution=quality.resolution)
    if not named.source:
        return quality
    return replace(named, languages=named.languages or quality.languages, multi=named.multi or quality.multi)


def verdict_for(quality: ReleaseQuality, facts: Optional[dict[str, Any]], matches: list[TorznabRelease],
                rules: dict[str, Any], size: Optional[int] = None) -> SlotVerdict:
    editions = rules.get("special_editions") or {}
    local = local_features(quality, facts, editions, size)
    remotes = [features_from_name(m.title, editions, m.size) for m in matches]
    return evaluate(local, remotes, rules)
