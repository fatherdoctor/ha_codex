// Text that a user selects in a chat stays selected while Codex works, and the page catches up afterwards.
// Called from browser_smoke.cjs against web_fixture.py; the open chat and its steps are invented replies.
// Each case, on a phone and wide: a new step comes, then the answer ends. The selection and its place stay, and once
// the selection ends, is copied or is 30 seconds old, the page is up to date. Without a selection nothing waits.
// Also: a new permission request shows at once, and a tap that ends the selection still reaches its button.
// Before the browser runs, one table checks the limit of select() on a stand-in page: a try that gives no
// selectionchange ends at the limit and is retried, and after the tries the failure names the paragraph.
const assert = require("node:assert/strict");

const PAGE = "http://127.0.0.1:9137/preview/";
const CHAT = "preview-00";
const SIZES = [
  { viewport: { width: 390, height: 844 }, hasTouch: true, isMobile: true },
  { viewport: { width: 1280, height: 900 } },
];
const OLD = "#messages .exchange:first-child .answer .message p";
const LIVE = "#activity-text .message p";
const CASES = [
  { name: "old answer, selection ends", place: OLD, end: clearSelection },
  { name: "live text, selection ends", place: LIVE, end: clearSelection },
  { name: "old answer, copy", place: OLD, end: copySelection },
  { name: "live text, copy", place: LIVE, end: copySelection },
  { name: "old answer, time limit", place: OLD, end: passTimeLimit },
  { name: "live text, time limit", place: LIVE, end: passTimeLimit },
  { name: "no selection", place: null },
];
const ANSWER = "The new answer.";
// The place of a line may differ by less than one line, for example when Stop leaves the line above it.
const PLACE_TOLERANCE = 24;
// One try of select() waits this long for the selectionchange, counted on the Node side.
const SELECT_LIMIT_MS = 5000;
// How many times select() looks for a paragraph before it fails and names it.
const SELECT_TRIES = 50;

/** Sixty short paragraphs, so that the chat scrolls. */
function paragraphs(word) {
  return Array.from({ length: 60 }, (_, index) => `${word} line ${index}.`).join("\n\n");
}

/** Open the chat with an old answer and a running one; `worker` is what the invented worker says from then on. */
async function openChat(browser, size, errors) {
  const context = await browser.newContext(size);
  const page = await context.newPage();
  page.on("pageerror", (error) => errors.push(error.message));
  const saved = (await (await page.request.get(`${PAGE}tasks/${CHAT}`)).json()).task;
  const times = { created_at: "2026-01-01T10:00:00+00:00", started_at: "2026-01-01T10:00:00+00:00" };
  const live = { ...times, turn_id: "turn-live", message: "Second question", status: "running", completed_at: null };
  const old = {
    ...times, turn_id: "turn-old", message: "First question", status: "completed",
    completed_at: "2026-01-01T10:00:09+00:00", summary: paragraphs("Old"),
  };
  const worker = {
    live,
    steps: [
      { index: 0, kind: "reasoning", status: "done", text: "Reading the files" },
      { index: 1, kind: "message", status: "done", text: paragraphs("Live") },
    ],
  };
  await page.route(/\/preview\/tasks\/preview-00$/, (route) => route.fulfill({ json: { ok: true, task: {
    ...saved, status: live.status, turns: [old, live], queued_message: worker.queued || null,
    permission_required: Boolean(live.approvals),
  } } }));
  await page.route(/\/preview\/tasks\/preview-00\/activity\?after=\d+$/, (route) => {
    const after = Number(new URL(route.request().url()).searchParams.get("after"));
    return route.fulfill({ json: {
      ok: true, turn_id: live.turn_id, seq: worker.steps.length, steps: worker.steps.slice(after),
      running: live.status === "running", elapsed_ms: 3000,
    } });
  });
  await page.clock.install();
  await page.addInitScript((id) => localStorage.setItem("codex-last-chat", id), CHAT);
  await page.goto(PAGE);
  await page.locator(LIVE).first().waitFor();
  return { context, page, worker };
}

/** Select one paragraph in the middle of the view, and wait until the page knows it. `limitMs` is the short
 * limit of the table in checkSelectLimit; a run of the check waits SELECT_LIMIT_MS. */
