// Where the permission cards of an exchange stand: below the working lines and above the answer, in the order of the
// requests, waiting or answered. Called from browser_smoke.cjs against web_fixture.py.
// 1. Live: a waiting card is below the working lines, and its closed line stays there after "Allow once".
// 2. Invented exchanges, at phone and desktop width: the order, no card twice, no line wider than its exchange.
// 3. A new card above a long partial answer comes into view once; answering it leaves the card and the scroll there.
const assert = require("node:assert/strict");
const path = require("node:path");

const PAGE = "http://127.0.0.1:9137/preview/";
const CHAT = "preview-00";
const SIZES = [{ width: 390, height: 844 }, { width: 1280, height: 900 }];
// Two gaps may differ by this much (rounding of the layout).
const GAP_TOLERANCE = 2;

/** One invented request; its scope names it in the measured order. */
function request(name, status) {
  return {
    approval_id: `card-place-${name}`, status, scope: name, can_allow: true,
    command: `cat /homeassistant/${name}.yaml ${"and-a-long-file-name-".repeat(12)}`,
  };
}

/** One invented exchange; `fields` replaces its parts. */
function turn(id, fields) {
  return {
    turn_id: id, message: `Question ${id}`, status: "completed", created_at: "2026-01-01T10:00:00+00:00",
    started_at: "2026-01-01T10:00:00+00:00", completed_at: "2026-01-01T10:00:09+00:00", ...fields,
  };
}

const RUNNING = { status: "running", completed_at: null };
const ANSWERED = [request("one", "allowed"), request("two", "denied")];
const ONE_WAITS = [request("one", "allowed"), request("two", "pending")];
const FIRST_WAITS = [request("one", "pending"), request("two", "allowed")];
const CASES = [
  { name: "finished", turns: [turn("t1", { summary: "Answer", approvals: ANSWERED })],
    order: ["message", "work", "one", "two", "answer"], even: true, picture: true },
  { name: "earlier", turns: [turn("t1", { summary: "Answer", approvals: ANSWERED }), turn("t2", { summary: "Later" })],
    order: ["message", "work", "one", "two", "answer"], even: true },
  { name: "running, no answer", turns: [turn("t1", { ...RUNNING, approvals: ONE_WAITS })],
    order: ["message", "work", "one", "two"] },
  { name: "running, partial answer", turns: [turn("t1", { ...RUNNING, summary: "Part", approvals: ONE_WAITS })],
    order: ["message", "work", "one", "two", "answer"] },
  { name: "running, the first one waits", turns: [turn("t1", { ...RUNNING, summary: "Part", approvals: FIRST_WAITS })],
    order: ["message", "work", "one", "two", "answer"] },
  { name: "no answer and no work", turns: [turn("t1", { status: "failed", approvals: [request("one", "expired")] })],
    order: ["message", "one"] },
];

/** Stop the reads that would put the fixture's own chat back over an invented one. */
async function holdChat(page) {
  // The first refresh reads the chat once more after it was opened, so wait until that one is over.
  await page.waitForFunction(() => polls.refresh.waiting);
  await page.evaluate(() => {
    polls.refresh.stop();
    polls.activity.stop();
    state.generation++;
  });
}

/** Draw invented exchanges in the open chat, with one step in the latest one. */
async function draw(page, turns, force = true) {
  await page.evaluate(({ turns, force }) => {
    const last = turns.at(-1);
    state.task = { ...state.task, title: "Invented chat", status: last.status, turns, queued_message: null };
    const step = { index: 0, kind: "reasoning", status: "done", text: "Reading the files" };
    // "loading" keeps the page from asking the worker for the steps of this invented exchange.
    state.activity = {
      id: state.id, turnId: last.turn_id, seq: 1, steps: new Map([[0, step]]), running: last.status === "running",
      startedAt: null, loaded: true, loading: true, expanded: null, open: new Set(),
    };
    renderTask(force);
  }, { turns, force });
}

/** In the page: the visible parts of an exchange from top to bottom, the gaps between them, and what is too wide. */
function measure(exchange) {
  const bounds = exchange.getBoundingClientRect();
  const name = (node) => {
    if (node.matches(".permission-card")) return node.querySelector(".permission-scope").textContent;
    if (node.matches(".answer")) return "answer";
    if (node.matches(".message.user")) return "message";
    return node.matches(".activity, .activity-text, .worked-line, .pending") ? "work" : node.className;
  };
  const parts = [...exchange.children]
    .map((node) => ({ name: name(node), box: node.getBoundingClientRect() }))
    .filter((part) => part.box.height > 0)
    .sort((a, b) => a.box.top - b.box.top);
  return {
    order: parts.map((part) => part.name).filter((part, i, all) => part !== "work" || all[i - 1] !== "work"),
    // From the work line down; the message above it has its own, larger gap.
    gaps: parts.slice(2).map((part, i) => part.box.top - parts[i + 1].box.bottom),
    wide: [...exchange.querySelectorAll(":scope > *, .permission-card > summary, .permission-headline")]
      .filter((node) => {
        const box = node.getBoundingClientRect();
        return box.width > 0 && (box.left < bounds.left - 1 || box.right > bounds.right + 1);
      })
      .map((node) => node.className || node.tagName),
  };
}

