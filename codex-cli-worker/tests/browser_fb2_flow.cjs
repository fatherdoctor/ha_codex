// Check the chat flow of the 0.3.5 restyle against web_fixture.py: the "Worked for" line with the steps inside it,
// answered permission requests as one closed line, a saved chat's readback showing nothing, the configuration check,
// and the column and bubble sizes. The page runs on its own here, with no Home Assistant parent window.
const { chromium } = require("playwright");
const assert = require("node:assert/strict");
const path = require("node:path");
const fs = require("node:fs");
const os = require("node:os");

const base = "http://127.0.0.1:9137/preview/";
// A turn id of the form the worker saves steps under (SAVED_TURN_ID in chat-thread.js), and the steps it then holds.
const SAVED_TURN_ID = "0123456789abcdef0123456789abcdef";
// Another id of the same form, for an exchange whose saved steps this check returns empty.
const EMPTY_TURN_ID = "ffffffffffffffffffffffffffffffff";
const SAVED_STEPS = [
  {index: 0, seq: 1, kind: "command", text: "Read the sensor history", status: "done", duration_ms: 1200},
  {index: 1, seq: 2, kind: "reasoning", text: "The reading is in range", status: "done"},
];
// The mark beside a configuration check's words, as renderConfigCheck in chat-thread.js writes it.
const MARKS = {valid: "✓", invalid: "✕", unavailable: "?"};
// The worker's route for the saved steps of one earlier exchange.
const ACTIVITY_ROUTE = /\/activity\?turn=/;
// The saved chats of web_fixture.py that hold a readback: one whose configuration check passed, one that failed.
const SAVED_CHATS = [
  {id: "preview-01", message: "Check my energy dashboard configuration.",
   answer: "The dashboard configuration is valid.", result: "valid",
   words: "Home Assistant configuration check passed", detail: ""},
  {id: "preview-03", message: "Review my evening lighting automation. Suggest improvements before making changes.",
   answer: "Your evening routine looks good. There are two small changes that would make it easier to maintain.",
   result: "invalid", words: "Home Assistant configuration check failed",
   detail: "Invalid config for 'automation' at automations.yaml, line 12: required key 'trigger' not provided"},
];

/** Return the top of an element in page coordinates. */
async function top(locator) {
  return (await locator.boundingBox()).y;
}

/** A finished live exchange: the closed "Worked for" line sits above the answer and opens the steps. */
async function checkLiveExchange(page) {
  await page.locator("#new-chat").click();
  await page.locator("#message").fill("Check the hallway lights");
  await page.getByRole("button", { name: "Send message", exact: true }).click();
  await page.waitForFunction(() =>
    /^Worked for \d+s$/.test(document.querySelector("#activity .activity-toggle")?.textContent || ""),
  );
  const toggle = page.locator("#activity > .activity-toggle");
  assert.equal(await toggle.getAttribute("aria-expanded"), "false", "the line is closed when the exchange ends");
  assert.equal(await page.locator("#activity-steps").isVisible(), false);
  const answer = page.locator(".exchange").last().locator(".answer");
  assert.ok((await top(toggle)) < (await top(answer)), "the line is above the answer");
  assert.equal(await page.locator(".answer #activity").count(), 0, "the line is not inside the answer");
  assert.equal(await toggle.evaluate(node => getComputedStyle(node).fontSize), "13px");
  await toggle.click();
  assert.equal(await page.locator("#activity-steps").isVisible(), true);
  assert.ok((await page.locator("#activity .step").count()) > 0);
  // The old wording is gone.
  assert.equal(await page.getByText(/Show activity|Hide activity/).count(), 0);
}

/** The chat column, the prompt box and the owner's bubble use the desktop app's sizes. */
async function checkSizes(page) {
  const sizes = await page.evaluate(() => {
    const area = document.getElementById("messages");
    const style = getComputedStyle(area);
    const column = area.clientWidth - parseFloat(style.paddingLeft) - parseFloat(style.paddingRight);
    const compose = document.querySelector(".compose-area");
    const composeStyle = getComputedStyle(compose);
    const prompt = compose.clientWidth - parseFloat(composeStyle.paddingLeft) - parseFloat(composeStyle.paddingRight);
    const bubble = getComputedStyle(document.querySelector(".message.user")).maxWidth;
    return { column, prompt, bubble, scroll: document.documentElement.scrollWidth <= innerWidth };
  });
  assert.ok(Math.abs(sizes.column - 720) <= 1, `chat column ${sizes.column}`);
  assert.ok(Math.abs(sizes.prompt - sizes.column) <= 1, `prompt box ${sizes.prompt} vs column ${sizes.column}`);
  assert.equal(sizes.bubble, "70%");
  assert.equal(sizes.scroll, true);
}

