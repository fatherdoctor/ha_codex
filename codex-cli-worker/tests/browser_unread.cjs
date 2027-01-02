// A chat gets the unread mark when an answer arrives that was not seen, and loses it once the end of the chat is in
// view, the page is in front and nothing covers it. The mark is kept on the device: the worker hears nothing of it.
// Run with tests/web_fixture.py serving the page; the chats are answers mocked here. Every text is synthetic.
// browser_smoke.cjs runs this file; it also runs alone.
const assert = require("node:assert/strict");
const path = require("node:path");
const fs = require("node:fs");
const os = require("node:os");

const BASE = "http://127.0.0.1:9137/preview/";
const [OPEN, OTHER] = ["chat-open", "chat-other"];
const LONG_ANSWER = Array.from({ length: 60 }, (_, n) => `Invented light ${n + 1} is off.`).join("\n\n");

/** A worker with two finished chats whose answers are longer than the window. */
class MockWorker {
  constructor() {
    this.minute = 0;
    this.posts = [];
    this.afterPage = null; // What another device does between two pages of the list.
    this.chats = new Map([[OPEN, "Porch lights"], [OTHER, "Garden lights"]].map(([id, title]) =>
      [id, { title, status: "completed", turns: [] }]));
    for (const id of this.chats.keys()) this.answer(id);
  }

  /** The next exchange of a chat ends, a minute after the one before it. */
  answer(id, status = "completed") {
    this.minute += 1;
    const chat = this.chats.get(id);
    const time = new Date(Date.UTC(2026, 11, 1, 12, this.minute)).toISOString();
    Object.assign(chat, { status, updated_at: time });
    chat.turns.push({ turn_id: String(this.minute).padStart(32, "0"), message: "Which lights are off?", status,
      created_at: time, updated_at: time, summary: status === "running" ? "" : LONG_ANSWER });
  }

  /** The ids of the chats that work. */
  working() {
    return [...this.chats.keys()].filter((id) => this.chats.get(id).status === "running");
  }

  task(id) {
    const { title, status, updated_at, turns } = this.chats.get(id);
    return { task_id: id, title, status, created_at: turns[0].created_at, updated_at, summary: "Every light is off.",
      question: "", pinned: false, archived: false, unread: false, can_continue: true, permission_required: false,
      history_incomplete: false, turns, current_turn_id: turns.at(-1).turn_id, queued_message: null };
  }

  reply(route) {
    const request = route.request();
    const [, id, action] = new URL(request.url()).pathname.split("/tasks")[1].split("/");
    if (request.method() !== "GET") this.posts.push(request.url());
    if (!id) {
      const query = new URL(request.url()).searchParams;
      const [from, limit] = [Number(query.get("offset")), Number(query.get("limit"))];
      assert.ok(limit >= 1 && limit <= 500, "the worker refuses a larger page");
      const all = [...this.chats.keys()].map((key) => this.task(key))
        .sort((a, b) => b.updated_at.localeCompare(a.updated_at));
      const json = { ok: true, tasks: all.slice(from, from + limit), total: all.length,
        next_offset: from + limit < all.length ? from + limit : null, queue: [],
        active_task_id: this.working()[0] || null, active_task_ids: this.working(), full: false };
      const change = this.afterPage;
      this.afterPage = null; // It happens once, after the rows of this page were taken.
      change?.();
      return route.fulfill({ json });
    }
    if (action === "activity")
      return route.fulfill({ json: { ok: true, steps: [], seq: 0, turn_id: this.task(id).current_turn_id,
        running: this.working().includes(id), elapsed_ms: 1000 } });
    return route.fulfill({ json: { ok: true, task: this.task(id) } });
  }
}

/** Read the list and the open chat now; an idle page does so every 12 seconds. */
const readNow = (page) => page.evaluate(async () => { await loadList(); await fetchSelected(); });
/** The ids of the chats with the mark. */
const marked = (page) => page.$$eval(".chat-row.unread:has(.unread-dot) .row-main",
  (rows) => rows.map((row) => row.dataset.taskId));
/** Scroll to the end of the open chat. */
const toEnd = (page) => page.evaluate(() => {
  const area = document.getElementById("messages");
  area.scrollTop = area.scrollHeight;
});

