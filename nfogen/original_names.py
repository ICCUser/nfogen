"""Nom de fichier d'origine d'un fichier telecharge par Radarr/Sonarr.

En reupload, le fichier mis en scene garde son nom d'origine (regle du
tracker : ne pas casser les cross-seeds) ; seul le titre de l'upload suit les
regles de nommage. Source du nom, dans l'ordre : `originalFilePath` (Radarr),
puis `sceneName` + extension du fichier local. Jamais devine : un nom absent,
douteux ou d'une autre extension compte comme inconnu.
"""
from __future__ import annotations

from pathlib import PurePosixPath
from typing import Any, Optional

from . import gapscan_config_store


class OriginalNamesUnavailable(Exception):
    """Radarr/Sonarr non configure ou injoignable."""


def _safe(name: str) -> Optional[str]:
    name = name.strip()
    if not name or name in (".", "..") or "/" in name or "\\" in name:
        return None
    return name


def original_name(
    local_filename: str, original_file_path: Optional[str], scene_name: Optional[str],
) -> Optional[str]:
    suffix = PurePosixPath(local_filename).suffix
    if original_file_path and original_file_path.strip():
        base = original_file_path.replace("\\", "/").rstrip("/").rsplit("/", 1)[-1]
        safe = _safe(base)
        if safe is not None and PurePosixPath(safe).suffix.lower() == suffix.lower():
            return safe
        return None
    if scene_name and scene_name.strip():
        name = scene_name.strip()
        if suffix and not name.lower().endswith(suffix.lower()):
            name += suffix
        return _safe(name)
    return None


def _basename(path: Optional[str]) -> Optional[str]:
    if not path:
        return None
    return path.replace("\\", "/").rsplit("/", 1)[-1] or None


def _names_from_records(records: list[dict[str, Any]]) -> dict[str, str]:
    names: dict[str, str] = {}
    for record in records:
        local = _basename(record.get("path"))
        if not local:
            continue
        found = original_name(local, record.get("originalFilePath"), record.get("sceneName"))
        if found is not None:
            names[local] = found
    return names


def fetch_original_names(radarr_movie_id: Optional[int], sonarr_series_id: Optional[int]) -> dict[str, str]:
    """Nom de base du fichier *arr (`path`) -> nom d'origine connu. Leve
    `OriginalNamesUnavailable` si l'API n'est pas configuree ou ne repond pas
    (message sans URL ni cle)."""
    from .radarr_client import RadarrClient, RadarrError
    from .sonarr_client import SonarrClient, SonarrError

    names: dict[str, str] = {}
    if radarr_movie_id is not None:
        config = gapscan_config_store.effective_radarr()
        if config is None:
            raise OriginalNamesUnavailable("Radarr non configuré")
        radarr = RadarrClient(*config)
        try:
            names.update(_names_from_records(radarr.list_movie_file_records(radarr_movie_id)))
        except RadarrError as exc:
            raise OriginalNamesUnavailable("Radarr injoignable") from exc
        finally:
            radarr.close()
    if sonarr_series_id is not None:
        config = gapscan_config_store.effective_sonarr()
        if config is None:
            raise OriginalNamesUnavailable("Sonarr non configuré")
        sonarr = SonarrClient(*config)
        try:
            names.update(_names_from_records(sonarr.list_episode_files(sonarr_series_id)))
        except SonarrError as exc:
            raise OriginalNamesUnavailable("Sonarr injoignable") from exc
        finally:
            sonarr.close()
    return names
