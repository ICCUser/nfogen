"""Attente de la verification d'un torrent ajoute en pause a qBittorrent :
complet a 100 % (on peut seeder), ecart (fichiers manquants, erreur, ou
verification terminee sous 100 %), delai depasse, ou annulation."""
from __future__ import annotations

import threading
import time
from typing import Any, Literal, Optional

_POLL_INTERVAL_SECONDS = 1.5
CHECK_TIMEOUT_SECONDS = 300.0

# "checkedUP" : qBittorrent >= 5 ; "pausedUP" avant. "queuedUP" : file pleine.
VERIFIED_COMPLETE_STATES = {"pausedUP", "queuedUP", "checkedUP"}
VERIFIED_MISMATCH_STATES = {"missingFiles", "error"}

CheckOutcome = Literal["complete", "mismatch", "timeout", "cancelled"]


def wait_for_check(
    qb: Any, infohash: str, cancel_event: threading.Event, *,
    timeout: Optional[float] = None, poll: Optional[float] = None,
) -> CheckOutcome:
    deadline = time.monotonic() + (CHECK_TIMEOUT_SECONDS if timeout is None else timeout)
    interval = _POLL_INTERVAL_SECONDS if poll is None else poll
    while time.monotonic() < deadline:
        if cancel_event.is_set():
            return "cancelled"
        entry = next((t for t in qb.list_torrents() if t.get("hash") == infohash), None)
        if entry is not None:
            state = entry.get("state")
            progress = entry.get("progress", 0.0)
            if state in VERIFIED_COMPLETE_STATES:
                return "complete" if progress == 1.0 else "mismatch"
            if state in VERIFIED_MISMATCH_STATES:
                return "mismatch"
        time.sleep(interval)
    return "timeout"
