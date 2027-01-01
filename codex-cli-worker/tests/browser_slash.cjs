// Check the slash commands of the message box against web_fixture.py.
const assert = require("node:assert/strict");

const BASE = "http://127.0.0.1:9137/preview/";
// A saved chat of the fixture that has token numbers. It is only read here, so the chat list stays as it was.
const SAVED_CHAT = "preview-01";
const SCREENS = [
  ["phone", { width: 390, height: 844 }, true],
  ["small-phone", { width: 320, height: 568 }, true],
  ["ipad", { width: 820, height: 1180 }, true],
  ["desktop", { width: 1440, height: 950 }, false],
];

// Sent in a saved, idle chat: what is typed, how it is sent, and the message and command of the request.
const SENT = [
  ["/compact", "Enter", "/compact", "compact"],
  ["/review", "Enter", "/review", "review"],
  ["/review the last commit", "Send", "/review the last commit", "review"],
  ["/Review the last commit", "Send", "/review the last commit", "review"],
  ["/compact now", "Send", "/compact now", undefined],
  ["/foo", "Send", "/foo", undefined],
  // Send takes the text as it is, also while the list is open.
  ["/comp", "Send", "/comp", undefined],
];

/** Type a text into the empty message box, key by key. */
async function type(page, text) {
  await page.locator("#message").fill("");
  await page.locator("#message").pressSequentially(text);
}
/** Return the names in the open list, in order. */
async function listed(page) {
  await page.locator("#slash-popover").waitFor();
  return page.locator(".slash-option").evaluateAll((rows) => rows.map((row) => row.id.replace("slash-", "")));
}
/** Wait until the open chat is saved and idle, and the page sends nothing. */
function idle(page) {
  return page.waitForFunction(() => chatIdle() && !state.busy && !state.loading);
}
/** Send a first message in a new chat. */
async function startChat(page, text) {
  await page.evaluate(() => selectChat(null));
  await page.locator("#message").fill(text);
  await page.locator("#send:not([disabled])").click();
}

/** The list and /status in a new chat, and /status in a saved chat. */
async function testStatus(page, touch, name) {
  const sent = [];
  page.on("request", (request) => {
    if (request.method() === "POST" && /\/(tasks|continue)$/.test(new URL(request.url()).pathname)) sent.push(request.url());
  });
  await type(page, "/");
  const names = await listed(page);
  assert.ok(names.includes("status") && names.includes("new"), `${name}: ${names}`);
  assert.ok(!names.includes("compact") && !names.includes("review"), `${name}: ${names}`);
  if (touch) {
    const heights = await page.locator(".slash-option").evaluateAll((rows) => rows.map((row) => row.getBoundingClientRect().height));
    assert.ok(heights.every((height) => height === 44), `${name}: row heights ${heights}`);
  }
  await page.locator("#message").press("Escape");
  assert.equal(await page.locator("#slash-popover").isHidden(), true, name);
  assert.equal(await page.locator("#message").inputValue(), "/", name);

  const card = page.locator("#messages > .status-card:last-child");
  await type(page, "/sta");
  await page.locator("#message").press("Enter");
  await card.waitFor();
  assert.equal(await card.locator("tbody tr").count(), 1, `${name}: the plan only`);
  assert.match(await card.locator("tbody").innerText(), /64% left/);
  await card.getByRole("button", { name: "Close" }).click();
  assert.equal(await page.locator(".status-card").count(), 0, name);

  await page.evaluate((id) => selectChat(id), SAVED_CHAT);
  await idle(page);
  // An old chat is not in the loaded list. It has the same commands.
  assert.deepEqual(await page.evaluate((id) => {
    const chats = state.chats;
    state.chats = chats.filter((chat) => chat.task_id !== id);
    const names = ["/compact", "/review", "/rename", "/export", "/archive", "/delete"].map((text) => slashCommand(text)?.command.name);
    state.chats = chats;
    return names;
  }, SAVED_CHAT), ["compact", "review", "rename", "export", "archive", "delete"], `${name}: a chat that is not in the list`);
  await type(page, "/sta");
  await page.locator("#message").press("Enter");
  await card.waitFor();
  assert.ok(await card.locator("tbody tr").count() > 1, name);
  assert.ok((await card.locator("tbody").innerText()).includes("(104,000 of 272,000 tokens)"), name);
  assert.equal(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), true, name);
  await page.reload();
  await idle(page);
  assert.equal(await page.locator(".status-card").count(), 0, `${name}: after a reload`);
  assert.deepEqual(sent, [], name);
}

