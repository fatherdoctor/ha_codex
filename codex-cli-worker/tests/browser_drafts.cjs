// The typed text of each chat stays over a reload of the tab, until it is sent or emptied. A full or blocked storage
// changes nothing else. Run with tests/web_fixture.py serving the page; every text is synthetic and no message
// reaches the worker. browser_smoke.cjs runs this file; it also runs alone.
const assert = require("node:assert/strict");

const BASE = "http://127.0.0.1:9137/preview/";
const [CHAT, OTHER] = ["preview-02", "preview-03"];
const TEXT = "Which invented lights are on?\nAnd the porch?";
const OTHER_TEXT = "Another invented question";

const box = (page) => page.locator("#message");
/** Open a chat, or a new one for null, and wait until it is loaded. */
const open = async (page, id) => {
  await page.evaluate((chat) => selectChat(chat), id);
  await page.waitForFunction((chat) => state.id === chat && !state.loading, id);
};
/** Send the text in the box; the answer of the worker is mocked in openPage(). */
const send = async (page) => {
  await page.waitForFunction(() => !document.getElementById("send").disabled);
  await page.locator("#send").click();
  await page.waitForFunction(() => !state.busy && !document.getElementById("message").value);
};

// What happens to the typed text before the reload, and what the box shows after it.
const RELOADS = [
  { name: "a saved chat", chat: CHAT, left: TEXT },
  { name: "a new chat", chat: null, left: TEXT },
  { name: "emptied", chat: CHAT, act: (page) => box(page).fill(""), left: "" },
  { name: "sent", chat: CHAT, act: send, left: "" },
];

// Storage that refuses to work, set up before the page loads.
const REFUSALS = [
  { name: "full", setup: () => {
    const setItem = Storage.prototype.setItem;
    Storage.prototype.setItem = function (...args) {
      if (this === window.sessionStorage) throw new DOMException("full", "QuotaExceededError");
      return setItem.apply(this, args);
    };
  } },
  { name: "blocked", setup: () => Object.defineProperty(window, "sessionStorage", {
    get() { throw new DOMException("blocked", "SecurityError"); },
  }) },
];

/** Open the page in a new browser context, with the answer to a sent message mocked. */
async function openPage(browser, errors, setup) {
  const context = await browser.newContext({ viewport: { width: 1280, height: 844 } });
  const page = await context.newPage();
  page.on("pageerror", (error) => errors.push(error.message));
  if (setup) await page.addInitScript(setup);
  await page.route("**/preview/tasks/*/continue", (route) =>
    route.fulfill({ json: { ok: true, task_id: CHAT, status: "in_queue" } }));
  await page.goto(BASE);
  await page.waitForFunction(() => state.catalog && state.chats.length);
  return { context, page };
}

async function testDrafts(browser, errors) {
  for (const { name, chat, act, left } of RELOADS) {
    const { context, page } = await openPage(browser, errors);
    await open(page, OTHER);
    await box(page).fill(OTHER_TEXT);
    await open(page, chat);
    await box(page).fill(TEXT);
    if (act) await act(page);
    await page.reload();
    await page.waitForFunction((id) => state.id === id && !state.loading, chat);
    assert.equal(await box(page).inputValue(), left, name);
    await open(page, OTHER);
    assert.equal(await box(page).inputValue(), OTHER_TEXT, `${name}: the other chat keeps its own text`);
    await context.close();
  }
  for (const { name, setup } of REFUSALS) {
    const { context, page } = await openPage(browser, errors, setup);
    await open(page, CHAT);
    await box(page).fill(TEXT);
    await open(page, OTHER);
    assert.equal(await box(page).inputValue(), "", `${name}: the other chat is empty`);
    await open(page, CHAT);
    assert.equal(await box(page).inputValue(), TEXT, `${name}: the text stays on the page`);
    await send(page);
    await context.close();
  }
  console.log("PASS: a typed text stays over a reload until it is sent or emptied, also beside a full or blocked storage");
}

module.exports = testDrafts;

if (require.main === module) {
  const { chromium } = require("playwright");
  (async () => {
    const browser = await chromium.launch();
    const errors = [];
    try {
      await testDrafts(browser, errors);
      assert.deepEqual(errors, []);
    } finally {
      await browser.close();
    }
  })().catch((error) => {
    console.error(error);
    process.exit(1);
  });
}
