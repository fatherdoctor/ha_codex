// A request that gets no answer ends after its limit. The send and the list routes below never answer,
// so the page's own limit must end each send: the page is free, the typed text stays, and the plain line
// says nobody knows whether the request arrived. Requests that are known to take longer (the message send
// that carries attached files, the download of a file for the share sheet, the slow steps of Remote Control
// and Full access) wait past the short limit and still arrive. Run with tests/web_fixture.py serving the page. Every chat and message
// here is synthetic. browser_smoke.cjs runs this file; it also runs alone. The first checks load the real
// chat-core.js in a stubbed page without a browser or a fixture: "node browser_send_timeout.cjs core"
// runs those alone.
const assert = require("node:assert/strict");
const zlib = require("node:zlib");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");
const { unpauseRemote } = require("./remote_unpaused.cjs");

const BASE = "http://127.0.0.1:9137/preview/";
const TYPED = "A message that never gets an answer.";
// A hold longer than the 15-second limit and shorter than the longer one, so the two limits tell apart.
const LONGER_HOLD_MS = 17000;
// Like cases in one table: the same send that never reaches an answer, in two chats.
const CASES = [
  {
    name: "the first message of a new chat",
    pattern: "**/preview/tasks",
    staysNew: true,
    open: (page) => page.evaluate(() => selectChat(null)),
  },
  {
    name: "a message to a saved chat",
    pattern: "**/preview/tasks/*/continue",
    staysNew: false,
    open: async (page) => {
      await page.locator(".chat-row").first().click();
      await page.waitForFunction(() => state.id !== null);
    },
  },
];

/**
 * Load the real chat-core.js in a small stubbed page (node:vm), with a fetch that never answers and a
 * clock whose limits are recorded but never run by themselves: each check fires the timer by hand, so
 * the checks are exact and quick, and no browser and no fixture are needed.
 */
function loadCore() {
  const timers = [];
  const requests = [];
  // A responder answers a request by url; without one the request never gets an answer.
  const responders = {};
  // The Home Assistant page around this one: it counts the session renewals and never answers them.
  const host = { renewals: 0 };
  const hass = {
    callWS: () => {
      host.renewals += 1;
      return new Promise(() => {});
    },
  };
  const stubElement = () => ({
    hidden: true,
    textContent: "",
    setAttribute() {},
    addEventListener() {},
    classList: { add() {}, remove() {}, toggle() {} },
    style: { setProperty() {}, removeProperty() {} },
    dataset: {},
  });
  const context = vm.createContext({
    console,
    document: {
      documentElement: {
        hasAttribute: () => false,
        style: { setProperty() {}, removeProperty() {} },
        dataset: {},
      },
      getElementById: () => stubElement(),
      createElement: () => ({ getContext: () => ({}) }),
      createElementNS: () => stubElement(),
      addEventListener() {},
    },
    navigator: { userAgent: "node-check" },
    window: {
      parent: { document: { querySelector: () => ({ hass }) }, location: { pathname: "/app/example" } },
    },
    // The limit is recorded with its real delay, fired by hand, and a cleared limit never fires.
    setTimeout: (fn, delay) => {
      timers.push({ fn, delay, cleared: false });
      return timers.length;
    },
    clearTimeout: (id) => {
      if (timers[id - 1]) timers[id - 1].cleared = true;
    },
    AbortController,
    fetch: (url, options) => {
      requests.push({ url, options });
      const respond = responders[url];
      if (respond) return respond(options);
      return new Promise((_resolve, reject) => {
        const signal = options && options.signal;
        const onAbort = () =>
          reject(Object.assign(new Error("The operation was aborted."), { name: "AbortError" }));
        if (signal && signal.aborted) onAbort();
        else if (signal) signal.addEventListener("abort", onAbort, { once: true });
        // The route never answers: the request ends only when the page ends it.
      });
    },
  });
  const source = fs.readFileSync(path.join(__dirname, "..", "web", "assets", "chat-core.js"), "utf8");
  vm.runInContext(
    source +
      "\n;globalThis.__check = { pageFetch, api, fileForShare, REQUEST_TIMEOUT_MS, LONG_REQUEST_TIMEOUT_MS };",
    context,
    { filename: "chat-core.js" },
  );
  return { helpers: context.__check, timers, requests, responders, host };
}

