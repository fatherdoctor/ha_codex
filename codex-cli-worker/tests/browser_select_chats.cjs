// Several chats selected in the side bar, then archived, restored or deleted together, at phone and desktop width.
// Called from browser_smoke.cjs against web_fixture.py. The test answers the list and the routes of a chat itself, so the
// fixture's own chats stay as they are and a refusal, a slow answer or a lost connection can be played.
const assert = require("node:assert/strict");
const path = require("node:path");

const PAGE = "http://127.0.0.1:9137/preview/";
const SIZES = [{ width: 390, height: 844 }, { width: 1280, height: 900 }];

/** One invented chat; `age` in minutes keeps the order of the list. */
function chat(id, age, fields = {}) {
  const at = new Date(Date.UTC(2026, 0, 1, 12) - age * 60000).toISOString();
  return {
    task_id: id, title: `Chat ${id}`, status: "completed", created_at: at, updated_at: at, summary: "Done",
    question: "", pinned: false, archived: false, can_continue: true, permission_required: false, ...fields,
  };
}
/** The list of most cases: one pinned chat, four others, one that works and one that waits in the queue. */
function sampleChats() {
  return [
    chat("p1", 0, { pinned: true }), chat("c1", 1), chat("c2", 2), chat("c3", 3), chat("c4", 4),
    chat("work", 5, { status: "running" }), chat("wait", 6),
  ];
}
/** More chats than one read of the list can bring: m0, the newest, to m519. */
const longList = (fields = {}) => Array.from({ length: 520 }, (_, index) => chat(`m${index}`, index, fields));
const queued = (id) => ({ task_id: id, queue_id: `q-${id}`, title: `Chat ${id}`, message: "Later", position: 1,
  created_at: "2026-01-01T12:00:00Z" });
const conflict = { status: 409, json: { ok: false, error: "Stop this task before deleting it." } };

/** A promise that the test ends when it wants to. */
function gate() {
  let open;
  const wait = new Promise((resolve) => { open = resolve; });
  return { wait, open };
}

/** Answer the page's requests for the list and for its chats from `world`, and keep what changes a chat. */
async function answer(route, world) {
  const request = route.request();
  const url = new URL(request.url());
  const [, id, part] = /\/tasks(?:\/([^/]+)(?:\/(.+))?)?$/.exec(url.pathname);
  if (!id) {
    if (world.listFails) return route.abort();
    if (world.listRefusal) return route.fulfill(world.listRefusal);
    const rows = url.searchParams.get("archived") === "true" ? world.archived : world.chats;
    const from = Number(url.searchParams.get("offset") || 0);
    const json = {
      ok: true, tasks: rows.slice(from, from + Number(url.searchParams.get("limit"))), total: rows.length,
      queue: world.queue, full: false,
      active_task_ids: rows.filter((row) => row.status === "running").map((row) => row.task_id),
    };
    const held = world.holdList;
    world.holdList = null; // Only this one waits, with the rows of the moment it was asked for.
    if (held) {
      world.listHeld = true;
      await held.wait;
    }
    if (world.listWait) await world.listWait; // Every read waits, also one that the page repeats by itself.
    return route.fulfill({ json });
  }
  const all = [...world.chats, ...world.archived];
  const task = all.find((row) => row.task_id === id);
  if (part === "activity") return route.fulfill({ json: { ok: true, turn_id: "t1", steps: [], seq: 0, running: false } });
  if (request.method() === "GET") {
    if (!task) return route.fulfill({ status: 404, json: { ok: false, error: "task not found" } });
    const turns = [{ turn_id: "t1", message: "Invented question", summary: "Invented answer", status: "completed",
      created_at: task.created_at, completed_at: task.updated_at }];
    return route.fulfill({ json: { ok: true, task: { ...task, turns } } });
  }
  const archived = part === "archive" ? request.postDataJSON().archived : undefined;
  world.sent.push(archived === undefined ? `${request.method()} ${id}` : `archived=${archived} ${id}`);
  const reply = await world.reply(id);
  if (reply === "lost") return route.abort();
  if (reply) return route.fulfill(reply);
  world.chats = world.chats.filter((row) => row.task_id !== id);
  world.archived = world.archived.filter((row) => row.task_id !== id);
  if (archived !== undefined) (archived ? world.archived : world.chats).push({ ...task, archived });
  return route.fulfill({ json: { ok: true } });
}

