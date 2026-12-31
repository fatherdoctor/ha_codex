// A question that a tool asks itself is a card that the user answers: a form of a text, a choice and a yes or no, or a
// link. Called from browser_smoke.cjs against web_fixture.py. Every question and address here is invented.
const assert = require("node:assert/strict");
const path = require("node:path");

const PAGE = "http://127.0.0.1:9137/preview/";
const SIZES = [{ width: 390, height: 844 }, { width: 1280, height: 900 }];
const FORM = "Request permission to ask a question";
const LINK = "Request permission to open a link";
const COMMAND = "Request permission to read sensor history";
const FORM_LINE = "Which lamp do you mean?";
const LINK_LINE = "Open this page to connect the lamp.";
const MARKUP = "<img src=x onerror=alert(1)> **not bold**";

const CASES = [
  { name: "answered form", message: FORM, check: answerForm, picture: "question-form.png" },
  { name: "required text left empty", message: FORM, check: leaveEmpty },
  { name: "redraw while typing", message: FORM, check: redraw },
  { name: "markup, then declined", message: FORM, check: decline },
  { name: "stopped", message: FORM, check: stop },
  { name: "undelivered answer", message: FORM, check: undelivered },
  { name: "link", message: LINK, check: openLink, picture: "question-link.png" },
  { name: "command", message: COMMAND, check: command },
];

/** Every card is inside its exchange, with nothing cut off. */
async function checkWidth(page, label) {
  const fits = await page.locator(".permission-card").evaluateAll((cards) => cards.length > 0 && cards.every((card) => {
    const [box, around] = [card, card.closest(".exchange")].map((node) => node.getBoundingClientRect());
    return box.left >= around.left - 1 && box.right <= around.right + 1 && card.scrollWidth <= card.clientWidth;
  }));
  assert.equal(fits, true, `${label}: a card is not wider than its exchange`);
}

/** Wait for the closed line, and check that nothing is left to press. */
async function closedLine(page, line, label) {
  await page.waitForFunction(
    (text) => document.querySelector("details.permission-card > summary")?.textContent === text, line);
  assert.equal(await page.locator(".permission-action").count(), 0, `${label}: no action is left`);
  await checkWidth(page, `${label}, closed`);
}

/** The request as the worker saved it. */
async function savedRecord(page) {
  const id = await page.evaluate(() => state.id);
  return (await (await page.request.get(`${PAGE}tasks/${id}`)).json()).task.approvals[0];
}

const press = (card, name) => card.getByRole("button", { name, exact: true }).click();

async function answerForm(page, card, label) {
  await card.getByLabel("Room").fill("Kitchen");
  await card.getByLabel("Color").selectOption({ label: "Cold white" });
  await card.getByLabel("Only at night").check();
  await press(card, "Send answer");
  await closedLine(page, `Answered: ${FORM_LINE}`, label);
  assert.deepEqual((await savedRecord(page)).answer, { room: "Kitchen", color: "cold", quiet: true }, label);
  await page.locator("details.question-card > summary").click();
  const shown = await page.locator("details.question-card").innerText();
  for (const text of ["Room: Kitchen", "Color: Cold white", "Only at night: Yes"])
    assert.ok(shown.includes(text), `${label}: ${text}`);
  await checkWidth(page, `${label}, open`);
}

async function leaveEmpty(page, card, label) {
  await card.getByLabel("Color").selectOption({ label: "Warm white" });
  await card.getByLabel("Only at night").check();
  await press(card, "Send answer");
  await page.locator("#error").waitFor();
  assert.match(await page.locator("#error").textContent(), /Room/, label);
  await page.waitForFunction(() => !state.busy);
  assert.equal((await savedRecord(page)).status, "pending", `${label}: the card still waits`);
  const color = await card.getByLabel("Color").evaluate((node) => node.selectedOptions[0].textContent);
  assert.equal(color, "Warm white", `${label}: the choice stays`);
  assert.equal(await card.getByLabel("Only at night").isChecked(), true, `${label}: the tick stays`);
  await press(card, "Decline");
  await closedLine(page, `Declined: ${FORM_LINE}`, label);
}

