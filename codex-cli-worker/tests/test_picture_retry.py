"""A picture that failed to load once is asked for again: only the worker's 410 or 404 says it is gone.

The page script is the one a browser runs, so this test reads it in a stubbed page (node:vm) with the runner of
test_web_ui_repairs.py: one invented picture, one failed load for each answer of the worker, and then how often the
picture was asked for again and whether the figure still holds it.
"""
import json
import shutil
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_web_ui_repairs import run_js  # The runner stays in the first file.

# The answers of the worker for one case go in place of __ANSWERS__ as JSON: a list of status numbers and "throw".
SCRIPT = r"""
const ctx = createDom();
ctx.__answers = __ANSWERS__;
loadAssets(ctx, ["vendor/marked.umd.js", "markdown.js", "chat-core.js", "chat-connection.js", "chat-thread.js",
  "chat-activity.js", "chat-helpers.js", "chat-settings.js", "chat-settings_parts.js"]);
(async () => {
  await vm.runInContext(`
    (async () => {
      let answer;
      fetch = async () => {
        if (answer === "throw") throw new Error("lost connection");
        return { status: answer };
      };
      const picture = { attachment_id: "a".repeat(32), kind: "image", name: "sheep.png", size: 2048 };
      const figure = renderAttachments("t1", [picture]).children[0];
      const img = figure.querySelector(".attachment-image");
      let reloads = 0;
      for (answer of globalThis.__answers) {
        const was = img.src;
        await img.onerror();
        if (img.src !== was) reloads += 1;  // A fresh address makes the browser load the picture again.
      }
      globalThis.__out = {
        reloads,
        pictureStays: Boolean(figure.querySelector(".attachment-image")),
        saysGone: Boolean(figure.querySelector(".attachment-missing")),
      };
    })()
  `, ctx);
  console.log(JSON.stringify(ctx.__out));
})();
"""

# Like cases in one table: the worker's answer after each failed load, how often the picture is asked for again, and
# whether the page says that it is gone.
CASES = (
    ("the daily cleanup removed the upload", (410,), 0, True),
    ("the picture is there", (200,), 1, False),
    ("the worker is still starting", (503,), 1, False),
    ("the file is not there", (404,), 0, True),
    ("no answer at all", ("throw",), 1, False),
    ("a failure first, then the 410", ("throw", 410), 1, True),
)
# Far more failed loads than a page should ever ask again for.
MANY = 50


@unittest.skipUnless(shutil.which("node"), "node is not installed here")
class PictureRetryTests(unittest.TestCase):
    """Only a 410 or a 404 takes the picture out of the chat; every other failure asks for it again."""

    def failed_loads(self, answers) -> dict:
        """Let the picture fail once for each answer and return what the figure holds after that."""
        return run_js(SCRIPT.replace("__ANSWERS__", json.dumps(answers)))

    def test_only_the_worker_says_the_picture_is_gone(self):
        # No subTest here: a case that fails must fail this test, and each message names its case.
        for name, answers, reloads, gone in CASES:
            result = self.failed_loads(answers)
            self.assertEqual(result, {"reloads": reloads, "pictureStays": not gone, "saysGone": gone}, name)

    def test_a_picture_that_never_loads_is_not_asked_for_without_end(self):
        result = self.failed_loads((503,) * MANY)
        self.assertGreater(result["reloads"], 0)
        self.assertLess(result["reloads"], MANY)
        self.assertTrue(result["pictureStays"])
        self.assertFalse(result["saysGone"])


if __name__ == "__main__":
    unittest.main()