/** On a phone the bubble keeps its wider limit and nothing scrolls sideways. */
async function checkPhone(browser) {
  const phone = await browser.newPage({ viewport: { width: 390, height: 844 } });
  await phone.emulateMedia({ colorScheme: "dark" });
  await phone.goto(base);
  await phone.locator(".chat-row").first().waitFor();
  await phone.locator('[data-task-id="preview-00"]').evaluate(node => node.click());
  await phone.locator(".message.user").first().waitFor();
  assert.equal(await phone.locator(".message.user").first().evaluate(node => getComputedStyle(node).maxWidth), "94%");
  assert.equal(await phone.evaluate(() => document.documentElement.scrollWidth <= innerWidth), true);
  await phone.close();
}

/** An allowed request shrinks to one closed line that opens to the same details. */
async function checkAnsweredApproval(page, output) {
  await page.locator("#new-chat").click();
  await page.locator("#message").fill("Request permission to read sensor history");
  await page.getByRole("button", { name: "Send message", exact: true }).click();
  await page.getByRole("button", { name: "Allow once", exact: true }).waitFor();
  const pending = page.locator(".permission-card");
  assert.equal(await pending.evaluate(node => node.tagName), "SECTION", "a waiting request is the full card");
  assert.equal(await page.locator(".permission-plain").first().isVisible(), true);
  await page.getByRole("button", { name: "Allow once", exact: true }).click();
  const card = page.locator("details.permission-card.is-answered");
  await card.waitFor();
  assert.equal(await card.evaluate(node => node.open), false);
  const summary = card.locator("summary");
  assert.match(await summary.textContent(), /^Allowed once: \S/);
  assert.ok((await summary.boundingBox()).height <= 28, "one line");
  assert.equal(await card.locator(".permission-plain").first().isVisible(), false);
  assert.equal(await card.locator(".permission-command").isVisible(), false);
  await summary.click();
  assert.equal(await card.locator(".permission-plain").first().isVisible(), true);
  assert.equal(await card.locator(".permission-command").isVisible(), true);
  await page.screenshot({ path: path.join(output, "fb2-flow-approval.png"), fullPage: true });
}

/**
 * An earlier answer gets its own "Worked for" line, which opens that exchange's saved steps, loaded from the worker
 * the first time the line opens. Readback an older chat saved draws nothing at all. The chat is invented and drawn
 * straight from the page's state, so its earlier answer's steps come from a route of this check.
 */
