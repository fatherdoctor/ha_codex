// The answer appears word by word while Codex writes it, and the full answer takes the place of these words.
// Each row of the table is what the worker sent and what the page shows, on a phone and wide. A stopped answer keeps
// its words above the stop line, also after a reload and after a later message.
// Run with tests/web_fixture.py serving the page; the chats are answers mocked here, so the fixture's own chats stay
// as they are. The mock keeps what the page sent. Every text is synthetic.
// browser_smoke.cjs runs this file; it also runs alone.
const assert = require("node:assert/strict");

const BASE = "http://127.0.0.1:9137/preview/";
const SIZES = [{ width: 390, height: 844 }, { width: 1280, height: 900 }];
const TIME = "2026-12-01T12:00:00Z";
const [OPEN, OTHER] = ["chat-words", "chat-words-other"];
const [OLD_TURN, LIVE_TURN, NEXT_TURN, OTHER_TURN] = ["1", "2", "3", "4"].map((sign) => sign.repeat(32));
const PIECES = ["The porch ", "light is ", "on, and ", "the hall ", "light is off."];
const FULL = PIECES.join("");
const NOTE = "Reading the invented list of lights.";
const OTHER_WORDS = "Words of the other chat.";

/** Sixty short paragraphs, so that the chat scrolls. */
const paragraphs = (word) => Array.from({ length: 60 }, (_, index) => `${word} line ${index}.`).join("\n\n");

/** One invented exchange with the steps and the words that the worker has for it. */
function turn(id, fields) {
  return { turn_id: id, message: "List the invented lights.", status: "running", created_at: TIME, started_at: TIME,
    summary: "", steps: [], partial: "", ...fields };
}

/** A worker with two chats that work. It keeps each request of the page, and can hold the steps read of one chat. */
class MockWorker {
  constructor() {
    this.chats = new Map([
      [OPEN, [turn(OLD_TURN, { status: "completed", completed_at: TIME, summary: paragraphs("Old") }), turn(LIVE_TURN)]],
      [OTHER, [turn(OTHER_TURN, { partial: OTHER_WORDS })]],
    ]);
    this.live = this.chats.get(OPEN)[1];
    this.sent = [];
    this.holdId = null;
    this.held = [];
  }

  task(id) {
    const turns = this.chats.get(id).map(({ steps, partial, ...saved }) => saved);
    const last = turns.at(-1);
    return { task_id: id, title: "Synthetic chat", status: last.status, created_at: TIME, updated_at: TIME,
      summary: last.summary, question: "", pinned: false, archived: false, can_continue: true,
      permission_required: false, history_incomplete: false, turns, current_turn_id: last.turn_id, queued_message: null };
  }

  /** The steps after a number and, whatever that number is, the words: the shape of the worker's own reply. */
  steps(id, query) {
    const turns = this.chats.get(id);
    const asked = query.get("turn") ? turns.find((item) => item.turn_id === query.get("turn")) : turns.at(-1);
    const running = asked.status === "running";
    return { ok: true, turn_id: asked.turn_id, seq: asked.steps.length, running, total: asked.steps.length,
      steps: asked.steps.slice(Number(query.get("after") || 0)), ...(asked.partial ? { partial: asked.partial } : {}),
      ...(running ? { elapsed_ms: 3000 } : {}) };
  }

  answer(route) {
    const url = new URL(route.request().url());
    const [, id, action = ""] = url.pathname.split("/tasks")[1].split("/");
    this.sent.push({ method: route.request().method(), id, action });
    if (!id) {
      const tasks = [...this.chats.keys()].map((chat) => this.task(chat));
      const active = tasks.filter((task) => task.status === "running").map((task) => task.task_id);
      return route.fulfill({ json: { ok: true, tasks, total: tasks.length, next_offset: null, queue: [],
        active_task_id: active[0] || null, active_task_ids: active, full: false } });
    }
    if (action === "activity") {
      const reply = { json: this.steps(id, url.searchParams) };
      if (id !== this.holdId) return route.fulfill(reply);
      this.held.push(() => route.fulfill(reply));
      return undefined;
    }
    if (action === "cancel") {
      // The words stay with the exchange, as the worker saves them with its steps.
      Object.assign(this.live, { status: "cancelled", summary: "Task cancelled", completed_at: TIME });
      return route.fulfill({ json: { ok: true, task_id: id, status: "cancelled" } });
    }
    return route.fulfill({ json: { ok: true, task: this.task(id) } });
  }

