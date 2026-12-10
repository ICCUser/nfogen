"""Regulateur de cadence partage et adaptatif pour les appels tracker.

Le tracker limite le processus entier (15 requetes/min pour C411) : tous les
clients d'un meme profil partagent donc un seul TrackerPacer. Module pur en
memoire, sans dependance. Un 429 declenche une pause et elargit l'intervalle,
une erreur 5xx/reseau l'elargit moins, des succes consecutifs le ramenent
progressivement vers l'intervalle de base. Les appels interactifs (UI) passent
avant les appels de fond ; dans chaque categorie, les appelants sont servis
dans leur ordre d'arrivee (file FIFO de tickets).
"""
from __future__ import annotations

import math
import threading
import time
from collections import deque

from .cancellation import OperationCancelled

MAX_INTERVAL_SECONDS = 60.0
RATE_LIMIT_FACTOR = 2.0
SERVER_ERROR_FACTOR = 1.5
RECOVERY_SUCCESSES = 10
RECOVERY_DIVISOR = 1.25
INTERACTIVE_TIMEOUT_SECONDS = 30.0
MIN_BACKOFF_SECONDS = 2.0  # intervalle utilise pour elargir quand la base est 0

_CANCEL_POLL_SECONDS = 0.05  # un Event ne reveille pas la Condition : on sonde
_GRANTED_WINDOW_SECONDS = 60.0  # fenetre de requests_last_minute


class TrackerBusy(RuntimeError):
    """Creneau tracker non obtenu a temps (tracker occupe ou en pause)."""

    def __init__(self, retry_in: float):
        self.retry_in = max(1, int(math.ceil(retry_in)))
        super().__init__(
            f"Tracker occupé ou en pause, réessayez dans {self.retry_in} s."
        )