// What keeps a user from seeing the answer in the open chat, and how that ends. Without `away` it is seen as it comes.
const CASES = [
  { name: "the end of the chat is in view" },
  { name: "a stopped chat has no answer", status: "cancelled",
    away: () => { document.getElementById("messages").scrollTop = 0; } },
  { name: "scrolled up", marks: true,
    away: () => { document.getElementById("messages").scrollTop = 0; },
    back: toEnd },
  { name: "selected text holds the drawing", marks: true,
    away: () => getSelection().selectAllChildren(document.querySelector("#messages .answer")),
    back: async (page) => {
      await page.evaluate(() => getSelection().removeAllRanges());
      await page.waitForFunction(() => !textHold.waiting);
      assert.deepEqual(await marked(page), [OPEN], "the answer is drawn now, but below the edge");
      await toEnd(page);
    } },
  { name: "the page is behind another one", marks: true,
    away: () => Object.defineProperty(document, "hidden", { configurable: true, get: () => true }),
    back: (page) => page.evaluate(() => {
      delete document.hidden;
      document.dispatchEvent(new Event("visibilitychange"));
    }) },
  { name: "a dialog covers it", marks: true,
    away: () => document.getElementById("share-dialog").showModal(),
    back: (page) => page.evaluate(() => document.getElementById("share-dialog").close()) },
  { name: "the side bar of a phone covers it", marks: true, width: 390,
    away: () => sidebar(true),
    back: (page) => page.locator("#close-sidebar").click() },
];

/** Open the page on the chat OPEN, at its end, in a browser that never saw it before. */
async function openPage(browser, errors, width = 1280) {
  const context = await browser.newContext({ viewport: { width, height: 844 } });
  const page = await context.newPage();
  page.on("pageerror", (error) => errors.push(error.message));
  const worker = new MockWorker();
  await page.route(/\/preview\/tasks(\?|\/)/, (route) => worker.reply(route));
  await page.goto(BASE);
  await page.waitForFunction(() => state.catalog && state.chats.length === 2);
  await page.evaluate((id) => selectChat(id), OPEN);
  await page.waitForFunction(() => chatEndInView());
  assert.deepEqual(await marked(page), [], "the answers from before the first visit have no mark");
  return { context, page, worker };
}

/** One case of the table: an answer arrives in the open chat. */
async function checkOpenChat(browser, errors, item) {
  const { context, page, worker } = await openPage(browser, errors, item.width);
  if (item.away) await page.evaluate(item.away);
  worker.answer(OPEN, item.status);
  await readNow(page);
  await readNow(page); // The mark, or its absence, also holds at the next read.
  assert.deepEqual(await marked(page), item.marks ? [OPEN] : [], item.name);
  if (item.back) {
    await item.back(page);
    await page.waitForFunction(() => !document.querySelector(".unread-dot"));
    await readNow(page);
    assert.deepEqual(await marked(page), [], `${item.name}: seen after that`);
  }
  assert.deepEqual(worker.posts, [], `${item.name}: the mark stays on the device`);
  await context.close();
}

/** The end stays in view when the chat area grows, the chat is drawn, and the area shrinks, all before the next frame. */
async function checkTwoSizesInOneFrame(browser, errors) {
  const { context, page } = await openPage(browser, errors);
  const room = (height) => page.evaluate((px) => { $("composer").style.marginTop = `${px}px`; }, height);
  await room(200);
  await page.waitForFunction(() => chatEndInView());
  await page.evaluate(() => {
    $("composer").style.marginTop = "0";
    renderTask(true);
    $("composer").style.marginTop = "100px";
  });
  await page.waitForFunction(() => chatEndInView(), null, { timeout: 5000 });
  await context.close();
}

