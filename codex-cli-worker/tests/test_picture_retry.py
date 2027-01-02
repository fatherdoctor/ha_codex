"""A picture that failed to load once is asked for again: only the worker's 410 says it is gone.

The page script is the one a browser runs, so this test reads it in a stubbed page (node:vm) with the runner of
test_web_ui_repairs.py: one invented picture, the answers the worker gives for each case in order, more failed loads
than the page asks for again, and then what the figure holds, how often the picture was asked for again, and its last
address.
"""
import json
import re
import shutil
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_web_ui_repairs import ASSETS, run_js  # The runner and the assets folder stay in the first file.

ADDRESS = "tasks/t1/attachments/" + "a" * 32
REMOVED = "Attachment removed after 7 days."
# PICTURE_TRIES in chat-thread.js, read from the page itself, so that the bound and this test cannot drift apart.
THREAD = (ASSETS / "chat-thread.js").read_text(encoding="utf-8")
bound = re.search(r"^const PICTURE_TRIES = (\d+);$", THREAD, re.MULTILINE)
assert bound is not None, "chat-thread.js holds no PICTURE_TRIES"
TRIES = int(bound[1])
# The test hands the picture more failed loads than the page asks for again, so the bound itself is proved.
LOADS = TRIES + 2

# The answers of the worker for one case go in place of __ANSWER__ as JSON: a list of status numbers and "throw",
# and __LOADS__ is how many failed loads the page gets.
SCRIPT = r"""
const ctx = createDom();
ctx.__answer = __ANSWER__;
loadAssets(ctx, ["vendor/marked.umd.js", "markdown.js", "chat-core.js", "chat-connection.js", "chat-thread.js",
  "chat-activity.js", "chat-helpers.js", "chat-settings.js", "chat-settings_parts.js"]);
(async () => {
  await vm.runInContext(`
    (async () => {
      const answers = globalThis.__answer;
      let calls = 0;
      fetch = async () => {
        // The answers in order, one for each failed load; the last of them stays while the tries go on.
        const answer = answers[calls] ?? answers[answers.length - 1];
        calls += 1;
        if (answer === "throw") throw new Error("lost connection");
        return { status: answer };
      };
      const picture = { attachment_id: "a".repeat(32), kind: "image", name: "sheep.png", size: 2048 };
      const figure = renderAttachments("t1", [picture]).children[0];
      const img = figure.querySelectorAll(".attachment-image")[0];
      const shown = () => (figure.querySelector(".attachment-missing") || {}).textContent || "";
      const before = img.src;
      let reloads = 0;
      for (let i = 0; i < __LOADS__; i++) {  // More failed loads than the page asks for again, so the bound is proved.
        const was = img.src;
        await img.onerror();
        // One ask for the picture again is one fresh address; a failure the page lets go changes nothing.
        if (img.src !== was) reloads += 1;
      }
      globalThis.__out = { before, last: img.src, reloads, line: shown() };
    })()
  `, ctx);
  console.log(JSON.stringify(ctx.__out));
})();
"""

# Like cases in one table: what the worker answers, one answer per failed load, then how often the picture is asked
# for again and the line the figure holds.
CASES = (
    ("the daily cleanup removed the upload", (410,), 0, REMOVED),
    ("the picture is there", (200,), TRIES, ""),
    ("the worker is still starting", (503,), TRIES, ""),
    ("another word for a file that is gone", (404,), TRIES, ""),
    ("no answer at all", ("throw",), TRIES, ""),
    # One failure that says nothing, then the 410: the picture is asked for again first, and the 410 still ends it.
    ("a failure first, then the 410", ("throw", 410), 1, REMOVED),
    ("the picture is there after one failure", ("throw", 200), TRIES, ""),
)


@unittest.skipUnless(shutil.which("node"), "node is not installed here")
class PictureRetryTests(unittest.TestCase):
    """Only a 410 takes the picture out of the chat; every other failure asks for it again."""

    def test_only_a_410_says_the_picture_is_gone(self):
        # No subTest here: a case that fails must fail this test, and each message names its case.
        for name, answers, reloads, line in CASES:
            script = SCRIPT.replace("__ANSWER__", json.dumps(answers)).replace("__LOADS__", str(LOADS))
            result = run_js(script)
            expected = f"{name}: {result}"
            self.assertEqual(result["before"], ADDRESS, expected)
            self.assertEqual(result["reloads"], reloads, expected)
            self.assertEqual(result["line"], line, expected)
            # Every ask for the picture again is a fresh address, so a failure the browser held is not asked twice.
            self.assertEqual(result["last"], ADDRESS + (f"?try={reloads}" if reloads else ""), expected)


if __name__ == "__main__":
    unittest.main()