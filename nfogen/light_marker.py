"""Marqueur HDLight/4KLight attendu dans le nom selon le debit video.

Regle du tracker (section `video.conformity.light_marker` du profil) : pour
un encode, sous le seuil de son format (resolution x codec), le marqueur est
obligatoire dans le titre ; a partir du seuil, il est interdit. Seuls les
encodes Blu-ray sont concernes (familles Bluray.HDLight / Bluray.4KLight) :
WEBRip, HDTV, DVDRip et WEB-DL gardent leur nom quel que soit le debit, et
les sources pures (REMUX/BDMV/ISO) non plus.

Fonction pure : aucune conclusion sur un debit inconnu. Une borne basse du
debit (analyse rapide) ne sert qu'a conclure "au-dessus du seuil".
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, Literal, Optional

_CODECS = {
    "X264": "h264", "H264": "h264", "AVC": "h264",
    "X265": "h265", "H265": "h265", "HEVC": "h265",
    "AV1": "av1",
}
_CODEC_LABELS = {"h264": "x264", "h265": "x265", "av1": "AV1"}
_PURE_TOKENS = ("REMUX", "BDMV", "ISO")


@dataclass(frozen=True)
class LightMarkerIssue:
    kind: Literal["missing", "superfluous"]
    marker: str
    threshold_kbps: int
    bit_rate_kbps: Optional[int]
    codec_label: str
    resolution: str


def normalize_codec(value: Optional[str]) -> Optional[str]:
    """Famille h264/h265/av1 depuis un codec de nom (x265, H.264) ou MediaInfo (HEVC, AVC)."""
    if not value:
        return None
    return _CODECS.get(re.sub(r"[^A-Z0-9]", "", value.upper()))


def _has_marker(name: str, marker: str) -> bool:
    return re.search(rf"(?<![A-Za-z0-9]){re.escape(marker)}(?![A-Za-z0-9])", name, re.IGNORECASE) is not None


def _exempt(source: Optional[str], config: dict[str, Any]) -> bool:
    if not source:
        return False
    upper = source.upper()
    if any(token in upper.replace("-", ".").split(".") for token in _PURE_TOKENS):
        return True
    exempt = {s.upper() for s in config.get("bitrate_exempt_sources", [])}
    # "WEB.NF" (plateforme apres WEB) est un WEB-DL au sens du tracker.
    return upper in exempt or (upper.startswith("WEB.") and "WEB" in exempt)


def _is_bluray(source: Optional[str]) -> bool:
    return bool(source) and "BLURAY" in source.upper().replace("-", ".").split(".")


def light_marker_issue(
    name: str, resolution: Optional[str], codec: Optional[str], source: Optional[str],
    bit_rate_bps: Optional[float], bit_rate_floor_bps: Optional[float], config: dict[str, Any],
) -> Optional[LightMarkerIssue]:
    section = config.get("light_marker") or {}
    family = normalize_codec(codec) or codec
    threshold = ((section.get("thresholds_kbps") or {}).get(resolution or "") or {}).get(family or "")
    marker = (section.get("markers") or {}).get(resolution or "")
    if not threshold or not marker or _exempt(source, config) or not _is_bluray(source):
        return None
    present = _has_marker(name, marker)
    common = {
        "marker": marker, "threshold_kbps": int(threshold),
        "codec_label": _CODEC_LABELS.get(family or "", family or ""), "resolution": resolution or "",
    }
    if bit_rate_bps:
        kbps = float(bit_rate_bps) / 1000
        if kbps < threshold and not present:
            return LightMarkerIssue(kind="missing", bit_rate_kbps=round(kbps), **common)
        if kbps >= threshold and present:
            return LightMarkerIssue(kind="superfluous", bit_rate_kbps=round(kbps), **common)
        return None
    if bit_rate_floor_bps and present and float(bit_rate_floor_bps) / 1000 >= threshold:
        return LightMarkerIssue(kind="superfluous", bit_rate_kbps=None, **common)
    return None


def _kbps(n: int) -> str:
    return f"{n:,}".replace(",", " ")


def issue_message(issue: LightMarkerIssue) -> str:
    fmt = f"pour du {issue.codec_label} {issue.resolution}p"
    threshold = _kbps(issue.threshold_kbps)
    if issue.kind == "missing":
        return (
            f"Débit vidéo {_kbps(issue.bit_rate_kbps or 0)} kb/s < {threshold} kb/s {fmt} : "
            f"ajoute {issue.marker} après la source dans le titre"
        )
    if issue.bit_rate_kbps is None:
        return f"Débit vidéo ≥ {threshold} kb/s {fmt} : retire {issue.marker} du titre"
    return (
        f"Débit vidéo {_kbps(issue.bit_rate_kbps)} kb/s ≥ {threshold} kb/s {fmt} : "
        f"retire {issue.marker} du titre"
    )


def apply_light_marker(name: str, issue: LightMarkerIssue, source: Optional[str]) -> str:
    """Nom corrige : marqueur insere juste apres le jeton de source
    ("missing"), ou retire ("superfluous"). Source absente ou introuvable
    dans le nom : nom inchange (jamais un marqueur place au hasard)."""
    tokens = name.split(".")
    if issue.kind == "superfluous":
        kept = [t for t in tokens if t.lower() != issue.marker.lower()]
        return ".".join(kept)
    if not source:
        return name
    wanted = [t.lower() for t in source.split(".") if t]
    lowered = [t.lower() for t in tokens]
    for start in range(len(tokens) - len(wanted) + 1):
        if lowered[start:start + len(wanted)] == wanted:
            end = start + len(wanted)
            return ".".join(tokens[:end] + [issue.marker] + tokens[end:])
    return name