/** An invented command arrives in the same exchange, so the page draws the chat again under the user's hands. */
async function redraw(page, card, label) {
  await card.getByLabel("Room").focus();
  await page.keyboard.type("Kit");
  const drawn = await page.evaluate(() => {
    const before = document.querySelector("section.question-card");
    const turns = structuredClone(state.task.turns);
    turns.at(-1).approvals.push(
      { approval_id: "invented-command", status: "pending", scope: "Once", can_allow: true, command: "ls" });
    state.task = { ...state.task, turns };
    renderTask();
    const field = document.activeElement;
    const others = document.querySelectorAll("section.permission-card:not(.question-card) .permission-action");
    return {
      redrawn: !before.isConnected, focused: field.matches("section.question-card .question-input"), text: field.value,
      command: [...others].map((button) => button.textContent),
    };
  });
  assert.deepEqual(drawn, { redrawn: true, focused: true, text: "Kit", command: ["Allow once", "Deny"] }, label);
  await page.keyboard.type("chen");
  assert.equal(await card.getByLabel("Room").inputValue(), "Kitchen", `${label}: the user types on`);
  await press(card, "Decline");
  await closedLine(page, `Declined: ${FORM_LINE}`, label);
}

async function decline(page, card, label) {
  assert.ok((await card.textContent()).includes(MARKUP), `${label}: the markup shows as text`);
  assert.equal(await card.locator("img").count(), 0, `${label}: and makes no element`);
  await press(card, "Decline");
  await closedLine(page, `Declined: ${FORM_LINE}`, label);
  assert.equal((await savedRecord(page)).status, "denied", label);
}

async function stop(page, card, label) {
  await page.locator("#cancel").click();
  await closedLine(page, `Expired: ${FORM_LINE}`, label);
}

/** An expired or declined form shows no answer values, even when an older saved record still holds them. */
async function undelivered(page, card, label) {
  const id = await page.evaluate(() => state.id);
  const approvalRoute = `**/preview/tasks/${id}/approvals/*`;
  const taskRoute = `**/preview/tasks/${id}`;
  let cancelStatus = 0;
  await card.getByLabel("Room").fill("Kitchen");
  await card.getByLabel("Color").selectOption({ label: "Cold white" });
  await card.getByLabel("Only at night").check();
  await page.route(approvalRoute, async (route) => {
    cancelStatus = (await page.request.post(`${PAGE}tasks/${id}/cancel`)).status();
    await route.fulfill({
      status: 503,
      json: { ok: false, error: "Could not deliver the decision. The exchange was stopped." },
    });
  });
  try {
    await press(card, "Send answer");
    await page.locator("#error").waitFor();
    assert.match(await page.locator("#error").textContent(), /deliver/i, label);
    await page.waitForFunction(() => !state.busy);
    assert.equal(cancelStatus, 200, `${label}: cancel succeeded`);
  } finally {
    await page.unroute(approvalRoute);
  }
  const checkHidden = async (expectedSummary, note) => {
    await closedLine(page, expectedSummary, note);
    const details = page.locator("details.question-card");
    if (!(await details.evaluate((node) => node.open))) await details.locator("summary").click();
    const shown = await details.innerText();
    assert.ok(shown.includes(FORM_LINE), `${note}: keeps the question text`);
    for (const text of ["Room: Kitchen", "Color: Cold white", "Only at night: Yes", "Kitchen", "Cold white"])
      assert.ok(!shown.includes(text), `${note}: must not show ${text}`);
    await checkWidth(page, `${note}, open`);
  };
  await checkHidden(`Expired: ${FORM_LINE}`, `${label}, undelivered`);

  // Older saved records from before the fix can still carry an answer object on a non-answered form.
  const staleAnswer = { room: "Kitchen", color: "cold", quiet: true };
  let staleStatus = "expired";
  await page.route(taskRoute, async (route) => {
    try {
      const response = await route.fetch();
      const body = await response.json();
      for (const list of [body.task?.approvals, body.task?.turns?.at(-1)?.approvals]) {
        if (list?.[0]) {
          list[0].status = staleStatus;
          list[0].answer = staleAnswer;
        }
      }
      await route.fulfill({ response, json: body });
    } catch (error) {
      if (!/disposed|has been closed/.test(error.message)) throw error;
    }
  });
  try {
    for (const [status, heading] of [["expired", "Expired"], ["denied", "Declined"], ["pending", "Expired"]]) {
      staleStatus = status;
      await page.evaluate(() => fetchSelected(true));
      await checkHidden(`${heading}: ${FORM_LINE}`, `${label}, old ${status} record`);
    }
  } finally {
    await page.unroute(taskRoute);
  }
}

