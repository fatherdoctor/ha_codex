// Run against web_fixture.py with Playwright available on NODE_PATH.
// Start a fresh fixture for each browser suite; suites change its conversation state.
const { chromium } = require("playwright");
const assert = require("node:assert/strict");
const path = require("node:path");
const fs = require("node:fs");
const os = require("node:os");
const zlib = require("node:zlib");
const { isDeepStrictEqual } = require("node:util");
/** Build a tiny valid PNG so the upload checks need no binary fixture. */
function pngBuffer(width = 8, height = 6) {
  const table = [...Array(256)].map((_, n) => {
    let c = n;
    for (let k = 0; k < 8; k++) c = c & 1 ? 0xedb88320 ^ (c >>> 1) : c >>> 1;
    return c >>> 0;
  });
  /** Return the CRC-32 checksum that a PNG chunk carries. */
  const crc = (buf) => {
    let c = 0xffffffff;
    for (const b of buf) c = table[(c ^ b) & 0xff] ^ (c >>> 8);
    return (c ^ 0xffffffff) >>> 0;
  };
  /** Build one PNG chunk: length, tag, data, and checksum. */
  const chunk = (tag, data) => {
    const len = Buffer.alloc(4);
    len.writeUInt32BE(data.length);
    const body = Buffer.concat([Buffer.from(tag), data]);
    const sum = Buffer.alloc(4);
    sum.writeUInt32BE(crc(body));
    return Buffer.concat([len, body, sum]);
  };
  const header = Buffer.alloc(13);
  header.writeUInt32BE(width, 0);
  header.writeUInt32BE(height, 4);
  header[8] = 8;
  header[9] = 2;
  const row = Buffer.concat([Buffer.from([0]), Buffer.alloc(width * 3, 0x80)]);
  return Buffer.concat([
    Buffer.from([0x89, 0x50, 0x4e, 0x47, 0x0d, 0x0a, 0x1a, 0x0a]),
    chunk("IHDR", header),
    chunk("IDAT", zlib.deflateSync(Buffer.concat(Array(height).fill(row)))),
    chunk("IEND", Buffer.alloc(0)),
  ]);
}
/** Open the model panel from the chip. */
async function openPicker(page) {
  await page.locator("#picker-button").click();
  await page.locator("#model-popover").waitFor();
}
/** The row in the model panel whose name is label. */
function modelRow(page, label) {
  return page
    .locator("#model-options .model-option")
    .filter({ has: page.getByText(label, { exact: true }) });
}
/**
 * Choose a model in the panel, which stays open. Returns once the choice is
 * saved.
 */
