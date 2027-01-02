"""The Stop button stays reachable while Codex works on a long answer.

placeStop in chat-activity.js moves the one Stop button into the running step list's heading. The exchange around that
heading grows with every step and every word of the answer, and the chat area scrolls it past. The stylesheets keep the
running block at the top of the chat, and an open list scrolls inside a limited height. The first test reads the page
as text, as the other page tests do. The second runs renderActivity in the Node harness of test_web_ui_repairs.py and
checks where the rebuilt list stands. browser_stop.cjs presses the button in a real page.
"""
from pathlib import Path
import re
import shutil
import unittest

from test_web_ui_repairs import run_js

ASSETS = Path(__file__).resolve().parents[1] / "web" / "assets"
COMMENT = re.compile(r"/\*.*?\*/", re.DOTALL)
# Every stylesheet the chat page loads, in load order (the page's own styles come after them).
PAGE_SHEETS = ("chat.css", "chat-messages.css", "chat-helpers.css", "chat-dialogs.css", "chat-accounts.css",
               "studio.css", "terminal.css")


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


class StopInViewTests(unittest.TestCase):
    def setUp(self):
        self.sheets = {name: (ASSETS / name).read_text(encoding="utf-8") for name in PAGE_SHEETS}
        self.activity = (ASSETS / "chat-activity.js").read_text(encoding="utf-8")

    def test_stop_stays_in_view_while_the_answer_grows(self):
        # One table of like cases: the chat area is what scrolls, the closed running heading holds its place at the
        # top of that scroll on a background of its own, its open list is bounded, and a finished one is not pinned.
        cases = (
            # (the stylesheet, the condition, the selector, the declaration, what it must say)
            ("chat.css", "", ".messages", "overflow-y", "auto"),
            ("chat-accounts.css", "", ".activity.running", "position", "sticky"),
            ("chat-accounts.css", "", ".activity.running", "top", "0"),
            ("chat-accounts.css", "", ".activity.running", "z-index", "2"),
            ("chat-accounts.css", "", ".activity.running", "background", "var(--bg)"),
            ("chat-accounts.css", "", ".pending:has(> .stop-button)", "position", "sticky"),
            ("chat-accounts.css", "", ".activity.running > .activity-steps", "max-height", "40vh"),
            ("chat-accounts.css", "", ".activity.running > .activity-steps", "overflow-y", "auto"),
            # A finished list keeps its plain place above the answer.
            ("chat-accounts.css", "", ".activity.worked", "position", None),
        )
        for name, condition, selector, property, wanted in cases:
            with self.subTest(selector=selector, declaration=property):
                self.assertEqual(declaration(self.sheets[name], condition, selector, property), wanted)
        # Only the running block or its waiting line sticks in the page's stylesheets.
        stuck = {selector.strip()
                 for sheet in self.sheets.values()
                 for _, selectors, body in rules(sheet)
                 if re.search(r"position\s*:\s*sticky", body)
                 for selector in selectors.split(",")}
        self.assertEqual(stuck, {".activity.running", ".pending:has(> .stop-button)"})
        # The script side of the promise: renderActivity puts the running class on the block while the exchange runs,
        # and placeStop keeps the button in the heading.
        self.assertIn('block.classList.toggle("running", running);', self.activity)
        self.assertIn('const line = active ? [$("activity"), $("pending")].find(node => node && !node.hidden) : null;',
                      self.activity)
        self.assertIn("target.firstElementChild.after(stopButton);", self.activity)


@unittest.skipUnless(shutil.which("node"), "node is not installed here")
class StopOpenListTests(unittest.TestCase):
    """renderActivity builds the running list anew on each draw."""

    def test_a_redraw_keeps_the_place_in_the_open_list(self):
        result = run_js(r"""
const ctx = createDom(["messages"]);
loadAssets(ctx, ["vendor/marked.umd.js", "markdown.js", "chat-core.js", "chat-connection.js", "chat-thread.js",
                 "chat-activity.js", "chat-helpers.js", "chat-settings.js", "chat-settings_parts.js",
                 "chat-connections.js", "chat-connections_parts.js", "chat-compose.js", "chat-commands.js",
                 "chat-select.js", "chat-unread.js", "chat-shell.js"]);
vm.runInContext(`
  const out = {};
  state.id = "open-chat";
  state.task = { task_id: "open-chat", status: "running", turns: [] };
  state.activity = {
    id: "open-chat", turnId: "t1", seq: 1,
    steps: new Map([[0, { index: 0, kind: "command", text: "ls", status: "done", duration_ms: 500 }]]),
    partial: "", running: true, startedAt: null, loaded: true, loading: false, expanded: true, open: new Set(),
  };
  // The harness's remove() leaves a child in its parent, so drop the older lists here: only the newest one stays.
  const list = () => {
    const block = $("activity");
    const newest = block.querySelectorAll(".activity-steps").at(-1);
    block.children.splice(0, block.children.length, newest);
    return newest;
  };
  renderActivity();
  // A reader who scrolled up stays there; a list at its end follows the newest step (the new list is 100 high).
  Object.assign(list(), { scrollHeight: 500, scrollTop: 50 });
  renderActivity();
  out.up = list().scrollTop;
  Object.assign(list(), { scrollHeight: 500, scrollTop: 400 });
  renderActivity();
  out.end = list().scrollTop;
  console.log(JSON.stringify({ out }));
`, ctx);
""")
        self.assertEqual(result["out"]["up"], 50)
        self.assertEqual(result["out"]["end"], 100)


if __name__ == "__main__":
    unittest.main()
