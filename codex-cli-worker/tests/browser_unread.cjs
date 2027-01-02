// A chat gets the unread mark when an answer arrives that was not seen, and loses it once the end of the chat is in
// view, the page is in front and nothing covers it. The mark is kept on the device: the worker hears nothing of it.
// A list of more chats than one read brings is read a page at a time; a chat another device deleted leaves it at the
// next refresh, also past the first page. The long list is checked in node without a browser or a fixture too, as the
// comment at the call below says; the browser check draws the rows for real.
// Run with tests/web_fixture.py serving the page; the chats are answers mocked here. Every text is synthetic.
// browser_smoke.cjs runs this file; it also runs alone.
const assert = require("node:assert/strict");
const path = require("node:path");
const fs = require("node:fs");
const os = require("node:os");
const vm = require("node:vm");
const { spawnSync } = require("node:child_process");

const BASE = "http://127.0.0.1:9137/preview/";
const [OPEN, OTHER] = ["chat-open", "chat-other"];
const LONG_ANSWER = Array.from({ length: 60 }, (_, n) => `Invented light ${n + 1} is off.`).join("\n\n");
/** The long list holds more chats than one read of it brings; long-0 is the newest of the chats it adds. */
const LONG_COUNT = 505;

/** A worker with two finished chats whose answers are longer than the window. */
class MockWorker {
  constructor() {
    this.minute = 0;
    this.posts = [];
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

  /** Chats older than the two above, so that the list holds more than one read of it brings. */
  olderChats(count) {
    for (let index = 0; index < count; index += 1) {
      const at = new Date(Date.UTC(2026, 0, 1, 12) - index * 60000).toISOString();
      this.chats.set(`long-${index}`, { title: `Chat long-${index}`, status: "completed", created_at: at,
        updated_at: at, turns: [] });
    }
  }

  /** The ids of the chats that work. */
  working() {
    return [...this.chats.keys()].filter((id) => this.chats.get(id).status === "running");
  }

  /** The record the list and the chat route answer with. A chat of the long list has no turns to draw. */
  task(id) {
    const { title, status, updated_at, turns, created_at } = this.chats.get(id);
    return { task_id: id, title, status, created_at: turns[0]?.created_at ?? created_at ?? updated_at, updated_at,
      summary: "Every light is off.", question: "", pinned: false, archived: false, unread: false, can_continue: true,
      permission_required: false, history_incomplete: false, turns, current_turn_id: turns.at(-1)?.turn_id,
      queued_message: null };
  }

  /** The order of the worker: pinned first, then the newest first, then by id. */
  listed() {
    return [...this.chats.keys()].map((key) => this.task(key))
      .sort((a, b) => b.updated_at.localeCompare(a.updated_at) || b.task_id.localeCompare(a.task_id));
  }

  reply(route) {
    const request = route.request();
    const url = new URL(request.url());
    const [, id, action] = url.pathname.split("/tasks")[1].split("/");
    if (request.method() !== "GET") this.posts.push(request.url());
    if (!id) {
      // One page of the list, as the worker answers it: the limit and the offset of the request decide the rows.
      const all = this.listed();
      const from = Number(url.searchParams.get("offset") || 0);
      const size = url.searchParams.get("limit");
      const tasks = size === null ? all.slice(from) : all.slice(from, from + Number(size));
      return route.fulfill({ json: { ok: true, tasks, total: all.length, next_offset: null, queue: [],
        active_task_id: this.working()[0] || null, active_task_ids: this.working(), full: false } });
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

/**
 * A chat that another device deleted leaves the list of this device at its next refresh, also when the list holds more
 * chats than one read of it brings. The refresh reads the pages that reach the oldest loaded chat, and the rows past
 * the first page stay loaded.
 */
const LONG_CASES = [
  { name: "the newest of the long chats", index: 0 },
  { name: "a chat inside the first read", index: 250 },
  { name: "the oldest chat, past the first read", index: LONG_COUNT - 1 },
];

/** One case of that table: the long list is loaded, then another device deletes one chat of it. */
async function checkDeletedFromLongList(browser, errors, item) {
  const { context, page, worker } = await openPage(browser, errors);
  worker.olderChats(LONG_COUNT);
  await page.evaluate(async () => { await loadList(); while (state.next !== null) await loadList(true); });
  assert.equal(await page.evaluate(() => state.chats.length), LONG_COUNT + 2, "every loaded chat has a row");
  const id = `long-${item.index}`;
  worker.chats.delete(id); // Another device deleted the chat.
  await readNow(page);
  assert.equal(await page.locator(`#chat-list [data-task-id="${id}"]`).count(), 0, item.name);
  assert.equal(await page.locator("#chat-list .row-main").count(), LONG_COUNT + 1,
    `${item.name}: the other chats keep their rows`);
  await context.close();
}

/**
 * Load the real chat-unread.js in a small stubbed page (node:vm), without a browser, a fixture or Playwright, and give
 * back its loadList() beside the page's state. renderList() and controls() draw rows and controls with the rest of the
 * page, and this check reads the list itself, so both stand for nothing here. The browser check above draws the same
 * list for real.
 */
function loadListCode() {
  const assets = path.join(__dirname, "..", "web", "assets");
  const context = vm.createContext({
    // What a browser hands to the scripts of the page.
    $: () => ({ innerHTML: "", clientHeight: 0, scrollHeight: 0, scrollTop: 0, hidden: false, dataset: {},
      classList: { add() {}, remove() {}, toggle() { return false; }, contains: () => false },
      setAttribute() {}, removeAttribute() {}, addEventListener() {}, focus() {} }),
    document: { hidden: false, addEventListener() {}, querySelector: () => null, querySelectorAll: () => [],
      activeElement: null },
    window: { addEventListener() {} },
    ResizeObserver: class { observe() {} },
    localStorage: { getItem: () => null, setItem() {}, removeItem() {} },
    // The state chat-core.js and chat-select.js keep while the page runs.
    state: { id: null, task: null, chats: [], queue: [], next: null, active: null, busy: false, loading: false,
      archived: false, listSignature: "", activeIds: new Set(), full: false },
    chatBatch: { busy: false, action: "", progress: "", plan: null, mark: 0, listPending: true },
    // The worker answers here; the other routes of a chat are not part of this check.
    watchRead: async (_name, send) => send(),
    api: async () => { throw new Error("the check answers the list itself"); },
    chatWorks: () => false,
    noteAttention() {},
    selectChat: async () => {},
    renderTask() {},
  });
  vm.runInContext(
    fs.readFileSync(path.join(assets, "chat-unread.js"), "utf8") + "\n;globalThis.__loadList = loadList;",
    context,
    { filename: "chat-unread.js" },
  );
  // Drawing the rows needs the rest of the page, and the check reads the list itself, not the rows.
  vm.runInContext("renderList = () => {};\ncontrols = () => {};", context, { filename: "chat-unread-stub.js" });
  return context;
}

/** The chats the worker holds: the two of the page, then LONG_COUNT older ones, the newest first. */
function workerChats() {
  return [
    { task_id: OPEN, status: "completed", updated_at: "2026-12-01T12:02:00.000Z" },
    { task_id: OTHER, status: "completed", updated_at: "2026-12-01T12:01:00.000Z" },
    ...Array.from({ length: LONG_COUNT }, (_, index) => ({
      task_id: `long-${index}`,
      status: "completed",
      updated_at: new Date(Date.UTC(2026, 0, 1, 12) - index * 60000).toISOString(),
    })),
  ];
}

/**
 * The same table as the browser check above, in node: the long list is loaded, another device deletes one chat of it,
 * and the next refresh drops that chat and keeps the others, also the rows past the first read. Each read of the
 * refresh starts where the one before it stopped, so the reads cover the loaded chats instead of leaving a hole, and
 * the answer carries every row they read. After the table come a move and a delete during such a refresh, and the
 * lists that one read covers.
 */
async function checkLongListInNode() {
  for (const item of LONG_CASES) {
    const context = loadListCode();
    const gone = `long-${item.index}`;
    const all = workerChats().filter((chat) => chat.task_id !== gone); // Another device deleted the chat.
    const asked = [];
    context.api = async (askedFor) => {
      const url = new URL(askedFor, "http://worker.invalid/");
      const from = Number(url.searchParams.get("offset"));
      const size = Number(url.searchParams.get("limit"));
      asked.push([from, size]);
      return { ok: true, tasks: all.slice(from, from + size), total: all.length, next_offset: null, queue: [],
        active_task_id: null, active_task_ids: [], full: false };
    };
    context.state.chats = workerChats();
    const data = await context.__loadList();
    const ids = new Set(context.state.chats.map((chat) => chat.task_id));
    assert.equal(ids.has(gone), false, `${item.name}: a chat another device deleted leaves the list`);
    assert.equal(context.state.chats.length, all.length, `${item.name}: the other chats keep their rows`);
    assert.equal(ids.has(all.at(-1).task_id), true, `${item.name}: the chat past the first read stays`);
    assert.equal(data.tasks.length, all.length, `${item.name}: the answer carries every row the refresh read`);
    assert.ok(asked.length > 1, `${item.name}: the refresh reads more than one page of the long list`);
    for (const [index, [from]] of asked.entries())
      assert.equal(from, index ? asked[index - 1][0] + asked[index - 1][1] : 0,
        `${item.name}: every read starts where the one before it stopped`);
  }
  await checkMovedChatDuringPage();
  await checkDeletedBetweenPages();
  for (const loaded of [20, 500]) await checkListKeepsItsLength(loaded);
}

/** One page of these chats, as the worker answers the request for it. */
function listPage(askedFor, all) {
  const url = new URL(askedFor, "http://worker.invalid/");
  const from = Number(url.searchParams.get("offset"));
  return { ok: true, tasks: all.slice(from, from + Number(url.searchParams.get("limit"))), total: all.length,
    next_offset: null, queue: [], active_task_id: null, active_task_ids: [], full: false };
}

/** A chat of the first page is deleted before the second one is read: the rows that move up are not skipped. */
async function checkDeletedBetweenPages() {
  const context = loadListCode();
  let all = workerChats();
  context.api = async (askedFor) => {
    const answer = listPage(askedFor, all);
    all = all.filter((chat) => chat.task_id !== "long-3");
    return answer;
  };
  context.state.chats = workerChats();
  await context.__loadList();
  const ids = new Set(context.state.chats.map((chat) => chat.task_id));
  assert.deepEqual(all.filter((chat) => !ids.has(chat.task_id)), [], "every chat the worker still holds keeps its row");
}

/** A refresh of a list that fits in one read brings as many rows as were loaded, also when a new chat came. */
async function checkListKeepsItsLength(loaded) {
  const context = loadListCode();
  const all = [{ task_id: "chat-new", status: "completed", updated_at: "2026-12-01T12:03:00.000Z" }, ...workerChats()];
  let reads = 0;
  context.api = async (askedFor) => {
    reads += 1;
    return listPage(askedFor, all);
  };
  context.state.chats = workerChats().slice(0, loaded);
  await context.__loadList();
  assert.deepEqual(Array.from(context.state.chats, (chat) => chat.task_id),
    all.slice(0, loaded).map((chat) => chat.task_id), `${loaded} loaded chats stay ${loaded} rows`);
  assert.equal(reads, 1, `${loaded} loaded chats need one read`);
}

/**
 * A move that the worker confirms while the second page of one refresh of a long list is on its way. The page was
 * asked for before the move and still holds the chat; the mark goes up with the move, so the refresh ends without an
 * answer and the row the move took out stays out.
 */
async function checkMovedChatDuringPage() {
  const context = loadListCode();
  const all = workerChats();
  const moved = "long-3";
  context.api = async (askedFor) => {
    const url = new URL(askedFor, "http://worker.invalid/");
    const from = Number(url.searchParams.get("offset"));
    const tasks = all.slice(from, from + Number(url.searchParams.get("limit")));
    if (from > 0) {
      // The worker built this page before the move; the move is confirmed while the page travels back.
      context.chatBatch.mark += 1;
      context.state.chats = context.state.chats.filter((chat) => chat.task_id !== moved);
    }
    return { ok: true, tasks, total: all.length, next_offset: null, queue: [], active_task_id: null,
      active_task_ids: [], full: false };
  };
  context.state.chats = workerChats();
  assert.equal(await context.__loadList(), null, "a move confirmed during the read drops the answer of the refresh");
  assert.equal(context.state.chats.some((chat) => chat.task_id === moved), false,
    "the moved chat stays out of the list");
}

async function testUnread(browser, output, errors) {
  for (const item of CASES) await checkOpenChat(browser, errors, item);
  for (const next of ["running", "cancelled"]) await checkMissedAnswer(browser, errors, next);
  for (const item of LONG_CASES) await checkDeletedFromLongList(browser, errors, item);
  await checkGrowingBox(browser, errors);
  await checkTwoSizesInOneFrame(browser, errors);
  await checkOtherChat(browser, output, errors);
  await checkStorageLimit(browser, errors);
  console.log("PASS: an answer that was not seen marks its chat on this device until the end of the chat is in view, "
    + "and a chat another device deleted leaves the long list");
}

module.exports = testUnread;

// The node check has to wait for loadList(), and a load of this file must end with an error when the check fails, so
// the check runs in a child of this process and the load reads the end of it. A change to loadList() then turns the
// load itself red even where the browser check below cannot start. Where no child can start, the end of the check
// stays in the exit code of this process.
const core = process.argv[2] === "core"; // The check alone, as "node browser_unread.cjs core" asks for it.
const child = process.env.CODEX_UNREAD_CORE === "1"; // The child the block below sends.
if (!core && !child) {
  const end = spawnSync(process.execPath, [__filename, "core"], {
    encoding: "utf8",
    env: { ...process.env, CODEX_UNREAD_CORE: "1" },
  });
  if (end.error) checkLongListInNode().catch((error) => { console.error(error); process.exitCode = 1; });
  else if (end.status !== 0)
    throw new Error(`the node check of the long list failed:\n${end.stderr || end.stdout}`);
}

if (require.main === module) {
  if (core || child) {
    checkLongListInNode().then(
      () => console.log("PASS (core): a chat another device deleted leaves the long list at its next refresh, the "
        + "other chats keep their rows, the reads of one refresh run on, the answer carries every row it read, and a "
        + "move confirmed during a read drops the answer of that refresh"),
      (error) => {
        console.error(error);
        process.exit(1);
      },
    );
  } else {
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
}
