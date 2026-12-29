// A question of Codex with choices stands in a card and becomes one closed line, and the answers of every waiting card
// have the same frame. Called from browser_smoke.cjs against web_fixture.py. Every chat and message here is invented.
// 1. Live cards: which buttons are filled and which have the frame, their height, and an answer by keyboard.
// 2. Invented exchanges: what the closed line says, what it opens to, and which message bubbles are left.
const assert = require("node:assert/strict");
const path = require("node:path");

const PAGE = "http://127.0.0.1:9137/preview/";
const CHAT = "preview-00";
const SIZES = [{ width: 390, height: 844 }, { width: 1280, height: 900 }];
const THEMES = ["light", "dark"];

// `press` is the button that answers the card at the end; every button that is not in `filled` has the frame.
const LIVE = [
  { name: "question", message: "Ask me before you remove the duplicate automation.",
    buttons: ["Go ahead", "Don't change anything"], filled: [], press: "Go ahead", line: "You chose: Go ahead" },
  { name: "permission", message: "Request permission to read sensor history",
    buttons: ["Allow once", "Deny", "Allow for this message"], filled: [], press: "Deny" },
  { name: "save", message: "Request permission to call the automation editor",
    buttons: ["Save", "Change", "Cancel"], filled: ["Save"], press: "Cancel" },
  { name: "tool-form", message: "Request permission to ask a question",
    buttons: ["Send answer", "Decline"], filled: ["Send answer"], press: "Decline" },
  { name: "tool-link", message: "Request permission to open a link",
    buttons: ["Open link", "Decline"], filled: [], press: "Decline" },
];

const FIRST = "Switch the lamp on";
const INTRO = "Two lamps have that name.";
const QUESTION = "Which lamp do you mean?";
const CHOICES = ["Kitchen", "Don't switch any"];
const TYPED = "The one in the shed";
const LONG = "Kitchen ceiling lamp beside the window ".repeat(5).trim();

/** One invented exchange. */
function turn(id, fields) {
  return {
    turn_id: id, message: FIRST, status: "completed", created_at: "2026-01-01T10:00:00+00:00",
    started_at: "2026-01-01T10:00:00+00:00", completed_at: "2026-01-01T10:00:09+00:00", ...fields,
  };
}
/** An exchange that ends with the question; Codex wrote the question and its choices in the answer too. */
const ask = (fields = {}) => turn("t1", {
  status: "waiting_for_input", summary: `${INTRO}\n\n**${QUESTION}**\n\n- Kitchen\n- Don’t switch any`,
  question: QUESTION, choices: CHOICES, ...fields,
});
const next = (message, fields = {}) => turn("t2", { message, summary: "Done.", ...fields });

// `line` is the closed line, null when the question has no card; `bubbles` are the messages of the user.
const DRAWN = [
  { name: "a choice taken", turns: [ask(), next(CHOICES[1])], line: `You chose: ${CHOICES[1]}`, bubbles: [FIRST], picture: true },
  { name: "a typed answer", turns: [ask(), next(TYPED)], line: "You answered", bubbles: [FIRST, TYPED], picture: true },
  { name: "a choice in a sentence", turns: [ask({ summary: `${INTRO} ${QUESTION} Kitchen, or Don't switch any.` }), next(TYPED)],
    line: "You answered", bubbles: [FIRST, TYPED] },
  { name: "an old chat that does not name the choice", turns: [ask({ summary: INTRO }), next("kitchen please")],
    line: "You answered", bubbles: [FIRST, "kitchen please"] },
  { name: "a command instead", turns: [ask(), next("/compact", { command: "compact" })],
    line: "Not answered", bubbles: [FIRST, "/compact"], picture: true },
  { name: "a scheduled run instead", turns: [ask(), next("Check the lamps", { task_source: "schedule" })],
    line: "Not answered", bubbles: [FIRST, "Check the lamps"] },
  { name: "a turn that ended", turns: [ask({ status: "cancelled" })], line: "Not answered", bubbles: [FIRST] },
  { name: "a question without choices", turns: [ask({ summary: INTRO, choices: [] }), next(TYPED)],
    line: null, bubbles: [FIRST, TYPED] },
];

/** In the page: the look of each answer of the waiting card. */
function buttonLooks(buttons) {
  return buttons.map((button) => {
    const style = getComputedStyle(button);
    return {
      name: button.textContent, filled: style.backgroundColor !== "rgba(0, 0, 0, 0)",
      framed: style.boxShadow === `${style.color} 0px 0px 0px 1px inset`,
      round: parseFloat(style.borderTopLeftRadius) >= button.clientHeight / 2,
      pill: button.clientHeight, height: button.getBoundingClientRect().height,
    };
  });
}

/** Neither the page nor a card is wider than its place. */
async function checkWidth(page, label) {
  const fits = await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth &&
    [...document.querySelectorAll("#messages .permission-card")].every((card) => card.scrollWidth <= card.clientWidth));
  assert.equal(fits, true, `${label}: nothing is too wide`);
}

