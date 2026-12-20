"""Attente de la verification d'un torrent ajoute en pause a qBittorrent :
complet a 100 % (on peut seeder), ecart (fichiers manquants, erreur, ou
verification terminee sous 100 %), delai depasse, ou annulation."""
from __future__ import annotations

import threading
import time
from typing import Any, Literal, Optional

_POLL_INTERVAL_SECONDS = 1.5
# Delai laisse a qBittorrent pour entamer la verification forcee.
RECHECK_GRACE_SECONDS = 30.0
CHECK_TIMEOUT_SECONDS = 300.0

# Verification terminee, fichier complet (progression 100 %) : a l'arret
# ("pausedUP" jusqu'a qBittorrent 4, "stoppedUP" depuis la 5), en file, ou
# deja lance (qBittorrent peut demarrer le torrent de lui-meme).
VERIFIED_COMPLETE_STATES = {
    "pausedUP", "stoppedUP", "queuedUP", "checkedUP", "stalledUP", "uploading", "forcedUP",
}
# Verification terminee, fichier incomplet ou absent : a l'arret, en erreur,
# ou en train de telecharger ce qui manque.
VERIFIED_MISMATCH_STATES = {
    "missingFiles", "error", "pausedDL", "stoppedDL", "queuedDL", "downloading", "stalledDL", "forcedDL",
}

CheckOutcome = Literal["complete", "mismatch", "timeout", "cancelled"]


def wait_for_check(
    qb: Any, infohash: str, cancel_event: threading.Event, *,
    timeout: Optional[float] = None, poll: Optional[float] = None,
    recheck_grace: float = RECHECK_GRACE_SECONDS,
) -> CheckOutcome:
    deadline = time.monotonic() + (CHECK_TIMEOUT_SECONDS if timeout is None else timeout)
    interval = _POLL_INTERVAL_SECONDS if poll is None else poll
    # qBittorrent 5 peut laisser a 0 % un torrent ajoute a l'arret sans l'avoir
    # verifie : avant de conclure a un ecart, une verification forcee (une fois).
    recheck = getattr(qb, "recheck", None)
    rechecked_at: Optional[float] = None
    saw_checking = False
    while time.monotonic() < deadline:
        if cancel_event.is_set():
            return "cancelled"
        entry = next((t for t in qb.list_torrents() if t.get("hash") == infohash), None)
        if entry is not None:
            state = entry.get("state")
            progress = entry.get("progress", 0.0)
            complete = state in VERIFIED_COMPLETE_STATES and progress == 1.0
            if complete:
                return "complete"
            if str(state).startswith("checking") or state == "queuedForChecking":
                saw_checking = True
            elif state in VERIFIED_COMPLETE_STATES or state in VERIFIED_MISMATCH_STATES:
                if recheck is None:
                    return "mismatch"
                if rechecked_at is None:
                    recheck(infohash)
                    rechecked_at = time.monotonic()
                elif saw_checking or time.monotonic() - rechecked_at >= recheck_grace:
                    return "mismatch"
        time.sleep(interval)
    return "timeout"
