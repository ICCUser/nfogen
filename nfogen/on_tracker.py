"""Fichier local deja present sur le tracker.

Un titre de la Bibliotheque est "deja sur le tracker" quand l'une des
releases gardees par le dernier scan (`c411_matches`) a exactement la meme
taille, a l'octet pres, que le fichier local (ou la somme des fichiers d'une
saison). Aucune tolerance ni comparaison de nom : une autre version du meme
titre n'a pas la meme taille, et un doute laisse le titre uploadable.
"""
from __future__ import annotations

from typing import Optional

from .torznab_client import TorznabRelease


def find_on_tracker(size_bytes: Optional[int], matches: list[TorznabRelease]) -> Optional[TorznabRelease]:
    if not size_bytes or size_bytes <= 0:
        return None
    return next((m for m in matches if m.size == size_bytes), None)