/** The error a request ends with; a request that succeeds is a failure of the check. */
const failureOf = (promise) =>
  promise.then(
    () => assert.fail("a request that should end with an error succeeded"),
    (error) => error,
  );

/** A promise that settles to "still waiting" on the next turn, before any timer fired by hand. */
const stillWaiting = (promise) =>
  Promise.race([
    promise.then((value) => value, (error) => error),
    new Promise((resolve) => setImmediate(() => resolve("still waiting"))),
  ]);

/**
 * The limits of the real chat-core.js, checked without a browser: every request carries the 15-second
 * limit; api() passes a limit a caller asks for; the download of a file for the share sheet carries the
 * longer one, and the clone of a repository the longest; the timer ends a request that gets no answer with
 * the plain line, also when only its body or its session renewal never ends; a signal of the caller ends it
 * with its own error instead; a limit is cleared when its request is complete; and the caller's signal is
 * let go when the request ends.
 */
async function checkCoreInNode() {
  const { helpers, timers, requests, responders, host } = loadCore();
  // 1. The two limits: every request, and the two named requests that take longer.
  assert.deepEqual(
    [helpers.REQUEST_TIMEOUT_MS, helpers.LONG_REQUEST_TIMEOUT_MS],
    [15000, 60000],
    "the limits are wrong",
  );
  // 2. The default limit: a request that gets no answer waits until the limit, then ends with the plain line.
  const pending = helpers.pageFetch("y");
  assert.equal(timers.at(-1).delay, 15000, "the default limit is not 15 seconds");
  assert.equal(await stillWaiting(pending), "still waiting", "a request ended before its limit");
  timers.at(-1).fn(); // The limit passes.
  const error = await failureOf(pending);
  assert.match(error.message, /did not answer within 15 seconds/);
  assert.match(error.message, /Nobody knows whether it arrived\. Nothing was sent again\./);
  // 3. A signal of the caller ends the request with its own error, not the plain line, at once.
  const controller = new AbortController();
  const ended = helpers.pageFetch("z", { signal: controller.signal });
  controller.abort();
  const outcome = await stillWaiting(ended);
  assert.notEqual(outcome, "still waiting", "the caller's signal did not end the request");
  assert.equal(outcome.name, "AbortError");
  // A signal that ended before the request was sent ends it at once, as before.
  const done = new AbortController();
  done.abort();
  const endedBefore = helpers.pageFetch("w", { signal: done.signal });
  const outcomeBefore = await stillWaiting(endedBefore);
  assert.notEqual(outcomeBefore, "still waiting", "an already-ended signal did not end the request at once");
  assert.equal(outcomeBefore.name, "AbortError");
  // 4. api() passes the limit a caller asks for, and keeps the default without one.
  const asked = helpers.api("tasks", { a: 1 }, "POST", { limitMs: 50 });
  assert.equal(timers.at(-1).delay, 50, "api() did not pass the caller's limit");
  assert.equal(await stillWaiting(asked), "still waiting", "api() ended the request before its limit");
  timers.at(-1).fn();
  const askedError = await failureOf(asked);
  assert.match(askedError.message, /did not answer within 0 seconds/);
  const plain = helpers.api("status");
  assert.equal(timers.at(-1).delay, 15000, "api() did not keep the default limit");
  timers.at(-1).fn();
  const plainError = await failureOf(plain);
  assert.match(plainError.message, /did not answer within 15 seconds/);
  // 5. The download of a file for the share sheet carries the longer limit.
  const download = helpers.fileForShare("files/note.txt", "note.txt");
  assert.equal(await stillWaiting(download), "still waiting");
  assert.equal(timers.at(-1).delay, 60000, "the share-sheet download does not carry the longer limit");
  timers.at(-1).fn();
  const downloadError = await failureOf(download);
  assert.match(downloadError.message, /did not answer within 60 seconds/);
  // The clone of a repository outlasts the 300 seconds the worker gives git.
  const clone = helpers.pageFetch("github/repos/clone", { method: "POST" });
  assert.ok(timers.at(-1).delay > 300000, "the clone of a repository ends before the worker's own limit");
  timers.at(-1).fn();
  await failureOf(clone);
  // 6. Every request went out through fetch with the page's own signal.
  assert.equal(requests.length, 7, "the requests did not all go through fetch");
  assert.ok(
    requests.every((request) => request.options.signal),
    "a request went out without the page's signal",
  );
  // 7. An answer that starts and never ends is ended by the limit too, each case twice: the second request
  // must not wait for what held the first. Nothing is sent again.
  responders["endless-body"] = (options) =>
    Promise.resolve(
      new Response(
        new ReadableStream({
          start(stream) {
            stream.enqueue(new TextEncoder().encode('{"ok":'));
            options.signal.addEventListener("abort", () => stream.error(options.signal.reason), { once: true });
          },
        }),
      ),
    );
  responders["endless-renewal"] = () => Promise.resolve(new Response(null, { status: 401 }));
  for (const name of ["endless-body", "endless-renewal"]) {
    for (const round of [1, 2]) {
      const held = helpers.api(name);
      const limit = timers.at(-1);
      assert.equal(await stillWaiting(held), "still waiting", `${name}: ended before its limit`);
      assert.equal(limit.cleared, false, `${name}: the limit was cleared before the answer was complete`);
      limit.fn();
      // Node may pass a stream's error on over a few turns, so allow a short real time, never forever.
      const heldError = await Promise.race([
        failureOf(held),
        new Promise((resolve) => setTimeout(resolve, 2000, new Error("still waiting"))),
      ]);
      assert.match(String(heldError.message), /Nobody knows whether it arrived/, `${name}: the limit did not end it`);
      assert.equal(requests.filter((request) => request.url === name).length, round, `${name}: sent again`);
    }
  }
  assert.equal(host.renewals, 2, "the second request waited for the renewal that never answered");
  // A complete answer reaches its caller, and its limit is cleared.
  responders.complete = () => Promise.resolve(new Response('{"ok":true}'));
  assert.deepEqual(await helpers.api("complete"), { ok: true });
  assert.equal(timers.at(-1).cleared, true, "the limit of a complete request was not cleared");
  // 8. The page lets go of the caller's signal when the request ends, so a signal used again does not
  // keep a listener of a finished request.
  const removed = [];
  const watched = helpers.pageFetch("watched", {
    signal: {
      aborted: false,
      addEventListener() {},
      removeEventListener: (_type, fn) => removed.push(fn),
    },
  });
  assert.equal(await stillWaiting(watched), "still waiting");
  timers.at(-1).fn(); // The limit passes.
  const watchedError = await failureOf(watched);
  assert.match(watchedError.message, /did not answer within 15 seconds/);
  assert.ok(removed.length >= 1, "the page kept its listener on the caller's signal");
}

