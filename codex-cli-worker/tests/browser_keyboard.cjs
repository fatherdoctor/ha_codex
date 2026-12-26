// Check that an on-screen keyboard does not cover the message box or the GitHub token field, and what Enter does.
// Run against web_fixture.py; browser_smoke.cjs calls it. A browser cannot open a real
// keyboard, so each case gives a viewport a smaller visible height, the way an iPad does
// while its keyboard is open, and sends the events that come with it.
const assert = require("node:assert/strict");
const path = require("node:path");

const ORIGIN = "http://127.0.0.1:9137";
const IPAD = { width: 820, height: 1180 };
const KEYBOARD = 400;
// A keyboard with a suggestion bar on a short screen: Settings no longer fits above it.
const TOKEN_KEYBOARD = 700;

/**
 * Replace window.visualViewport with one whose height a test sets. With hostOnly, only the
 * top page gets it: the frame keeps its full height, as in the Home Assistant app.
 */
function fakeViewport(hostOnly) {
  if (hostOnly && window !== window.top) return;
  const viewport = new EventTarget();
  Object.assign(viewport, { offsetTop: 0, offsetLeft: 0, scale: 1, width: innerWidth, height: innerHeight });
  Object.defineProperty(window, "visualViewport", { configurable: true, get: () => viewport });
  window.openKeyboard = (covered, scale = 1) => {
    viewport.height = innerHeight - covered;
    viewport.scale = scale;
    viewport.dispatchEvent(new Event("resize"));
  };
}

/** The bottom edge of an element, in the coordinates of the page it is in. */
function bottom(frame, selector) {
  return frame.locator(selector).evaluate((el) => el.getBoundingClientRect().bottom);
}

/** The height the page lays out, in CSS pixels. */
function appHeight(frame) {
  return frame.locator(".app").evaluate((el) => el.getBoundingClientRect().height);
}

/** The page opened alone, as in a browser: the message box moves above the keyboard and back. */
async function checkPage(browser, output, errors) {
  const context = await browser.newContext({ viewport: IPAD, hasTouch: true });
  await context.addInitScript(fakeViewport, false);
  const page = await context.newPage();
  page.on("pageerror", (error) => errors.push(error.message));
  await page.goto(`${ORIGIN}/preview/`);
  await page.locator(".chat-row").first().waitFor({ state: "attached" });
  assert(await bottom(page, "#message") > IPAD.height - KEYBOARD, "the message box starts low on the page");
  await page.locator("#message").focus();
  await page.evaluate((covered) => window.openKeyboard(covered), KEYBOARD);
  assert.equal(await appHeight(page), IPAD.height - KEYBOARD);
  assert(await bottom(page, "#message") <= IPAD.height - KEYBOARD, "the keyboard covers the message box");
  assert(await bottom(page, "#composer") <= IPAD.height - KEYBOARD, "the keyboard covers the send row");
  await page.screenshot({ path: path.join(output, "keyboard-ipad-message.png"), animations: "disabled" });
  // A pinch zoom also makes the visible part smaller; the page keeps its size then.
  await page.evaluate(() => window.openKeyboard(innerHeight / 2, 2));
  assert.equal(await appHeight(page), IPAD.height - KEYBOARD);
  await page.evaluate(() => window.openKeyboard(0));
  assert.equal(await appHeight(page), IPAD.height);
  assert.equal(await page.evaluate(() => document.documentElement.dataset.keyboard), undefined);
  await context.close();
}

