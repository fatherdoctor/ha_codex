"""The settings button rule leaves icon, subtle, settings toggle and permission option buttons alone.

That no element or style rule uses a class removed in 0.4.0 is checked in a real browser by browser_unused_styles.cjs.
"""
from pathlib import Path
import unittest

WEB = Path(__file__).resolve().parents[1] / "web"


class UnusedStylesTest(unittest.TestCase):
    def test_settings_button_rule_keeps_its_other_exceptions(self):
        # The settings button rule named text-button among the buttons it leaves alone; the others stay.
        text = (WEB / "assets" / "chat-dialogs.css").read_text(encoding="utf-8")
        self.assertIn(":is(#settings, .studio-sheet) button:not(.icon, .subtle, .settings-toggle, .permission-option) {", text)


if __name__ == "__main__":
    unittest.main()