  /** How many times the page has asked for the steps of the open chat. */
  reads() {
    return this.sent.filter(({ id, action }) => id === OPEN && action === "activity").length;
  }

  /** The turn ends with its full answer, and the worker withdraws the words. */
  finish(summary = FULL) {
    Object.assign(this.live, { status: "completed", completed_at: TIME, summary, partial: "" });
  }
}

/** Wait on this side until the check holds. */
async function until(page, check, label) {
  for (let wait = 0; wait < 100; wait++) {
    if (await check()) return;
    await page.waitForTimeout(100);
  }
  assert.fail(`${label}: waited too long`);
}

/** The words in the place of the answer that is not complete; empty when the page shows none. */
const shownWords = (page) => page.evaluate(() => {
  const box = document.getElementById("answer-words");
  return box && !box.hidden ? box.innerText.trim() : "";
});

/** The worker has written this much; wait until the page shows exactly that. */
async function write(page, worker, text, label) {
  worker.live.partial = text;
  await until(page, async () => await shownWords(page) === text.trim(), `${label}: the page shows "${text.slice(0, 40)}"`);
}

/** The full answer stands once, and no other copy of its words is left. */
async function standsOnce(page, label) {
  await page.locator("#messages .exchange").nth(1).locator(".answer > .message").waitFor();
  const seen = await page.evaluate((full) => ({
    answers: [...document.querySelectorAll("#messages .exchange:nth-of-type(2) .answer .message")]
      .map((node) => node.textContent.trim()),
    copies: document.getElementById("messages").textContent.split(full).length - 1,
  }), FULL);
  assert.deepEqual(seen, { answers: [FULL], copies: 1 }, `${label}: the whole answer stands once`);
}

/** Tell the page that its tab is away or back. */
const setAway = (page, away) => page.evaluate((hidden) => {
  Object.defineProperty(document, "hidden", { configurable: true, get: () => hidden });
  document.dispatchEvent(new Event("visibilitychange"));
}, away);

const scrollTop = (page) => page.locator("#messages").evaluate((node) => node.scrollTop);
const fromEnd = (page) => page.locator("#messages").evaluate((node) =>
  node.scrollHeight - node.scrollTop - node.clientHeight);

/** The stopped exchange shows these words, one stop line below them, and nothing else. */
async function aboveStopLine(page, words, label) {
  await until(page, () => page.evaluate((text) => {
    const exchange = document.querySelectorAll("#messages .exchange")[1];
    const line = [...exchange?.querySelectorAll(".turn-meta") || []].find((node) => node.textContent.startsWith("Stopped"));
    const box = exchange?.querySelector(".answer-words");
    return Boolean(line && box) && box.textContent.trim() === text &&
      box.getBoundingClientRect().height > 0 && box.getBoundingClientRect().bottom <= line.getBoundingClientRect().top &&
      !exchange.innerText.includes("Task cancelled");
  }, words.trim()), label);
}

