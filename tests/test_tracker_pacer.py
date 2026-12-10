"""Tests du regulateur de cadence tracker partage (nfogen.tracker_pacer)."""
import threading
import time

import pytest

from nfogen import tracker_pacer
from nfogen.cancellation import OperationCancelled
from nfogen.tracker_pacer import (
    MIN_BACKOFF_SECONDS,
    TrackerBusy,
    TrackerPacer,
)


@pytest.fixture(autouse=True)
def _reset_pacers():
    tracker_pacer.reset_for_tests()
    yield
    tracker_pacer.reset_for_tests()


def test_base_interval_spaces_requests():
    pacer = TrackerPacer(0.1)
    stamps = []
    for _ in range(3):
        pacer.acquire()
        stamps.append(time.monotonic())
    assert stamps[1] - stamps[0] >= 0.09
    assert stamps[2] - stamps[1] >= 0.09


def test_two_threads_share_interval():
    pacer = tracker_pacer.for_profile("c411", 0.1)

    def worker():
        shared = tracker_pacer.for_profile("c411", 0.1)
        for _ in range(3):
            shared.acquire()

    threads = [threading.Thread(target=worker) for _ in range(2)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=5)
        assert not t.is_alive()
    # Instants d'octroi enregistres DANS le pacer : independants du
    # moment ou chaque thread reprend la main apres acquire().
    stamps = list(pacer._granted)
    assert len(stamps) == 6
    for a, b in zip(stamps, stamps[1:]):
        assert b - a >= 0.1 - 1e-6


def test_for_profile_is_singleton_and_updates_base():
    a = tracker_pacer.for_profile("c411", 0.1)
    b = tracker_pacer.for_profile("c411", 0.2)
    assert a is b
    assert b.status()["base_interval"] == 0.2
    assert "c411" in tracker_pacer.all_status()


def test_rate_limited_pauses_and_doubles():
    pacer = TrackerPacer(0.05)
    before = time.time()
    pacer.report("rate_limited", retry_after=0.3)
    st = pacer.status()
    assert abs(st["paused_until"] - (before + 0.3)) <= 0.05
    assert st["current_interval"] == 2 * max(0.05, MIN_BACKOFF_SECONDS)
    assert st["last_rate_limited_at"] is not None
    # La requete suivante attend au moins la pause ET l'intervalle elargi.
    start = time.monotonic()
    with pytest.raises(TrackerBusy) as exc:
        pacer.acquire(timeout=0.3)
    assert time.monotonic() - start >= 0.25
    assert exc.value.retry_in >= st["current_interval"] - 1


def test_server_error_widens_by_1_5():
    pacer = TrackerPacer(0.05)
    pacer.report("server_error")
    assert pacer.status()["current_interval"] == 1.5 * max(0.05, MIN_BACKOFF_SECONDS)


def test_interval_capped_at_60():
    pacer = TrackerPacer(0.05)
    pacer._current = 50.0
    pacer.report("server_error")
    assert pacer.status()["current_interval"] == 60.0
    pacer.report("rate_limited", retry_after=0)
    assert pacer.status()["current_interval"] == 60.0


def test_recovers_after_10_successes():
    pacer = TrackerPacer(1.0)
    pacer._current = 8.0
    for _ in range(9):
        pacer.report("ok")
    assert pacer.status()["current_interval"] == 8.0
    pacer.report("ok")
    assert pacer.status()["current_interval"] == pytest.approx(6.4)
    pacer._current = 1.1
    for _ in range(10):
        pacer.report("ok")
    assert pacer.status()["current_interval"] == 1.0
    for _ in range(10):
        pacer.report("ok")
    assert pacer.status()["current_interval"] == 1.0


def test_failure_resets_success_counter():
    pacer = TrackerPacer(1.0)
    pacer._current = 8.0
    for _ in range(9):
        pacer.report("ok")
    pacer.report("server_error")
    widened = pacer.status()["current_interval"]
    assert widened == 12.0
    for _ in range(9):
        pacer.report("ok")
    assert pacer.status()["current_interval"] == widened
    pacer.report("ok")
    assert pacer.status()["current_interval"] == pytest.approx(widened / 1.25)


def test_interactive_timeout_raises_tracker_busy():
    pacer = TrackerPacer(0.05)
    pacer.report("rate_limited", retry_after=5)
    start = time.monotonic()
    with pytest.raises(TrackerBusy) as exc:
        pacer.acquire(interactive=True, timeout=0.2)
    assert time.monotonic() - start < 0.5
    assert "réessayez dans" in str(exc.value)


def test_interactive_goes_before_background():
    pacer = TrackerPacer(0.2)
    pacer.acquire()  # le prochain creneau est dans 0,2 s
    order = []
    lock = threading.Lock()

    def background():
        pacer.acquire()
        with lock:
            order.append(("background", time.monotonic()))

    bg = threading.Thread(target=background)
    bg.start()
    # Le thread de fond attend deja (arrive AVANT l'appel interactif).
    assert _wait_until(lambda: len(pacer._background_waiters) == 1)
    pacer.acquire(interactive=True)
    with lock:
        order.append(("interactive", time.monotonic()))
    bg.join(timeout=3)
    assert not bg.is_alive()
    assert [name for name, _ in order] == ["interactive", "background"]
    granted = list(pacer._granted)
    assert len(granted) == 3
    assert granted[2] - granted[1] >= 0.2 - 1e-6  # le fond attend le creneau suivant


