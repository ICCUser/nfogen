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
    stamps = []
    lock = threading.Lock()

    def worker():
        pacer = tracker_pacer.for_profile("c411", 0.1)
        for _ in range(3):
            pacer.acquire()
            with lock:
                stamps.append(time.monotonic())

    threads = [threading.Thread(target=worker) for _ in range(2)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=5)
    stamps.sort()
    assert len(stamps) == 6
    for a, b in zip(stamps, stamps[1:]):
        assert b - a >= 0.09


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
    start = time.monotonic()
    pacer.acquire()
    assert time.monotonic() - start >= 0.25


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
            order.append("background")

    bg = threading.Thread(target=background)
    bg.start()
    time.sleep(0.03)  # le thread de fond attend deja
    pacer.acquire(interactive=True)
    with lock:
        order.append("interactive")
    bg.join(timeout=3)
    assert order == ["interactive", "background"]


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
    start = time.monotonic()
    pacer.acquire()  # ne doit pas rester bloque par l'attente annulee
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
