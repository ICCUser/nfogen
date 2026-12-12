"""Synchronisation en tache de fond de l'inventaire Bibliotheque :
recalcule gapscan_library.list_library() et persiste le resultat via
library_inventory_store, pour que GET /gapscan/library (nfogen/api.py)
n'ait plus jamais a interroger Radarr/Sonarr en fonctionnement normal.

Trois declencheurs, un seul chemin de code (sync_now()) : demarrage du
service, intervalle fixe (boucle de start()), et bouton "Rafraichir"
manuel (appel direct a sync_now() depuis l'API, voir nfogen/api.py).

Regle centrale (gestion d'erreur) : une synchro qui echoue ne doit JAMAIS
ecraser une copie locale valide -- le nouvel inventaire est calcule
entierement en memoire ; library_inventory_store.save() n'est appele
qu'apres succes complet.
"""
from __future__ import annotations

import logging
import threading
import time
from dataclasses import dataclass
from typing import Any, Optional

from . import (
    gapscan_config_store,
    gapscan_library,
    gapscan_runner,
    library_inventory_store,
    mediainfo_scan_runner,
    task_manager,
)
from .gapscan_library import LibraryItem
from .radarr_client import RadarrClient, RadarrError
from .sonarr_client import SonarrClient, SonarrError

logger = logging.getLogger("nfogen.library_sync_runner")

# Seul profil bundle actuellement (voir nfogen/profiles/c411/rules.json) --
# pas de multi-profil ici, le statut tracker par profil reste gere par
# gapscan_runner.results()/genre_of ailleurs (YAGNI, non demande).
_PROFILE = "c411"

_lock = threading.Lock()
_stop_event = threading.Event()
_thread: Optional[threading.Thread] = None


@dataclass
class SyncState:
    last_attempt_at: Optional[float] = None
    last_attempt_error: Optional[str] = None


_state = SyncState()


def last_attempt() -> SyncState:
    return _state


def sync_now(
    radarr: Optional[Any] = None, sonarr: Optional[Any] = None, *, wait: bool = False,
) -> Optional[list[LibraryItem]]:
    """Une synchro immediate. Renvoie la liste calculee en cas de succes
    (deja persistee via library_inventory_store.save()), `None` si aucune
    synchro n'a pu avoir lieu maintenant (verrou deja pris par une autre
    synchro en cours -- jamais bloquant), si aucune instance Sonarr/Radarr
    n'est configuree, ou si Radarr/Sonarr ont leve une erreur. Ne leve
    jamais elle-meme -- voir `last_attempt()` pour le detail de l'echec.

    `radarr`/`sonarr` (optionnels) : instances DEJA CONSTRUITES par
    l'appelant (meme convention que gapscan_library.list_library()) --
    utilisees telles quelles SANS etre fermees ici, l'appelant en reste
    proprietaire. Sert a nfogen/api.py, qui garde ses propres references
    RadarrClient/SonarrClient (patchables en tests, `monkeypatch.setattr(
    mod, "RadarrClient", ...)` -- une classe importee ici directement
    serait une liaison distincte, invisible a ce patch). Si aucun des deux
    n'est fourni (cas normal : boucle de fond de start(), qui n'a pas de
    contexte HTTP a partir duquel construire des clients) : construits
    depuis la configuration, et alors fermes ici en fin de synchro.

    `wait=True` : attend la fin d'une synchro deja en cours puis
    synchronise (webhook Radarr/Sonarr : le fichier importe ne doit pas
    attendre la synchro periodique suivante)."""
    if not _lock.acquire(blocking=wait):
        _state.last_attempt_error = "Synchronisation déjà en cours."
        logger.info("library_sync_runner: synchro deja en cours, declenchement ignore")
        return None
    try:
        _state.last_attempt_at = time.time()
        owns_clients = radarr is None and sonarr is None
        if owns_clients:
            sonarr_config = gapscan_config_store.effective_sonarr()
            radarr_config = gapscan_config_store.effective_radarr()
            if sonarr_config is None and radarr_config is None:
                _state.last_attempt_error = "Aucune instance Sonarr ni Radarr configurée."
                logger.info("library_sync_runner: %s", _state.last_attempt_error)
                return None
            sonarr = SonarrClient(*sonarr_config) if sonarr_config else None
            radarr = RadarrClient(*radarr_config) if radarr_config else None
        # Le travail effectif (et lui seul) est une tache du registre : une
        # synchro refusee ci-dessus (deja en cours, rien de configure) n'en
        # cree pas. Une erreur Radarr/Sonarr la termine en `error` avec son
        # message, puis est relancee vers le `except` ci-dessous.
        with task_manager.track("library_sync", "Synchro Bibliothèque") as handle:
            try:
                items = gapscan_library.list_library(
                    radarr=radarr, sonarr=sonarr,
                    previous_results=gapscan_runner.results(), profile=_PROFILE,
                    radarr_path_mappings=gapscan_config_store.effective_radarr_path_mappings(),
                    sonarr_path_mappings=gapscan_config_store.effective_sonarr_path_mappings(),
                )
            finally:
                if owns_clients:
                    if sonarr is not None:
                        sonarr.close()
                    if radarr is not None:
                        radarr.close()
            library_inventory_store.save(items, _state.last_attempt_at)
            handle.done({"items": len(items)})
    except (RadarrError, SonarrError) as exc:
        _state.last_attempt_error = str(exc)
        logger.warning("library_sync_runner: synchro echouee : %s", exc)
        return None
    else:
        _state.last_attempt_error = None
        logger.info("library_sync_runner: synchro reussie (%d items)", len(items))
        # Analyse MediaInfo de fond : fichiers nouveaux ou disparus. Jamais
        # bloquant pour la synchro, qui a deja reussi.
        try:
            mediainfo_scan_runner.on_library_synced(items)
        except Exception as exc:
            logger.warning("library_sync_runner: file d'analyse MediaInfo non mise a jour (%s)",
                           type(exc).__name__)
        return items
    finally:
        _lock.release()


def start(interval_seconds: float) -> None:
    """Lance le thread de synchro en tache de fond (idempotent -- un appel
    alors qu'un thread tourne deja ne fait rien de plus). Premiere synchro
    immediate, puis boucle toutes les `interval_seconds`."""
    global _thread
    if _thread is not None and _thread.is_alive():
        return
    _stop_event.clear()

    def _loop() -> None:
        while not _stop_event.is_set():
            sync_now()
            _stop_event.wait(interval_seconds)

    _thread = threading.Thread(target=_loop, daemon=True, name="library-sync")
    _thread.start()


def stop() -> None:
    """Arrete le thread de synchro (tests uniquement -- le processus nfogen
    ne s'arrete jamais autrement qu'en tuant le service)."""
    _stop_event.set()
    if _thread is not None:
        _thread.join(timeout=5)
