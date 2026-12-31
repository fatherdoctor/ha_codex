// Stop says whether it worked: a line while it is under way, then that the chat stopped, or after 8 seconds that it
// did not, with the button back. A second press while one is under way sends nothing. A stopped chat that the worker
// still holds says Stopping, also after a reload, and can be deleted once it says Stopped.
// Run with tests/web_fixture.py serving the page; the chat is an answer mocked here. Every text is synthetic.
// browser_smoke.cjs runs this file; it also runs alone.
const assert = require("node:assert/strict");

const BASE = "http://127.0.0.1:9137/preview/";
const CHAT = "chat-stop";
const TIME = "2026-12-01T12:00:00Z";
const WAITING = "Then list the invented garden lights.";
const REFUSAL = "An invented reason to wait.";
const [STOPPING, STOPPED, FAILED] = ["Stopping…", "Stopped.", "Could not stop. It still works."];

/**
 * A worker with one chat that works. It refuses a Stop, or holds it until finishStop(). With `overdue`, the stopped
 * turn does not end: the chat keeps its runner, and cannot be deleted, until the test clears `overdue`.
 */
class MockWorker {
  constructor(refuses, overdue = false) {
    Object.assign(this, { refuses, overdue, works: true, deleted: false, stops: 0, held: null });
  }

  task() {
    const status = this.works ? "running" : "cancelled";
    const turn = { turn_id: "1".repeat(32), message: "List the invented lights.", status, created_at: TIME, summary: "" };
    return { task_id: CHAT, title: "Synthetic chat", status, created_at: TIME, updated_at: TIME, summary: "",
      question: "", pinned: false, archived: false, can_continue: true, permission_required: false,
      history_incomplete: false, turns: [turn], current_turn_id: turn.turn_id, queued_message: null };
  }

  answer(route) {
    const [, id, action] = new URL(route.request().url()).pathname.split("/tasks")[1].split("/");
    const active = this.works || this.overdue ? [CHAT] : [];
    const tasks = this.deleted ? [] : [this.task()];
    if (!id)
      return route.fulfill({ json: { ok: true, tasks, total: tasks.length, next_offset: null, queue: [],
        active_task_id: active[0] || null, active_task_ids: active, full: false } });
    if (route.request().method() === "DELETE") {
      if (active.length) return route.fulfill({ status: 409, json: { ok: false, error: REFUSAL } });
      this.deleted = true;
      return route.fulfill({ json: { ok: true, task_id: CHAT, deleted: true } });
    }
    if (this.deleted) return route.fulfill({ status: 404, json: { ok: false, error: "task not found" } });
    if (action === "activity")
      return route.fulfill({ json: { ok: true, steps: [], seq: 0, turn_id: this.task().current_turn_id,
        running: this.works, elapsed_ms: 1000 } });
    if (action === "cancel") {
      this.stops += 1;
      if (this.refuses) return route.fulfill({ status: 500, json: { ok: false, error: "An invented refusal." } });
      this.held = route;
      return undefined;
    }
    return route.fulfill({ json: { ok: true, task: this.task() } });
  }

  /** The chat ends, and the held Stop gets its answer with the message that waited. */
  finishStop() {
    this.works = false;
    return this.held.fulfill({ json: { ok: true, task_id: CHAT, status: "cancelled", returned_message: WAITING } });
  }
}

const CASES = [
  { name: "the worker stops the chat", refuses: false, fails: false },
  { name: "the answer comes after the limit", refuses: false, fails: true },
  { name: "the worker refuses, then a new press works", refuses: true, fails: true, pressAgain: true },
];

/** Wait until the line above the message box starts with these words. */
function noticeSays(page, words) {
  return page.waitForFunction((text) => {
    const notice = document.getElementById("notice");
    return !notice.hidden && notice.textContent.startsWith(text);
  }, words);
}

/** One case of the table: press Stop, press again while it is under way, and follow it to its end. */
async function checkCase(browser, errors, item) {
  const context = await browser.newContext({ viewport: { width: 1280, height: 900 } });
  const page = await context.newPage();
  page.on("pageerror", (error) => errors.push(error.message));
  const worker = new MockWorker(item.refuses);
  await page.route(/\/preview\/tasks(\?|\/)/, (route) => worker.answer(route));
  await page.goto(BASE);
  await page.waitForFunction(() => state.catalog && state.chats.length === 1);
  await page.evaluate((id) => selectChat(id), CHAT);
  const button = page.locator("#cancel");

  const pressed = Date.now();
  await button.click();
  await noticeSays(page, STOPPING);
  assert.equal(await button.isDisabled(), true, `${item.name}: the button waits`);
  // Past the disabled button too, as a press that came just before it was disabled.
  await page.evaluate(() => { stopButton.onclick(); });
  if (item.fails) {
    await noticeSays(page, FAILED);
    const waited = Date.now() - pressed;
    assert.ok(waited >= 7900 && waited < 12000, `${item.name}: said so after ${waited} ms`);
    assert.equal(await button.isVisible(), true, `${item.name}: the button is there`);
    assert.equal(await button.isEnabled(), true, `${item.name}: the button is back`);
  }
  assert.equal(worker.stops, 1, `${item.name}: the second press sent nothing`);
  if (item.pressAgain) {
    worker.refuses = false;
    await button.click();
    await noticeSays(page, STOPPING);
    await page.waitForFunction(() => document.getElementById("error").hidden);
  }
  // The press reaches the mocked worker a moment after the line shows.
  for (let turn = 0; !worker.held && turn < 50; turn += 1) await page.waitForTimeout(100);
  await worker.finishStop();
  await noticeSays(page, STOPPED);
  await page.waitForFunction(() => !state.busy && document.getElementById("cancel").hidden);
  assert.equal(worker.stops, item.pressAgain ? 2 : 1, `${item.name}: one request for each press that counts`);
  assert.equal(await page.locator("#message").inputValue(), WAITING, `${item.name}: the waiting message is back`);
  await context.close();
}