/** The link opens exactly its address and answers once; while the page is busy, or for another chat, it does nothing. */
async function openLink(page, card, label) {
  const context = page.context();
  await context.route(/^https:\/\/lamps\.example\.test\//, (route) =>
    route.fulfill({ contentType: "text/html", body: "<title>Invented page</title>" }));
  let answers = 0;
  page.on("request", (request) => {
    if (request.method() === "POST" && request.url().includes("/approvals/")) answers += 1;
  });
  const { address, host } = (await savedRecord(page)).link;
  assert.equal(await card.locator(".permission-command").textContent(), address, `${label}: the whole address`);
  assert.ok((await card.innerText()).includes(`Host: ${host}`), `${label}: the host apart`);

  const link = card.getByRole("link", { name: "Open link", exact: true });
  const tabs = context.pages().length;
  await page.evaluate(() => { state.busy = true; controls(); });
  await link.click({ force: true });
  await page.waitForTimeout(300); // Time for a tab or an answer that must not come.
  await page.evaluate(() => { state.busy = false; controls(); });
  const stopped = await link.evaluate((node) => {
    const id = state.id;
    state.id = "another-chat";
    const went = node.dispatchEvent(new MouseEvent("click", { bubbles: true, cancelable: true }));
    state.id = id;
    return !went;
  });
  assert.equal(stopped, true, `${label}: the card of another chat opens nothing`);
  assert.deepEqual([context.pages().length, answers], [tabs, 0], `${label}: a busy page opens and sends nothing`);

  const opened = context.waitForEvent("page");
  await link.click();
  const tab = await opened;
  await tab.waitForURL((url) => url.href === address);
  assert.equal(await tab.evaluate(() => window.opener), null, `${label}: the new page has no way back`);
  await tab.close();
  await closedLine(page, `Answered: ${LINK_LINE}`, label);
  assert.equal(answers, 1, `${label}: one answer`);
}

async function command(page, card, label) {
  assert.equal(await page.locator(".question-card").count(), 0, label);
  assert.deepEqual(await card.locator(".permission-action").allTextContents(),
    ["Allow once", "Deny", "Allow for this message"], label);
  await press(card, "Deny");
  await page.locator("details.permission-card").waitFor();
}

module.exports = async function checkQuestionCard(browser, output, errors) {
  for (const viewport of SIZES) {
    const context = await browser.newContext({ viewport });
    const page = await context.newPage();
    page.on("pageerror", (error) => errors.push(error.message));
    // Each case starts in a new chat, not in the one of the case before.
    await page.addInitScript(() => localStorage.removeItem("codex-last-chat"));
    for (const item of CASES) {
      const label = `question card, ${item.name} at ${viewport.width}px`;
      await page.goto(PAGE);
      await page.locator(".chat-row").first().waitFor({ state: "attached" });
      await page.locator("#message").fill(item.message);
      await page.getByRole("button", { name: "Send message", exact: true }).click();
      const card = page.locator(`section.${item.message === COMMAND ? "permission" : "question"}-card`);
      await card.waitFor();
      await page.waitForFunction(() => !state.busy);
      await checkWidth(page, label);
      if (item.picture && viewport.width === SIZES[0].width)
        await card.screenshot({ path: path.join(output, item.picture), animations: "disabled" });
      await item.check(page, card, label);
      // The next case needs a free worker.
      await page.waitForFunction(() => !["queued", "running"].includes(state.task?.status) && !state.busy);
    }
    await context.close();
  }
  assert.deepEqual(errors, [], "no page error");
};
