// Where the permission cards of an exchange stand: below the working lines and above the answer, in the order of the
// requests, waiting or answered. Called from browser_smoke.cjs against web_fixture.py; it also runs alone.
// 1. Live: a waiting card is below the working lines, and its closed line stays there after "Allow once".
// 2. Invented exchanges, at phone and desktop width: the order, no card twice, no line wider than its exchange.
// 3. A new card above a long partial answer comes into view once; answering it leaves the card and the scroll there.
// 4. On a phone with no AGENTS.md: a waiting question and a waiting permission request each keep the "No workspace
//    instructions yet" note away and their answer button is reached; after the answer the note is back, and after
//    Dismiss it stays away. The note's two buttons are pills, like the other card buttons.
// 5. A question of Codex with choices waits at "waiting_for_input" too, and a late read of the file does not bring
//    the note back over a card that still waits.
// 6. The welcome screen holds no waiting card, so the note is back there; saving the instructions makes the file
//    exist, so the note stays away for good.
const assert = require("node:assert/strict");
const path = require("node:path");
const fs = require("node:fs");
const os = require("node:os");

const PAGE = "http://127.0.0.1:9137/preview/";
const CHAT = "preview-00";
const SIZES = [{ width: 390, height: 844 }, { width: 1280, height: 900 }];
// Two gaps may differ by this much (rounding of the layout).
const GAP_TOLERANCE = 2;

/** One invented request; the word after "card-place-" in its id names it in the measured order. */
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
    order: ["message", "correction control", "work", "one", "two", "answer"], even: true, picture: true },
  { name: "earlier", turns: [turn("t1", { summary: "Answer", approvals: ANSWERED }), turn("t2", { summary: "Later" })],
    order: ["message", "correction control", "work", "one", "two", "answer"], even: true },
  { name: "running, no answer", turns: [turn("t1", { ...RUNNING, approvals: ONE_WAITS })],
    order: ["message", "correction control", "work", "one", "two"] },
  { name: "running, partial answer", turns: [turn("t1", { ...RUNNING, summary: "Part", approvals: ONE_WAITS })],
    order: ["message", "correction control", "work", "one", "two", "answer"] },
  { name: "running, the first one waits", turns: [turn("t1", { ...RUNNING, summary: "Part", approvals: FIRST_WAITS })],
    order: ["message", "correction control", "work", "one", "two", "answer"] },
  { name: "no answer and no work", turns: [turn("t1", { status: "failed", approvals: [request("one", "expired")] })],
    order: ["message", "correction control", "one"] },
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
    if (node.matches(".permission-card")) return node.dataset.approvalId.split("-")[2];
    if (node.matches(".answer")) return "answer";
    if (node.matches(".message.user")) return "message";
    if (node.matches(".correct-button")) return "correction control";
    return node.matches(".activity, .activity-text, .worked-line, .pending") ? "work" : node.className;
  };
  const parts = [...exchange.children]
    .map((node) => ({ name: name(node), box: node.getBoundingClientRect() }))
    .filter((part) => part.box.height > 0)
    .sort((a, b) => a.box.top - b.box.top);
  return {
    order: parts.map((part) => part.name).filter((part, i, all) => part !== "work" || all[i - 1] !== "work"),
    // Measure spacing from the work line through the cards and answer.
    gaps: parts.slice(3).map((part, i) => part.box.top - parts[i + 2].box.bottom),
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
  const waiting = { ...request("two", "pending"), approval_id: `card-place-two-${size.width}` };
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
  assert.deepEqual(measured.order, ["message", "correction control", "work", "one", "two", "answer"], `${label}: the order stays`);
  assert.deepEqual(measured.wide, [], `${label}: wider than the exchange`);
}

/** The two cards that wait for an answer in the note test, each with the button that answers it. */
const NOTE_CARDS = [
  { name: "permission request", button: "Allow once",
    approval: () => request("three", "pending") },
  { name: "question", button: "Send answer",
    approval: () => ({ approval_id: "card-place-ask", kind: "question", status: "pending",
      question: "Which room should I warm first?", scope: "sensor.history" }) },
];

/** The invented exchange of one note case: one card, "pending" while it waits, "allowed" once it is answered. */
function noteTurn(kind, status, extra) {
  const { approval } = NOTE_CARDS.find((item) => item.name === kind);
  return turn("t1", {
    ...(status === "pending" ? RUNNING : { summary: "Answer" }),
    approvals: [{ ...approval(), status }], ...extra,
  });
}