/**
 * The message send that carries attached files asks for the longer limit in its call to api(). This is
 * a source check: running the whole page needs a browser (checkUploadWait below); with this, the removed
 * call is red even without one.
 */
function checkSendAsksLongerLimit() {
  const compose = fs.readFileSync(
    path.join(__dirname, "..", "web", "assets", "chat-compose.js"),
    "utf8",
  );
  assert.match(
    compose,
    /attachments\.length \? \{ limitMs: LONG_REQUEST_TIMEOUT_MS \} : \{\}/,
    "the send with attached files does not ask for the longer limit",
  );
}

/** One case of the table: a send whose route never answers ends after the 15-second limit. */
async function checkCase(browser, errors, item) {
  const context = await browser.newContext({ viewport: { width: 1280, height: 900 } });
  const page = await context.newPage();
  page.on("pageerror", (error) => errors.push(error.message));
  let attempts = 0;
  // A route that never answers: the handler counts the attempt and holds the request open.
  await page.route(item.pattern, () => {
    attempts += 1;
  });
  await page.goto(BASE);
  await page.locator(".chat-row").first().waitFor({ state: "attached" });
  // Every request carries the 15-second limit; the two named requests that are known to take longer
  // (the download of a file for the share sheet, the message send that carries attached files) carry more.
  assert.deepEqual(
    await page.evaluate(() => [REQUEST_TIMEOUT_MS, LONG_REQUEST_TIMEOUT_MS]),
    [15000, 60000],
    `${item.name}: the limits are wrong`,
  );
  await item.open(page);
  // The worker stops answering also the reads a failed send makes afterwards (the list read and the
  // selected chat's read): block them now, after the page has loaded, so the page must free itself
  // without any answer at all.
  await page.route("**/preview/tasks?*", () => {
    /* never answers */
  });
  if (!item.staysNew)
    await page.route("**/preview/tasks/*", () => {
      /* never answers */
    });
  await page.locator("#message").fill(TYPED);
  // A saved chat's Send stays disabled until its task is read; wait for the button, never a fixed time.
  await page.waitForFunction(() => !document.querySelector("#send").disabled);
  await page.locator("#send").click();
  // The limit passes and the plain line says nobody knows whether the request arrived.
  await page
    .locator("#error")
    .filter({ hasText: "did not answer within 15 seconds" })
    .waitFor({ timeout: 30000 });
  assert.match(
    await page.locator("#error").textContent(),
    /Nobody knows whether it arrived\. Nothing was sent again\./,
    item.name,
  );
  // The page is free at the moment the line shows, while the refresh below still gets no answer: the
  // message box is writable and Send is usable.
  assert.equal(
    await page.locator("#message").isEditable(),
    true,
    `${item.name}: the box stayed read-only after the line showed`,
  );
  assert.equal(
    await page.locator("#send").isDisabled(),
    false,
    `${item.name}: Send stayed disabled after the line showed`,
  );
  // The page is free again: the message box is writable and Send can be used with the text it holds.
  await page.waitForFunction(
    () =>
      !state.busy &&
      !document.querySelector("#message").readOnly &&
      !document.querySelector("#send").disabled,
  );
  assert.equal(await page.locator("#message").inputValue(), TYPED, item.name);
  if (item.staysNew)
    assert.equal(await page.evaluate(() => state.id), null, `${item.name}: a chat opened without an answer`);
  // The page never sends the request again by itself.
  await page.waitForTimeout(1000);
  assert.equal(attempts, 1, `${item.name}: the request was sent ${attempts} times`);
  await context.close();
}

