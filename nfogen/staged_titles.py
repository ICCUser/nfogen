"""Titres mis en scene : un `<release_name>.torrent` a la racine du dossier
de mise en scene = un titre. Le dossier est la source de verite (il couvre
aussi les titres mis en scene hors de l'historique d'upload).

Le nom de release est celui du fichier `.torrent` : le nom interne du
torrent peut etre le nom de fichier d'origine (reupload). Un `.torrent`
illisible reste liste, avec son erreur, et ne fait jamais echouer la liste.
"""
from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

import torf


@dataclass(frozen=True)
class StagedTitle:
    release_name: str
    torrent_path: str
    infohash: Optional[str]
    staged_at: float
    error: Optional[str]
    size: Optional[int] = None  # taille totale des fichiers du torrent


def _read(path: Path) -> StagedTitle:
    release_name = path.name[: -len(".torrent")]
    try:
        staged_at = path.stat().st_mtime
    except OSError:
        staged_at = 0.0
    size: Optional[int] = None
    try:
        torrent = torf.Torrent.read(str(path))
        infohash: Optional[str] = torrent.infohash.lower()
        size = torrent.size
        error = None
    except Exception as exc:  # noqa: BLE001 -- un fichier illisible reste liste avec son erreur
        infohash, error = None, f"Torrent illisible ({type(exc).__name__})"
    return StagedTitle(
        release_name=release_name, torrent_path=str(path), infohash=infohash,
        staged_at=staged_at, error=error, size=size,
    )


def list_staged(staging_dir: str) -> list[StagedTitle]:
    try:
        entries = [
            Path(e.path) for e in os.scandir(staging_dir) if e.is_file() and e.name.endswith(".torrent")
        ]
    except OSError:
        return []
    return sorted((_read(p) for p in entries), key=lambda t: t.staged_at, reverse=True)
