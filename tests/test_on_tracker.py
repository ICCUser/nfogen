"""Fichier local deja present sur le tracker : taille exacte (nfogen/on_tracker.py)."""
from __future__ import annotations

from nfogen.on_tracker import find_on_tracker
from nfogen.torznab_client import TorznabRelease


def _r(title: str, size):
    return TorznabRelease(title=title, guid=f"g-{title}", link="l", size=size, infohash=f"h-{title}")


def test_find_on_tracker_exact():
    assert find_on_tracker(4_500_000_123, [_r("A", 1), _r("B", 4_500_000_123)]).title == "B"


def test_find_on_tracker_off_by_one_byte():
    assert find_on_tracker(4_500_000_123, [_r("A", 4_500_000_124), _r("B", 4_500_000_122)]) is None


def test_find_on_tracker_first_of_equal_sizes():
    assert find_on_tracker(10, [_r("A", 10), _r("B", 10)]).title == "A"


def test_find_on_tracker_zero_size():
    assert find_on_tracker(0, [_r("A", 0)]) is None


def test_find_on_tracker_none_size():
    assert find_on_tracker(None, [_r("A", None)]) is None
    assert find_on_tracker(10, [_r("A", None)]) is None