/** The live permission chat: the card is below the working lines before and after the answer. */
async function checkLive(page) {
  await page.goto(PAGE);
  await page.locator(".chat-row").first().waitFor();
  await page.locator("#new-chat").click();
  await page.locator("#message").fill("Request permission to read sensor history");
  await page.getByRole("button", { name: "Send message", exact: true }).click();
  const allow = page.getByRole("button", { name: "Allow once", exact: true });
  await allow.waitFor();
  await page.locator("#activity > .activity-toggle").waitFor();
  const belowWork = () => page.evaluate(() => {
    const work = document.querySelector("#activity").getBoundingClientRect();
    const cards = document.querySelectorAll(".permission-card");
    return cards.length === 1 && work.height > 0 && cards[0].getBoundingClientRect().top >= work.bottom;
  });
  assert.equal(await belowWork(), true, "live: the waiting card is below the working lines");
  await allow.click();
  await page.locator("details.permission-card.is-answered").waitFor();
  await page.locator("#activity .activity-toggle, #activity .worked-line").first().waitFor();
  assert.equal(await belowWork(), true, "live: the closed line stays below the working lines");
  await page.locator(".exchange .answer").waitFor();
  assert.equal(await belowWork(), true, "live: and also once the answer is there");
}

/** Each invented exchange has its parts in order, each card once, and nothing too wide. */
async function checkOrder(page, output, size) {
  for (const item of CASES) {
    const label = `${item.name} at ${size.width}px`;
    await draw(page, item.turns);
    const exchange = page.locator("#messages .exchange").first();
    const measured = await exchange.evaluate(measure);
    assert.deepEqual(measured.order, item.order, label);
    assert.deepEqual(measured.wide, [], `${label}: wider than the exchange`);
    if (item.even)
      assert.ok(Math.max(...measured.gaps) - Math.min(...measured.gaps) <= GAP_TOLERANCE,
        `${label}: uneven gaps ${measured.gaps}`);
    if (item.picture && size.width === 1280)
      await exchange.screenshot({ path: path.join(output, "card-place.png"), animations: "disabled" });
  }
}

/** A new card above a long partial answer comes into view once, and answering it moves neither it nor the chat. */
async function checkView(page, size) {
  const label = `new card at ${size.width}px`;
  const lines = "A line of invented text.\n\n".repeat(60);
  const exchange = (second, summary = lines) => [turn("t1", {
    ...RUNNING, message: lines, summary, approvals: [request("one", "allowed"), ...(second ? [second] : [])],
  })];
  const waiting = { ...request("two", "pending"), approval_id: `card-place-new-${size.width}` };
  const allowed = { ...waiting, status: "allowed" };
  const place = () => page.evaluate(() => {
    const area = document.getElementById("messages");
    const card = [...area.querySelectorAll(".permission-card")].at(-1).getBoundingClientRect();
    const view = area.getBoundingClientRect();
    return {
      scroll: area.scrollTop, top: card.top, inView: card.top >= view.top - 1 && card.bottom <= view.bottom + 1,
    };
  });
  const scrollUp = () => page.evaluate(() => { document.getElementById("messages").scrollTop = 0; });

  await draw(page, exchange(null));
  await scrollUp();
  await draw(page, exchange(waiting), false);
  assert.equal((await place()).inView, true, `${label}: it comes into view`);
  await scrollUp();
  await draw(page, exchange(waiting, `${lines}More.`), false);
  assert.equal((await place()).scroll, 0, `${label}: a later redraw keeps the scroll position`);

  // Answer it with its own button; the worker's two replies are invented, like the chat.
  await page.locator(".permission-card").last().scrollIntoViewIfNeeded();
  const allow = page.getByRole("button", { name: "Allow once", exact: true });
  await allow.scrollIntoViewIfNeeded();
  const before = await place();
  const task = await page.evaluate(() => state.task);
  await page.route(`**/preview/tasks/${CHAT}/approvals/*`, (route) => route.fulfill({ json: { ok: true } }));
  await page.route(`**/preview/tasks/${CHAT}`, (route) =>
    route.fulfill({ json: { ok: true, task: { ...task, turns: exchange(allowed) } } }));
  await allow.click();
  await page.waitForFunction(() => document.querySelectorAll(".permission-card.is-answered").length === 2 && !state.busy);
  const after = await place();
  assert.ok(Math.abs(after.scroll - before.scroll) <= 1, `${label}: the answer leaves the scroll position`);
  assert.ok(Math.abs(after.top - before.top) <= 16, `${label}: the closed line stands where the card stood`);
  const measured = await page.locator("#messages .exchange").first().evaluate(measure);
  assert.deepEqual(measured.order, ["message", "work", "one", "two", "answer"], `${label}: the order stays`);
  assert.deepEqual(measured.wide, [], `${label}: wider than the exchange`);
}

module.exports = async function checkCardPlace(browser, output, errors) {
  const live = await browser.newPage({ viewport: { width: 1280, height: 900 } });
  live.on("pageerror", (error) => errors.push(error.message));
  await checkLive(live);
  await live.close();
  for (const size of SIZES) {
    const page = await browser.newPage({ viewport: size });
    page.on("pageerror", (error) => errors.push(error.message));
    await page.addInitScript((id) => localStorage.setItem("codex-last-chat", id), CHAT);
    await page.goto(PAGE);
    await page.waitForFunction((id) => state.id === id && state.task && !state.loading, CHAT);
    await holdChat(page);
    await checkOrder(page, output, size);
    await checkView(page, size);
    await page.close();
  }
  assert.deepEqual(errors, [], "no page error");
};