/** The page in a frame that keeps its height, as in the Home Assistant app; the message box and the token field. */
async function checkFrame(browser, output, errors) {
  const context = await browser.newContext({ viewport: IPAD, hasTouch: true });
  await context.addInitScript(fakeViewport, true);
  // The host page has the same origin as the chat page, as Home Assistant's ingress does.
  await context.route(`${ORIGIN}/keyboard-host.html`, (route) =>
    route.fulfill({
      contentType: "text/html",
      body: '<!doctype html><body style="margin:0"><iframe src="/preview/" style="border:0;width:100vw;height:100vh;display:block"></iframe></body>',
    }),
  );
  const page = await context.newPage();
  page.on("pageerror", (error) => errors.push(error.message));
  await page.goto(`${ORIGIN}/keyboard-host.html`);
  const chat = page.frameLocator("iframe");
  await chat.locator(".chat-row").first().waitFor({ state: "attached" });
  const frame = page.frames().find((candidate) => candidate !== page.mainFrame());
  frame.on("pageerror", (error) => errors.push(error.message));
  const visible = IPAD.height - KEYBOARD;

  await chat.locator("#message").focus();
  await page.evaluate((covered) => window.openKeyboard(covered), KEYBOARD);
  assert.equal(await appHeight(chat), visible);
  assert(await bottom(chat, "#message") <= visible, "in the frame, the keyboard covers the message box");
  await page.evaluate(() => window.openKeyboard(0));
  assert.equal(await appHeight(chat), IPAD.height);

  // The token field in Settings: the dialog sits above the keyboard and scrolls the field into view.
  await chat.locator("#settings-button").click();
  await chat.locator("#settings").waitFor();
  // Open Accounts, then GitHub, then "Use a token instead", the way a person does.
  for (const section of ["#accounts-section", "#github-section"]) {
    const toggle = chat.locator(`${section} > :is(h3, h4) > .settings-toggle`);
    if ((await toggle.getAttribute("aria-expanded")) !== "true") await toggle.click();
  }
  await chat.locator("#github-token > summary").click();
  // A larger keyboard than the dialog's height leaves room for, with Settings scrolled to its top:
  // the field is then below the part in view, so only the scroll on focus can show it.
  const tokenVisible = IPAD.height - TOKEN_KEYBOARD;
  const offset = await frame.evaluate(() => {
    const settings = document.getElementById("settings");
    const field = document.getElementById("github-token-value");
    field.focus({ preventScroll: true });
    settings.scrollTop = 0;
    return field.getBoundingClientRect().bottom - settings.getBoundingClientRect().top;
  });
  assert(offset > tokenVisible, `the token field is too high in Settings to need a scroll: ${offset}`);
  await page.evaluate((covered) => window.openKeyboard(covered), TOKEN_KEYBOARD);
  assert(await bottom(chat, "#settings") <= tokenVisible, "the keyboard covers the Settings dialog");
  const field = await chat.locator("#github-token-value").evaluate((el) => el.getBoundingClientRect());
  assert(field.top >= 0 && field.bottom <= tokenVisible, `the token field is not above the keyboard: ${field.top}-${field.bottom}`);
  await page.screenshot({ path: path.join(output, "keyboard-ipad-token.png"), animations: "disabled" });
  await context.close();
}

/** Where the message box, its row and the list of messages are now. */
function boxPlace(page) {
  return page.evaluate(() => {
    const edges = (id) => document.getElementById(id).getBoundingClientRect();
    return {
      top: edges("composer").top,
      bottom: Math.max(edges("composer").bottom, edges("send").bottom),
      height: edges("message").height,
      scroll: document.getElementById("messages").scrollTop,
    };
  });
}