async function chooseModel(page, label) {
  if (await page.locator("#model-popover").isHidden()) await openPicker(page);
  await modelRow(page, label).click();
  await page.waitForFunction(
    (label) =>
      document.querySelector("#picker-model").textContent === label &&
      !document.querySelector("#picker-button").disabled,
    label, );
}
/** Wait until the chip shows the reasoning level label and the picker is ready again. */
async function effortSaved(page, label) {
  await page.waitForFunction(
    (label) =>
      document.querySelector("#effort-label").textContent === label &&
      !document.querySelector("#picker-button").disabled,
    label, );
}
/** The settings that the worker has for a chat. */
function workerSettings(page, id) {
  return page.evaluate(
    async (id) => (await (await fetch(`tasks/${id}`)).json()).task.chat_settings,
    id, );
}
/** Wait until the worker has these settings for a chat; a choice made while the chat works is saved when it ends. */
async function settingsSaved(page, id, expected, label) {
  let saved = await workerSettings(page, id);
  for (let wait = 0; wait < 50 && !isDeepStrictEqual(saved, expected); wait++) {
    await page.waitForTimeout(200);
    saved = await workerSettings(page, id);
  }
  assert.deepEqual(saved, expected, label);
}
const DEFAULT_SETTINGS = { model: null, reasoning_effort: null, fast: null };
// A level and then a model, chosen quickly around the end of an answer. lateList: the answer has ended, but the page
// has not read the list since, so it still takes the chat for working. refused: the worker cannot save the choice.
const CHOICE_CASES = [
  { name: "chosen while the chat works" },
  { name: "chosen before the page reads the list again", lateList: true },
  { name: "the save fails", refused: true },
];
/** Both choices reach the chat at the worker, or the page shows the old ones and an error. */
async function checkQuickChoices(browser, errors, { name, lateList, refused }) {
  const context = await browser.newContext({ viewport: { width: 1280, height: 900 } });
  const page = await context.newPage();
  page.on("pageerror", (error) => errors.push(error.message));
  /** Set what the next new chat starts on. */
  const startOn = (settings) =>
    page.evaluate(
      (settings) =>
        fetch("chat-options/new-chat", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ chat_settings: settings }),
        }),
      settings, );
  /** Let the held answer end, and wait until the page shows that. */
  const endAnswer = async () => {
    await page.evaluate(() => fetch("fixture/release", { method: "POST" }));
    await page.locator("#activity .activity-toggle").getByText(/^Worked for/).waitFor();
  };
  await page.goto("http://127.0.0.1:9137/preview/");
  const before = await page.evaluate(
    async () => (await (await fetch("chat-options")).json()).new_chat_settings, );
  await startOn(DEFAULT_SETTINGS);
  await page.reload();
  await page.waitForFunction(() => !document.querySelector("#picker-button").disabled);
  await page.locator("#message").fill("Take your time and list the invented shed lights.");
  await page.locator("#send").click();
  await page.locator("#activity #cancel").waitFor();
  const id = await page.evaluate(() => state.id);
  let holding = Boolean(lateList);
  const lists = [];
  await page.route(/\/tasks\?summary=true/, (route) =>
    holding ? lists.push(route) : route.continue(), );
  if (refused)
    await page.route(/\/tasks\/[^/]+\/settings$/, (route) =>
      route.fulfill({ status: 500, json: { ok: false, error: "Could not save conversation settings. Try again." } }), );
  if (lateList) await endAnswer();
  await openPicker(page);
  await page.locator("#effort-slider").press("End");
  await effortSaved(page, "Ultra");
  await chooseModel(page, "GPT-6.1 Terra");
  holding = false;
  for (const route of lists) await route.continue();
  if (!lateList) await endAnswer();
  if (refused) {
    await page.locator("#error").waitFor();
    await settingsSaved(page, id, DEFAULT_SETTINGS, name);
  } else {
    await settingsSaved(page, id, { model: "gpt-6.1-terra", reasoning_effort: "ultra", fast: null }, name);
    await page.reload(); // Then the page has only what the worker saved.
  }
  await effortSaved(page, refused ? "Medium" : "Ultra");
  assert.equal(
    await page.locator("#picker-model").textContent(),
    refused ? "GPT-6.2 Sol" : "GPT-6.1 Terra",
    name, );
  // The checks that run after this one find the choice for new chats as it was.
  await startOn(before || DEFAULT_SETTINGS);
  await context.close();
}
const PIN_MENU_CHAT = "preview-10";
const PIN_MENU_CASES = [
  { name: "pinned in the second tab", start: false },
  { name: "unpinned in the second tab", start: true },
];
async function checkPinStays(browser, errors) {
  const id = PIN_MENU_CHAT;
  const context = await browser.newContext({ viewport: { width: 1280, height: 900 } });
  const page = await context.newPage();
  page.on("pageerror", (error) => errors.push(error.message));
  const second = await context.newPage();
  await second.route("http://127.0.0.1:9137/preview/pin-second-tab", (route) =>
    route.fulfill({ contentType: "text/html", body: "<!doctype html><title>Second tab</title>" }));
  await second.goto("http://127.0.0.1:9137/preview/pin-second-tab");
  const fromSecondTab = async (path, body) => {
    const status = await second.evaluate(async ({ path, body }) =>
      (await fetch(path, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) })).status,
      { path, body });
    assert.equal(status, 200, `the second tab's ${path} was refused`);
  };
  const pinBodies = [];
  page.on("request", (request) => {
    if (request.method() === "POST" && /\/tasks\/[^/]+\/pin$/.test(new URL(request.url()).pathname)) pinBodies.push(request.postData());
  });
  const groupOfRow = () =>
    page.evaluate((id) => {
      let group = "";
      for (const node of document.getElementById("chat-list").children) {
        if (node.classList.contains("list-group")) group = node.textContent;
        else if (node.querySelector(`[data-task-id="${CSS.escape(id)}"]`)) return group;
      }
      return `no row for ${id}`;
    }, id);
  const openMenu = async () => {
    await page.locator(`.chat-row:has([data-task-id="${id}"])`).hover();
    await page.locator(`[data-menu-for="${id}"]`).click();
    await page.locator("#chat-menu").waitFor({ state: "visible" });
  };
  for (const { name, start } of PIN_MENU_CASES) {
    await fromSecondTab(`tasks/${id}/pin`, { pinned: start });
    await page.goto("http://127.0.0.1:9137/preview/");
    await page.locator(".chat-row").first().waitFor();
    await page.evaluate(async () => { while (state.next !== null) await loadList(true); });
    await openMenu();
    assert.equal(await page.locator('#chat-menu [data-action="pin"]').textContent(), start ? "Unpin chat" : "Pin chat", name);
    const title = `Renamed in the second tab, ${start ? "first" : "second"} case`;
    await fromSecondTab(`tasks/${id}/title`, { title });
    await page.evaluate(() => loadList());
    await page.waitForFunction(([id, title]) => document.querySelector(`[data-task-id="${CSS.escape(id)}"] .row-title`)?.textContent.trim() === title, [id, title]);
    assert.equal(await page.locator("#chat-menu").isVisible(), true, `${name}: an update of the title closed the menu`);
    const flipped = !start;
    let resumeList;
    const listPaused = new Promise((resolve) => { resumeList = resolve; });
    const pauseList = async (route) => { await listPaused; await route.continue(); };
    await page.route("**/tasks?summary=true**", pauseList);
    await fromSecondTab(`tasks/${id}/pin`, { pinned: flipped });
    // The open chat may learn the new state before the list refreshes.
    await page.evaluate(([id, pinned]) => { chatOf(id).pinned = pinned; }, [id, flipped]);
    pinBodies.length = 0;
    await Promise.all([
      page.waitForResponse((response) => response.request().method() === "POST" &&
        new URL(response.url()).pathname.endsWith(`/tasks/${id}/pin`)),
      page.locator('#chat-menu [data-action="pin"]').click(),
    ]);
    assert.deepEqual(pinBodies.map((body) => JSON.parse(body)), [{ pinned: flipped }], `${name}: stale action sent the wrong choice`);
    assert.equal(await page.evaluate(async (id) => (await (await fetch(`tasks/${id}`)).json()).task.pinned, id), flipped,
      `${name}: stale action changed the saved pin`);
    await page.unroute("**/tasks?summary=true**", pauseList);
    resumeList();
    await openMenu();
    await fromSecondTab(`tasks/${id}/pin`, { pinned: start });
    await page.evaluate(() => loadList());
    await page.locator("#chat-menu").waitFor({ state: "hidden" });
    await openMenu();
    await fromSecondTab(`tasks/${id}/pin`, { pinned: flipped });
    await page.evaluate(() => loadList());
    await page.locator("#chat-menu").waitFor({ state: "hidden" }); // The menu goes; its offered action is stale.
    const workerPin = await page.evaluate(async (id) => (await (await fetch(`tasks/${id}`)).json()).task.pinned, id);
    assert.equal(workerPin, flipped, `${name}: the change from the second tab was undone`);
    assert.equal(await groupOfRow(), flipped ? "Pinned" : "Recent", name);
    await openMenu();
    assert.equal(await page.locator('#chat-menu [data-action="pin"]').textContent(), flipped ? "Unpin chat" : "Pin chat", name);
    pinBodies.length = 0;
    await page.locator('#chat-menu [data-action="pin"]').click();
    const groupAtStart = start ? "Pinned" : "Recent";
    let seen = "";
    for (let wait = 0; wait < 100 && (seen = await groupOfRow()) !== groupAtStart; wait++) await page.waitForTimeout(100);
    assert.equal(seen, groupAtStart, name);
    assert.deepEqual(pinBodies.map((body) => JSON.parse(body)), [{ pinned: start }], `${name}: the click did not send the choice the menu offered`);
    await page.reload();
    await page.locator(".chat-row").first().waitFor();
    await page.evaluate(async () => { while (state.next !== null) await loadList(true); });
    assert.equal(await groupOfRow(), groupAtStart, `${name}: the group changed after reload`);
  }
  // Leave the fixture as it was: the chat unpinned and under its seeded title.
  await fromSecondTab(`tasks/${id}/pin`, { pinned: false });
  await fromSecondTab(`tasks/${id}/title`, { title: "Earlier chat 10" });
  // A restored chat can have a title menu before its row reaches the first page.
  await page.reload();
  await page.locator(".chat-row").first().waitFor();
  const older = await page.evaluate(async () => {
    const response = await fetch("tasks?summary=true&order=pinned_first&archived=false&limit=1&offset=20");
    const [chat] = (await response.json()).tasks;
    await selectChat(chat.task_id);
    return chat.task_id;
  });
  await page.locator("#title-menu").click();
  await page.getByRole("menuitem", { name: "Pin chat", exact: true }).waitFor();
  await fromSecondTab(`tasks/${older}/pin`, { pinned: true });
  await page.evaluate(() => loadList());
  assert.equal(await page.locator("#chat-menu").isVisible(), false, "stale title menu");
  await fromSecondTab(`tasks/${older}/pin`, { pinned: false });
  await context.close();
}
/**
 * The correction of one message: the draft opens on the original text with a clear correction label, a draft
 * already in the composer is preserved, Cancel changes nothing, a stale turn is refused and the draft stays, one
 * accepted correction per action, and the draft is kept on a chat switch and on a reload. The choices the open
 * draft offers follow the chat: Send now or Queue while it runs, a normal follow-up once idle, and a fresh choice
 * when the turn changes. The reference's travel through the steer, the queue and the history is checked case by
 * case in tests/test_conversations.py.
 */
