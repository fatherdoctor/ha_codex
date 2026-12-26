"""The message box has one button that makes it tall and small again, and no drag handle.

This test reads the page files. How the box behaves on a phone with the keyboard open, where the list of messages stays
and what Send does are checked in a real browser by checkTallBox in browser_keyboard.cjs, which browser_smoke.cjs runs.
"""
from html.parser import HTMLParser
from pathlib import Path
import re
import unittest

WEB = Path(__file__).resolve().parents[1] / "web"


class ComposerButtons(HTMLParser):
    """The buttons in the form of the message box."""

    def __init__(self):
        super().__init__()
        self.inside = False
        self.buttons = []

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == "form":
            self.inside = attrs.get("id") == "composer"
        elif tag == "button" and self.inside:
            self.buttons.append(attrs)

    def handle_endtag(self, tag):
        if tag == "form":
            self.inside = False


class MessageBoxTests(unittest.TestCase):
    def test_one_named_button_sizes_the_box(self):
        page = ComposerButtons()
        page.feed((WEB / "index.html").read_text(encoding="utf-8"))
        sizing = [button for button in page.buttons if button.get("aria-controls") == "message"]
        self.assertEqual(len(sizing), 1)
        self.assertEqual(sizing[0].get("type"), "button", "a press must not send the message")
        self.assertTrue(sizing[0].get("aria-label"))
        script = (WEB / "assets" / "chat-compose.js").read_text(encoding="utf-8")
        self.assertIn(f'$("{sizing[0]["id"]}").onclick', script)

    def test_the_box_has_no_drag_handle(self):
        styles = "".join((WEB / "assets" / name).read_text(encoding="utf-8")
                         for name in ("chat.css", "chat-messages.css", "chat-dialogs.css", "chat-accounts.css", "studio.css"))
        rules = re.findall(r"#message\s*\{([^}]*)\}", styles)
        self.assertEqual(re.findall(r"resize:\s*(\w+)", " ".join(rules)), ["none"])


if __name__ == "__main__":
    unittest.main()