/** An answer in another chat is marked, also after a reload, until that chat is opened. */
async function checkOtherChat(browser, output, errors) {
  const { context, page, worker } = await openPage(browser, errors);
  worker.answer(OTHER);
  await readNow(page);
  assert.deepEqual(await marked(page), [OTHER]);
  assert.equal(await page.locator(".unread-dot").getAttribute("aria-label"), "New answer");
  await page.reload();
  await page.locator(".unread-dot").waitFor();
  await page.waitForFunction(() => chatEndInView());
  assert.deepEqual(await marked(page), [OTHER], "the mark is there after a reload");
  await page.screenshot({ path: path.join(output, "unread.png"), animations: "disabled" });
  await page.locator(`[data-task-id="${OTHER}"]`).click();
  await page.waitForFunction(() => !document.querySelector(".unread-dot"));
  await page.reload();
  await page.waitForFunction(() => state.chats.length === 2);
  assert.deepEqual(await marked(page), [], "an answer that was seen stays seen");
  assert.deepEqual(worker.posts, []);
  await context.close();
}

/** An answer that ended between two reads of the list is marked, although the next exchange already has this status. */
async function checkMissedAnswer(browser, errors, next) {
  const { context, page, worker } = await openPage(browser, errors);
  worker.answer(OTHER);
  worker.answer(OTHER, next);
  await readNow(page);
  await page.waitForFunction(() => document.querySelector(".unread-dot"));
  assert.deepEqual(await marked(page), [OTHER], `an answer before a ${next} exchange`);
  await page.locator(`[data-task-id="${OTHER}"]`).click();
  await page.waitForFunction(() => !document.querySelector(".unread-dot"));
  // Away from that chat, and in a page that has to look for the answer again, it stays seen.
  await page.evaluate((id) => selectChat(id), OPEN);
  const looked = page.waitForResponse((response) => response.url().endsWith(`/tasks/${OTHER}`));
  await page.reload();
  await looked;
  await readNow(page);
  assert.deepEqual(await marked(page), [], `seen before a ${next} exchange`);
  assert.deepEqual(worker.posts, []);
  await context.close();
}

/** A message box that grows does not cover the end of the chat, and does not move a user who reads further up. */
async function checkGrowingBox(browser, errors) {
  const { context, page } = await openPage(browser, errors);
  const grow = (height) => page.evaluate(async (px) => {
    $("message").style.height = px;
    for (let frame = 0; frame < 3; frame += 1) await new Promise(requestAnimationFrame);
    return { end: chatEndInView(), top: $("messages").scrollTop };
  }, height);
  assert.equal((await grow("170px")).end, true, "the end stays in view above a taller box");
  await grow("40px");
  await page.evaluate(() => { $("messages").scrollTop = 200; });
  assert.deepEqual(await grow("170px"), { end: false, top: 200 }, "a place further up stays");
  const drawn = await page.evaluate(() => {
    const height = $("messages").clientHeight;
    state.full = true; // The note about the queue comes with this drawing.
    state.signature = "";
    renderTask(true);
    return { lower: $("messages").clientHeight < height, end: chatEndInView() };
  });
  assert.deepEqual(drawn, { lower: true, end: true }, "a note that comes with the chat does not cover its end");
  await context.close();
}

/** The oldest unseen answer keeps its mark when a seen record can make room. */
async function checkStorageLimit(browser, errors) {
  const { context, page, worker } = await openPage(browser, errors);
  worker.answer(OTHER);
  const oldest = Date.parse(worker.task(OTHER).updated_at);
  worker.chats.set("chat-seen", { title: "Hall lights", status: "completed", turns: [] });
  worker.answer("chat-seen");
  const seen = Date.parse(worker.task("chat-seen").updated_at);
  await page.evaluate(({ id, oldest, seen }) => {
    const chats = [[id, { at: oldest, unread: true }], ["chat-seen", { at: seen, unread: false }]];
    for (let index = 0; index < 498; index += 1) {
      chats.push([`stored-${index}`, { at: seen + index + 1, unread: true }]);
    }
    localStorage.setItem("codex-unread-answers", JSON.stringify({ since: oldest - 1, chats }));
    document.getElementById("messages").scrollTop = 0;
  }, { id: OTHER, oldest, seen });
  worker.answer(OPEN);
  await readNow(page);
  await readNow(page); // The dropped seen record does not come back as new.
  assert.deepEqual((await marked(page)).sort(), [OPEN, OTHER].sort());
  await context.close();
}