/** Build a tiny valid PNG so the upload check needs no binary fixture. */
function pngBuffer(width = 8, height = 6) {
  const table = [...Array(256)].map((_, n) => {
    let c = n;
    for (let k = 0; k < 8; k++) c = c & 1 ? 0xedb88320 ^ (c >>> 1) : c >>> 1;
    return c >>> 0;
  });
  /** Return the CRC-32 checksum that a PNG chunk carries. */
  const crc = (buf) => {
    let c = 0xffffffff;
    for (const b of buf) c = table[(c ^ b) & 0xff] ^ (c >>> 8);
    return (c ^ 0xffffffff) >>> 0;
  };
  /** Build one PNG chunk: length, tag, data, and checksum. */
  const chunk = (tag, data) => {
    const len = Buffer.alloc(4);
    len.writeUInt32BE(data.length);
    const body = Buffer.concat([Buffer.from(tag), data]);
    const sum = Buffer.alloc(4);
    sum.writeUInt32BE(crc(body));
    return Buffer.concat([len, body, sum]);
  };
  const header = Buffer.alloc(13);
  header.writeUInt32BE(width, 0);
  header.writeUInt32BE(height, 4);
  header[8] = 8;
  header[9] = 2;
  const row = Buffer.concat([Buffer.from([0]), Buffer.alloc(width * 3, 0x80)]);
  return Buffer.concat([
    Buffer.from([0x89, 0x50, 0x4e, 0x47, 0x0d, 0x0a, 0x1a, 0x0a]),
    chunk("IHDR", header),
    chunk("IDAT", zlib.deflateSync(Buffer.concat(Array(height).fill(row)))),
    chunk("IEND", Buffer.alloc(0)),
  ]);
}