def test_cancel_event_aborts_wait():
    pacer = TrackerPacer(0.05)
    pacer.report("rate_limited", retry_after=5)
    cancel = threading.Event()
    threading.Timer(0.1, cancel.set).start()
    start = time.monotonic()
    with pytest.raises(OperationCancelled):
        pacer.acquire(cancel_event=cancel)
    assert time.monotonic() - start < 0.5


def test_cancelled_interactive_releases_background():
    pacer = TrackerPacer(0.05)
    pacer.acquire()
    cancel = threading.Event()
    cancel.set()
    with pytest.raises(OperationCancelled):
        pacer.acquire(interactive=True, cancel_event=cancel)
    done = threading.Event()

    def background():
        pacer.acquire()  # ne doit pas rester bloque par l'attente annulee
        done.set()

    t = threading.Thread(target=background, daemon=True)
    start = time.monotonic()
    t.start()
    t.join(timeout=2)
    assert done.is_set(), "acquire de fond bloque apres une attente interactive annulee"
    assert time.monotonic() - start < 0.3


def test_zero_base_does_not_wait_but_adapts():
    pacer = TrackerPacer(0)
    start = time.monotonic()
    pacer.acquire()
    pacer.acquire()
    assert time.monotonic() - start < 0.05
    pacer.report("rate_limited")
    assert pacer.status()["paused_until"] is not None
    with pytest.raises(TrackerBusy):
        pacer.acquire(timeout=0.1)


def test_status_has_no_secret_fields():
    pacer = TrackerPacer(0.1)
    pacer.acquire()
    assert set(pacer.status()) == {
        "base_interval",
        "current_interval",
        "paused_until",
        "last_rate_limited_at",
        "requests_last_minute",
    }
    assert pacer.status()["requests_last_minute"] == 1


class _FakeTime:
    """Horloge monotone pilotee par le test ; time() reste reel."""

    def __init__(self) -> None:
        self.now = 1000.0

    def monotonic(self) -> float:
        return self.now

    def time(self) -> float:
        return time.time()


def test_granted_history_stays_bounded(monkeypatch):
    fake = _FakeTime()
    monkeypatch.setattr(tracker_pacer, "time", fake)
    pacer = TrackerPacer(0)
    for _ in range(500):
        pacer.acquire()
        fake.now += 1.0  # 500 s au total : bien au-dela de la fenetre de 60 s
    assert len(pacer._granted) <= 61
    assert pacer.status()["requests_last_minute"] <= 61


def test_server_error_delays_next_request():
    pacer = TrackerPacer(0)
    pacer.acquire()
    pacer.report("server_error")
    widened = pacer.status()["current_interval"]
    assert widened == 1.5 * MIN_BACKOFF_SECONDS
    with pytest.raises(TrackerBusy) as exc:
        pacer.acquire(timeout=0.1)
    assert exc.value.retry_in >= widened - 1


def test_rate_limited_moves_next_slot_too():
    pacer = TrackerPacer(0)
    pacer.report("rate_limited", retry_after=0.1)
    assert pacer._next_slot >= time.monotonic() + MIN_BACKOFF_SECONDS


def _wait_until(predicate, timeout=3.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.005)
    return False


def test_background_waiters_served_in_arrival_order():
    pacer = TrackerPacer(0.15)
    pacer.acquire()  # le prochain creneau est dans 0,15 s
    order = []
    lock = threading.Lock()
    cancels = [threading.Event(), None, threading.Event()]

    def worker(idx):
        try:
            pacer.acquire(cancel_event=cancels[idx])
        except OperationCancelled:
            return
        with lock:
            order.append(idx)

    threads = []
    for idx in range(3):
        t = threading.Thread(target=worker, args=(idx,))
        t.start()
        threads.append(t)
        assert _wait_until(lambda n=idx + 1: len(pacer._background_waiters) == n)
    for t in threads:
        t.join(timeout=5)
        assert not t.is_alive()
    assert order == [0, 1, 2]
    assert [b - a >= 0.14 for a, b in zip(list(pacer._granted), list(pacer._granted)[1:])] == [True] * 3


def test_cancelled_middle_waiter_does_not_block_next():
    pacer = TrackerPacer(0.15)
    pacer.acquire()
    order = []
    lock = threading.Lock()
    cancel_middle = threading.Event()
    results = {}

    def worker(idx, cancel):
        try:
            pacer.acquire(cancel_event=cancel)
        except OperationCancelled:
            results[idx] = "cancelled"
            return
        with lock:
            order.append(idx)

    threads = []
    for idx, cancel in enumerate([None, cancel_middle, None]):
        t = threading.Thread(target=worker, args=(idx, cancel))
        t.start()
        threads.append(t)
        assert _wait_until(lambda n=idx + 1: len(pacer._background_waiters) == n)
    cancel_middle.set()
    for t in threads:
        t.join(timeout=5)
        assert not t.is_alive()
    assert results == {1: "cancelled"}
    assert order == [0, 2]
    assert not pacer._background_waiters


def test_interactive_timeout_releases_its_ticket():
    pacer = TrackerPacer(0.3)
    pacer.acquire()  # le prochain creneau est dans 0,3 s
    with pytest.raises(TrackerBusy):
        pacer.acquire(interactive=True, timeout=0.05)
    assert not pacer._interactive_waiters
    done = threading.Event()

    def background():
        pacer.acquire()
        done.set()

    threading.Thread(target=background, daemon=True).start()
    assert done.wait(timeout=3)
