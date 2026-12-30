// Run the composer checks with web_fixture.py serving a fresh preview.
const assert = require("node:assert/strict");
const { mkdir } = require("node:fs/promises");
const os = require("node:os");
const path = require("node:path");
const { chromium } = require("playwright");

async function main() {
  const output = process.env.CODEX_CHAT_QA_DIR || path.join(os.tmpdir(), "codex-chat-qa");
  await mkdir(output, { recursive: true });
  const browser = await chromium.launch();
  const errors = [];
  try {
    await require("./browser_drafts.cjs")(browser, errors);
    await require("./browser_draft_keep.cjs")(browser, output, errors);
    assert.deepEqual(errors, []);
  } finally {
    await browser.close();
  }
}

main().catch((error) => {
  console.error(error);
  process.exitCode = 1;
});