/** The button makes the message box tall and small again on a phone, with the keyboard closed and open. */
async function checkTallBox(browser, output, errors) {
  const phone = { width: 390, height: 844 };
  const context = await browser.newContext({ viewport: phone, hasTouch: true, isMobile: true });
  await context.addInitScript(fakeViewport, false);
  const page = await context.newPage();
  page.on("pageerror", (error) => errors.push(error.message));
  // The message is not given to the fixture's worker, so the checks that run after this one find it as it was.
  await page.route(/\/preview\/tasks$/, async (route) => {
    if (route.request().method() !== "POST") return route.fallback();
    const id = await page.evaluate(() => state.chats[0].task_id);
    return route.fulfill({ json: { ok: true, task_id: id, status: "running" } });
  });
  // The hint above the box also takes room on the short page.
  await page.route("**/agents", (route) => route.fulfill({ json: { ok: true, exists: false, content: "" } }));
  await page.goto(`${ORIGIN}/preview/`);
  await page.waitForFunction(() => !document.getElementById("picker-button").disabled && state.chats.length);
  await page.evaluate(() => selectChat(null));
  await page.locator("#agents-hint").waitFor();
  const button = page.locator("#message-size");
  const long = "A line of an invented long message.\n".repeat(40);
  for (const [text, visible] of [["", 844], [long, 844], ["", 500], [long, 500]]) {
    const label = `${text ? "long" : "empty"} message, ${visible} px visible`;
    await page.locator("#message").fill(text);
    await page.evaluate((covered) => window.openKeyboard(covered), phone.height - visible);
    await page.evaluate(() => {
      const list = document.getElementById("messages");
      const filler = document.createElement("div");
      filler.style.height = "3000px";
      list.replaceChildren(filler);
      list.scrollTop = list.scrollHeight;
    });
    const small = await boxPlace(page);
    assert(small.bottom <= visible, `${label}: the small box ends at ${small.bottom}`);
    await button.click();
    const tall = await boxPlace(page);
    assert(tall.height > small.height, `${label}: the box does not grow (${small.height} to ${tall.height})`);
    assert(tall.top >= 0 && tall.bottom <= visible, `${label}: the tall box is at ${tall.top}-${tall.bottom}`);
    assert.equal(tall.scroll, small.scroll, `${label}: the list moved when the box grew`);
    assert.equal(await page.evaluate(() => document.activeElement.id), "message", `${label}: the focus left the box`);
    await button.click();
    assert.deepEqual(await boxPlace(page), small, `${label}: the box or the list is not back in its place`);
  }
  await button.click();
  await page.screenshot({ path: path.join(output, "keyboard-phone-tall.png"), animations: "disabled" });
  await page.locator("#send").click();
  await page.waitForFunction(() => !state.busy && !document.getElementById("message").value);
  assert((await boxPlace(page)).height < 60, "the box is not small after Send");
  await context.close();
}

// The pointer decides what Enter does, so each kind has a narrow and a wide window.
const ENTER_SCREENS = [
  ["phone", { width: 390, height: 844 }, true],
  ["tablet", { width: 1180, height: 820 }, true],
  ["narrow desktop window", { width: 600, height: 800 }, false],
  ["desktop", { width: 1440, height: 950 }, false],
];
// A key, or the fields of a key event of a text composition; what it does with a touch pointer, and with a mouse.
const ENTER_KEYS = [
  ["Enter", "line", "send"],
  ["Shift+Enter", "line", "line"],
  ["Control+Enter", "send", "send"],
  ["Meta+Enter", "send", "send"],
  [{ key: "Enter", isComposing: true }, "ignored", "ignored"],
  [{ key: "Enter", ctrlKey: true, isComposing: true }, "ignored", "ignored"],
  // Safari: the composition has just ended, and only the key code tells.
  [{ key: "Enter", keyCode: 229 }, "ignored", "ignored"],
];

