"""On a narrow phone the resize arrow stays off the typing field, and the actions sheet stays on the screen.

This test reads the stylesheets: chat-messages.css holds the arrow (#message-size) and the field beside it, chat.css
holds the actions sheet of one chat (chat-shell.js makes it a sheet at max-width: 700px), and chat-accounts.css makes
every button at least 44 px wide for a finger. browser_phone_list.cjs and checkTallBox in browser_keyboard.cjs check
what a finger sees in a real browser.
"""
from pathlib import Path
import re
import unittest

ASSETS = Path(__file__).resolve().parents[1] / "web" / "assets"
COMMENT = re.compile(r"/\*.*?\*/", re.DOTALL)
# The sheet stops 24 px short of the part above an open keyboard, as the model panel of studio.css does.
SHEET_LIMIT = "calc(var(--visible-height, 100dvh) - 24px)"


def rules(text):
    """(condition, selector, body) for every rule of a stylesheet, in the order the file holds them.

    The condition is the @media the rule stands in, or "" for a rule of the page itself.
    """
    plain = COMMENT.sub("", text)
    stack = []  # one (name, the index just after its "{") for every block left open
    head = 0
    for index, char in enumerate(plain):
        if char == "{":
            stack.append((plain[head:index].strip(), index + 1))
            head = index + 1
        elif char == "}":
            if not stack:
                head = index + 1
                continue
            name, body_at = stack.pop()
            head = index + 1
            if name.startswith("@"):
                continue
            condition = " and ".join(
                frame[0][len("@media"):].strip() for frame in stack if frame[0].startswith("@media")
            )
            yield condition, name, plain[body_at:index]


def declaration(stylesheet, condition, selector, name):
    """The value of one declaration, or None when no rule of that condition names that selector."""
    for found, selectors, body in rules(stylesheet):
        if found != condition or selector not in [part.strip() for part in selectors.split(",")]:
            continue
        hit = re.search(rf"(?:^|;)\s*{re.escape(name)}\s*:\s*([^;]+)", body)
        if hit:
            return hit.group(1).strip()
    return None


class PhoneLayoutTests(unittest.TestCase):
    def setUp(self):
        self.messages = (ASSETS / "chat-messages.css").read_text(encoding="utf-8")
        self.chat = (ASSETS / "chat.css").read_text(encoding="utf-8")
        self.accounts = (ASSETS / "chat-accounts.css").read_text(encoding="utf-8")

    def px(self, stylesheet, condition, selector, name):
        """The pixel number of one declaration: the 34 of `width: calc(100% - 34px)`, the -10 of `right: -10px`.

        A rule that is not there fails the test where it is read, so a missing width is never read as a wide room.
        """
        where = f"{selector} in {condition or 'the page itself'}"
        value = declaration(stylesheet, condition, selector, name)
        self.assertIsNotNone(value, f"{where} has no {name} at all")
        numbers = re.findall(r"(-?\d+(?:\.\d+)?)px", value)
        self.assertTrue(numbers, f"{where} gives {value!r}, which is no number of pixels")
        return float(numbers[-1])

    def arrow_covers(self, condition):
        """The pixels of the typing field that the resize arrow covers, for the pointer this condition names."""
        arrow = self.px(self.messages, "", "#message-size", "width")
        if condition:
            # A finger makes every button at least this wide (chat-accounts.css).
            arrow = max(arrow, self.px(self.accounts, condition, "button", "min-width"))
        # The arrow hangs 10 px past the right edge of the row it stands above, so less of it reaches the field.
        overhang = -self.px(self.messages, "", "#message-size", "right")
        # The field gives up this much of the row's width for the arrow.
        room = self.px(self.messages, condition, "#composer > #message", "width")
        return arrow - overhang - room

    def test_a_narrow_phone_keeps_the_arrow_off_the_field_and_the_sheet_on_the_screen(self):
        # The arrow is 28 px wide for a mouse and 44 px for a finger, and it hangs 10 px past the right edge of the
        # row it stands above, so it needs 18 px of the field for a mouse and 34 px for a finger.
        cases = (
            # (the pointer, the pixels the field gives up, the pixels the arrow may cover of the field,
            #  the sheet's height limit, the sheet scrolls)
            ("(pointer: coarse)", 34, 0, SHEET_LIMIT, True),
            ("", 18, 0, SHEET_LIMIT, True),
        )
        for condition, room, allowed, limit, scrolls in cases:
            with self.subTest(pointer=condition or "a mouse"):
                where = f"the typing field in {condition or 'the page itself'}"
                self.assertEqual(
                    self.px(self.messages, condition, "#composer > #message", "width"),
                    room,
                    f"{where} does not give the arrow its {room} px",
                )
                covered = self.arrow_covers(condition)
                self.assertLessEqual(covered, allowed, f"the arrow covers {covered} px of the typing field")
                # The sheet is one rule of the page; chat-shell.js gives it the class on a phone.
                self.assertEqual(declaration(self.chat, "", ".chat-menu.sheet", "max-height"), limit)
                # Its bottom edge follows an open keyboard too, or the last rows stay under the keyboard.
                self.assertIn("--visible-height", declaration(self.chat, "", ".chat-menu.sheet", "inset") or "")
                self.assertEqual(
                    declaration(self.chat, "", ".chat-menu.sheet", "overflow-y") in ("auto", "scroll"),
                    scrolls,
                )


if __name__ == "__main__":
    unittest.main()