/** What goes to the worker from a saved chat that is idle; the next message removes the table of /status. */
async function testSent(page, name) {
  await startChat(page, "A note for Kite");
  await page.locator("#messages .answer .turn-meta").waitFor();
  await idle(page);
  let releaseStatus;
  let statusRequested;
  const requested = new Promise((resolve) => { statusRequested = resolve; });
  const held = new Promise((resolve) => { releaseStatus = resolve; });
  await page.route("**/status-card", async (route) => {
    statusRequested();
    await held;
    await route.continue();
  });
  await type(page, "/status");
  await page.locator("#message").press("Enter");
  await requested;
  await type(page, "Another note");
  await page.locator("#send").click();
  const response = page.waitForResponse((r) => r.url().endsWith("/status-card"));
  releaseStatus();
  await response;
  await idle(page);
  await page.unroute("**/status-card");
  assert.equal(await page.locator(".status-card").count(), 0, `${name}: delayed status`);
  await type(page, "/");
  // Fast depends on the model.
  assert.deepEqual((await listed(page)).filter((command) => command !== "fast"),
    ["status", "compact", "review", "new", "model", "rename", "export", "archive", "delete"], name);
  await type(page, "/usage");
  await page.locator("#message").press("Enter");
  await page.locator(".status-card").waitFor();
  for (const [typed, how, message, command] of SENT) {
    await type(page, typed);
    const [request] = await Promise.all([
      page.waitForRequest((r) => r.method() === "POST" && r.url().endsWith("/continue")),
      how === "Enter" ? page.locator("#message").press("Enter") : page.locator("#send").click(),
    ]);
    const body = request.postDataJSON();
    assert.deepEqual([body.message, body.command], [message, command], `${name}: ${typed}`);
    await idle(page);
    assert.equal(await page.locator("#message").inputValue(), "", `${name}: ${typed}`);
    assert.equal(await page.locator(".status-card").count(), 0, `${name}: ${typed}`);
  }
}

/** A chat that works offers Stop, and no command that needs an idle chat. */
async function testWorking(page, name) {
  await startChat(page, "Take your time, Kite");
  try {
    await page.locator("#cancel").waitFor();
    await page.waitForFunction(() => !state.busy);
    await type(page, "/");
    const names = await listed(page);
    assert.ok(names.includes("stop"), `${name}: ${names}`);
    assert.ok(!names.includes("compact") && !names.includes("review"), `${name}: ${names}`);
  } finally {
    await page.request.post(`${BASE}fixture/release`);
  }
  await idle(page);
}

// The worker's zone is two hours ahead of UTC and the browser is in New York: past midnight there, the evening before here.
const BROWSER_ZONE = "America/New_York";
const RESET_AT = "2026-11-16T03:30:00+02:00";
const NO_USAGE = {
  status: "ok", error: "", five_hour_percent: "", five_hour_reset: "", five_hour_reset_at: "",
  weekly_percent: "", weekly_reset: "", weekly_reset_at: "",
};
// The usage the worker reports, what the plan row shows, and whether it marks the figures as saved ones.
const PLANS = [
  ["nothing left", { five_hour_percent: "0", five_hour_reset: "03:30", five_hour_reset_at: RESET_AT },
    ["5h 0% left", "Nov 15, 2026", "8:30"], false],
  ["weekly only, saved", { status: "deferred", weekly_percent: "41", weekly_reset: "03:30 on 16 Nov", weekly_reset_at: RESET_AT },
    ["7d 41% left", "Nov 15, 2026", "8:30"], true],
  ["no instant", { five_hour_percent: "64", five_hour_reset: "19:20" }, ["5h 64% left, resets 19:20"], false],
];