/**
 * The message send that carries attached files is known to take longer: a send with files that answers
 * after more than 15 seconds still arrives. With the short limit (or when the send forgets to ask for
 * the longer one) the request would end as a timeout instead and no message would arrive.
 */
async function checkUploadWait(browser, errors) {
  const context = await browser.newContext({ viewport: { width: 1280, height: 900 } });
  const page = await context.newPage();
  page.on("pageerror", (error) => errors.push(error.message));
  let attempts = 0;
  await page.route("**/preview/tasks", async (route) => {
    attempts += 1;
    await new Promise((done) => setTimeout(done, LONGER_HOLD_MS));
    try {
      await route.continue(); // The worker answers after the hold; the page has ended the request only if it ended it.
    } catch (_) {
      /* The page ended the request. */
    }
  });
  await page.goto(BASE);
  await page.locator(".chat-row").first().waitFor({ state: "attached" });
  await page.evaluate(() => selectChat(null));
  await page.locator("#file-input").setInputFiles({
    name: "slow.png",
    mimeType: "image/png",
    buffer: pngBuffer(),
  });
  await page.locator(".pending-file").waitFor();
  const text = "A message with an image that takes its time.";
  await page.locator("#message").fill(text);
  await page.waitForFunction(() => !document.querySelector("#send").disabled);
  await page.locator("#send").click();
  // The send waits past the short limit and the answer arrives, once, with no error line.
  await page
    .locator("#messages")
    .getByText("Preview response: " + text, { exact: true })
    .waitFor({ timeout: 40000 });
  assert.equal(await page.locator("#error").isHidden(), true, "the slow send showed an error");
  assert.equal(attempts, 1, `the send was made ${attempts} times`);
  await context.close();
}

/**
 * The download of a file for the share sheet is known to take longer: fileForShare() waits past the
 * short limit and returns the file. With the short limit it would end as a timeout instead.
 */
async function checkDownloadWait(browser, errors) {
  const context = await browser.newContext({ viewport: { width: 1280, height: 900 } });
  const page = await context.newPage();
  page.on("pageerror", (error) => errors.push(error.message));
  await page.route("**/preview/slow-download", async (route) => {
    await new Promise((done) => setTimeout(done, LONGER_HOLD_MS));
    try {
      await route.fulfill({ contentType: "text/plain", body: "kept copy" });
    } catch (_) {
      /* The page ended the request. */
    }
  });
  await page.goto(BASE);
  await page.locator(".chat-row").first().waitFor({ state: "attached" });
  // The real fileForShare() against the slow route: the file arrives, named and sized, no timeout error.
  const result = await page.evaluate(() =>
    fileForShare("slow-download", "note.txt").then(
      (file) => [file.name, file.size],
      (error) => error.message,
    ),
  );
  assert.deepEqual(result, ["note.txt", 9]);
  await context.close();
}

/**
 * A signal of the caller ends the request too, and that is not a timeout: the caller's own error
 * reaches its caller, not the plain line. A request ended by the caller must not wait for the limit.
 */
async function checkCallerSignal(browser, errors) {
  const context = await browser.newContext({ viewport: { width: 1280, height: 900 } });
  const page = await context.newPage();
  page.on("pageerror", (error) => errors.push(error.message));
  await page.route("**/preview/never-endless", () => {
    /* never answers */
  });
  await page.goto(BASE);
  await page.locator(".chat-row").first().waitFor({ state: "attached" });
  const name = await page.evaluate(async () => {
    const controller = new AbortController();
    const ending = pageFetch("never-endless", { signal: controller.signal });
    setTimeout(() => controller.abort(), 500);
    try {
      await ending;
      return "no error";
    } catch (error) {
      return error.name;
    }
  });
  assert.equal(name, "AbortError", "the caller's signal did not end the request with its own error");
  await context.close();
}