async function checkEarlierAnswer(page) {
  const requests = [];
  const activityRoute = route => {
    const url = new URL(route.request().url());
    const parts = url.pathname.split("/");
    const turn = url.searchParams.get("turn");
    requests.push({ chat: parts[parts.indexOf("tasks") + 1], turn });
    const steps = turn === EMPTY_TURN_ID ? [] : SAVED_STEPS;
    return route.fulfill({
      status: 200, contentType: "application/json",
      body: JSON.stringify({ok: true, turn_id: turn, seq: steps.length, running: false, total: steps.length, steps}),
    });
  };
  await page.route(ACTIVITY_ROUTE, activityRoute);
  const chatId = await page.evaluate(() => state.id);
  await page.evaluate(({ savedId, emptyId }) => {
    const failed = { check_id: "c1", status: "failed", entity_id: "sensor.sample_power", message: "Sample failure" };
    const passed = { check_id: "c2", status: "passed", entity_id: "sensor.sample_energy" };
    state.task = {
      ...state.task,
      title: "Invented chat",
      status: "completed",
      queued_message: null,
      turns: [
        {
          // A turn id of this form can have saved steps, so its line opens a list that the worker fills.
          turn_id: savedId, message: "First question", status: "completed", summary: "First answer",
          created_at: "2026-01-01T10:00:00+00:00", started_at: "2026-01-01T10:00:05+00:00",
          completed_at: "2026-01-01T10:01:26+00:00", verification: [failed, passed],
          approvals: [{ approval_id: "a1", status: "denied", command: "rm /homeassistant/sample.yaml\nsecond line", scope: "Sample scope" }],
        },
        // An exchange with only readback has no answer, so it draws no empty answer box either.
        { turn_id: "t2", message: "Second question", status: "completed", verification: [passed] },
        // The same exchange with a configuration check: the check is an answer of its own, so it still shows.
        { turn_id: "t2b", message: "Second question again", status: "completed", verification: [failed],
          config_check: { result: "invalid", errors: "Invalid config for 'automation' at automations.yaml, line 12" } },
        { turn_id: "t3", message: "Third question", status: "completed", summary: "Third answer",
          started_at: "2026-01-01T10:02:00+00:00", completed_at: "2026-01-01T10:02:09+00:00" },
        // An exchange whose turn id has the same form, but whose saved steps are empty.
        { turn_id: emptyId, message: "Fourth question", status: "completed", summary: "Fourth answer",
          started_at: "2026-01-01T10:03:00+00:00", completed_at: "2026-01-01T10:03:07+00:00" },
        { turn_id: "t4", message: "Fifth question", status: "completed", summary: "Fifth answer" },
        // The latest exchange draws its line from the open chat's steps, which is checked above.
        { turn_id: "t5", message: "Sixth question", status: "completed", summary: "Sixth answer" },
      ],
    };
    renderTask(true);
  }, { savedId: SAVED_TURN_ID, emptyId: EMPTY_TURN_ID });
  const first = page.locator(".exchange").nth(0);
  const worked = first.locator(".activity.worked > .activity-toggle");
  assert.equal(await worked.textContent(), "Worked for 1m 21s");
  assert.equal(await worked.locator(".activity-chevron").count(), 1, "the line has its arrow, like the latest one");
  assert.equal(await worked.getAttribute("aria-expanded"), "false");
  assert.ok((await top(worked)) < (await top(first.locator(".answer"))));
  // The readback of an older chat shows nowhere, and no line stands under the answer for it.
  assert.equal(await page.locator(".verification").count(), 0);
  assert.equal(await page.locator(".check-failed-line").count(), 0);
  // The denied request is one closed line with the command's first line only.
  assert.equal(await first.locator("details.permission-card summary").textContent(), "Denied: rm /homeassistant/sample.yaml");
  assert.equal(requests.length, 0, "nothing is fetched before the line opens");
  await worked.click();
  assert.equal(await worked.getAttribute("aria-expanded"), "true");
  assert.equal(await first.locator(".activity.worked .activity-steps").isVisible(), true);
  await first.locator(".activity-steps .step-group-head").waitFor();
  assert.equal(await first.locator(".activity-steps p.muted").count(), 0, "the loading line is gone");
  assert.equal(requests.length, 1, "the steps load from the worker the first time the line opens");
  assert.deepEqual(requests[0], { chat: chatId, turn: SAVED_TURN_ID }, "the request names the chat and the exchange");
  assert.equal(await first.locator(".activity-steps .step").count(), 2);
  assert.match(await first.locator(".activity-steps .step-group-head").textContent(), /^Ran a command, thought/);
  // The owner's choice stays when the chat is drawn again.
  await page.evaluate(() => renderTask(true));
  assert.equal(await page.locator(".exchange").nth(0).locator(".activity.worked > .activity-toggle").getAttribute("aria-expanded"), "true");
  assert.equal(await page.locator(".exchange").nth(0).locator(".activity-steps .step").count(), 2);
  await first.locator(".activity.worked > .activity-toggle").click();
  assert.equal(await first.locator(".activity.worked .activity-steps").isVisible(), false);
  // An exchange with only readback draws no answer box.
  assert.equal(await page.locator(".exchange").nth(1).locator(".answer, .check-failed-line").count(), 0);
  // The same exchange with a configuration check still shows it: the check is an answer of its own.
  const checked = page.locator(".exchange").nth(2);
  assert.equal(await checked.locator(".answer .check.check-invalid").count(), 1,
    "a configuration check keeps its exchange visible");
  assert.equal(await checked.locator(".answer .check").textContent(),
    "✕Home Assistant configuration check failedInvalid config for 'automation' at automations.yaml, line 12");
  assert.equal(await checked.locator(".answer .message").count(), 0, "the answer holds the check only");
  // An exchange whose saved steps are empty says so inside its list.
  const empty = page.locator(".exchange").nth(4);
  assert.equal(await empty.locator(".activity.worked > .activity-toggle").textContent(), "Worked for 7s");
  await empty.locator(".activity.worked > .activity-toggle").click();
  // The list first says it is loading, so wait for what it says once the steps have arrived.
  await page.waitForFunction(index => document.querySelectorAll(".exchange")[index]
    .querySelector(".activity-steps p")?.textContent === "No steps were saved for this answer.", 4);
  assert.equal(await empty.locator(".activity-steps p.muted").textContent(), "No steps were saved for this answer.");
  assert.deepEqual(requests[1], { chat: chatId, turn: EMPTY_TURN_ID }, "the second request names the other exchange");
  // An answer whose turn id cannot have saved steps keeps its time as plain text; with no times either, nothing.
  assert.equal(await page.locator(".exchange").nth(3).locator(".worked-line").textContent(), "Worked for 9s");
  assert.equal(await page.locator(".exchange").nth(5).locator(".worked-line, .activity-toggle").count(), 0);
  assert.equal(requests.length, 2, "the steps are fetched once per exchange");
  await page.unroute(ACTIVITY_ROUTE, activityRoute);
}