class TrackerPacer:
    def __init__(self, base_interval: float):
        self._cond = threading.Condition()
        self._base = max(0.0, float(base_interval))
        self._current = self._base
        self._next_slot = 0.0  # monotonic : plus tot pour le prochain creneau
        self._paused_until = 0.0  # monotonic
        self._last_rate_limited_at: float | None = None  # epoch
        self._successes = 0
        # Files FIFO de tickets (un objet par attente) : seul le ticket en
        # tete de sa file peut prendre le creneau ; les tickets interactifs
        # passent avant tous les tickets de fond.
        self._interactive_waiters: deque[object] = deque()
        self._background_waiters: deque[object] = deque()
        self._granted: deque[float] = deque()  # monotonic des creneaux accordes

    def _trim_granted(self, now: float) -> None:
        """Oublie les creneaux sortis de la fenetre (appele sous _cond)."""
        while self._granted and now - self._granted[0] > _GRANTED_WINDOW_SECONDS:
            self._granted.popleft()

    # -- acquisition -------------------------------------------------------

    def acquire(
        self,
        *,
        interactive: bool = False,
        timeout: float | None = None,
        cancel_event: threading.Event | None = None,
    ) -> None:
        """Bloque jusqu'au prochain creneau. TrackerBusy si `timeout` est
        depasse (30 s par defaut en mode interactif), OperationCancelled si
        `cancel_event` est leve pendant l'attente."""
        if timeout is None and interactive:
            timeout = INTERACTIVE_TIMEOUT_SECONDS
        deadline = None if timeout is None else time.monotonic() + timeout
        ticket = object()
        own_queue = self._interactive_waiters if interactive else self._background_waiters
        with self._cond:
            own_queue.append(ticket)
            try:
                while True:
                    if cancel_event is not None and cancel_event.is_set():
                        raise OperationCancelled("Attente du tracker annulée.")
                    now = time.monotonic()
                    ready_at = max(self._next_slot, self._paused_until)
                    # Bloque tant qu'un ticket arrive avant (meme file) ou
                    # qu'un appel interactif attend (pour un appel de fond).
                    blocked = own_queue[0] is not ticket or (
                        not interactive and bool(self._interactive_waiters)
                    )
                    if not blocked and now >= ready_at:
                        self._next_slot = now + self._current
                        self._granted.append(now)
                        self._trim_granted(now)
                        return
                    if deadline is not None and now >= deadline:
                        raise TrackerBusy(max(ready_at - now, 0.0))
                    wait = _CANCEL_POLL_SECONDS if blocked else ready_at - now
                    if cancel_event is not None:
                        wait = min(wait, _CANCEL_POLL_SECONDS)
                    if deadline is not None:
                        wait = min(wait, deadline - now)
                    self._cond.wait(max(wait, 0.001))
            finally:
                # Creneau obtenu, timeout ou annulation : le ticket quitte
                # toujours sa file, et les suivants sont reveilles (jamais
                # d'interblocage derriere une attente abandonnee).
                own_queue.remove(ticket)
                self._cond.notify_all()

    # -- retour d'experience ----------------------------------------------

    def report(self, outcome: str, retry_after: float | None = None) -> None:
        """`outcome` : "ok", "rate_limited" ou "server_error"."""
        if outcome not in ("ok", "rate_limited", "server_error"):
            raise ValueError(f"outcome inconnu : {outcome!r}")
        with self._cond:
            if outcome == "ok":
                self._successes += 1
                if self._successes >= RECOVERY_SUCCESSES:
                    self._current = max(self._base, self._current / RECOVERY_DIVISOR)
                    self._successes = 0
            elif outcome == "rate_limited":
                pause = max(retry_after or 0.0, self._current)
                if pause <= 0:
                    # Base 0 : sans plancher la pause serait vide.
                    pause = MIN_BACKOFF_SECONDS
                self._paused_until = max(self._paused_until, time.monotonic() + pause)
                self._last_rate_limited_at = time.time()
                self._current = min(
                    MAX_INTERVAL_SECONDS,
                    max(self._current, MIN_BACKOFF_SECONDS) * RATE_LIMIT_FACTOR,
                )
                self._successes = 0
                # La requete suivante attend aussi l'intervalle elargi.
                self._next_slot = max(self._next_slot, time.monotonic() + self._current)
            else:
                self._current = min(
                    MAX_INTERVAL_SECONDS,
                    max(self._current, MIN_BACKOFF_SECONDS) * SERVER_ERROR_FACTOR,
                )
                self._successes = 0
                # Sans ca, la toute prochaine requete partait au creneau
                # deja calcule avec l'ancien intervalle.
                self._next_slot = max(self._next_slot, time.monotonic() + self._current)
            self._cond.notify_all()

    def set_base_interval(self, seconds: float) -> None:
        with self._cond:
            new_base = max(0.0, float(seconds))
            if self._current == self._base:
                self._current = new_base
            else:
                self._current = max(self._current, new_base)
            self._base = new_base
            self._cond.notify_all()

    def status(self) -> dict:
        with self._cond:
            now = time.monotonic()
            self._trim_granted(now)
            paused = None
            if self._paused_until > now:
                paused = time.time() + (self._paused_until - now)
            return {
                "base_interval": self._base,
                "current_interval": self._current,
                "paused_until": paused,
                "last_rate_limited_at": self._last_rate_limited_at,
                "requests_last_minute": len(self._granted),
            }


_registry: dict[str, TrackerPacer] = {}
_registry_lock = threading.Lock()


def for_profile(profile: str, base_interval: float | None = None) -> TrackerPacer:
    """Un singleton par profil ; `base_interval` met a jour la base."""
    with _registry_lock:
        pacer = _registry.get(profile)
        if pacer is None:
            pacer = TrackerPacer(base_interval if base_interval is not None else 0.0)
            _registry[profile] = pacer
            return pacer
    if base_interval is not None:
        pacer.set_base_interval(base_interval)
    return pacer


def all_status() -> dict[str, dict]:
    with _registry_lock:
        items = list(_registry.items())
    return {name: pacer.status() for name, pacer in items}


def reset_for_tests() -> None:
    with _registry_lock:
        _registry.clear()
