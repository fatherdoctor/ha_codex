"""Compatibility of names replaced on the original call module."""

from pathlib import Path
import sys
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import ha_call


def test_replaced_names_reach_moved_functions():
    row = {"entity_id": "light.example", "state": "on"}
    cases = (
        ("dims_to_zero", lambda body: True, lambda: ha_call.expected_state("light.turn_on", {}, "light.example"), "off"),
        ("note_entry", lambda row, expected: "sample", lambda: ha_call.readback_line([(row, "on")]), "Readback: sample."),
        ("MAX_APP_FIELD_CHARS", 2, lambda: ha_call.app_fields({"name": "abcd"}, ("name",)), {"name": "ab"}),
        ("MAX_CHANGED_REPORTED", 1, lambda: ha_call.changed_entities([row, row]), ["light.example"]),
    )
    for name, replacement, run, expected in cases:
        with patch.object(ha_call, name, replacement):
            assert run() == expected