async function checkCorrection(browser, errors) {
  const context = await browser.newContext({ viewport: { width: 1280, height: 900 } });
  const page = await context.newPage();
  page.on("pageerror", (error) => errors.push(error.message));
  await page.goto("http://127.0.0.1:9137/preview/");
  await page.locator(".chat-row").first().waitFor();
  await page.locator("#message").fill("Turn on the porch light at sunset.");
  await page.locator("#send").click();
  await page.waitForFunction(() => state.id && state.task?.turns?.length === 1);
  const id = await page.evaluate(() => state.id);
  const original = await page.evaluate(() => state.task.turns[0]);
  const draftOf = () => page.evaluate(() => ({ open: !$("correction-panel").hidden, text: $("correction-text").value,
    box: $("message").value, title: $("correction-title").textContent, note: $("correction-note").textContent,
    now: !$("correction-now").hidden, queue: !$("correction-queue").hidden, follow: !$("correction-send").hidden }));
  const openCorrect = () => page.locator("#messages .correct-button").first().click();
  const release = () => page.evaluate(() => fetch("fixture/release", { method: "POST" }));
  let completed = false;
  try {
    // Cancel changes nothing, and a draft already in the composer is preserved.
    await page.locator("#message").fill("a draft I am composing"); await openCorrect();
    let draft = await draftOf();
    assert.equal(draft.open && draft.text === original.message, true, "the draft opens on the original text");
    assert.match(draft.title, /^Correction/, "the draft carries a clear correction label");
    assert.match(draft.note, /work already done stands/, "the draft says the work already done stands");
    assert.equal(draft.box, "a draft I am composing", "the composer draft is preserved");
    await page.locator("#correction-text").fill("Please use the kitchen light instead.");
    await page.locator("#correction-cancel").click();
    draft = await draftOf();
    assert.deepEqual([draft.open, draft.box], [false, "a draft I am composing"], "Cancel closes the draft, keeps the box");
    assert.equal(await page.evaluate(() => state.task.turns.length), 1, "Cancel changes nothing: no message was sent");
    // A stale turn is refused in the chat the request selected, and the draft stays.
    await openCorrect(); await page.evaluate(() => { state.correction.turn_id = "f".repeat(32); });
    await page.locator("#correction-send").click();
    await page.locator("#error:not([hidden])").waitFor();
    assert.match(await page.locator("#error").textContent(), /no longer in this chat/, "a stale turn is refused");
    draft = await draftOf();
    assert.equal(draft.open && draft.text === original.message, true, "the draft stays on the refusal");
    // One accepted correction per action: it goes once below the original, and a repeated action id is recorded.
    // The click waits for the idle chat to offer the follow-up; the worker judges its own state when the text lands.
    await page.evaluate((turnId) => { state.correction.turn_id = turnId; }, original.turn_id);
    const actionId = await page.evaluate(() => state.correction.correction_id);
    await page.locator("#correction-send").click();
    await page.locator("#messages .correction-label").first().waitFor();
    const again = await page.evaluate(async ({ id, actionId, turnId }) => (await (await fetch(`tasks/${id}/continue`, { method: "POST",
      headers: { "Content-Type": "application/json" }, body: JSON.stringify({ message: "x", corrects_turn_id: turnId, correction_id: actionId }) })).json()),
      { id, actionId, turnId: original.turn_id });
    const history = await page.evaluate(async (id) => (await (await fetch(`tasks/${id}`)).json()).task.turns, id);
    assert.equal(history.length, 2, "the correction is a new message below the original");
    assert.deepEqual([history[0].message, history[1].corrects_turn_id], [original.message, original.turn_id], "the original stays and the new message refers to it");
    assert.deepEqual([again.recorded, again.turn_id], [true, history[1].turn_id], "a repeated action gives the turn it made");
    // The draft is kept on a chat switch and on a reload; the history comes back marked.
    await openCorrect();
    await page.locator("#correction-text").fill("kept across the switch");
    await page.evaluate(() => selectChat("preview-00")); await page.waitForFunction(() => state.id === "preview-00");
    assert.equal((await draftOf()).open, false, "another chat shows no correction draft");
    await page.evaluate((id) => selectChat(id), id);
    await page.waitForFunction(([id]) => state.id === id && state.task, [id]);
    assert.equal((await draftOf()).text, "kept across the switch", "the draft is kept on a chat switch");
    await page.reload({ waitUntil: "load" });
    await page.locator(".chat-row").first().waitFor();
    await page.evaluate((id) => selectChat(id), id);
    await page.locator("#messages .exchange").nth(1).locator(".correction-label").waitFor();
    await openCorrect(); assert.equal((await draftOf()).text, "kept across the switch", "the draft is kept on a reload");
    await page.locator("#correction-cancel").click();
    // The choices follow the chat: idle offers a normal follow-up, a running chat offers Send now or Queue, and
    // when the turn changes the open draft asks for a fresh choice.
    await openCorrect(); draft = await draftOf();
    assert.equal(draft.follow && !draft.now && !draft.queue, true, "an idle chat offers a normal follow-up");
    await page.locator("#correction-text").fill("Please use the kitchen light instead.");
    await page.evaluate((id) => api(`tasks/${encodeURIComponent(id)}/continue`, {
      message: "Take your time and wait for me.",
    }, "POST"), id);
    await page.waitForFunction(() => state.task?.status === "running");
    await openCorrect(); draft = await draftOf();
    assert.equal(draft.now && draft.queue && !draft.follow, true, "a running chat offers Send now or Queue");
    await release();
    await page.waitForFunction(() => !$("correction-panel").hidden && !$("correction-send").hidden); draft = await draftOf();
    assert.equal(draft.follow && !draft.now && !draft.queue, true, "when the turn changes, the choice is fresh");
    completed = true;
  } finally {
    // A suite that ended here mid-way leaves its chat held: let it go, so the next suite starts free.
    if (!completed) await release();
    await context.close();
  }
}