// The worker's own field for the code that a person types, and an invented value made at run time.
const PAIRING_FIELD = "pairing_code";
const value = "x".repeat(8);
const REMOTE_ON = {
  enabled: true, available: true, state: "ready", message: "Ready.",
  machine_name: "Home Assistant", configured_name: "Home Assistant", log: [],
};
const REMOTE_OFF = { ...REMOTE_ON, enabled: false, state: "off", message: "Off." };

/** The answer of the Full access route; the page needs the warning and its id to turn it on. */
const fullAccessAnswer = (enabled) => ({
  ok: true,
  full_access: { enabled, warning: "A synthetic warning.", warning_id: "synthetic-warning" },
});

/** Open the remote connection window and press one of its buttons, once the state is shown. */
async function pressRemote(page, button) {
  await page.evaluate(() => openConnection());
  await page.waitForFunction((id) => {
    const node = document.querySelector(id);
    return !node.hidden && !node.disabled && document.body.dataset.connection === "ready";
  }, button);
  await page.locator(button).click();
}

/** Turn Full access on: the button in Settings, then the confirmed warning. */
async function pressFullAccess(page) {
  await page.waitForFunction(() => !document.querySelector("#full-access-toggle").disabled);
  await page.evaluate(() => {
    document.querySelector("#full-access-toggle").click();
    document.querySelector("#full-access-confirm").click();
  });
}

// Delay each answer to cover the worker command and its cleanup. For stop and Full access,
// include the wait for another stop already running.
const SLOW_STEPS = [
  {
    name: "a new pairing code",
    post: "remote-control/pair",
    read: "remote-control",
    workerMs: 96000,
    before: { ok: true, remote_control: REMOTE_ON },
    after: { ok: true, remote_control: { ...REMOTE_ON, [PAIRING_FIELD]: value } },
    press: (page) => pressRemote(page, "#remote-control-pair"),
    shown: ["#remote-control-card .pairing-code", value],
  },
  {
    name: "Remote Control turned off",
    post: "remote-control/stop",
    read: "remote-control",
    workerMs: 73000,
    before: { ok: true, remote_control: REMOTE_ON },
    after: { ok: true, remote_control: REMOTE_OFF },
    press: (page) => pressRemote(page, "#remote-control-stop"),
    shown: ["#remote-control-status", "Off. When on"],
  },
  {
    name: "Full access turned on",
    post: "full-access",
    read: "full-access",
    workerMs: 73000,
    before: fullAccessAnswer(false),
    after: fullAccessAnswer(true),
    press: pressFullAccess,
    shown: ["#full-access-result", "Full access is on."],
  },
  {
    name: "Full access turned on, and the answer is lost",
    post: "full-access",
    read: "full-access",
    lost: true,
    workerMs: 91000,
    before: fullAccessAnswer(false),
    after: fullAccessAnswer(true),
    press: pressFullAccess,
    // The page reads the setting again: the change arrived, so the button now turns it off.
    shown: ["#full-access-toggle", "Turn off Full access"],
  },
];

/**
 * One slow step: the page's clock moves past the time the worker can take, and only then the answer comes.
 * It must still reach the page. A lost answer ends at the page's limit, and the page shows what the worker has.
 */