/** Send one message in a new chat, look at its waiting card and answer it with the keyboard. */
async function checkLive(page, picture, size, item, label) {
  await page.goto(PAGE);
  await page.locator(".chat-row").first().waitFor({ state: "attached" });
  await page.locator("#message").fill(item.message);
  await page.getByRole("button", { name: "Send message", exact: true }).click();
  const card = page.locator("#messages section.permission-card");
  await card.waitFor();
  const looks = await card.locator(".choices > *").evaluateAll(buttonLooks);
  assert.deepEqual(looks.map(({ name, filled, framed, round }) => ({ name, filled, framed, round })),
    item.buttons.map((name) => {
      const filled = item.filled.includes(name);
      return { name, filled, framed: !filled, round: true };
    }), label);
  const least = size.width <= 700 ? 44 : 40;
  assert.ok(looks.every(({ pill, height }) => pill >= 40 && height >= least), `${label}: ${JSON.stringify(looks)}`);
  await checkWidth(page, label);
  await picture(card, item.name);
  if (item.name === "question") {
    const parts = await card.evaluate((node) => [...node.children].map((part) => part.className.split(" ")));
    assert.ok(parts.length === 2 && parts[0].includes("question") && parts[1].includes("choices"),
      `${label}: the question, then its buttons`);
    assert.equal(await card.getByRole("group", { name: "Answers Codex offers" }).count(), 1, `${label}: the group label`);
  }
  const button = card.getByRole("button", { name: item.press, exact: true });
  await page.waitForFunction(() => !state.busy);
  await button.and(page.locator(":enabled")).waitFor();
  await button.focus();
  await page.keyboard.press("Enter");
  const line = page.locator("#messages details.permission-card > summary");
  await line.waitFor();
  if (item.line) assert.equal(await line.textContent(), item.line, label);
  // The next case needs a free worker.
  await page.waitForFunction(() => !["queued", "running"].includes(state.task?.status) && !state.busy);
}

/** Open a saved chat and stop the reads that would put it back over an invented one. */
async function holdChat(page) {
  await page.goto(PAGE);
  await page.locator(".chat-row").first().waitFor({ state: "attached" });
  await page.evaluate((id) => selectChat(id), CHAT);
  await page.waitForFunction((id) => state.id === id && state.task && !state.loading && polls.refresh.waiting, CHAT);
  await page.evaluate(() => {
    polls.refresh.stop();
    polls.activity.stop();
    state.generation++;
  });
}

/** Draw invented exchanges in the open chat. */
function draw(page, turns) {
  return page.evaluate((turns) => {
    const last = turns.at(-1);
    state.task = { ...state.task, title: "Invented chat", status: last.status, turns, queued_message: null };
    // "loading" keeps the page from asking the worker for the steps of this invented exchange.
    state.activity = {
      id: state.id, turnId: last.turn_id, seq: 0, steps: new Map(), running: false,
      startedAt: null, loaded: true, loading: true, expanded: null, open: new Set(),
    };
    renderTask(true);
  }, turns);
}

/** The first answer's text outside its card. */
const textOutside = (page) => page.locator("#messages .answer").first().evaluate((node) => {
  const copy = node.cloneNode(true);
  for (const part of copy.querySelectorAll(".permission-card, .turn-meta")) part.remove();
  return copy.textContent.trim();
});

async function checkDrawn(page, picture, item, label) {
  await draw(page, item.turns);
  assert.deepEqual(await page.locator("#messages .message.user").allTextContents(), item.bubbles, label);
  assert.equal(await page.locator("#messages .choices").count(), 0, `${label}: nothing is left to press`);
  if (item.line === null) {
    assert.equal(await page.locator("#messages .permission-card").count(), 0, `${label}: no card`);
    assert.equal(await page.locator("#messages .answer").getByText(QUESTION, { exact: true }).isVisible(), true, label);
    return;
  }
  assert.equal(await textOutside(page), INTRO, `${label}: the question and its choices are not written twice`);
  const card = page.locator("#messages details.permission-card");
  const line = card.locator("summary");
  assert.equal(await line.textContent(), item.line, label);
  const question = card.getByText(QUESTION, { exact: true });
  assert.equal(await question.isVisible(), false, `${label}: it starts closed`);
  if (item.picture) await picture(page.locator("#messages"), item.name.replaceAll(" ", "-"));
  await line.focus();
  await page.keyboard.press("Enter");
  assert.equal(await question.isVisible(), true, `${label}: it opens to the question`);
  await checkWidth(page, label);
}

module.exports = async function checkEverydayCards(browser, output, errors) {
  for (const viewport of SIZES) for (const colorScheme of THEMES) {
    const context = await browser.newContext({ viewport, colorScheme });
    const page = await context.newPage();
    page.on("pageerror", (error) => errors.push(error.message));
    // Each live case starts in a new chat, not in the one of the case before.
    await page.addInitScript(() => localStorage.removeItem("codex-last-chat"));
    const where = `${viewport.width}px, ${colorScheme}`;
    const picture = (part, name) => part.screenshot({
      path: path.join(output, `everyday-${name}-${viewport.width}-${colorScheme}.png`), animations: "disabled",
    });
    for (const item of LIVE) await checkLive(page, picture, viewport, item, `${item.name} at ${where}`);
    await holdChat(page);
    // Each case opens its own line: the page remembers an opened one by its exchange.
    for (const [index, item] of DRAWN.entries()) {
      const turns = item.turns.map((entry) => ({ ...entry, turn_id: `${entry.turn_id}-${index}` }));
      await checkDrawn(page, picture, { ...item, turns }, `${item.name} at ${where}`);
    }
    await draw(page, [ask({ summary: INTRO, choices: [LONG, "Hall"] })]);
    assert.equal(await page.locator("#messages .choice").count(), 2, `a long choice at ${where}`);
    await checkWidth(page, `a long choice at ${where}`);
    await context.close();
  }
  assert.deepEqual(errors, [], "no page error");
};