// What another device does while this one shows 520 chats; the open chat is the last of them, OTHER the one before it.
const LONG_LIST_CASES = [
  { name: "a chat after the first 500 is deleted", change: (worker) => worker.chats.delete(OTHER) },
  { name: "a chat of the first 500 is deleted", change: (worker) => worker.chats.delete("lamp-517") },
  { name: "a chat is deleted between two pages", between: true, change: (worker) => worker.chats.delete("lamp-517") },
  { name: "the last chat moves up between two pages", between: true, change: (worker) => worker.answer(OPEN) },
];

/** A refresh of more than 500 chats drops a deleted one and no other, also when the list changes during the read. */
async function checkLongList(browser, errors, { name, between, change }) {
  const { context, page, worker } = await openPage(browser, errors);
  for (let index = 0; index < 518; index += 1) {
    worker.chats.set(`lamp-${index}`, { title: `Lamp ${index}`, status: "completed", turns: [] });
    worker.answer(`lamp-${index}`);
  }
  await page.evaluate(async (id) => {
    await loadList();
    while (state.next !== null) await loadList(true);
    await selectChat(id);
  }, OPEN);
  await page.waitForFunction((id) => state.id === id && state.task && !state.loading, OPEN);
  const listed = () => page.$$eval(".chat-row .row-main", (rows) => rows.map((row) => row.dataset.taskId).sort());
  const live = () => [...worker.chats.keys()].sort();
  assert.deepEqual(await listed(), live(), `${name}: every chat is loaded`);

  if (between) worker.afterPage = () => change(worker);
  else change(worker);
  await readNow(page);
  const shown = new Set(await listed());
  assert.deepEqual(live().filter((id) => !shown.has(id)), [], `${name}: no chat that exists goes away`);
  if (between) await readNow(page); // The pages did not fit together; the next refresh settles it.
  assert.deepEqual(await listed(), live(), `${name}: only the chats that exist`);
  assert.equal(await page.evaluate(() => state.id), OPEN, `${name}: the open chat stays open`);
  await context.close();
}

/** A chat moving beyond the loaded range must not hide the open chat at a page boundary. */
async function checkBoundaryMove(browser, errors) {
  const { context, page, worker } = await openPage(browser, errors);
  for (let index = 0; index < 598; index += 1) {
    worker.chats.set(`lamp-${index}`, { title: `Lamp ${index}`, status: "completed", turns: [] });
    worker.answer(`lamp-${index}`);
  }
  await page.evaluate(async () => {
    await loadList();
    while (state.chats.length < 520) await loadList(true);
    await selectChat(state.chats[500].task_id);
  });
  const selected = await page.evaluate(() => state.id);
  worker.afterPage = () => { worker.chats.get("lamp-597").updated_at = "2000-01-01T00:00:00.000Z"; };
  await readNow(page);
  assert.equal(await page.evaluate(() => state.id), selected, "the open chat stays open when a chat moves down");
  assert.ok(await page.evaluate((id) => state.chats.some((chat) => chat.task_id === id), selected));
  await context.close();
}

async function testUnread(browser, output, errors) {
  for (const item of CASES) await checkOpenChat(browser, errors, item);
  for (const next of ["running", "cancelled"]) await checkMissedAnswer(browser, errors, next);
  await checkGrowingBox(browser, errors);
  await checkTwoSizesInOneFrame(browser, errors);
  await checkOtherChat(browser, output, errors);
  await checkStorageLimit(browser, errors);
  for (const item of LONG_LIST_CASES) await checkLongList(browser, errors, item);
  await checkBoundaryMove(browser, errors);
  console.log("PASS: an answer that was not seen marks its chat on this device until the end of the chat is in view");
  console.log("PASS: a chat deleted on another device leaves a list of more than 500 chats");
}

module.exports = testUnread;

if (require.main === module) {
  const { chromium } = require("playwright");
  (async () => {
    const output = process.env.CODEX_CHAT_QA_DIR || path.join(os.tmpdir(), "codex-chat-qa");
    fs.mkdirSync(output, { recursive: true });
    const browser = await chromium.launch();
    const errors = [];
    try {
      await testUnread(browser, output, errors);
      assert.deepEqual(errors, []);
    } finally {
      await browser.close();
    }
  })().catch((error) => {
    console.error(error);
    process.exit(1);
  });
}
