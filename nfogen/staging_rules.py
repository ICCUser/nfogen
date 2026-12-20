"""Verdicts de mise en scene : un titre qui ne peut pas partir sur le
tracker ne doit pas etre mis en scene.

- Doublon exact : une release du dernier scan a exactement la taille du ou
  des fichiers locaux (voir on_tracker.py). Le partage passe alors par le
  cross-seed du torrent d'origine, pas par un nouvel upload.
- Slot "battu" ou "aucun slot" (voir slots.py) : bloque.
- Marqueur HDLight/4KLight : corrige dans le nom propose ; un nom final
  dont le marqueur reste faux est bloque.

Titre jamais scanne, taille illisible ou faits techniques inconnus : aucun
blocage (un doute laisse le titre envoyable).
"""
from __future__ import annotations

import os
from dataclasses import dataclass
from typing import Any, Callable, Literal, Optional

from . import conformity, gapscan_runner, on_tracker, slots
from .light_marker import apply_light_marker, issue_message

BlockKind = Literal["on_tracker", "beaten", "no_slot", "light_marker"]


@dataclass(frozen=True)
class StagingBlock:
    kind: BlockKind
    message: str
    c411_guid: Optional[str] = None
    c411_name: Optional[str] = None
    result_key: Optional[str] = None


def results_for_paths(paths: list[str]) -> list[Any]:
    wanted = set(paths)
    return [
        r for r in gapscan_runner.results()
        if r.media_type in ("movie", "series") and wanted & set(r.local_paths)
    ]


def _total_size(paths: list[str], result: Any, size_of: Callable[[str], int]) -> Optional[int]:
    try:
        return sum(size_of(p) for p in paths if p in set(result.local_paths))
    except OSError:
        return None


def slot_block(
    paths: list[str], facts: Optional[dict[str, Any]], profile: str,
    size_of: Callable[[str], int] = os.path.getsize,
) -> Optional[StagingBlock]:
    from .gapscan_library import result_key

    results = results_for_paths(paths)
    for result in results:
        match = on_tracker.find_on_tracker(_total_size(paths, result, size_of), result.c411_matches)
        if match is not None:
            return StagingBlock(
                kind="on_tracker",
                message=(
                    f"Déjà sur C411 (même fichier) : {match.title}. Mise en scène inutile : "
                    "utilise « Cross-seed » dans la Bibliothèque."
                ),
                c411_guid=match.guid, c411_name=match.title, result_key=result_key(result),
            )
    rules = slots.rules_for(profile)
    if rules is None:
        return None
    for result in results:
        quality = slots.local_quality(result.local_quality, result.local_paths)
        verdict = slots.verdict_for(quality, facts, result.c411_matches, rules)
        if verdict.status in ("beaten", "no_slot"):
            return StagingBlock(
                kind=verdict.status, message=f"Slot C411 — {verdict.reason} : mise en scène bloquée.",
            )
    return None


def _issue(name: str, facts: Optional[dict[str, Any]], profile: str) -> Any:
    rules = conformity.rules_for(profile)
    if not facts or rules is None:
        return None
    return conformity.light_marker_issue_for(name, facts, rules)


def fix_light_marker(
    name: str, facts: Optional[dict[str, Any]], profile: str,
) -> tuple[str, Optional[str]]:
    from .quality import parse_release_name

    issue = _issue(name, facts, profile)
    if issue is None:
        return name, None
    fixed = apply_light_marker(name, issue, parse_release_name(name).source)
    if fixed == name:
        return name, None
    action = "ajouté" if issue.kind == "missing" else "retiré"
    return fixed, f"Nom corrigé : {issue.marker} {action} ({issue_message(issue)})"


def light_marker_block(
    name: str, facts: Optional[dict[str, Any]], profile: str,
) -> Optional[StagingBlock]:
    issue = _issue(name, facts, profile)
    if issue is None:
        return None
    return StagingBlock(kind="light_marker", message=issue_message(issue))