/** Open the page on `world` with the list in view, and return the actions and readings that the cases share. */
async function open(browser, size, errors, fields = {}) {
  const phone = size.width < 700;
  const context = await browser.newContext({ viewport: size, hasTouch: phone, isMobile: phone });
  const page = await context.newPage();
  page.on("pageerror", (error) => errors.push(error.message));
  const world = {
    chats: sampleChats(), archived: [], queue: [queued("wait")], sent: [], reply: () => null,
    holdList: null, listHeld: false, listWait: null, listFails: false, listRefusal: null, ...fields,
  };
  await page.route(/\/preview\/tasks(?:[/?]|$)/, (route) =>
    answer(route, world).catch((error) => { if (!world.closing) throw error; })); // A poll may be under way at the end.
  await page.goto(PAGE);
  await page.locator(".chat-row").first().waitFor({ state: "attached" });
  if (phone) {
    await page.getByRole("button", { name: "Open conversations", exact: true }).click();
    await page.waitForFunction(() => document.querySelector("#sidebar").getBoundingClientRect().x >= 0);
  }
  const row = (id) => page.locator(`#chat-list .row-main[data-task-id="${id}"]`);
  const it = {
    page, context, world, phone, row,
    bar: page.locator("#select-bar"),
    dialog: page.locator("#delete-dialog"),
    menuItem: async (id, action) => {
      await row(id).focus();
      await page.keyboard.press("Shift+F10");
      await page.locator(`#chat-menu [data-action="${action}"]`).click();
    },
    /** Select chats: the first one through its menu, each other one with a tap. */
    pick: async (first, ...rest) => {
      await it.menuItem(first, "select");
      await it.bar.waitFor();
      for (const id of rest) await row(id).click();
      assert.deepEqual((await it.ticked()).sort(), [first, ...rest].sort(), "the ticked rows");
      await it.checkBar();
    },
    ticked: () => page.locator('#chat-list [aria-checked="true"]').evaluateAll((rows) => rows.map((node) => node.dataset.taskId)),
    listed: () => page.locator("#chat-list .row-main").evaluateAll((rows) => rows.map((node) => node.dataset.taskId)),
    count: () => page.locator("#select-count").textContent(),
    openId: () => page.evaluate(() => state.id),
    reload: () => page.evaluate(async () => { await loadList(); }),
    openChat: async (id) => {
      await row(id).click();
      await page.waitForFunction((chatId) => state.id === chatId && state.task && !state.loading, id);
    },
    sentCount: async (count) => {
      for (let wait = 0; wait < 100 && world.sent.length < count; wait++) await page.waitForTimeout(20);
      assert.equal(world.sent.length, count, `requests sent: ${world.sent}`);
    },
    finished: () => page.waitForFunction(() => !chatBatch.busy),
    checkBar: async () => {
      assert.equal(await it.bar.evaluate((bar) => {
        const side = document.querySelector("#sidebar").getBoundingClientRect();
        const box = bar.getBoundingClientRect();
        return bar.scrollWidth <= bar.clientWidth && box.left >= side.left && box.right <= side.right;
      }), true, "the bar is not wider than the side bar");
    },
    /** The side bar of a phone slides over the chat; it must be open still. */
    checkSidebar: async () => {
      if (phone) assert.equal(await page.evaluate(() => document.body.classList.contains("sidebar-open")), true, "the side bar is open");
    },
  };
  return it;
}