async function checkSlowStep(browser, errors, item) {
  const context = await browser.newContext({ viewport: { width: 1280, height: 900 } });
  const page = await context.newPage();
  page.on("pageerror", (error) => errors.push(error.message));
  await page.clock.install();
  let answer = item.before;
  let posts = 0;
  const ended = [];
  page.on("requestfailed", (request) => {
    if (request.method() === "POST" && request.url().endsWith(`/${item.post}`)) ended.push(request.url());
  });
  let release;
  const released = new Promise((done) => (release = done));
  let arrive;
  const arrived = new Promise((done) => (arrive = done));
  /** Hold the change until the check releases it; a lost answer never comes. */
  const change = async (route) => {
    posts += 1;
    if (item.lost) answer = item.after; // The worker made the change; only its answer is lost.
    arrive();
    if (item.lost) return;
    await released;
    answer = item.after;
    await reply(route, { json: answer });
  };
  /** Answer a request; the page may have ended it already when its clock moved. */
  const reply = (route, options) => route.fulfill(options).catch(() => {});
  await unpauseRemote(page);
  // The fixture's status also carries the Full access setting; without it only the setting's own route speaks.
  await page.route("**/preview/status", async (route) => {
    const response = await route.fetch();
    const { full_access: _setting, ...rest } = await response.json();
    await reply(route, { response, json: rest });
  });
  await page.route(`**/preview/${item.read}`, (route) =>
    route.request().method() === "POST" ? change(route) : reply(route, { json: answer }),
  );
  if (item.post !== item.read) await page.route(`**/preview/${item.post}`, change);
  await page.goto(BASE);
  await page.locator(".chat-row").first().waitFor({ state: "attached" });
  await item.press(page);
  await arrived;
  await page.clock.fastForward(item.workerMs);
  release();
  await page.waitForFunction(
    ([selector, text]) => document.querySelector(selector)?.textContent.includes(text),
    item.shown,
  );
  assert.equal(ended.length, item.lost ? 1 : 0, `${item.name}: the page's limit is wrong`);
  assert.equal(posts, 1, `${item.name}: the request was sent ${posts} times`);
  if (item.lost) {
    await page.waitForFunction(() => !document.querySelector("#full-access-toggle").disabled);
    assert.match(await page.locator("#full-access-result").textContent(), /Nobody knows whether it arrived/, item.name);
  }
  await page.unrouteAll({ behavior: "ignoreErrors" });
  await context.close();
}

async function testSendTimeout(browser, errors) {
  await checkCoreInNode();
  checkSendAsksLongerLimit();
  for (const item of CASES) await checkCase(browser, errors, item);
  await checkCallerSignal(browser, errors);
  await checkUploadWait(browser, errors);
  await checkDownloadWait(browser, errors);
  for (const item of SLOW_STEPS) await checkSlowStep(browser, errors, item);
  console.log(
    "PASS: the limits of the real chat-core.js checked without a browser (15 seconds for every request, the longer one for the send that carries attached files and the share-sheet download, the plain line, the longest one for the clone of a repository, the caller's own error, a body or a session renewal that never ends, a limit cleared when its request is complete, the caller's signal let go); a route that never answers ends after the 15-second limit (a new chat's first message, a message to a saved chat) even when the reads after it get no answer either; the typed text stays, the page is free at the moment the plain line shows, and nothing is sent again; the message send that carries attached files and the download of a file for the share sheet wait past the short limit and still arrive; a new pairing code, Remote Control turned off and a change of Full access wait longer than the worker's own limit, and a lost answer about Full access makes the page read the setting again; a signal of the caller ends the request with its own error",
  );
}

module.exports = testSendTimeout;
module.exports.pngBuffer = pngBuffer; // browser_connection.cjs sends the same small picture.

if (require.main === module) {
  // "node browser_send_timeout.cjs core" checks the real chat-core.js limits without a browser, a
  // fixture or Playwright; without the argument the whole file runs, which needs both.
  if (process.argv[2] === "core") {
    checkCoreInNode()
      .then(() => {
        checkSendAsksLongerLimit();
        console.log(
          "PASS (core): every request carries the 15-second limit, api() passes the limit a caller asks for, the share-sheet download carries the longer one, the send with attached files asks for it, the timer ends a request with the plain line, the caller's signal ends it with its own error, the clone of a repository the longest, a body or a session renewal that never ends is ended too, a limit is cleared when its request is complete, and the caller's signal is let go",
        );
      })
      .catch((error) => {
        console.error(error);
        process.exit(1);
      });
  } else {
    const { chromium } = require("playwright");
    (async () => {
      const browser = await chromium.launch();
      const errors = [];
      try {
        await testSendTimeout(browser, errors);
        assert.deepEqual(errors, []);
      } finally {
        await browser.close();
      }
    })().catch((error) => {
      console.error(error);
      process.exit(1);
    });
  }
}