/**
 * A chat saved before 0.7 holds the readback of its exchanges. It shows its message, its answer and its
 * configuration check; the readback draws nothing, and no line stands under the answer for it.
 */
async function checkSavedChat(page, { id, message, answer, result, words, detail }) {
  const label = `saved chat ${id}`;
  await page.locator(`[data-task-id="${id}"]`).evaluate(node => node.click());
  await page.locator("#messages").getByText(answer, { exact: true }).waitFor();
  assert.ok((await page.locator(".message.user").first().textContent()).includes(message), `${label}: the message shows`);
  assert.equal(await page.locator(".verification").count(), 0, `${label}: the readback draws nothing`);
  assert.equal(await page.locator(".check-failed-line").count(), 0, `${label}: no line under the answer`);
  const check = page.locator("#messages .check");
  assert.equal(await check.count(), 1, `${label}: the configuration check shows`);
  assert.equal(await check.getAttribute("class"), `check check-${result}`, `${label}: its result`);
  // Its mark, its words and, when it failed, the errors it points to.
  assert.equal(await check.textContent(), `${MARKS[result]}${words}${detail}`, `${label}: its words`);
  assert.equal(await check.locator(".check-detail").count(), detail ? 1 : 0, `${label}: its errors`);
}

/** Run the checks in a light desktop page, then a dark phone page. */
async function main() {
  const output = process.env.CODEX_CHAT_QA_DIR || path.join(os.tmpdir(), "codex-chat-qa");
  fs.mkdirSync(output, { recursive: true });
  const browser = await chromium.launch({
    headless: true,
    ...(process.env.CODEX_CHAT_BROWSER ? { channel: process.env.CODEX_CHAT_BROWSER } : {}),
  });
  try {
    const page = await browser.newPage({ viewport: { width: 1440, height: 950 } });
    const errors = [];
    page.on("pageerror", error => errors.push(error.message));
    await page.goto(base);
    await page.locator(".chat-row").first().waitFor();
    await checkLiveExchange(page);
    await checkSizes(page);
    await page.screenshot({ path: path.join(output, "fb2-flow-desktop.png"), fullPage: true });
    await checkAnsweredApproval(page, output);
    await checkEarlierAnswer(page);
    // The two saved chats that hold a readback, one with a check that passed and one that failed.
    for (const saved of SAVED_CHATS) await checkSavedChat(page, saved);
    await checkPhone(browser);
    assert.deepEqual(errors, []);
    console.log(
      "PASS: Worked for line above the answer with the steps inside it, a saved chat's readback showing nothing, answered requests as one closed line, 720 px column and 70 % bubble, phone in dark mode.",
    );
  } finally {
    await browser.close();
  }
}
main().catch(error => {
  console.error(error);
  process.exit(1);
});