/** Touch the middle of a row for this many milliseconds. */
async function press(it, id, hold) {
  const input = await it.context.newCDPSession(it.page);
  await it.row(id).scrollIntoViewIfNeeded(); // A raw touch does not scroll, and would hit what covers the row.
  const box = await it.row(id).boundingBox();
  const point = { x: box.x + box.width / 2, y: box.y + box.height / 2 };
  // The touch must land on the pressed row itself, not on something that covers it.
  assert.equal(await it.row(id).evaluate((row, at) => {
    const node = document.elementFromPoint(at.x, at.y);
    return Boolean(node) && (node === row || row.contains(node));
  }, point), true, `the press point of ${id} is inside its row`);
  await input.send("Input.dispatchTouchEvent", {
    type: "touchStart", touchPoints: [point],
  });
  await it.page.waitForTimeout(hold);
  await input.send("Input.dispatchTouchEvent", { type: "touchEnd", touchPoints: [] });
}

/**
 * Move m0 out of a list of 520 loaded chats with its own menu, first refused and then done, while a read of the list
 * from before the move is answered only after it.
 */
async function moveFromLongList(it, archived) {
  const { page, world } = it;
  const all = longList().map((row) => row.task_id).sort();
  const others = all.filter((id) => id !== "m0");
  const listed = async () => (await it.listed()).sort();
  if (!archived) await page.locator("#archive-list").click();
  await it.row("m0").waitFor();
  await page.evaluate(async () => { while (state.next !== null) await loadList(true); });
  for (const id of ["m0", "m1"]) {
    await it.openChat(id);
    await page.evaluate((text) => { $("message").value = text; controls(); }, `Draft of ${id}`);
  }

  world.reply = () => conflict;
  await it.menuItem("m0", "archive");
  await page.locator("#sidebar-error").waitFor();
  await it.reload();
  assert.deepEqual(await listed(), all, "a refused move keeps every row");

  world.reply = () => null;
  const early = gate();
  world.holdList = early;
  await page.evaluate(() => { window.earlyRead = loadList(); });
  for (let wait = 0; wait < 100 && !world.listHeld; wait++) await page.waitForTimeout(20);
  assert.equal(world.listHeld, true);
  await it.menuItem("m0", "archive");
  await it.row("m0").waitFor({ state: "detached" });
  early.open();
  await page.evaluate(async () => { await window.earlyRead; });
  assert.deepEqual(await listed(), others, "the older answer does not put the row back");
  await it.reload();
  assert.deepEqual(await listed(), others, "the other rows stay after a refresh");
  assert.deepEqual(world.sent, [`archived=${archived} m0`, `archived=${archived} m0`]);
  assert.deepEqual(await page.evaluate(() => [state.id, $("message").value, state.drafts.get("m0")]),
    ["m1", "Draft of m1", "Draft of m0"], "the open chat and the drafts stay");

  await page.locator("#archive-list").click();
  await it.row("m0").waitFor();
  assert.deepEqual((await listed()).filter((id) => all.includes(id)), ["m0"], "only the moved chat is in the other list");
}

/** Change the number of chats while the 20 loaded rows stay the same; the button for older chats must follow it. */
async function changeTotal(it, before, after) {
  const { page, world } = it;
  const older = page.getByRole("button", { name: "Load older chats", exact: true });
  const all = longList().slice(0, 21);
  const ids = all.map((row) => row.task_id);
  await it.reload();
  assert.deepEqual([await it.listed(), await older.isVisible()], [ids.slice(0, 20), before > 20], `${before} chats`);
  world.chats = all.slice(0, after);
  await it.reload();
  assert.deepEqual([await it.listed(), await older.isVisible()], [ids.slice(0, 20), after > 20], `${after} chats`);
  if (after <= 20) return;
  await older.click();
  await it.row(ids[20]).waitFor();
  assert.deepEqual([await it.listed(), await older.isVisible()], [ids, false], "the button brings the restored chat");
}

