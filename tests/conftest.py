"""Isolation des tests : jamais de base reelle ni de fichiers JSON legacy.

Le bloc module s'execute avant tout import de `nfogen` (pytest charge
conftest.py avant les modules de test).
"""
import os
import tempfile

os.environ["NFOGEN_DATA_DIR"] = tempfile.mkdtemp(prefix="nfogen-test-")
for _var in (
    "NFOGEN_GAPSCAN_CONFIG_FILE",
    "NFOGEN_GAPSCAN_RESULTS_FILE",
    "NFOGEN_LIBRARY_INVENTORY_FILE",
    "NFOGEN_UPLOAD_HISTORY_FILE",
):
    os.environ.pop(_var, None)

import pytest  # noqa: E402

from nfogen import db  # noqa: E402


@pytest.fixture(autouse=True)
def _isolated_data_dir(tmp_path, monkeypatch):
    monkeypatch.setenv("NFOGEN_DATA_DIR", str(tmp_path / "data"))
    db.reset_for_tests()
    yield
    db.reset_for_tests()
