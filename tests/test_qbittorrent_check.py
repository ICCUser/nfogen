"""Fin de verification d'un torrent ajoute a qBittorrent (nfogen/qbittorrent_check.py),
etats qBittorrent 4 et 5."""
from __future__ import annotations

import threading

import pytest

from nfogen.qbittorrent_check import wait_for_check


class FakeQB:
    def __init__(self, *snapshots):
        self._snapshots = list(snapshots)

    def list_torrents(self):
        snap = self._snapshots.pop(0) if len(self._snapshots) > 1 else self._snapshots[0]
        return [{"hash": "abc", **snap}] if snap else []


def _wait(*snapshots):
    return wait_for_check(FakeQB(*snapshots), "abc", threading.Event(), timeout=1.0, poll=0.001)


@pytest.mark.parametrize("state", ["pausedUP", "stoppedUP", "queuedUP", "checkedUP",
                                   "stalledUP", "uploading", "forcedUP"])
def test_complete_states(state):
    assert _wait({"state": state, "progress": 1.0}) == "complete"


@pytest.mark.parametrize("state", ["pausedDL", "stoppedDL", "missingFiles", "error",
                                   "downloading", "stalledDL", "forcedDL"])
def test_mismatch_states(state):
    assert _wait({"state": state, "progress": 0.4}) == "mismatch"


def test_waits_while_checking():
    snapshots = (
        None, {"state": "checkingUP", "progress": 0.5}, {"state": "checkingResumeData", "progress": 0.0},
        {"state": "stoppedUP", "progress": 1.0},
    )
    assert _wait(*snapshots) == "complete"


def test_complete_state_below_100_is_mismatch():
    assert _wait({"state": "stoppedUP", "progress": 0.98}) == "mismatch"


def test_timeout_while_checking():
    assert _wait({"state": "checkingUP", "progress": 0.1}) == "timeout"