/** How the first read of the other list can go, and the line that then tells of it. */
const SWITCH_READS = [
  { name: "is slow", set: { listWait: true } },
  { name: "is lost", set: { listFails: true }, line: "#list-connection" },
  { name: "is refused", set: { listRefusal: { status: 409, json: { ok: false, error: "The list is not ready." } } },
    line: "#sidebar-error" },
];
/** Two lists of 22 chats each, so that both have older chats to load; one recent chat waits in the queue. */
const switchChats = (name, fields = {}) => Array.from({ length: 22 }, (_, index) => chat(`${name}${index}`, index, fields));

/** Go to the archived chats and back while the read of the other list does not bring its rows; then Refresh does. */
async function switchLists(it, { set, line }) {
  const { page, world } = it;
  const older = page.locator("#load-more");
  // The queue is the same in both lists and comes first.
  const rowsOf = (rows) => ["r5", ...rows.slice(0, 20).map((row) => row.task_id).filter((id) => id !== "r5")];
  const shown = async () => [await it.listed(), await page.locator("#chat-list button").count() > 0, await older.isVisible()];
  assert.deepEqual(await shown(), [rowsOf(world.chats), true, true], "the recent chats at the start");
  for (const [rows, first, action] of [[world.archived, "a0", "Restore"], [world.chats, "r0", "Archive"]]) {
    const slow = gate();
    Object.assign(world, set, { listWait: set.listWait ? slow.wait : null });
    await page.locator("#archive-list").click();
    assert.deepEqual(await shown(), [[], false, false], `no old row or button before ${first}`);
    if (line) {
      await page.locator(line).waitFor();
      assert.deepEqual(await shown(), [[], false, false], `no old row or button after the failure before ${first}`);
    }
    Object.assign(world, { listWait: null, listFails: false, listRefusal: null });
    await page.locator("#refresh").click();
    await it.row(first).waitFor();
    slow.open();
    await it.reload();
    assert.deepEqual(await shown(), [rowsOf(rows), true, true], `only the rows of the list with ${first}`);
    await it.pick(first); // Through the menu of the row.
    assert.equal(await page.locator("#select-archive").getAttribute("aria-label"), action);
    await page.locator("#select-close").click();
    await it.bar.waitFor({ state: "hidden" });
  }
}