async function select(page, place, index, limitMs = SELECT_LIMIT_MS) {
  // A redraw can replace the paragraph between finding and selecting it. A node that left the page gives no
  // selectionchange, so find it again instead of waiting for an event that cannot come. A paragraph that stays
  // in the page but gives no event would wait forever, and the page clock is the test clock, so a timer in the
  // page does not help. Each try therefore races against a limit on this side and is then retried as well.
  for (let attempt = 0; attempt < SELECT_TRIES; attempt++) {
    const selection = page.locator(place).nth(index).evaluate((node) => new Promise((done) => {
      if (!node.isConnected) return done(false);
      document.getElementById("messages").focus({ preventScroll: true });
      node.scrollIntoView({ block: "center" });
      document.addEventListener("selectionchange", () => done(true), { once: true });
      const range = document.createRange();
      range.selectNodeContents(node);
      getSelection().removeAllRanges();
      getSelection().addRange(range);
    }));
    // A try that loses the race stays unfinished in the page; nothing waits for its result, and a failure of
    // it that comes late cannot become an unhandled rejection.
    selection.catch(() => {});
    let timer;
    const limit = new Promise((resolve) => { timer = setTimeout(() => resolve(false), limitMs); });
    let selected;
    try {
      selected = await Promise.race([selection, limit]);
    } finally {
      // The timer goes even when the try fails, so no try leaves one waiting.
      clearTimeout(timer);
    }
    if (selected) return;
  }
  assert.fail(`no paragraph ${index} of ${place} stayed long enough to select after ${SELECT_TRIES} tries`);
}

// The stand-in page of the table below: every try takes its answer from `answers` in order, and "wait" never
// answers, as a paragraph that stays in the page but gives no selectionchange does.
function standInPage(answers) {
  return {
    locator: () => ({
      nth: () => ({
        evaluate: () => {
          const answer = answers.shift();
          return answer === "wait" ? new Promise(() => {}) : Promise.resolve(answer);
        },
      }),
    }),
  };
}

// One table of like cases for the limit in select(), with the short limit below, so the table is quick and
// needs no browser. The five seconds of a run are the value checkSelectLimit checks first.
const SELECT_SELF = [
  { name: "the first try selects", answers: [true], fails: false },
  { name: "a detached node, then a select", answers: [false, true], fails: false },
  { name: "the first try gives no event", answers: ["wait", true], fails: false },
  { name: "no event ever", answers: Array(SELECT_TRIES).fill("wait"), fails: true },
];

/** The limit and the retries of select() on the stand-in page: a try that gives no event ends at the limit and
 * is retried, and after the tries the failure names the paragraph. The watch ends a try that waits past its
 * limit, so a lost race fails the table instead of hanging it. */
async function checkSelectLimit() {
  assert.equal(SELECT_LIMIT_MS, 5000, "one try of select() waits five seconds");
  const short = 10;
  for (const { name, answers, fails } of SELECT_SELF) {
    const run = select(standInPage([...answers]), "#one", 3, short);
    let watch;
    const deadline = new Promise((resolve, reject) => {
      watch = setTimeout(() => reject(new Error(`${name}: select() waits past its limit, the race is gone`)),
        short * (SELECT_TRIES + 2) + 2000);
    });
    try {
      if (fails) {
        await assert.rejects(Promise.race([run, deadline]),
          new RegExp(`no paragraph 3 of #one stayed long enough to select after ${SELECT_TRIES} tries`));
      } else {
        assert.equal(await Promise.race([run, deadline]), undefined, `${name}: select() ends without a result`);
      }
    } finally {
      clearTimeout(watch);
    }
  }
}

/** The selected text and how far down the screen it is. */
function selected(page) {
  return page.evaluate(() => {
    const selection = getSelection();
    return {
      text: selection.toString().trim(),
      top: selection.rangeCount ? selection.getRangeAt(0).getBoundingClientRect().top : null,
    };
  });
}

function clearSelection(page) {
  return page.evaluate(() => getSelection().removeAllRanges());
}
function copySelection(page) {
  return page.keyboard.press("ControlOrMeta+C");
}
/** Thirty seconds count from the last change of the selection, so a change after twenty starts them again. */
async function passTimeLimit(page, place, checkHeld) {
  await page.clock.fastForward(20000);
  await select(page, place, 9);
  await page.clock.fastForward(20000);
  await checkHeld();
  await page.clock.fastForward(11000);
}

/** The worker reports one more step; the page has read it. */
async function addStep(page, worker) {
  worker.steps.push({ index: 2, kind: "command", status: "done", text: "ls" });
  await page.waitForFunction(() => state.activity.steps.size === 3);
}
/** The answer ends; the page has read that too. */
async function endAnswer(page, worker) {
  Object.assign(worker.live, { status: "completed", completed_at: "2026-01-01T10:01:00+00:00", summary: ANSWER });
  await page.waitForFunction(() => state.task.status === "completed" && !state.activity.running);
}

