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

from nfogen import (  # noqa: E402
    arr_webhook,
    db,
    mediainfo_cache,
    mediainfo_scan_runner,
    task_manager,
    tracker_pacer,
)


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
    mediainfo_scan_runner.reset_for_tests()
    arr_webhook.reset_for_tests()
    _reset_dashboard()
    yield
    _wait_for_background_scan()
    mediainfo_scan_runner.reset_for_tests()
    arr_webhook.reset_for_tests()
    db.reset_for_tests()
    tracker_pacer.reset_for_tests()
    task_manager.reset_for_tests()
    mediainfo_cache.reset_for_tests()
    _reset_dashboard()


class FakeMediaInfoBackend:
    """Remplace les trois acces MediaInfo d'extract (`_parse_xml`,
    `_mediainfo_from_xml`, `_parse_text`) : aucune bibliotheque native,
    appels enregistres dans `calls` sous la forme (`"xml"|"text"`, vitesse)."""

    def __init__(self, monkeypatch, *, quick, full=None, quick_raises=False,
                 text="General\nComplete name : orig.mkv\n"):
        from nfogen import extract

        self.calls: list[tuple[str, float]] = []
        self.quick = quick
        self.full = full if full is not None else quick
        self.quick_raises = quick_raises
        self.text = text
        monkeypatch.setattr(extract, "_parse_xml", self._parse_xml)
        monkeypatch.setattr(extract, "_mediainfo_from_xml", self._from_xml)
        monkeypatch.setattr(extract, "_parse_text", self._parse_text)

    def _parse_xml(self, path, parse_speed):
        self.calls.append(("xml", parse_speed))
        if parse_speed == 0.5 and self.quick_raises:
            raise RuntimeError("analyse rapide instable sur ce fichier")
        return "<fake-quick/>" if parse_speed == 0.5 else "<fake-full/>"

    def _from_xml(self, xml):
        return self.quick if xml == "<fake-quick/>" else self.full

    def _parse_text(self, path, parse_speed, full):
        self.calls.append(("text", parse_speed))
        return self.text

    def speeds(self, kind):
        return [s for k, s in self.calls if k == kind]


@pytest.fixture
def fake_mediainfo(monkeypatch):
    """`fake_mediainfo(quick=..., full=..., quick_raises=..., text=...)`."""
    return lambda **kw: FakeMediaInfoBackend(monkeypatch, **kw)
