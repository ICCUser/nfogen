"""Isolation des tests : jamais de base reelle ni de fichiers JSON legacy.

Le bloc module s'execute avant tout import de `nfogen` (pytest charge
conftest.py avant les modules de test).
"""
import os
import sys
import tempfile
import time

os.environ["NFOGEN_DATA_DIR"] = tempfile.mkdtemp(prefix="nfogen-test-")
for _var in (
    "NFOGEN_GAPSCAN_CONFIG_FILE",
    "NFOGEN_GAPSCAN_RESULTS_FILE",
    "NFOGEN_LIBRARY_INVENTORY_FILE",
    "NFOGEN_UPLOAD_HISTORY_FILE",
):
    os.environ.pop(_var, None)

import pytest  # noqa: E402

from nfogen import db, mediainfo_cache, task_manager, tracker_pacer  # noqa: E402


def _wait_for_background_scan(timeout: float = 10.0) -> None:
    """Un scan GapScan de fond (thread daemon) sauvegarde ses resultats en
    base : fermer sa connexion depuis un autre thread pendant ce temps fait
    planter SQLite. On attend donc la fin du scan avant de reinitialiser."""
    runner = sys.modules.get("nfogen.gapscan_runner")
    if runner is None:
        return
    deadline = time.monotonic() + timeout
    while runner.status()["state"] == "running":
        if time.monotonic() >= deadline:
            pytest.fail("un scan GapScan de fond ne s'est pas termine apres le test")
        time.sleep(0.01)


def _reset_dashboard() -> None:
    try:
        from nfogen import dashboard
    except ImportError:  # extra gapscan absent
        return
    dashboard.reset_for_tests()


@pytest.fixture(autouse=True)
def _isolated_data_dir(tmp_path, monkeypatch):
    monkeypatch.setenv("NFOGEN_DATA_DIR", str(tmp_path / "data"))
    db.reset_for_tests()
    tracker_pacer.reset_for_tests()
    task_manager.reset_for_tests()
    mediainfo_cache.reset_for_tests()
    _reset_dashboard()
    yield
    _wait_for_background_scan()
    db.reset_for_tests()
    tracker_pacer.reset_for_tests()
    task_manager.reset_for_tests()
    mediainfo_cache.reset_for_tests()
    _reset_dashboard()
