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

/** What the slot of an older page holds for a chat; that page shows it as text. */
const oldSlot = (page, id) => page.evaluate((key) =>
  [sessionStorage.getItem(key), localStorage.getItem(key)], `codex-draft:${id || ""}`);
/** Put a text in the slot of an older page, as that page does; with `shared` also in the copy that outlives the app. */
const seedOld = (page, id, text, shared = false) => page.evaluate(([key, value, both]) => {
  sessionStorage.setItem(key, value);
  if (both) localStorage.setItem(key, value);
}, [`codex-draft:${id || ""}`, text, shared]);

// A stored record as an earlier build wrote it, and a person's own text with the same field names.
const RECORD = JSON.stringify({ text: TEXT, revision: "", write: "m1-1-abc" });
const LOOKALIKE = JSON.stringify({ text: "An invented lamp", write: "soon" });

// Where a draft was made, and what the box shows after a reload and after the app closes. The slot of an older page
// stays free in every row, so that page never shows a stored record as text.
const OLD_PAGE = [
  { name: "typed on the old page", make: (page, id) => seedOld(page, id, TEXT), left: TEXT },
  { name: "typed on this page", make: (page) => box(page).fill(TEXT), typedHere: true, left: TEXT },
  { name: "an empty box", make: async () => {}, typedHere: true, left: "" },
  { name: "a record that an earlier build left in the old slot",
    make: (page, id) => seedOld(page, id, RECORD, true), left: TEXT },
  { name: "a text typed on the old page that only looks like a record",
    make: (page, id) => seedOld(page, id, LOOKALIKE), left: LOOKALIKE },
  { name: "an empty record that an earlier build left in the old slot",
    make: (page, id) => seedOld(page, id, JSON.stringify({ text: "", revision: "", write: null })), left: "" },
  { name: "typed on this page, then another on the old page", make: async (page, id) => {
    await box(page).fill(TEXT);
    await seedOld(page, id, OTHER_TEXT);
  }, left: `${OTHER_TEXT}\n\n${TEXT}` },
];

// A draft in the slot of an older page whose storage has no room for the new slot; with `swap` there is room for one of
// the two, so the draft can still move.
const NO_ROOM = [
  { name: "no room for this window's own draft", where: "sessionStorage", value: TEXT },
  { name: "no room for the shared draft", where: "localStorage", value: RECORD },
  { name: "room for one copy of this window's own draft", where: "sessionStorage", value: TEXT, swap: true },
  { name: "room for one copy of the shared draft", where: "localStorage", value: RECORD, swap: true },
];
/** Refuse a new draft slot in one storage, before the page loads: always, or with `swap` while the old slot is taken. */
const refuseDrafts = (where, swap = false) => ({ content: `{
  const setItem = Storage.prototype.setItem;
  const prefix = "codex-draft-record:";
  Storage.prototype.setItem = function (key, value) {
    if (this === window.${where} && key.startsWith(prefix)
      && (!${swap} || this.getItem("codex-draft:" + key.slice(prefix.length)) !== null))
      throw new DOMException("full", "QuotaExceededError");
    return setItem.call(this, key, value);
  };
}` });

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
  for (const { name, make, typedHere, left } of OLD_PAGE) {
    for (const chat of [CHAT, null]) {
      const label = `${name}, ${chat || "a new chat"}`;
      const { context, page } = await openPage(browser, errors);
      await open(page, chat);
      await make(page, chat);
      if (typedHere) assert.deepEqual(await oldSlot(page, chat), [null, null], `${label}: the old slot stays free`);
      await page.reload();
      await page.waitForFunction((id) => state.id === id && !state.loading, chat);
      assert.equal(await box(page).inputValue(), left, `${label}: after a reload`);
      assert.deepEqual(await oldSlot(page, chat), [null, null], `${label}: the old slot is free after a reload`);
      await page.close();
      const again = await context.newPage();
      again.on("pageerror", (error) => errors.push(error.message));
      await again.goto(BASE);
      await again.waitForFunction(() => state.catalog && state.chats.length);
      await open(again, chat);
      assert.equal(await box(again).inputValue(), left, `${label}: after the app closes`);
      assert.deepEqual(await oldSlot(again, chat), [null, null], `${label}: the old slot is free in a new window`);
      await context.close();
    }
  }
  for (const { name, where, value, swap } of NO_ROOM) {
    for (const next of ["", OTHER_TEXT]) {
      const { context, page } = await openPage(browser, errors, refuseDrafts(where, swap));
      await page.evaluate(([storage, key, text]) => window[storage].setItem(key, text), [where, `codex-draft:${CHAT}`, value]);
      await page.reload();
      await page.waitForFunction(() => state.catalog && state.chats.length);
      if (swap) assert.deepEqual(await oldSlot(page, CHAT), [null, null], `${name}: the draft moved out of the old slot`);
      await open(page, CHAT);
      assert.equal(await box(page).inputValue(), TEXT, `${name}: the text still shows`);
      await box(page).fill(next);
      if (!next) assert.deepEqual(await oldSlot(page, CHAT), [null, null], `${name}: an emptied box frees the old slot`);
      await page.reload();
      await page.waitForFunction((id) => state.id === id && !state.loading, CHAT);
      assert.equal(await box(page).inputValue(), next, `${name}: the replaced text does not come back`);
      await context.close();
    }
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
  console.log("PASS: a typed text stays over a reload until it is sent or emptied, also beside a full or blocked storage, and an older page's slot stays free");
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