const ROWS = [
  { name: "five pieces of one answer", async check(page, worker, label) {
    for (let count = 1; count <= PIECES.length; count++)
      await write(page, worker, PIECES.slice(0, count).join(""), label);
    worker.finish();
    await standsOnce(page, label);
  } },
  { name: "a picture before the growing answer", async check(page, worker, label) {
    worker.live.attachments = [{ kind: "image", attachment_id: "a".repeat(32), place: "before_answer" }];
    await page.locator("#messages .exchange").nth(1).locator(".attachments-first").waitFor();
    await write(page, worker, PIECES[0], label);
    assert.equal(await page.locator(".attachments-first + .answer-words").count(), 1,
      `${label}: the picture stays above the words`);
    worker.finish();
    await standsOnce(page, label);
  } },
  { name: "the turn ends while the tab is away", async check(page, worker, label) {
    await write(page, worker, PIECES[0], label);
    await setAway(page, true);
    await page.waitForTimeout(500); // A read that was on its way is over.
    const before = worker.reads();
    worker.finish();
    await page.waitForTimeout(1500);
    assert.equal(worker.reads(), before, `${label}: a tab that is away reads nothing`);
    await setAway(page, false);
    await standsOnce(page, label);
  } },
  { name: "a commentary message", async check(page, worker, label) {
    worker.live.steps.push({ index: 0, seq: 1, kind: "message", phase: "commentary", status: "done", text: NOTE });
    await page.locator("#activity-text").getByText(NOTE, { exact: true }).waitFor();
    assert.equal(await shownWords(page), "", `${label}: it is no part of the answer`);
    await write(page, worker, PIECES[0], label);
    assert.equal(await page.locator("#activity-text").innerText(), NOTE, `${label}: it stays with the steps`);
    worker.finish();
    await standsOnce(page, label);
    assert.equal((await page.locator("#activity-steps > .message").textContent()).trim(), NOTE,
      `${label}: it is in the list of steps at the end`);
  } },
  { name: "a second chat sends words", async check(page, worker, label) {
    // The steps read of the other chat gets its answer only after this chat is open again.
    worker.holdId = OTHER;
    await page.evaluate((id) => selectChat(id), OTHER);
    await until(page, () => worker.held.length > 0, `${label}: the other chat is read`);
    await page.evaluate((id) => selectChat(id), OPEN);
    await write(page, worker, PIECES[0], label);
    worker.holdId = null;
    for (const release of worker.held) await release();
    await write(page, worker, PIECES[0] + PIECES[1], label);
    assert.ok(!(await page.locator("#messages").textContent()).includes(OTHER_WORDS), `${label}: they stay out of this chat`);
  } },
  { name: "text is selected in an older answer", async check(page, worker, label) {
    await write(page, worker, PIECES[0], label);
    const selected = () => page.evaluate(() => getSelection().toString().trim());
    await page.locator("#messages .exchange").first().locator(".answer .message p").nth(5).evaluate((node) => {
      node.scrollIntoView({ block: "center" });
      getSelection().selectAllChildren(node);
    });
    assert.equal(await selected(), "Old line 5.", `${label}: the text is selected`);
    for (const count of [2, 3]) {
      const text = PIECES.slice(0, count).join("");
      worker.live.partial = text;
      await page.waitForFunction((words) => state.activity.partial === words, text);
      assert.equal(await selected(), "Old line 5.", `${label}: the selection stays at piece ${count}`);
    }
    await page.evaluate(() => getSelection().removeAllRanges());
    await write(page, worker, PIECES.slice(0, 3).join(""), label);
  } },
  { name: "the user scrolled up", async check(page, worker, label) {
    await write(page, worker, PIECES[0], label);
    await page.locator("#messages").evaluate((node) => { node.scrollTop = 0; });
    const long = `${PIECES[0]}\n\n${paragraphs("New")}`;
    worker.live.partial = long;
    await page.locator("#answer-words").getByText("New line 59.", { exact: true }).waitFor();
    assert.equal(await scrollTop(page), 0, `${label}: the page does not jump`);
    // At the end of the chat the page follows the words.
    await page.locator("#messages").evaluate((node) => { node.scrollTop = node.scrollHeight; });
    worker.live.partial = `${long}\n\n${paragraphs("Last")}`;
    await page.locator("#answer-words").getByText("Last line 59.", { exact: true }).waitFor();
    assert.ok(await fromEnd(page) < 100, `${label}: the end stays in view for a user who is there`);
  } },
  { name: "stop in the middle, then reload", posts: ["cancel"], async check(page, worker, label) {
    const words = PIECES.slice(0, 2).join("");
    await write(page, worker, words, label);
    await page.locator("#cancel").click();
    await aboveStopLine(page, words, `${label}: after the stop`);
    await page.reload();
    await aboveStopLine(page, words, `${label}: after the reload`);
    // A later message makes it an earlier exchange, whose saved words the page asks for by its turn.
    worker.chats.get(OPEN).push(turn(NEXT_TURN, { status: "completed", completed_at: TIME, summary: "A later answer." }));
    await page.reload();
    await aboveStopLine(page, words, `${label}: after a later message`);
  } },
  { name: "failure after some words", async check(page, worker, label) {
    const words = PIECES[0];
    const summary = "Could not finish the request.";
    await write(page, worker, words, label);
    Object.assign(worker.live, { status: "failed", summary, completed_at: TIME });
    await until(page, () => page.evaluate(({ words, summary }) => {
      const answer = document.querySelectorAll("#messages .exchange")[1]?.querySelector(".answer");
      const box = answer?.querySelector(".answer-words:not([hidden])");
      const error = answer?.querySelector(".answer-words + .message");
      const line = answer?.querySelector(".turn-meta");
      return box?.textContent.trim() === words && error?.textContent.trim() === summary &&
        line?.textContent.startsWith("Failed · ") &&
        box.getBoundingClientRect().bottom <= error.getBoundingClientRect().top;
    }, { words: words.trim(), summary }), label);
  } },
  { name: "a mark that is not closed yet", async check(page, worker, label) {
    for (const [written, shown] of [["The **por", "The por"], ["The **porch*", "The porch"], ["The **porch** is `o", "The porch is o"],
      ["The **porch** is `on`", "The porch is on"], ["The light is *on*", "The light is on"], ["The *", "The"],
      ["Two * three", "Two * three"], ["The **porch\nlight", "The porch\nlight"],
      ["The **porch\nlight**", "The porch\nlight"], ["Try `**` now", "Try ** now"]]) {
      worker.live.partial = written;
      await until(page, async () => await shownWords(page) === shown, `${label}: "${written}"`);
    }
  } },
  { name: "no piece at all", async check(page, worker, label) {
    const before = worker.reads();
    await until(page, () => worker.reads() >= before + 2, `${label}: the page reads the steps`);
    assert.equal(await shownWords(page), "", `${label}: nothing stands in for the answer`);
    worker.finish();
    await standsOnce(page, label);
  } },
];

