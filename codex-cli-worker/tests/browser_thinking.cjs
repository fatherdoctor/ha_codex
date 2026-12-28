// The live "Thinking:" line shows Codex's newest reasoning summary while a turn runs.
// Called from browser_smoke.cjs against web_fixture.py. The chat's live steps are replaced in the browser with
// invented reasoning and command steps. At 320 and 1280 px:
// 1. A running reasoning step with text shows as one line, its line breaks folded into spaces.
// 2. An update of that step replaces the line; a newer reasoning step takes its place.
// 3. The steps line keeps its count and its elapsed time.
// 4. The line sits under the step list, so with the list open the newest thought is next to the newest step.
// 5. The line is gone once the turn ends, and absent while no reasoning step has text.
// 6. While the turn runs, its four rows (the steps line, the Thinking line, the progress text and the footer) have
//    vertical room; a finished reply keeps its own spacing.
// 7. The list holds its rows, and a finished list with nothing to open shows its total time as plain text.
// 8. A finished list that saved no time and holds only a text message is named; the block shows only while there is
//    something to show.
const assert = require("node:assert/strict");

const WIDTHS = [320, 1280];
const CHAT = "preview-00";
const PAGE = "http://127.0.0.1:9137/preview/";

/**
 * Replace the chat's live steps with the given ones and draw the activity block again. `times` sets the latest
 * exchange's start and end, so a finished exchange can have a "Worked for" time or none.
 */
async function showSteps(page, steps, running = true, times = null) {
  await page.evaluate(
    ({ steps, running, times }) => {
      polls.activity.stop();
      state.task.status = running ? "running" : "completed";
      const turn = state.task.turns.at(-1);
      turn.started_at = times?.started_at || "";
      turn.completed_at = times?.completed_at || "";
      const activity = state.activity?.id === state.id ? state.activity : null;
      state.activity = {
        id: state.id,
        turnId: "example",
        seq: steps.length,
        steps: new Map(steps.map((step) => [step.index, step])),
        running,
        startedAt: activity?.startedAt ?? Date.now() - 3000,
        expanded: activity?.expanded ?? false,
        open: new Set(),
      };
      renderActivity();
    },
    { steps, running, times },
  );
}

/** Return one invented step in the shape the worker sends. */
function step(index, kind, text, status = "running") {
  return { index, kind, text, status };
}

/** Return the text of the Thinking line, or null when the page shows none. */
async function thinkingText(page) {
  const line = page.locator(".activity-thinking");
  return (await line.count()) ? line.textContent() : null;
}

async function checkWidth(page, label) {
  await page.goto(PAGE);
  await page.waitForFunction((id) => state.id === id && state.task, CHAT);
  await page.locator("#activity").waitFor({ state: "attached" });

  await showSteps(page, [step(1, "reasoning", "Reviewing the\ninput")]);
  assert.equal(await thinkingText(page), "Thinking: Reviewing the input", `${label}: line breaks fold into spaces`);
  assert.match(await page.locator(".activity-toggle").textContent(), /1 step.*3s/, `${label}: count and time stay`);
  const pad = (selector) => page.locator(selector).evaluate((el) => getComputedStyle(el).paddingBottom);
  assert.equal(await pad(".activity-toggle"), "8px", `${label}: the running steps line has room`);
  assert.equal(await pad(".activity-thinking"), "10px", `${label}: the Thinking line has room under it`);
  const style = (selector, name) => page.locator(selector).evaluate((el, name) => getComputedStyle(el)[name], name);
  const footer = "#activity ~ .answer .turn-meta";
  assert.equal(await style(footer, "marginTop"), "22px", `${label}: the footer has room above it`);
  await showSteps(page, [step(1, "reasoning", "Reviewing the input"), step(2, "message", "Reading the files")]);
  const progress = "#activity-text > .message";
  assert.equal(await style(progress, "marginTop"), "6px", `${label}: the progress text has room above it`);
  assert.equal(await style(progress, "marginBottom"), "16px", `${label}: the progress text has room under it`);

  await showSteps(page, [step(1, "reasoning", "Checking the results")]);
  assert.equal(await thinkingText(page), "Thinking: Checking the results", `${label}: an update replaces the line`);

  await showSteps(page, [step(1, "reasoning", "Checking the results", "done"), step(2, "reasoning", "Latest summary")]);
  assert.equal(await thinkingText(page), "Thinking: Latest summary", `${label}: the newest summary wins`);
  assert.equal(await page.locator(".activity-thinking").count(), 1, `${label}: one line only`);
  assert.match(await page.locator(".activity-toggle").textContent(), /2 steps/, `${label}: the count follows`);

  await page.locator(".activity-toggle").click();
  assert.equal(await page.locator("#activity-steps").isVisible(), true, `${label}: the list opens`);
  assert.ok(
    await page.evaluate(() => document.querySelector("#activity-steps").nextElementSibling?.classList.contains("activity-thinking")),
    `${label}: the line sits under the open step list`,
  );
  assert.equal(await page.locator("#activity-steps .step").count(), 2, `${label}: the list holds the steps`);
  assert.deepEqual(
    await page.locator("#activity-steps .step-text").allTextContents(),
    ["Checking the results", "Latest summary"],
    `${label}: in the order they ran`,
  );

  await showSteps(page, [step(1, "reasoning", "Latest summary", "done")], false);
  assert.equal(await thinkingText(page), null, `${label}: gone once the turn ends`);
  assert.equal(await pad(".activity-toggle"), "4px", `${label}: a finished list keeps its spacing`);
  assert.equal(await style(footer, "marginTop"), "15px", `${label}: a finished footer keeps its spacing`);

  await showSteps(page, [step(3, "command", "Checking")]);
  assert.equal(await thinkingText(page), null, `${label}: absent without a summary`);

  // A finished exchange with a time and no steps: the time alone, as plain text with nothing to open.
  await showSteps(page, [], false,
    { started_at: "2026-01-01T10:00:00+00:00", completed_at: "2026-01-01T10:01:26+00:00" });
  assert.equal(await page.locator("#activity > .worked-line").textContent(), "Worked for 1m 21s",
    `${label}: the total time alone`);
  assert.equal(await page.locator("#activity .activity-toggle").count(), 0, `${label}: nothing to open`);
  // A finished exchange that saved no time and holds only a text message: the list is still named.
  await showSteps(page, [step(1, "message", "Reading the files")], false);
  assert.equal(await page.locator("#activity .activity-toggle").textContent(), "Activity",
    `${label}: a list with no steps keeps its name`);
  // The block shows only while there is something to show.
  await showSteps(page, [], false);
  assert.equal(await page.locator("#activity").isVisible(), false, `${label}: nothing to show`);
  await showSteps(page, [step(1, "reasoning", "Checking")], false);
  assert.equal(await page.locator("#activity").isVisible(), true, `${label}: the steps show`);
}

module.exports = async function checkThinking(browser, output, errors) {
  for (const width of WIDTHS) {
    const page = await browser.newPage({ viewport: { width, height: 900 } });
    page.on("pageerror", (error) => errors.push(error.message));
    await page.addInitScript((id) => localStorage.setItem("codex-last-chat", id), CHAT);
    await checkWidth(page, `thinking line ${width} px`);
    await page.close();
  }
};