/** On a phone with no AGENTS.md: the note waits its turn while a card waits, and Dismiss keeps it away for good.
 * Each assertion turns red when one part of the wiring is taken out:
 * - "the note shows with nothing waiting" guards the read of the file (agentsHintMissing in studio.js);
 * - "the waiting card keeps the note away" guards hintWaits in renderTask (chat-thread.js) and the call of
 *   setAgentsHintWaiting (studio.js); without either the note stays over the answer buttons;
 * - "the hiding is not a dismissal" guards that setAgentsHintWaiting writes no dismissal key;
 * - "after the answer the note is back" guards that renderTask recomputes the flag on every redraw;
 * - "Dismiss keeps the note away" guards the dismissal key in setAgentsHintWaiting.
 */
async function checkNote(page) {
  const { width, height } = SIZES[0];
  const hint = page.locator("#agents-hint");
  const forget = () => page.evaluate(() => localStorage.removeItem("codex-agents-hint-dismissed"));
  // No AGENTS.md, so the note has something to say; the dismissal of an earlier check must not carry over.
  await page.route("**/agents", (route) => route.fulfill({ json: { ok: true, exists: false, content: "" } }));
  await page.addInitScript(() => localStorage.removeItem("codex-agents-hint-dismissed"));
  await page.addInitScript((id) => localStorage.setItem("codex-last-chat", id), CHAT);
  await page.goto(PAGE);
  await page.waitForFunction((id) => state.id === id && state.task && !state.loading, CHAT);
  await holdChat(page);
  await hint.waitFor();
  assert.equal(await hint.isVisible(), true, `${width}px: the note shows with nothing waiting`);
  // The note's two buttons take the pill shape of the other card buttons, not the plain 9 px corner.
  const radii = await page.locator("#agents-hint .settings-actions > button").evaluateAll(
    (buttons) => buttons.map((button) => parseFloat(getComputedStyle(button).borderTopLeftRadius)));
  assert.ok(radii.length === 2 && radii.every((radius) => radius >= 20), `the note's buttons are pills: ${radii}`);
  for (const item of NOTE_CARDS) {
    const label = `${item.name} at ${width}px`;
    await forget();
    await draw(page, [noteTurn(item.name, "allowed")]);
    assert.equal(await hint.isVisible(), true, `${label}: the note shows with nothing waiting`);
    await draw(page, [noteTurn(item.name, "pending")]);
    assert.equal(await hint.isVisible(), false, `${label}: the waiting card keeps the note away`);
    assert.equal(await page.evaluate(() => localStorage.getItem("codex-agents-hint-dismissed")), null,
      `${label}: the hiding is not a dismissal`);
    const box = await page.getByRole("button", { name: item.button, exact: true }).boundingBox();
    assert.ok(box && box.y >= 0 && box.y + box.height <= height, `${label}: the ${item.button} button is reached`);
    // The same holds when the waiting card stands above a partial answer of its exchange.
    await draw(page, [noteTurn(item.name, "pending", { summary: "Part" })]);
    assert.equal(await hint.isVisible(), false, `${label}: a card above a partial answer keeps the note away too`);
    await draw(page, [noteTurn(item.name, "allowed")]);
    assert.equal(await hint.isVisible(), true, `${label}: after the answer the note is back`);
    await page.locator("#agents-hint-dismiss").click();
    await draw(page, [noteTurn(item.name, "pending")]);
    assert.equal(await hint.isVisible(), false, `${label}: Dismiss keeps the note away`);
    await draw(page, [noteTurn(item.name, "allowed")]);
    assert.equal(await hint.isVisible(), false, `${label}: and keeps it away with nothing waiting`);
  }
  // A question of Codex with choices waits for its answer too; its task stands at "waiting_for_input", not "running".
  {
    const label = `question of Codex at ${width}px`;
    const asked = { question: "Which room should I warm first?", choices: ["The porch", "The study"] };
    await forget();
    await draw(page, [turn("t1", { status: "waiting_for_input", completed_at: null, ...asked })]);
    assert.equal(await hint.isVisible(), false, `${label}: the waiting question keeps the note away`);
    const box = await page.getByRole("button", { name: "The porch", exact: true }).boundingBox();
    assert.ok(box && box.y >= 0 && box.y + box.height <= height, `${label}: the choice button is reached`);
    await draw(page, [turn("t1", { status: "completed", completed_at: "2026-01-01T10:00:09+00:00", ...asked })]);
    assert.equal(await hint.isVisible(), true, `${label}: after the answer the note is back`);
  }
  // The read of the file can answer after a card already waits (as on a reload with a remembered chat): away.
  await forget();
  await draw(page, [noteTurn("permission request", "pending")]);
  assert.equal(await hint.isVisible(), false, "a late read: the waiting card keeps the note away");
  await page.evaluate(() => loadAgentsHint());
  assert.equal(await hint.isVisible(), false, "a late read: the note is not shown over the waiting card");
  await page.unroute("**/agents");
}