const CASES = [
  ...SWITCH_READS.map((read) => ({
    name: `the other list ${read.name}`, queue: [queued("r5")], chats: () => switchChats("r"),
    archived: switchChats("a", { archived: true }), run: (it) => switchLists(it, read),
  })),
  ...[[20, 21], [21, 20]].map(([before, after]) => ({
    name: `the button for older chats, from ${before} to ${after} chats`, queue: [],
    chats: () => longList().slice(0, before), run: (it) => changeTotal(it, before, after),
  })),
  { name: "the menu starts the mode and a tap ticks", run: async (it, output, size) => {
    const { page } = it;
    await it.menuItem("c1", "select");
    assert.deepEqual([await it.ticked(), await it.count()], [["c1"], "1 selected"]);
    await it.row("c2").click();
    assert.deepEqual([await it.ticked(), await it.count(), await it.openId()], [["c1", "c2"], "2 selected", null]);
    await page.screenshot({ path: path.join(output, `select-chats-${size.width}.png`), animations: "disabled" });
    const box = page.getByRole("checkbox", { name: "Chat c3", exact: true });
    await box.focus();
    for (const checked of [true, false]) {
      await page.keyboard.press("Space");
      assert.equal(await box.isChecked(), checked, "Space toggles the row");
    }
    if (it.phone) await press(it, "c4", 700);
    else await it.row("c4").click({ button: "right" });
    assert.equal(await page.locator("#chat-menu").isHidden(), true, "no menu in the mode");
    if (it.phone) {
      const small = await page.locator("#select-bar button, #chat-list .row-main").evaluateAll((nodes) =>
        nodes.map((node) => node.getBoundingClientRect()).filter((rect) => rect.width < 43.9 || rect.height < 43.9).length);
      assert.equal(small, 0, "every target is 44 px or more");
    }
    await page.evaluate(() => { document.documentElement.dataset.textSize = "largest"; });
    await it.checkBar();
  } },
  { name: "a chat that works or waits cannot be ticked", run: async (it) => {
    await it.pick("c1");
    for (const id of ["work", "wait"]) {
      await it.row(id).click({ force: true });
      assert.equal(await it.row(id).getAttribute("aria-disabled"), "true", id);
      assert.notEqual(await it.row(id).getAttribute("title"), "", id);
    }
    assert.deepEqual(await it.ticked(), ["c1"]);
    await it.page.locator("#select-all").click();
    assert.deepEqual(await it.ticked(), ["p1", "c1", "c2", "c3", "c4"]);
    await it.page.locator("#select-all").click();
    assert.deepEqual(await it.ticked(), []);
    for (const id of ["#select-archive", "#select-delete"]) assert.equal(await it.page.locator(id).isDisabled(), true, id);
  } },
  { name: "archive and restore", run: async (it) => {
    await it.pick("c3", "p1", "c1");
    await it.bar.getByRole("button", { name: "Archive", exact: true }).click();
    await it.bar.waitFor({ state: "hidden" });
    assert.deepEqual(it.world.sent, ["archived=true p1", "archived=true c1", "archived=true c3"]);
    assert.deepEqual(await it.listed(), ["wait", "c2", "c4", "work"]);
    await it.checkSidebar();
    await it.page.locator("#archive-list").click();
    await it.row("c1").waitFor();
    await it.pick("c1", "p1");
    await it.bar.getByRole("button", { name: "Restore", exact: true }).click();
    await it.bar.waitFor({ state: "hidden" });
    assert.deepEqual(it.world.sent.slice(3), ["archived=false p1", "archived=false c1"]);
  } },
  { name: "delete, after a cancel", run: async (it) => {
    await it.openChat("c1");
    await it.pick("p1", "c1", "c2");
    await it.page.locator("#select-delete").click();
    assert.match(await it.page.locator("#delete-title").textContent(), /3 chats/);
    assert.match(await it.page.locator("#delete-text").textContent(), /1 of them pinned/);
    await it.page.locator("#delete-cancel").click();
    assert.deepEqual([it.world.sent, (await it.ticked()).length], [[], 3]);
    await it.page.locator("#select-delete").click();
    await it.page.locator("#delete-confirm").click();
    await it.bar.waitFor({ state: "hidden" });
    assert.deepEqual(it.world.sent, ["DELETE p1", "DELETE c1", "DELETE c2"]);
    assert.deepEqual([await it.openId(), await it.dialog.isVisible()], [null, false]);
    await it.checkSidebar();
  } },
  { name: "one of three refuses", run: async (it) => {
    it.world.reply = (id) => {
      if (id !== "c2") return null;
      it.world.queue = [queued("c2")];
      return conflict;
    };
    await it.openChat("c1");
    await it.pick("c1", "c2", "c3");
    await it.page.locator("#select-delete").click();
    await it.page.locator("#delete-confirm").click();
    await it.finished();
    assert.deepEqual(it.world.sent, ["DELETE c1", "DELETE c2", "DELETE c3"]);
    assert.deepEqual(await it.listed(), ["c2", "p1", "c4", "work", "wait"]);
    assert.deepEqual([await it.ticked(), await it.openId(), await it.bar.isVisible(), await it.dialog.isVisible()], [[], null, true, false]);
    assert.match(await it.page.locator("#sidebar-error").textContent(), /2 of 3 .*1 is still working/);
    await it.checkSidebar();
  } },
  { name: "one of three is gone already", run: async (it) => {
    it.world.reply = (id) => {
      if (id !== "c2") return null;
      it.world.chats = it.world.chats.filter((row) => row.task_id !== id);
      return { status: 404, json: { ok: false, error: "task not found" } };
    };
    await it.pick("c1", "c2", "c3");
    await it.page.locator("#select-delete").click();
    await it.page.locator("#delete-confirm").click();
    await it.bar.waitFor({ state: "hidden" });
    assert.equal(it.world.sent.length, 3);
    assert.deepEqual(await it.listed(), ["wait", "p1", "c4", "work"]);
  } },
  { name: "the connection is lost", run: async (it) => {
    it.world.reply = (id) => {
      if (id !== "c2") return null;
      it.world.listFails = true;
      return "lost";
    };
    await it.pick("c1", "c2", "c3");
    await it.page.locator("#select-delete").click();
    await it.page.locator("#delete-confirm").click();
    await it.finished();
    assert.deepEqual(it.world.sent, ["DELETE c1", "DELETE c2"]);
    assert.deepEqual([await it.ticked(), (await it.listed()).includes("c1")], [["c2", "c3"], false]);
    assert.equal(await it.page.locator("#sidebar-error").isVisible(), true);
    assert.match(await it.page.locator("#sidebar-error").textContent(), /1 of 3 .*Chat c2/);
  } },
  { name: "nothing else starts while an archive runs", run: async (it) => {
    const { page, world } = it;
    const first = gate();
    world.reply = async (id) => { if (id === "c1") await first.wait; return null; };
    await it.pick("c1", "c2");
    await page.locator("#select-archive").click();
    await it.sentCount(1);
    await page.evaluate(() => {
      document.dispatchEvent(new CustomEvent("thread-action", { detail: { action: "archive", id: "c4" } }));
      openDelete("c4");
      openChatMenu("c4");
      document.getElementById("archive-list").onclick();
      for (const id of ["select-archive", "select-delete"]) document.getElementById(id).onclick();
    });
    assert.deepEqual([await it.dialog.isVisible(), await page.locator("#chat-menu").isVisible()], [false, false]);
    assert.equal(await page.evaluate(() => Boolean(state.archived)), false, "the list did not change");
    for (const id of ["#new-chat", "#archive-list", "#select-close", "#select-all", "#select-archive", "#select-delete"])
      assert.equal(await page.locator(id).isDisabled(), true, id);
    if (it.phone) {
      await page.locator("#close-sidebar").click();
      await page.locator("#scrim").click({ position: { x: 380, y: 600 } });
    }
    await page.keyboard.press("Escape");
    await it.checkSidebar();
    assert.equal(await it.bar.isVisible(), true);
    first.open();
    await it.bar.waitFor({ state: "hidden" });
    assert.deepEqual(world.sent, ["archived=true c1", "archived=true c2"]);
  } },
  { name: "the progress of a delete stays open", run: async (it) => {
    const { page, world } = it;
    const first = gate();
    world.reply = async (id) => { if (id === "c1") await first.wait; return null; };
    await it.pick("c1", "c2");
    await page.locator("#select-delete").click();
    await page.locator("#delete-confirm").click();
    await it.sentCount(1);
    assert.equal(await page.locator("#delete-cancel").isDisabled(), true);
    assert.match(await page.locator("#delete-progress").textContent(), /1 of 2/);
    await page.keyboard.press("Escape");
    await page.keyboard.press("Escape");
    await page.mouse.click(3, 3);
    assert.equal(await it.dialog.isVisible(), true, "the dialog is open still");
    await it.checkSidebar();
    first.open();
    await it.bar.waitFor({ state: "hidden" });
    assert.deepEqual([world.sent.length, await it.dialog.isVisible()], [2, false]);
  } },
  { name: "archive one of more than 500 rows from its menu", queue: [], chats: longList, run: (it) => moveFromLongList(it, true) },
  { name: "restore one of more than 500 rows from its menu", queue: [], chats: () => [chat("c1", 1)],
    archived: longList({ archived: true }), run: (it) => moveFromLongList(it, false) },
  { name: "a list of more than 500 rows", queue: [], chats: longList,
    run: async (it) => {
      const { page, world } = it;
      await page.evaluate(async () => { while (state.next !== null) await loadList(true); });
      assert.equal((await it.listed()).length, 520);
      const early = gate();
      world.holdList = early;
      await page.evaluate(() => { loadList(); });
      for (let wait = 0; wait < 100 && !world.listHeld; wait++) await page.waitForTimeout(20);
      assert.equal(world.listHeld, true);
      await it.pick("m0");
      await page.locator("#select-archive").click();
      await it.bar.waitFor({ state: "hidden" });
      const late = page.waitForResponse(/\/tasks\?/);
      early.open();
      await late;
      await page.waitForTimeout(100); // The page needs a moment to use an answer, if it did.
      await it.reload();
      const listed = await it.listed();
      assert.deepEqual([listed.includes("m0"), listed.length], [false, 519]);
    } },
  { name: "a ticked chat goes away", run: async (it) => {
    await it.pick("c1", "c2");
    it.world.chats = it.world.chats.filter((row) => row.task_id !== "c1");
    await it.reload();
    assert.deepEqual([await it.ticked(), await it.count()], [["c2"], "1 selected"]);
  } },
  { name: "the ways out", archived: [chat("a1", 1, { archived: true })], run: async (it) => {
    const { page, world } = it;
    for (const leave of [
      () => page.locator("#select-close").click(),
      () => page.keyboard.press("Escape"),
      () => page.locator("#archive-list").click(),
    ]) {
      await it.pick("c1");
      assert.equal(await page.locator("#chat-list .row-menu").count(), 0, "no menu buttons in the mode");
      await leave();
      await it.bar.waitFor({ state: "hidden" });
      await page.locator("#chat-list .row-menu").first().waitFor({ state: "attached" });
      await it.checkSidebar();
    }
    // The mode does not start on a list that is still loading.
    await it.row("a1").waitFor();
    const loading = gate();
    world.holdList = loading;
    await page.locator("#archive-list").click();
    await page.evaluate(() => startSelecting("c1"));
    assert.equal(await it.bar.isVisible(), false);
    loading.open();
    await it.row("c1").waitFor();
    await it.pick("c1");
  } },
  { name: "from the menu of the title row", run: async (it) => {
    await it.openChat("c1");
    if (it.phone) await it.page.locator("#close-sidebar").click();
    await it.page.locator(".title-menu:visible").click();
    await it.page.locator('#chat-menu [data-action="select"]').click();
    await it.bar.waitFor();
    await it.checkSidebar();
    assert.deepEqual(await it.ticked(), ["c1"]);
  } },
  { name: "the selection changes under the question, then a single delete", run: async (it) => {
    const { page, world } = it;
    await it.pick("c1", "c2", "c3");
    await page.locator("#select-delete").click();
    world.chats = world.chats.filter((row) => row.task_id !== "c2");
    await it.reload();
    await it.dialog.waitFor({ state: "hidden" });
    assert.deepEqual([world.sent, await it.ticked()], [[], ["c1", "c3"]]);
    assert.equal(await page.locator("#sidebar-error").isVisible(), true);
    await page.locator("#select-close").click();
    await it.menuItem("c1", "delete");
    assert.equal(await page.locator("#delete-title").textContent(), "Delete chat?");
    assert.equal(await page.locator("#delete-text").textContent(),
      "“Chat c1” and its saved history will be removed. This cannot be undone.");
    await page.locator("#delete-confirm").click();
    await it.row("c1").waitFor({ state: "detached" });
    assert.deepEqual(world.sent, ["DELETE c1"]);
  } },
];

module.exports = async function checkSelectChats(browser, output, errors) {
  for (const size of SIZES)
    for (const item of CASES) {
      const label = `select chats: ${item.name} at ${size.width}px`;
      const fields = {};
      if (item.chats) fields.chats = item.chats();
      if (item.queue) fields.queue = item.queue;
      if (item.archived) fields.archived = item.archived;
      const it = await open(browser, size, errors, fields);
      try {
        await item.run(it, output, size);
        if (await it.bar.isVisible()) await it.checkBar();
      } catch (error) {
        error.message = `${label}: ${error.message}`;
        throw error;
      }
      assert.deepEqual(errors, [], label);
      it.world.closing = true;
      await it.context.close();
    }
};
