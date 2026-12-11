import pytest

from nfogen.transfer_rate import TransferMeter

MB = 1024 * 1024


class FakeClock:
    def __init__(self) -> None:
        self.t = 100.0

    def __call__(self) -> float:
        return self.t


def test_no_rate_before_one_second():
    clock = FakeClock()
    meter = TransferMeter(clock=clock)
    first = meter.update(0, 1000 * MB)
    assert first == {"bytes_done": 0, "bytes_total": 1000 * MB, "rate_bps": None, "eta_seconds": None}
    clock.t += 0.5
    assert meter.update(50 * MB, 1000 * MB)["rate_bps"] is None


def test_constant_rate_and_eta():
    clock = FakeClock()
    meter = TransferMeter(clock=clock)
    for i in range(0, 4):
        stats = meter.update(i * 100 * MB, 1000 * MB)
        clock.t += 1.0
    assert stats["rate_bps"] == pytest.approx(100 * MB)
    assert stats["eta_seconds"] == pytest.approx(7.0)


def test_rate_uses_sliding_window():
    clock = FakeClock()
    meter = TransferMeter(window=5.0, clock=clock)
    done = 0
    for _ in range(10):  # 10 s a 10 Mo/s
        meter.update(done, 10_000 * MB)
        done += 10 * MB
        clock.t += 1.0
    for _ in range(6):  # puis 6 s a 100 Mo/s
        stats = meter.update(done, 10_000 * MB)
        done += 100 * MB
        clock.t += 1.0
    assert stats["rate_bps"] == pytest.approx(100 * MB)


def test_backwards_progress_resets():
    clock = FakeClock()
    meter = TransferMeter(clock=clock)
    meter.update(0, 100 * MB)
    clock.t += 2
    meter.update(80 * MB, 100 * MB)
    clock.t += 0.5
    stats = meter.update(10 * MB, 100 * MB)
    assert stats["rate_bps"] is None and stats["bytes_done"] == 10 * MB


def test_zero_rate_and_zero_total_give_no_eta():
    clock = FakeClock()
    meter = TransferMeter(clock=clock)
    meter.update(10 * MB, 100 * MB)
    clock.t += 2
    stats = meter.update(10 * MB, 100 * MB)
    assert stats["rate_bps"] is None and stats["eta_seconds"] is None
    empty = TransferMeter(clock=clock)
    empty.update(0, 0)
    clock.t += 2
    assert empty.update(0, 0)["eta_seconds"] is None


def test_finished_copy_has_zero_eta():
    clock = FakeClock()
    meter = TransferMeter(clock=clock)
    meter.update(0, 100 * MB)
    clock.t += 2
    stats = meter.update(100 * MB, 100 * MB)
    assert stats["eta_seconds"] == 0.0
