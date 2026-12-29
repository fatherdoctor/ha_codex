"""Tests for approval confirmation wording and Home Assistant MCP argument validation."""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

WORKER = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(WORKER))

import approval_words  # noqa: E402


class ApprovalWordsTests(unittest.TestCase):
    """Non-dict tool parameters fall back to generic tool words."""

    def test_falsy_non_dict_params_or_data_fall_back(self) -> None:
        for bad in ([], False, 0, ""):
            with self.subTest(bad=bad):
                self.assertIsNone(approval_words._hass_mcp_confirmation(
                    "entity_action", {"entity_id": "light.desk_lamp", "action": "on", "params": bad}
                ))
                self.assertIsNone(approval_words._hass_mcp_confirmation(
                    "call_service_tool", {"domain": "light", "service": "turn_on", "data": bad}
                ))


if __name__ == "__main__":
    unittest.main()