/** Wait until the open chat's title row and its row in the list both show this status. */
function chatSays(page, word) {
  return page.waitForFunction((text) =>
    document.getElementById("chat-status").textContent.startsWith(text) &&
    document.querySelector("#chat-list .row-meta")?.textContent.startsWith(text), word);
}

/** Open the menu of the open chat and return its Delete button. */
async function deleteItem(page) {
  await page.locator("#title-menu:visible, #phone-title-menu:visible").first().click();
  return page.locator('#chat-menu [data-action="delete"]');
}

/** A turn that ignores the interrupt: the chat says Stopping until the worker lets it go, and only then it goes away. */
async function checkOverdue(browser, errors, viewport) {
  const label = `overdue at ${viewport.width}`;
  const context = await browser.newContext({ viewport });
  const page = await context.newPage();
  page.on("pageerror", (error) => errors.push(error.message));
  const worker = new MockWorker(false, true);
  await page.route(/\/preview\/tasks(\?|\/)/, (route) => worker.answer(route));
  await page.goto(BASE);
  await page.waitForFunction(() => state.catalog && state.chats.length === 1);
  await page.evaluate((id) => selectChat(id), CHAT);
  await page.locator("#cancel").click();
  for (let turn = 0; !worker.held && turn < 50; turn += 1) await page.waitForTimeout(100);
  await worker.finishStop();
  await page.waitForFunction(() => !state.busy && document.getElementById("cancel").hidden);
  await chatSays(page, "Stopping");
  await noticeSays(page, STOPPING);

  // The page is opened again: the state comes from the worker, not from the press.
  await page.reload();
  await page.waitForFunction((id) => state.catalog && state.task?.task_id === id, CHAT);
  await chatSays(page, "Stopping");
  await noticeSays(page, STOPPING);
  const waiting = await deleteItem(page);
  assert.equal(await waiting.isDisabled(), true, `${label}: Delete waits`);
  assert.equal(await waiting.locator("small").isVisible(), true, `${label}: the menu says why`);
  await page.keyboard.press("Escape");
  // A question that was already open when the page learned of the wait: the worker refuses, and its reason shows.
  await page.evaluate((id) => openDelete(id), CHAT);
  await page.locator("#delete-confirm").click();
  await page.waitForFunction((text) => document.getElementById("delete-error").textContent === text, REFUSAL);
  await page.locator("#delete-cancel").click();
  assert.equal(worker.deleted, false, `${label}: the chat stays`);

  // The turn ends: the page finds out by itself, and the same Delete works.
  worker.overdue = false;
  await chatSays(page, "Stopped");
  await noticeSays(page, STOPPED);
  const ready = await deleteItem(page);
  assert.equal(await ready.isEnabled(), true, `${label}: Delete is back`);
  assert.equal(await ready.locator("small").count(), 0, `${label}: nothing to explain`);
  await ready.click();
  await page.locator("#delete-confirm").click();
  await page.waitForFunction(() => state.id === null && !state.chats.length);
  assert.equal(worker.deleted, true, `${label}: the chat is deleted`);
  await context.close();
}

async function testStop(browser, errors) {
  for (const item of CASES) await checkCase(browser, errors, item);
  for (const viewport of [{ width: 390, height: 844 }, { width: 1280, height: 900 }])
    await checkOverdue(browser, errors, viewport);
  console.log("PASS: Stop says that it is under way, that the chat stopped, or after 8 seconds that it did not");
  console.log("PASS: a stopped chat says Stopping, and cannot be deleted, until the worker lets it go");
}

module.exports = testStop;

if (require.main === module) {
  const { chromium } = require("playwright");
  (async () => {
    const browser = await chromium.launch();
    const errors = [];
    try {
      await testStop(browser, errors);
      assert.deepEqual(errors, []);
    } finally {
      await browser.close();
    }
  })().catch((error) => {
    console.error(error);
    process.exit(1);
  });
}
