"""Debit et temps restant d'une copie, lisses sur une fenetre glissante.

`TransferMeter.update(fait, total)` est appele a chaque bloc copie et renvoie
de quoi afficher `1,2 Go / 2,8 Go · 85 Mo/s · reste ~20 s`. Le debit est la
pente entre le plus ancien et le plus recent echantillon des `window`
dernieres secondes : il suit un ralentissement sans sauter a chaque bloc.
Tant que la fenetre couvre moins d'une seconde (debut de copie, lien dur
instantane) ou que rien n'avance, `rate_bps`/`eta_seconds` valent None.
"""
from __future__ import annotations

import time
from collections import deque
from typing import Any, Callable, Optional

_MIN_SPAN_SECONDS = 1.0


class TransferMeter:
    def __init__(self, window: float = 5.0, clock: Callable[[], float] = time.monotonic) -> None:
        self._window = window
        self._clock = clock
        self._samples: deque[tuple[float, int]] = deque()

    def update(self, done: int, total: int) -> dict[str, Any]:
        now = self._clock()
        if self._samples and done < self._samples[-1][1]:
            self._samples.clear()  # nouvelle copie ou reprise : on repart de zero
        self._samples.append((now, done))
        while self._samples and self._samples[0][0] < now - self._window:
            self._samples.popleft()

        rate: Optional[float] = None
        first_t, first_done = self._samples[0]
        span = now - first_t
        if span >= _MIN_SPAN_SECONDS and done > first_done:
            rate = (done - first_done) / span

        eta: Optional[float] = None
        if total > 0 and done >= total:
            eta = 0.0
        elif total > 0 and rate:
            eta = (total - done) / rate
        return {"bytes_done": done, "bytes_total": total, "rate_bps": rate, "eta_seconds": eta}
