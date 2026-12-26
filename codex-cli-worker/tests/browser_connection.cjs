// The page while the worker cannot be reached: one line in the chat and in the chat list, the answer buttons of the
// cards off, and all of it back by itself. Called from browser_smoke.cjs against web_fixture.py; it also runs alone.
// The test answers the list, the chat and its steps itself, so a lost or late answer can be played.
const assert = require("node:assert/strict");
const path = require("node:path");

const PAGE = "http://127.0.0.1:9137/preview/";
const CHAT = "invented-chat";
const SIZES = [{ width: 390, height: 844 }, { width: 1280, height: 900 }];
const TIMES = { created_at: "2026-01-01T10:00:00+00:00", started_at: "2026-01-01T10:00:00+00:00" };

// The two cards with answers: a waiting permission request, and a question with choices.
const CARDS = {
  permission: {
    button: ".permission-action",
    task: { status: "running", permission_required: true },
    turn: { status: "running", completed_at: null, approvals: [{
      approval_id: "invented-request", status: "pending", scope: "One command", can_allow: true, command: "ls",
    }] },
  },
  question: {
    button: ".choice",
    task: { status: "waiting_for_input" },
    turn: {
      status: "waiting_for_input", completed_at: "2026-01-01T10:00:09+00:00", summary: "Two automations do the same.",
      question: "Remove one?", choices: ["Go ahead", "Change nothing"],
    },
  },
};
// How the reads go wrong; `only` limits it to the requests that match.
const CASES = [
  { name: "lost", card: "permission", trouble: "lost", picture: true },
  { name: "lost", card: "question", trouble: "lost" },
  { name: "the app restarts", card: "permission", trouble: "gateway" },
  { name: "only the steps are lost", card: "permission", trouble: "lost", only: /\/activity$/ },
  { name: "late", card: "permission", trouble: "late" },
  { name: "late", card: "question", trouble: "late" },
  { name: "the answer is lost", card: "permission", trouble: "lost", answer: true },
  { name: "the answer is lost", card: "question", trouble: "lost", answer: true },
];

/** Answer one request of the page from `world`; an answer to a card is lost, and all reads after it. */
async function reply(route, world) {
  const request = route.request();
  const { pathname } = new URL(request.url());
  if (request.method() === "POST") {
    world.sent += 1;
    world.trouble = "lost";
  }
  if (world.trouble && (!world.only || world.only.test(pathname))) {
    if (world.trouble === "lost") return route.abort();
    if (world.trouble === "gateway")
      return route.fulfill({ status: 502, contentType: "text/plain", body: "502: Bad Gateway" });
    await world.held; // Late: the answer comes once the test lets it.
  }
  const { task, turn } = CARDS[world.card];
  const running = task.status === "running";
  if (pathname.endsWith("/activity"))
    return route.fulfill({ json: { ok: true, turn_id: "t1", steps: [], seq: 0, running, elapsed_ms: 1000 } });
  const chat = {
    task_id: CHAT, title: "Invented chat", created_at: TIMES.created_at, updated_at: TIMES.created_at, summary: "",
    question: "", pinned: false, archived: false, can_continue: true, permission_required: false, ...task,
  };
  if (pathname.endsWith("/tasks"))
    return route.fulfill({ json: {
      ok: true, tasks: [chat], total: 1, queue: [], full: false, active_task_ids: running ? [CHAT] : [],
    } });
  return route.fulfill({ json: {
    ok: true, task: { ...chat, turns: [{ ...TIMES, turn_id: "t1", message: "Invented question", ...turn }] },
  } });
}

/** Wait until the page shows the lost state, or no longer does: both lines and every answer button of the card. */
function shows(page, lost, button) {
  return page.waitForFunction(({ lost, button }) => {
    const lines = ["connection-chat", "connection-list"].map((id) => document.getElementById(id));
    const buttons = [...document.querySelectorAll(`#messages ${button}`)];
    return lines.every((line) => line.hidden !== lost) && buttons.length > 1 &&
      buttons.every((node) => node.disabled === lost);
  }, { lost, button }, { timeout: 25000 });
}

/** One row of the table: the page works, loses the worker, says so, and comes back by itself. */
async function checkCase(browser, output, errors, size, item) {
  const label = `connection: ${item.name}, ${item.card} card at ${size.width}px`;
  const context = await browser.newContext({ viewport: size });
  const page = await context.newPage();
  page.on("pageerror", (error) => errors.push(error.message));
  let release;
  const world = {
    card: item.card, trouble: null, only: item.only, sent: 0, held: new Promise((done) => { release = done; }),
  };
  await page.route(/\/preview\/tasks(?:[/?]|$)/, (route) =>
    reply(route, world).catch((error) => { if (!world.closing) throw error; })); // A poll may be under way at the end.
  await page.addInitScript((id) => localStorage.setItem("codex-last-chat", id), CHAT);
  try {
    const { button } = CARDS[item.card];
    await page.goto(PAGE);
    await shows(page, false, button);
    if (item.answer) await page.locator(`#messages ${button}`).first().click();
    else {
      world.trouble = item.trouble;
      // An idle page reads every 12 seconds; do not wait for that.
      await page.evaluate(() => { polls.refresh.run(); });
    }
    await shows(page, true, button);
    assert.equal(await page.locator("#connection-chat").isVisible(), true, `${label}: the line in the chat`);
    assert.equal(await page.locator("#sidebar-error").isHidden(), true, `${label}: no second line in the list`);
    if (item.answer) {
      const text = await page.locator("#error").textContent();
      assert.match(text, /could not be confirmed.*look at the chat again/i, label);
      assert.doesNotMatch(text, /fetch|HTTP|network/i, `${label}: no raw error`);
    } else assert.equal(await page.locator("#error").isHidden(), true, `${label}: no second line in the chat`);
    if (size.width < 700) {
      assert.equal(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), true, label);
      if (item.picture)
        await page.screenshot({ path: path.join(output, "connection-lost-phone.png"), animations: "disabled" });
    }
    world.trouble = null;
    release();
    await shows(page, false, button);
    assert.equal(world.sent, item.answer ? 1 : 0, `${label}: no answer is sent again`);
  } catch (error) {
    error.message = `${label}: ${error.message}`;
    throw error;
  } finally {
    world.closing = true;
    release();
    await context.close();
  }
}

async function checkConnection(browser, output, errors) {
  for (const size of SIZES) for (const item of CASES) await checkCase(browser, output, errors, size, item);
  assert.deepEqual(errors, [], "no page error");
}
module.exports = checkConnection;

if (require.main === module) {
  const { chromium } = require("playwright");
  const fs = require("node:fs");
  const os = require("node:os");
  (async () => {
    const output = process.env.CODEX_CHAT_QA_DIR || path.join(os.tmpdir(), "codex-chat-qa");
    fs.mkdirSync(output, { recursive: true });
    const browser = await chromium.launch();
    try {
      await checkConnection(browser, output, []);
      console.log("PASS: the connection lost, late and back");
    } finally {
      await browser.close();
    }
  })().catch((error) => {
    console.error(error);
    process.exit(1);
  });
}
