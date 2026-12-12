from __future__ import annotations

import copy
import json
from pathlib import Path
from typing import Any

import pytest

from nfogen import rules

_PATH = Path(rules.__file__).parent / "profiles" / "c411" / "rules.json"


def _document() -> dict[str, Any]:
    return json.loads(_PATH.read_text(encoding="utf-8"))


def _slots_section() -> dict[str, Any]:
    return _document()["video"]["slots"]


def test_c411_declares_28_slots():
    section = _slots_section()
    codes = [s["code"] for s in section["slots"]]
    assert len(codes) == 28 and len(set(codes)) == 28
    assert sum(1 for s in section["slots"] if s["profile"] == "pure") == 7
    assert sum(1 for s in section["slots"] if s["profile"] == "hcopt") == 12
    assert sum(1 for s in section["slots"] if s["profile"] == "opti") == 7
    assert sum(1 for s in section["slots"] if s["profile"] == "compat") == 2


def test_main_slots_exist():
    section = _slots_section()
    assert set(section["main_slots"]) <= {s["code"] for s in section["slots"]}
    assert set(section["main_slots"]) == {"COMPAT-01", "OPTI-1080-SDR-BD", "HCOPT-2160-WR-H265-HDR"}


def test_every_slot_references_known_order_and_profile():
    section = _slots_section()
    for s in section["slots"]:
        assert s["source_order"] in section["source_orders"]
        assert s["profile"] in section["profiles"]


def test_c411_profile_with_slots_passes_schema():
    rules.validate_rules_document(_document())


def test_schema_rejects_unknown_slot_key():
    doc = copy.deepcopy(_document())
    doc["video"]["slots"]["slots"][0]["famille"] = ["remux"]
    with pytest.raises(ValueError):
        rules.validate_rules_document(doc)