/** On a phone with no AGENTS.md: the welcome screen holds no waiting card, and saving the instructions keeps the
 * note away for good. Each assertion turns red when one part of the wiring is taken out:
 * - "nothing waits on the welcome screen" guards the chat-view listener in studio.js that clears the waiting flag
 *   when no chat is open; without it a chat left waiting keeps the note hidden on the welcome screen;
 * - "the note stays away once the instructions are saved" guards that a save clears agentsHintMissing in studio.js;
 *   without it the next redraw brings the note back over a file that now exists.
 */
async function checkNoteEdges(page) {
  const { width } = SIZES[0];
  const hint = page.locator("#agents-hint");
  const forget = () => page.evaluate(() => localStorage.removeItem("codex-agents-hint-dismissed"));
  await page.route("**/agents", (route) => route.fulfill({ json: { ok: true, exists: false, content: "" } }));
  await page.addInitScript(() => localStorage.removeItem("codex-agents-hint-dismissed"));
  await page.addInitScript((id) => localStorage.setItem("codex-last-chat", id), CHAT);
  await page.goto(PAGE);
  await page.waitForFunction((id) => state.id === id && state.task && !state.loading, CHAT);
  await holdChat(page);
  await hint.waitFor();
  // The welcome screen: after a waiting chat, nothing waits there, so the note is back.
  await forget();
  await draw(page, [noteTurn("permission request", "pending")]);
  assert.equal(await hint.isVisible(), false, `${width}px welcome: the waiting chat keeps the note away`);
  await page.evaluate(() => selectChat(null));
  await page.waitForFunction(() => state.task === null && !state.loading);
  assert.equal(await hint.isVisible(), true,
    `${width}px welcome: nothing waits on the welcome screen, so the note is back`);
  // Back in a chat only the file holds the note; saving the instructions makes the file exist, so it stays away.
  // The refresh poll is already stopped by the holdChat above, so the invented turn is not read over.
  await page.evaluate((id) => selectChat(id), CHAT);
  await page.waitForFunction((id) => state.id === id && state.task && !state.loading, CHAT);
  await draw(page, [noteTurn("permission request", "allowed")]);
  assert.equal(await hint.isVisible(), true, `${width}px save: the note shows before the save`);
  await page.locator("#agents-hint-open").click();
  await page.waitForFunction(() => !document.getElementById("agents").disabled);
  await page.locator("#agents").fill("Invented workspace rules.");
  await page.locator("#save-agents").click();
  await page.waitForFunction(() => /saved/.test(document.getElementById("workspace-result").textContent));
  await page.evaluate(() => renderTask(true));
  assert.equal(await hint.isVisible(), false,
    `${width}px save: the note stays away once the instructions are saved`);
  await page.unroute("**/agents");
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
  const phone = await browser.newPage({ viewport: SIZES[0] });
  phone.on("pageerror", (error) => errors.push(error.message));
  await checkNote(phone);
  await phone.close();
  const edges = await browser.newPage({ viewport: SIZES[0] });
  edges.on("pageerror", (error) => errors.push(error.message));
  await checkNoteEdges(edges);
  await edges.close();
  assert.deepEqual(errors, [], "no page error");
};

/** Run these checks on their own; the picture of a finished exchange goes to the output folder. */
async function main() {
  const { chromium } = require("playwright");
  const output = process.env.CODEX_CHAT_QA_DIR || path.join(os.tmpdir(), "codex-chat-qa");
  fs.mkdirSync(output, { recursive: true });
  const browser = await chromium.launch(
    process.env.CODEX_CHAT_BROWSER ? { channel: process.env.CODEX_CHAT_BROWSER } : {});
  try {
    const errors = [];
    await checkCardPlace(browser, output, errors);
    console.log("PASS: permission cards keep their place, and the note above the message box waits while a card waits.");
  } finally {
    await browser.close();
  }
}
if (require.main === module) main().catch((error) => { console.error(error); process.exit(1); });