/** One row of the table: each change is held while text is selected, and drawn after `end`. */
async function checkCase(page, worker, { place, end }, label) {
  const heading = page.locator("#activity > .activity-toggle");
  const answer = page.locator("#messages").getByText(ANSWER, { exact: true });
  assert.equal(await page.locator("#cancel").isVisible(), true, `${label}: Stop shows while Codex works`);
  const changes = [
    { name: "a new step", make: addStep, done: heading.filter({ hasText: "2 steps" }) },
    { name: "the end of the answer", make: endAnswer, done: answer },
  ];
  if (place) await select(page, place, 5);
  const before = await selected(page);
  if (place) assert.match(before.text, / line 5\.$/, `${label}: the text is selected`);
  for (const { name, make, done } of changes) {
    await make(page, worker);
    if (place) {
      const after = await selected(page);
      assert.equal(after.text, before.text, `${label}: the selection survives ${name}`);
      assert.ok(Math.abs(after.top - before.top) < PLACE_TOLERANCE, `${label}: the place stays at ${name}`);
      assert.equal(await done.count(), 0, `${label}: ${name} waits`);
    } else await done.waitFor();
  }
  assert.equal(await page.locator("#cancel").isHidden(), true, `${label}: no Stop after the end`);
  if (place) {
    const checkHeld = async () => assert.equal(await answer.count(), 0, `${label}: the answer waits`);
    const scroll = () => page.locator("#messages").evaluate((node) => node.scrollTop);
    const top = await scroll();
    await end(page, place, checkHeld);
    await answer.waitFor();
    if (place === OLD && end !== passTimeLimit)
      assert.ok(Math.abs(await scroll() - top) < PLACE_TOLERANCE, `${label}: the place stays after drawing`);
  }
}

/** Elapsed text stays selectable, and copying near the bottom keeps the same place when more text appears. */
async function checkElapsedAndScroll(page, worker) {
  await select(page, "#activity .elapsed", 0);
  const elapsed = (await selected(page)).text;
  assert.ok(elapsed);
  await page.clock.fastForward(2000);
  assert.equal((await selected(page)).text, elapsed);
  await clearSelection(page);

  await select(page, LIVE, 58);
  const messages = page.locator("#messages");
  const top = await messages.evaluate((node) => node.scrollTop);
  assert.ok(await messages.evaluate((node) => node.scrollHeight - node.scrollTop - node.clientHeight < 100));
  worker.steps.push({ index: 2, kind: "message", status: "done", text: paragraphs("More") });
  await page.waitForFunction(() => state.activity.steps.size === 3);
  await copySelection(page);
  await page.locator(LIVE).filter({ hasText: "More line 0." }).waitFor();
  assert.equal(await messages.evaluate((node) => node.scrollTop), top);

  worker.queued = { queue_id: "queued-example", message: "Next question" };
  await page.evaluate(() => fetchSelected());
  await select(page, "#queued-note", 0);
  const note = (await selected(page)).text;
  assert.ok(note);
  await page.evaluate(() => fetchSelected());
  assert.equal((await selected(page)).text, note);
}

/** A tap that ends the selection opens the steps, and a new request does not wait for selected text. */
async function checkTapAndRequest(page, worker, label) {
  await select(page, LIVE, 0);
  await addStep(page, worker);
  await page.locator("#activity > .activity-toggle").click();
  await page.locator("#activity-steps").waitFor();
  assert.equal(await page.locator("#activity-steps .step").count(), 2, `${label}: the tap opens the steps, all of them`);

  await select(page, OLD, 5);
  worker.live.approvals = [{
    approval_id: "text-select-request", status: "pending", scope: "One command", can_allow: true, command: "ls",
  }];
  await page.evaluate(() => fetchSelected());
  assert.equal(await page.getByRole("button", { name: "Allow once", exact: true }).count(), 1,
    `${label}: a new request shows at once`);
}

module.exports = async function checkTextSelect(browser, output, errors) {
  // The limit of select(), on the stand-in page, before any browser starts.
  await checkSelectLimit();
  for (const size of SIZES) {
    const width = `${size.viewport.width}px`;
    for (const item of CASES) {
      const { context, page, worker } = await openChat(browser, size, errors);
      await checkCase(page, worker, item, `${item.name} at ${width}`);
      await context.close();
    }
    const { context, page, worker } = await openChat(browser, size, errors);
    await checkTapAndRequest(page, worker, `tap and request at ${width}`);
    await context.close();
    const scroll = await openChat(browser, size, errors);
    await checkElapsedAndScroll(scroll.page, scroll.worker);
    await scroll.context.close();
  }
  assert.deepEqual(errors, [], "no page error");
};