(async () => {
  const output =
    process.env.CODEX_CHAT_QA_DIR || path.join(os.tmpdir(), "codex-chat-qa");
  fs.mkdirSync(output, { recursive: true });
  const browser = await chromium.launch({
    headless: true,
    ...(process.env.CODEX_CHAT_BROWSER
      ? { channel: process.env.CODEX_CHAT_BROWSER }
      : {}),
  });
  try {
    const page = await browser.newPage({
      viewport: { width: 1440, height: 950 },
    });
    const errors = [];
    page.on("pageerror", (error) => errors.push(error.message));
    const requested = [];
    page.on("request", (request) => requested.push(request.url()));
    await page.goto("http://127.0.0.1:9137/preview/");
    await page.locator(".chat-row").first().waitFor();
    assert.equal(await page.locator(".chat-row").count(), 20);
    // The empty message box is one line of text above the control row.
    assert.equal(await page.locator("#message").getAttribute("rows"), "1");
    const composerHeight = await page.locator("#composer").evaluate((node) => node.getBoundingClientRect().height);
    assert.ok(composerHeight < 120, `empty composer is ${composerHeight} px high`);
    await page.getByRole("button", { name: "Load older chats" }).click();
    await page.waitForFunction(
      () => document.querySelectorAll(".chat-row").length === 25, );
    // The quota left is a bar next to its figure: green, and red below 5%.
    await page.waitForFunction(
      () => document.querySelector("#usage-weekly").textContent === "3% left", );
    assert.deepEqual(
      await page.evaluate(() =>
        ["usage-five-hour", "usage-weekly"].map((id) => {
          const fill = document.getElementById(`${id}-bar`);
          return [
            document.getElementById(id).textContent,
            fill.style.width,
            fill.parentElement.className,
            getComputedStyle(fill).backgroundColor,
            fill.parentElement.title,
          ];
        }),
      ),
      [
        ["64% left", "64%", "usage-bar", "rgb(12, 163, 12)", "Resets 19:20"],
        [
          "3% left",
          "3%",
          "usage-bar low",
          "rgb(208, 59, 59)",
          "Resets 12:00 on 8 Oct",
        ],
      ], );
    // An account can lack either limit, or both. In a good read, a limit the
    // account does not report reads Unknown; a bad value or a failed read reads
    // Unavailable. Both show an empty outline, and the other limit keeps its bar.
    /**
     * Render a quota payload in the page and return, for each limit, the text
     * shown, the bar width, and the bar's classes.
     */
    const quotaRows = (usage) =>
      page.evaluate((value) => {
        renderUsage(value);
        return ["usage-five-hour", "usage-weekly"].map((id) => {
          const fill = document.getElementById(`${id}-bar`);
          return [
            document.getElementById(id).textContent,
            fill.style.width,
            fill.parentElement.className,
          ];
        });
      }, usage);
    const missing = ["Unavailable", "0px", "usage-bar unknown"];
    const unreported = ["Unknown", "0px", "usage-bar unknown"];
    assert.deepEqual(await quotaRows({ status: "ok", weekly_percent: "87" }), [
      unreported,
      ["87% left", "87%", "usage-bar"],
    ]);
    assert.equal(await page.locator("#usage-note").isHidden(), true);
    assert.deepEqual(
      await quotaRows({ status: "ok", five_hour_percent: "2", weekly_percent: "" }),
      [["2% left", "2%", "usage-bar low"], unreported], );
    // Neither limit, values that are not percentages, and no quota data at all.
    for (const usage of [
      {},
      { status: "error", five_hour_percent: "n/a", weekly_percent: 140 },
      { status: "ok", five_hour_percent: null, weekly_percent: -1 },
      null,
    ]) {
      assert.deepEqual(await quotaRows(usage), [
        usage?.status === "ok" ? unreported : missing,
        missing,
      ]);
      const note = await page.locator("#usage-note").textContent();
      assert.match(note, usage?.status === "ok" ? /^$/ : /^Quota is currently unavailable\. .*few minutes/);
    }
    // A failed read shows the worker's reason in place of the general note.
    const reason = "Codex usage is unavailable. Codex is not signed in.";
    assert.deepEqual(await quotaRows({ status: "unavailable", error: reason }), [missing, missing]);
    assert.equal(await page.locator("#usage-note").textContent(), reason);
    await page.evaluate(() => loadUsage());
    await page.waitForFunction(
      () => document.querySelector("#usage-weekly").textContent === "3% left", );
    // The line about the Codex integration is hidden while the integration is
    // connected, and guides in every other state.
    const notice = page.locator("#integration-notice");
    assert.equal(await notice.isHidden(), true);
    const minimum = await page.evaluate(
      async () => (await api("status")).integration.minimum_version, );
    assert.match(minimum, /^\d+(\.\d+)+$/);
    /**
     * Have the fixture report the given state of the integration, read the
     * status again, and wait until the line shows the given text. An empty
     * text waits for the line to be hidden; a list waits for each of its parts.
     */
    const integrationLine = async (target, state, text) => {
      await target.evaluate(async (value) => {
        await fetch("fixture/integration", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ state: value }),
        });
        // A read that is already under way may still carry the previous state.
        while (usageLoading) await new Promise((done) => setTimeout(done, 20));
        await loadUsage();
      }, state);
      await target.waitForFunction((expected) => {
        const line = document.getElementById("integration-notice");
        if (Array.isArray(expected))
          return !line.hidden && expected.every((part) => line.textContent.includes(part));
        return expected
          ? !line.hidden && line.textContent === expected
          : line.hidden && line.textContent === "";
      }, text);
    };
    // The two settled faults keep their one-sentence advice; the not-connected line is checked by
    // meaning, because it covers a first setup and a lost contact with the same words.
    const integrationLines = {
      not_installed:
        "Some features are not available because the Codex integration is not installed. How to install it",
      outdated: `Some features are not available because the Codex integration is out of date. Update it to ${minimum} or newer, then restart Home Assistant.`,
      not_connected: [
        "chat now",
        "restart Home Assistant once",
        "Settings > Devices & services",
        "already set up shows its status",
      ],
    };
    for (const [state, text] of Object.entries(integrationLines)) {
      await integrationLine(page, state, text);
      // Only a missing integration gets the link to the installation steps.
      assert.equal(
        await notice.locator("a").count(),
        state === "not_installed" ? 1 : 0, );
      // The line is a notice, not a dialog: no close button, and no new kind built for it.
      assert.equal(await notice.locator("button").count(), 0, `${state}: a button shows`);
    }
    // The chat line goes away by itself once the integration is loaded.
    await integrationLine(page, "ok", "");
    // A worker that has just started, and a state this page does not know, show nothing.
    await integrationLine(page, "starting", "");
    await integrationLine(page, "not_installed", integrationLines.not_installed);
    await integrationLine(page, "something_new", "");
    await integrationLine(page, "not_installed", integrationLines.not_installed);
    assert.deepEqual(
      await notice
        .locator("a")
        .evaluate((link) => [link.href, link.target, link.rel]),
      [
        "https://github.com/fatherdoctor/ha_codex#installation",
        "_blank",
        "noreferrer noopener",
      ], );
    // The same state read again leaves the line, and its link, as they are.
    assert.equal(
      await page.evaluate((version) => {
        const line = document.getElementById("integration-notice");
        const link = line.querySelector("a");
        renderIntegration({ state: "not_installed", minimum_version: version });
        return line.querySelector("a") === link;
      }, minimum),
      true, );
    /**
     * Scroll the messages to the end and check that the line still fills the
     * row between the chat header and the messages, without widening the page.
     */
    const integrationLineStaysOnTop = (target) =>
      target.evaluate(() => {
        const messages = document.getElementById("messages");
        messages.scrollTop = messages.scrollHeight;
        // The chat column; a phone hides the title row and shows its slim row instead.
        const header = document.querySelector("main").getBoundingClientRect();
        const line = document
          .getElementById("integration-notice")
          .getBoundingClientRect();
        const list = messages.getBoundingClientRect();
        return (
          Math.abs(line.top - (document.querySelector(".phone-thread-tools").offsetHeight ? document.querySelector(".phone-thread-tools") : document.querySelector(".chat-header")).getBoundingClientRect().bottom) < 1 &&
          Math.abs(line.bottom - list.top) < 1 &&
          Math.abs(line.left - header.left) < 1 &&
          Math.abs(line.width - header.width) < 1 &&
          line.height > 0 &&
          document.documentElement.scrollWidth <= innerWidth
        );
      });
    assert.equal(await integrationLineStaysOnTop(page), true);
    await page.screenshot({
      path: path.join(output, "integration-notice.png"),
      animations: "disabled",
    });
    await integrationLine(page, "ok", "");
    // The answer to an older chat options request does not replace a newer one.
    assert.equal(
      await page.evaluate(async () => {
        const request = api;
        const answers = [];
        api = (path, ...rest) =>
          path === "chat-options"
            ? new Promise((resolve) => answers.push(resolve))
            : request(path, ...rest);
        const older = loadChatOptions(true);
        const newer = loadChatOptions(true);
        answers[1]({ ...state.catalog, default_model: "newer" });
        answers[0]({ ...state.catalog, default_model: "older" });
        await Promise.all([older, newer]);
        const kept = state.catalog.default_model;
        api = request;
        await loadChatOptions(true);
        return kept;
      }),
      "newer", );
    // Chat actions: hovering a row reveals its menu button; pin, rename, delete.
    await page.locator('.chat-row:has([data-task-id="preview-05"])').hover();
    await page.locator('[data-menu-for="preview-05"]').click();
    await page.locator("#chat-menu").waitFor({ state: "visible" });
    assert.equal(
      await page.locator('#chat-menu [data-action="close"]').isVisible(),
      false,
    );
    await page.getByRole("menuitem", { name: "Pin chat" }).click();
    await page.waitForFunction(
      () =>
        document.querySelector(".list-group")?.textContent === "Pinned" &&
        document.querySelector(".row-main").dataset.taskId === "preview-05",
    );
    assert.equal(await page.locator(".pin-icon").count(), 1);
    // Keyboard: Shift+F10 opens the menu with its first item, Rename, focused;
    // arrows move, Enter activates.
    const focusedAction = () =>
      page.evaluate(() => document.activeElement.dataset.action);
    await page.locator('[data-task-id="preview-06"]').focus();
    await page.keyboard.press("Shift+F10");
    await page.locator("#chat-menu").waitFor({ state: "visible" });
    assert.equal(await focusedAction(), "rename");
    await page.keyboard.press("ArrowDown");
    assert.equal(await focusedAction(), "pin");
    await page.keyboard.press("ArrowUp");
    assert.equal(await focusedAction(), "rename");
    await page.keyboard.press("Enter");
    await page.locator("#rename-dialog").waitFor({ state: "visible" });
    await page.locator("#rename-input").fill("  Porch   lights ");
    await page.keyboard.press("Enter");
    await page.waitForFunction(
      () =>
        document.querySelector('[data-task-id="preview-06"] .row-title')
          .textContent === "Porch lights",
    );
    // Right-click opens the same menu; Delete asks for confirmation first.
    await page
      .locator('[data-task-id="preview-07"]')
      .click({ button: "right" });
    await page.getByRole("menuitem", { name: "Delete" }).click();
    await page.locator("#delete-dialog").waitFor({ state: "visible" });
    await page.locator("#delete-cancel").click();
    assert.equal(await page.locator(".chat-row").count(), 25);
    await page
      .locator('[data-task-id="preview-07"]')
      .click({ button: "right" });
    await page.getByRole("menuitem", { name: "Delete" }).click();
    await page.locator("#delete-confirm").click();
    await page.waitForFunction(
      () =>
        document.querySelectorAll(".chat-row").length === 24 &&
        !document.querySelector('[data-task-id="preview-07"]'),
    );
    const managed = await page.evaluate(async () => ({
      listing: (
        await (
          await fetch("tasks?summary=true&order=pinned_first&limit=3")
        ).json()
      ).tasks,
      deleted: (await fetch("tasks/preview-07")).status,
      renamed: (await (await fetch("tasks/preview-06")).json()).task.title,
    }));
    assert.equal(managed.listing[0].task_id, "preview-05");
    assert.equal(managed.listing[0].pinned, true);
    assert.equal(managed.deleted, 404);
    assert.equal(managed.renamed, "Porch lights");
    await page.locator('[data-task-id="preview-02"]').click();
    const image = page.locator("#messages img.attachment-image");
    await image.waitFor();
    assert.equal(await image.count(), 1);
    await page.waitForFunction(() => {
      const img = document.querySelector("#messages img.attachment-image");
      return img && img.complete && img.naturalWidth > 0;
    });
    assert.match(
      await image.getAttribute("src"),
      /\/preview\/tasks\/preview-02\/attachments\/[0-9a-f]{32}$/,
    );
    assert.match(
      await page
        .locator("#messages .attachment figcaption a")
        .getAttribute("href"),
      /\?download=1$/,
    );
    const served = await page.evaluate(async () => {
      const src = document.querySelector("#messages img.attachment-image").src;
      const ok = await fetch(src);
      const missing = await fetch(
        "tasks/preview-02/attachments/" + "0".repeat(32),
      );
      const download = await fetch(src + "?download=1");
      return {
        status: ok.status,
        type: ok.headers.get("content-type"),
        nosniff: ok.headers.get("x-content-type-options"),
        disposition: download.headers.get("content-disposition"),
        missing: missing.status,
      };
    });
    assert.equal(served.status, 200);
    assert.equal(served.type, "image/png");
    assert.equal(served.nosniff, "nosniff");
    assert.match(served.disposition, /^attachment;/);
    assert.equal(served.missing, 404);
    await page.screenshot({
      path: path.join(output, "generated-image.png"),
      fullPage: true,
      animations: "disabled",
    });
    // An old saved chat can hold an answered request of a setup tool; it draws as the normal closed card,
    // with its answer in the closed line and the exchange's time below it, and the console shows no error.
    const consoleErrors = [];
    const noteConsole = (message) => {
      if (message.type() === "error") consoleErrors.push(message.text());
    };
    page.on("console", noteConsole);
    await page.locator('[data-task-id="preview-08"]').click();
    const savedCard = page.locator("#messages details.permission-card");
    await savedCard.waitFor();
    assert.equal(await savedCard.count(), 1, "the old saved request draws one card");
    assert.equal(
      await savedCard.locator("summary").textContent(),
      'Denied: Save the automation "Porch light at sunset".',
    );
    assert.match(
      await page.locator("#messages .exchange:has(details.permission-card) .turn-meta").textContent(),
      /^Completed · Sep 12, 2026, \d/,
    );
    // It opens to the details of every other tool request, and nothing is left to press.
    await savedCard.locator("summary").click();
    await savedCard.getByText("Tool: home_assistant_setup.automation", { exact: true }).waitFor();
    assert.equal(
      JSON.parse(await savedCard.locator(".permission-command").textContent()).title,
      "Porch light at sunset",
    );
    assert.equal(await savedCard.locator("button").count(), 0);
    page.off("console", noteConsole);
    assert.deepEqual(consoleErrors, [], "the old saved request logs no error");
    assert.deepEqual(errors, [], "the old saved request throws no error");
    // Markdown in a sent message and in the answer is shown formatted.
    await page.locator('[data-task-id="preview-04"]').click();
    const sentMarkdown = page.locator("#messages .message.user");
    await sentMarkdown.locator("pre").waitFor();
    assert.equal(
      await sentMarkdown.locator("pre code").textContent(),
      "trigger:\n  - platform: sun\n    event: sunset",
    );
    assert.equal(await sentMarkdown.locator(".md-lang").textContent(), "yaml");
    assert.equal(
      await sentMarkdown.locator("p code").textContent(),
      "automation.evening_lights",
    );
    assert.equal(
      await sentMarkdown.locator("strong").textContent(),
      "20 minutes before sunset",
    );
    const answerMarkdown = page.locator("#messages .answer");
    assert.equal(
      await answerMarkdown.locator(".message").first().textContent(),
      "Done. automation.evening_lights now starts 20 minutes before sunset.",
    );
    assert.equal(await answerMarkdown.locator("h4").textContent(), "What changed");
    assert.equal(await answerMarkdown.locator("h5").textContent(), "Next steps");
    assert.equal(await answerMarkdown.locator("ul > li").count(), 2);
    assert.equal(await answerMarkdown.locator("ol > li").count(), 2);
    assert.equal(await answerMarkdown.locator("em").textContent(), "scene");
    assert.match(
      await answerMarkdown.locator("pre code").textContent(),
      /^trigger:\n {2}- platform: sun\n[^]*now asks\."$/,
    );
    assert.deepEqual(await answerMarkdown.locator("th").allTextContents(), [
      "Check",
      "Result",
    ]);
    // A <br> breaks the line inside a table cell.
    assert.equal(await answerMarkdown.locator("td br").count(), 1);
    assert.equal(
      await answerMarkdown.locator("blockquote").textContent(),
      "A negative offset runs before the event, a positive one after it.",
    );
    const docsLink = answerMarkdown.locator("a");
    assert.equal(
      await docsLink.getAttribute("href"),
      "https://www.home-assistant.io/docs/automation/trigger/#sun-trigger",
    );
    assert.equal(await docsLink.getAttribute("target"), "_blank");
    assert.equal(await docsLink.getAttribute("rel"), "noreferrer noopener");
    // None of the Markdown symbols are left in the conversation or its preview.
    assert.doesNotMatch(
      await page.locator("#messages").textContent(),
      /```|\*\*|##|<br>|\]\(/,
    );
    assert.equal(
      await page
        .locator('[data-task-id="preview-04"] .row-preview')
        .textContent(),
      "Done. automation.evening_lights now starts 20 minutes before sunset.",
    );
    await page.setViewportSize({ width: 1440, height: 1400 });
    await page.screenshot({
      path: path.join(output, "markdown.png"),
      fullPage: true,
      animations: "disabled",
    });
    await page.setViewportSize({ width: 1440, height: 950 });
    // Laundry schedule: typeset the equations and keep the Markdown around them.
    const inlineMath = String.raw`\(30 + 45 + 20 = 95\)`;
    const displayMath = String.raw`\[
15 + 95 = 110
\]`;
    const dollarMath = "$$15 + 95 = 110$$";
    const laundry = await page.evaluate(({ inlineMath, displayMath, dollarMath }) => {
      const answer = renderMarkdown([
        "Each load takes " + inlineMath + " minutes.",
        "**Earliest finish:**",
        displayMath,
        dollarMath,
        "The supply budget is $15.",
      ].join("\n\n"), "message");
      const source = selector => [...answer.querySelectorAll(selector)].map(node => node.textContent.trim());
      return {
        inline: source(".md-math:not(.md-math-display) annotation"),
        blocks: source(".md-math-display annotation"),
        code: answer.querySelectorAll("code").length,
        label: answer.querySelector("strong")?.textContent,
        lastLine: answer.lastElementChild.textContent,
      };
    }, { inlineMath, displayMath, dollarMath });
    assert.deepEqual(laundry, {
      inline: ["30 + 45 + 20 = 95"],
      blocks: ["15 + 95 = 110", "15 + 95 = 110"],
      code: 0,
      label: "Earliest finish:",
      lastLine: "The supply budget is $15.",
    });
    // A message that would keep the parser busy, or is very long, stays plain text.
    assert.deepEqual(
      await page.evaluate(() => {
        const slow = renderMarkdown("**a ".repeat(12000), "message");
        const long = renderMarkdown("# Title\n" + "a".repeat(50000), "message");
        return [
          slow.className,
          slow.childElementCount,
          slow.textContent.length,
          long.className,
          long.childElementCount,
        ];
      }),
      ["message", 0, 48000, "message", 0],
    );
    // At phone and desktop widths a finished reply (its activity line, its text and its
    // "Completed" line) starts at the left edge of the message column, with no indent, and no part of it is cut off.
    await page.locator('[data-task-id="preview-00"]').click();
    await page.locator("#activity.worked .activity-toggle").waitFor();
    await page.locator("#messages .answer .turn-meta").waitFor();
    for (const width of [320, 390, 700, 1280]) {
      await page.setViewportSize({ width, height: 900 });
      const reply = await page.evaluate(() => {
        const area = document.querySelector("#messages");
        const box = area.getBoundingClientRect();
        const style = getComputedStyle(area);
        const left = box.left + parseFloat(style.paddingLeft);
        const right = box.right - parseFloat(style.paddingRight);
        const exchange = [...area.querySelectorAll(".exchange")].at(-1);
        const parts = {
          worked: exchange.querySelector("#activity .activity-toggle"),
          text: exchange.querySelector(".answer > .message"),
          completed: exchange.querySelector(".answer > .turn-meta"),
        };
        return {
          left,
          right,
          windowRight: innerWidth,
          scrolled: area.scrollLeft,
          wider: area.scrollWidth > area.clientWidth,
          parts: Object.fromEntries(
            Object.entries(parts).map(([name, node]) => {
              const rect = node.getBoundingClientRect();
              // The reply text and the Completed line are measured at their first character, so an indent counts.
              let left = rect.left;
              if (name !== "worked") {
                const walker = document.createTreeWalker(node, NodeFilter.SHOW_TEXT, {
                  acceptNode: (text) => (text.data.trim() ? NodeFilter.FILTER_ACCEPT : NodeFilter.FILTER_SKIP),
                });
                const text = walker.nextNode();
                const range = document.createRange();
                const start = text.data.search(/\S/);
                range.setStart(text, start);
                range.setEnd(text, start + 1);
                left = range.getBoundingClientRect().left;
              }
              return [name, { left, right: rect.right, cut: node.scrollWidth > node.clientWidth + 1 }];
            }),
          ),
        };
      });
      assert.equal(reply.scrolled, 0, `the messages scroll sideways at ${width} px`);
      assert.equal(reply.wider, false, `the messages are wider than their column at ${width} px`);
      for (const [name, part] of Object.entries(reply.parts)) {
        assert.ok(
          Math.abs(part.left - reply.left) <= 1,
          `${name} starts at ${part.left} px, the column at ${reply.left} px (${width} px window)`,
        );
        assert.ok(
          part.right <= reply.right + 0.5 && part.right <= reply.windowRight,
          `${name} ends at ${part.right} px, past the column at ${reply.right} px (${width} px window)`,
        );
        assert.equal(part.cut, false, `${name} is cut off at ${width} px`);
      }
      // The pulsing dot of the working line ("Working on your request… · 4 steps · 4s") sits on the middle of
      // the line, not on its text baseline. A copy of the line is measured; the real one is on screen only while Codex works.
      const line = await page.evaluate(() => {
        const block = document.createElement("div");
        block.className = "activity running";
        block.id = "dot-check";
        const toggle = document.createElement("button");
        toggle.className = "activity-toggle";
        const chevron = document.createElement("span");
        chevron.className = "activity-chevron";
        const label = document.createElement("span");
        label.textContent = "Working on your request… · 4 steps";
        const elapsed = document.createElement("span");
        elapsed.className = "elapsed";
        elapsed.textContent = " · 4s";
        label.append(elapsed);
        toggle.append(chevron, label);
        block.append(toggle);
        const area = document.querySelector("#messages");
        area.append(block);
        block.scrollIntoView({ block: "center" });
        const rect = (node) => {
          const r = node.getBoundingClientRect();
          return { x: r.left, y: r.top, width: r.width, height: r.height };
        };
        return { toggle: rect(toggle), chevron: rect(chevron), label: rect(label) };
      });
      // The dot is drawn by ::before, so find its rows in a picture of the chevron's column of the line.
      const shot = await page.screenshot({
        clip: { x: line.chevron.x, y: line.toggle.y, width: line.chevron.width, height: line.toggle.height },
        animations: "disabled",
      });
      const dotRows = await page.evaluate(async (data) => {
        document.querySelector("#dot-check").remove();
        const image = new Image();
        image.src = `data:image/png;base64,${data}`;
        await image.decode();
        const canvas = document.createElement("canvas");
        canvas.width = image.width;
        canvas.height = image.height;
        const context = canvas.getContext("2d");
        context.drawImage(image, 0, 0);
        const pixels = context.getImageData(0, 0, image.width, image.height).data;
        const background = pixels.slice(0, 3);
        const rows = [];
        for (let y = 0; y < image.height; y++)
          for (let x = 0; x < image.width; x++) {
            const at = (y * image.width + x) * 4;
            if ([0, 1, 2].some((c) => Math.abs(pixels[at + c] - background[c]) > 40)) {
              rows.push(y);
              break;
            }
          }
        return rows;
      }, shot.toString("base64"));
      assert.ok(dotRows.length >= 4, `the working dot is not drawn at ${width} px`);
      const dot = {
        dot: line.toggle.y + (dotRows[0] + dotRows.at(-1) + 1) / 2,
        line: line.label.y + line.label.height / 2,
      };
      assert.ok(
        Math.abs(dot.dot - dot.line) <= 1.5,
        `the working dot's middle is at ${dot.dot} px, the line's at ${dot.line} px (${width} px window)`,
      );
    }
    await page.setViewportSize({ width: 1440, height: 950 });
    await page.locator('[data-task-id="preview-00"]').click();
    await page
      .locator("#messages")
      .getByText("Your evening routine looks good.", { exact: false })
      .waitFor();
    // The numbered suggestions of this answer are a list.
    assert.equal(await page.locator("#messages .details ol > li").count(), 2);
    // A finished exchange keeps its steps behind a collapsed toggle. This saved chat has no start time,
    // so the line counts the steps instead of reading "Worked for".
    const storedToggle = page.locator("#activity .activity-toggle");
    await storedToggle.waitFor();
    assert.equal(await storedToggle.textContent(), "Activity (3 steps)");
    assert.equal(await page.locator("#activity-steps").isVisible(), false);
    await storedToggle.click();
    assert.equal(await page.locator("#activity .step").count(), 3);
    assert.equal(
      await page.locator("#activity .step-command .step-text").textContent(),
      "cat /homeassistant/automations.yaml",
    );
    await page.getByRole("button", { name: "Show output" }).click();
    await page.locator("#activity .step-output").waitFor();
    await page.screenshot({
      path: path.join(output, "activity-finished.png"),
      fullPage: true,
    });
    await storedToggle.click();
    assert.equal(await page.locator("#activity-steps").isVisible(), false);
    // The cases that follow stand in the three files named after this one, in the order they ran here.
    await require("./browser_smoke_2.cjs")(browser, output, errors, page, {
      openPicker,
      chooseModel,
      effortSaved,
      settingsSaved,
    });
    const { shot } = await require("./browser_smoke_3.cjs")(browser, output, errors, page, {
      pngBuffer,
      requested,
    });
    await require("./browser_smoke_4.cjs")(browser, output, errors, page, {
      openPicker,
      modelRow,
      effortSaved,
      shot,
      integrationLine,
      integrationLines,
      integrationLineStaysOnTop,
    });
    await require("./browser_approvals.cjs")(browser, output, errors);
    await require("./browser_text_size.cjs")(browser, output, errors);
    await require("./browser_slash.cjs")(browser, errors);
    await require("./browser_file_link.cjs")(browser, output, errors);
    await require("./browser_app_save.cjs")(browser, output, errors);
    await require("./browser_answer_bleed.cjs")(browser, output, errors);
    await require("./browser_thinking.cjs")(browser, output, errors);
    await require("./browser_reply_layout.cjs")(browser, output, errors);
    await require("./browser_picture_place.cjs")(browser, output, errors);
    await require("./browser_poll.cjs")(browser, output, errors);
    await require("./browser_keyboard.cjs")(browser, output, errors);
    await require("./browser_ha_links.cjs")(browser, output, errors);
    await require("./browser_card_place.cjs")(browser, output, errors);
    await require("./browser_question_card.cjs")(browser, output, errors);
    await require("./browser_everyday_cards.cjs")(browser, output, errors);
    await require("./browser_text_select.cjs")(browser, output, errors);
    await require("./browser_select_chats.cjs")(browser, output, errors);
    await require("./browser_ha_shapes.cjs")(browser, output, errors);
    await require("./browser_send_timeout.cjs")(browser, errors);
    await require("./browser_stop.cjs")(browser, errors);
    await require("./browser_helpers.cjs")(browser, output, errors);
    await require("./browser_connection.cjs")(browser, output, errors);
    await require("./browser_unread.cjs")(browser, output, errors);
    await require("./browser_drafts.cjs")(browser, errors);
    // browser_draft_keep.cjs covers reopening drafts, two windows, and recovery when a chat changes.
    await require("./browser_draft_keep.cjs")(browser, output, errors);
    await require("./browser_http_upload.cjs")(browser, errors);
    await require("./browser_dropped_file.cjs")(browser, output, errors);
    for (const item of CHOICE_CASES) await checkQuickChoices(browser, errors, item);
    await checkPinStays(browser, errors);
    await checkCorrection(browser, errors);
    // In Home Assistant's light theme a fill that is too light for white text is darkened; the dark theme keeps it.
    for (const [darkMode, color, fill, text] of [
      [false, "#009ac7", "#00708f", "#ffffff"],
      [false, "#6344ff", "#6344ff", "#212121"],
      [true, "#009ac7", "#009ac7", "#212121"],
    ]) {
      const host = await browser.newPage();
      const url = "http://127.0.0.1:9137/preview/theme-host";
      await host.route(url, (route) =>
        route.fulfill({
          contentType: "text/html",
          body: `<!doctype html><home-assistant style="--primary-color:${color};--text-light-primary-color:#212121"></home-assistant><script>document.querySelector("home-assistant").hass={themes:{darkMode:${darkMode}}};</script><iframe src="./"></iframe>`,
        }),
      );
      await host.goto(url);
      const frame = await (await host.waitForSelector("iframe")).contentFrame();
      await frame.waitForFunction((theme) => document.documentElement.dataset.theme === theme, darkMode ? "dark" : "light");
      assert.deepEqual(
        await frame.evaluate(() =>
          ["--primary-color", "--text-light-primary-color"].map((name) =>
            document.documentElement.style.getPropertyValue(name).trim(),
          ),
        ),
        [fill, text],
        `${color}, dark mode ${darkMode}`,
      );
      await host.close();
    }
    assert.deepEqual(errors, []);
    console.log(
      "PASS: queued messages (wait behind a working chat, edit, remove, start in order), choices under a question (pick one, draft kept, late answer refused), attached images (pick, reject, remove, send, render, batch stays with its chat, send waits for decoding), chat actions (pin, rename, delete, long press, the pin menu that closes when another tab changes the pin), several chats selected at once (archive, restore, delete, refusals, a lost connection),generated image attachments, Markdown formatting (sent messages, answers, untrusted text, slow or long text, narrow screens), saved model/reasoning choices, model compatibility, the model a chat runs on by name, quota bars, the line about the Codex integration, keyboard/reset controls, history, pagination, continuation, new chats, drafts, the unsent text staying when the app closes and across windows and devices, reopening the last chat, safe text, settings, text size (three sizes, kept per device, phone and iPad), slash commands (the list, the status table, what is sent, a chat that works), file links in answers (card, download, refused paths), narration kept out of the answer (inside the closed list, aligned with it at four widths), the live Thinking line (newest summary, replaced as it streams, under the steps, gone at the end), reply layout (five transcript-shaped examples at four widths: narration count, edges, gaps), the place of pictures (above the answer when made first, else below it), the on-screen keyboard (message box and token field above it, also in a frame), links to Home Assistant screens (five forms, top window, other paths stay text), permission cards that keep their place (below the working lines, above the answer), question cards of a tool (a form, a link, what was typed kept across a redraw, answered, declined and expired), questions of Codex in a card (a choice taken, a typed answer, not answered) and the frame of the answer buttons, corrections of a message (cancel, the draft already in the composer kept, a stale turn refused, the draft kept on an error, a chat switch and a reload, one accepted correction per action, the choice the chat offers, the reference carried through the queue, the steer and the history), selected text that stays selected while Codex works, resize, mobile and dark mode, a route that never answers ending after the 15-second limit (the typed text kept, the page free, nothing sent again), the send that carries attached files and the share-sheet download waiting past that limit and still arriving, and a signal of the caller ending the request with its own error. Screenshots: " +
        output,
    );
  } finally {
    await browser.close();
  }
})().catch((error) => {
  console.error(error);
  process.exitCode = 1;
});