/** What Enter does in the message box and in the editor of a waiting message, for both kinds of pointer. */
async function checkEnter(browser, errors) {
  const saved = "preview-01";
  const isSend = (request) =>
    request.method() === "POST" && /\/preview\/(tasks|queue\/[^/]+)$/.test(new URL(request.url()).pathname);
  for (const [name, viewport, touch] of ENTER_SCREENS) {
    const context = await browser.newContext({ viewport, hasTouch: touch, isMobile: touch && viewport.width < 800 });
    const page = await context.newPage();
    page.on("pageerror", (error) => errors.push(error.message));
    const sent = [];
    page.on("request", (request) => { if (isSend(request)) sent.push(request); });
    // The fixture's worker gets no message, so the checks that run after this one find it as it was.
    await page.route(/\/preview\/(tasks|queue\/[^/]+)$/, (route) =>
      isSend(route.request())
        ? route.fulfill({ status: 400, json: { ok: false, error: "Refused by this check." } })
        : route.fallback(),
    );
    /** Open the page with an empty new chat, or with the editor of a waiting message. */
    const open = async (id) => {
      await page.goto(`${ORIGIN}/preview/`);
      await page.waitForFunction(() => state.catalog && state.chats.length && !state.loading);
      await page.evaluate((chat) => selectChat(chat), id);
      if (id) await page.locator("#queued-edit-button").click();
    };
    await open(null);
    // A saved chat of the fixture, shown with an invented waiting message.
    const chat = await page.evaluate((id) => api(`tasks/${id}`), saved);
    chat.task.queued_message = { queue_id: "waiting-1", task_id: saved, message: "A waiting line", position: 1 };
    await page.route(new RegExp(`/preview/tasks/${saved}$`), (route) => route.fulfill({ json: chat }));

    for (const [selector, id, target] of [["#message", null, "/tasks"], ["#queued-edit", saved, "/queue/waiting-1"]]) {
      await open(id);
      const box = page.locator(selector);
      for (const [key, withTouch, withMouse] of ENTER_KEYS) {
        const expected = touch ? withTouch : withMouse;
        const label = `${name}, ${selector}, ${JSON.stringify(key)}`;
        const before = sent.length;
        await box.fill("One line");
        if (expected === "send") {
          await Promise.all([page.waitForResponse((response) => isSend(response.request())), box.press(key)]);
          assert.equal(sent.length, before + 1, `${label}: sent once`);
          const request = sent[before];
          assert(new URL(request.url()).pathname.endsWith(target), `${label}: sent to ${request.url()}`);
          const body = request.postDataJSON();
          assert.equal(body.prompt ?? body.message, "One line", label);
          // The refused send reads the chat again; a fresh page keeps that out of the next case.
          await open(id);
          continue;
        }
        if (expected === "line") await box.press(key);
        else {
          // The page leaves the key to the text composition.
          assert.equal(await box.evaluate((el, fields) =>
            el.dispatchEvent(new KeyboardEvent("keydown", { bubbles: true, cancelable: true, ...fields })), key), true, label);
        }
        assert.equal(await box.inputValue(), expected === "line" ? "One line\n" : "One line", label);
        assert.equal(sent.length, before, `${label}: nothing is sent`);
      }
    }
    await open(null);
    const box = page.locator("#message");
    for (const fields of [{ key: "Enter", isComposing: true }, { key: "Enter", keyCode: 229 }]) {
      await box.fill("/sta");
      assert.equal(await page.locator("#slash-popover").isVisible(), true);
      assert.equal(await box.evaluate((el, value) =>
        el.dispatchEvent(new KeyboardEvent("keydown", { bubbles: true, cancelable: true, ...value })), fields), true);
      assert.equal(await box.inputValue(), "/sta");
    }
    // The open command list keeps its Enter with both kinds of pointer.
    await box.fill("/sta");
    const unsent = sent.length;
    await box.press("Enter");
    await page.locator("#messages > .status-card").waitFor();
    assert.equal(await box.inputValue(), "", `${name}: Enter runs the command`);
    assert.equal(sent.length, unsent, `${name}: the command sends no message`);
    for (const key of ["Control+Enter", "Meta+Enter"]) {
      await box.fill("/sta");
      const before = sent.length;
      await Promise.all([page.waitForResponse((response) => isSend(response.request())), box.press(key)]);
      assert.equal(sent.length, before + 1);
      assert.equal(sent[before].postDataJSON().prompt, "/sta");
      await open(null);
    }
    await context.close();
  }
}

module.exports = async function testKeyboard(browser, output, errors) {
  await checkPage(browser, output, errors);
  await checkTallBox(browser, output, errors);
  await checkEnter(browser, errors);
  await checkFrame(browser, output, errors);
};