/** One row at one size, in a page and with a worker of its own. */
async function checkRow(browser, errors, viewport, { name, check, posts = [] }) {
  const label = `${name} at ${viewport.width}px`;
  const context = await browser.newContext({ viewport });
  try {
    const page = await context.newPage();
    page.on("pageerror", (error) => errors.push(error.message));
    const worker = new MockWorker();
    await page.route(/\/preview\/tasks(\?|\/)/, (route) => worker.answer(route));
    await page.goto(BASE);
    await page.waitForFunction(() => state.catalog && state.chats.length === 2);
    await page.evaluate((id) => selectChat(id), OPEN);
    await page.waitForFunction(() => state.activity?.loaded);
    await check(page, worker, label);
    assert.deepEqual(worker.sent.filter(({ method }) => method !== "GET").map(({ action }) => action), posts,
      `${label}: the page sends nothing else`);
  } finally {
    await context.close();
  }
}

async function testLiveWords(browser, errors) {
  for (const viewport of SIZES)
    for (const row of ROWS) await checkRow(browser, errors, viewport, row);
  assert.deepEqual(errors, [], "no page error");
  console.log("PASS: the answer appears word by word, once, in its own chat, and a stopped one keeps its words");
}

module.exports = testLiveWords;

if (require.main === module) {
  const { chromium } = require("playwright");
  (async () => {
    const browser = await chromium.launch(
      process.env.CODEX_CHAT_BROWSER ? { channel: process.env.CODEX_CHAT_BROWSER } : {});
    try {
      await testLiveWords(browser, []);
    } finally {
      await browser.close();
    }
  })().catch((error) => {
    console.error(error);
    process.exit(1);
  });
}