/** The plan row that the page builds itself, in a new chat and in a chat whose first message waits in the queue. */
async function testPlanRow(browser) {
  const context = await browser.newContext({
    viewport: { width: 1440, height: 950 }, locale: "en-US", timezoneId: BROWSER_ZONE,
  });
  try {
    const page = await context.newPage();
    let usage = NO_USAGE;
    // Only the worker's own status: the sign-in has a status address too.
    await page.route((url) => url.pathname === "/preview/status", async (route) => {
      const response = await route.fetch();
      await route.fulfill({ response, json: { ...await response.json(), codex_usage: usage } });
    });
    const checkPlans = async (chat) => {
      const card = page.locator("#messages > .status-card");
      for (const [name, reported, shown, saved] of PLANS) {
        usage = { ...NO_USAGE, ...reported };
        await type(page, "/status");
        await page.locator("#message").press("Enter");
        await card.waitFor();
        const text = await card.locator("tbody").innerText();
        for (const part of shown) assert.ok(text.includes(part), `${chat}, ${name}: ${text}`);
        assert.ok(!text.includes("03:30"), `${chat}, ${name}: the worker's time shows: ${text}`);
        assert.equal(/last known/i.test(text), saved, `${chat}, ${name}: ${text}`);
        await card.getByRole("button", { name: "Close" }).click();
      }
    };
    await page.goto(BASE);
    await page.locator(".chat-row").first().waitFor({ state: "attached" });
    await page.locator("#picker-button:not([disabled])").waitFor();
    await checkPlans("new chat");
    await startChat(page, "Take your time, Kite");
    try {
      await page.locator("#cancel").waitFor();
      await page.waitForFunction(() => !state.busy);
      await startChat(page, "A note for Moss");
      await page.waitForFunction(() => state.task?.status === "in_queue" && !state.busy && !state.loading);
      await checkPlans("queued chat");
    } finally {
      await page.request.post(`${BASE}fixture/release`);
    }
    await idle(page);
  } finally {
    await context.close();
  }
}

/** Run the checks of the slash commands on each screen. */
async function testSlash(browser, errors) {
  for (const [name, viewport, touch] of SCREENS) {
    const context = await browser.newContext({
      viewport,
      hasTouch: touch,
      isMobile: touch && viewport.width < 800,
    });
    try {
      const page = await context.newPage();
      page.on("pageerror", (error) => errors.push(error.message));
      await page.goto(BASE);
      await page.locator(".chat-row").first().waitFor({ state: "attached" });
      await page.locator("#picker-button:not([disabled])").waitFor();
      await testStatus(page, touch, name);
      await testSent(page, name);
      await testWorking(page, name);
    } finally {
      await context.close();
    }
  }
  await testPlanRow(browser);
  await testNoFastTier(browser);
}

/**
 * When the chat's model has no Fast tier (the worker sends fast: null), the
 * Fast switch is disabled and off, and the chip shows no bolt.
 */
async function testNoFastTier(browser) {
  const context = await browser.newContext({ viewport: { width: 1440, height: 950 } });
  try {
    const page = await context.newPage();
    await page.route("**/chat-options", async (route) => {
      const response = await route.fetch();
      const catalog = await response.json();
      for (const model of catalog.models) model.fast = null;
      catalog.default_fast = null;
      await route.fulfill({ response, json: catalog });
    });
    await page.goto(BASE);
    await page.locator(".chat-row").first().waitFor({ state: "attached" });
    await page.locator("#new-chat").evaluate((el) => el.click());
    await page.locator("#picker-button:not([disabled])").waitFor();
    await page.locator("#picker-button").click();
    await page.locator("#model-popover").waitFor();
    assert.equal(await page.locator("#effort-fast").isDisabled(), true);
    assert.equal(await page.locator("#effort-fast").getAttribute("aria-checked"), "false");
    assert.equal(await page.locator("#picker-fast").isHidden(), true);
  } finally {
    await context.close();
  }
}

module.exports = testSlash;

if (require.main === module) {
  const { chromium } = require("playwright");
  (async () => {
    const browser = await chromium.launch();
    const errors = [];
    try {
      await testSlash(browser, errors);
      assert.deepEqual(errors, []);
      console.log("browser_slash PASS");
    } finally {
      await browser.close();
    }
  })().catch((error) => {
    console.error(error);
    process.exit(1);
  });
}
