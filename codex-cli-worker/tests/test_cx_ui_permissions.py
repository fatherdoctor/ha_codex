"""The texts of the Permissions window."""
import unittest
from pathlib import Path

WEB = Path(__file__).resolve().parents[1] / "web"


class ModeWordsTests(unittest.TestCase):
    """The Permissions window: the text of each mode button, as the page shows it."""

    def test_each_mode_names_what_it_does(self):
        html = (WEB / "index.html").read_text(encoding="utf-8")
        # The whole text of each button, so a mode that stops naming a folder is red, and so is a mode with no
        # text at all. Ask for approval names the three folders a command may write in without a request, the
        # writable roots of the default sandbox in server.py (SHARE_ROOT, MEDIA_ROOT, ADDON_CONFIG_ROOT).
        cases = (
            ("default", "Edits Home Assistant's files, /share, /media and /addon_config, the app's own folder. "
                        "Asks before anything else."),
            ("auto-review", "Codex's own reviewer decides. It does not ask you."),
            ("read-only", "Looks at everything. Asks before every change."),
            ("full-access", "Off. An administrator can turn it on in Settings."),
        )
        for mode, text in cases:
            with self.subTest(mode=mode):
                button = html.split(f'data-mode="{mode}"', 1)[1].split("</button>", 1)[0]
                # The full-access span carries an id of its own, so the text is taken after the first ">".
                shown = button.split("<span", 1)[1].split(">", 1)[1].split("</span>", 1)[0]
                self.assertEqual(shown, text)
