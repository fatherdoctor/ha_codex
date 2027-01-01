// Check that an on-screen keyboard does not cover the message box, the list of commands or the GitHub token field,
// what Enter does, and that no text field of a dialog is under 16 px on a phone.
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

/**
 * The host page of a frame: the same origin as the chat page, as Home Assistant's ingress does. Without the viewport
 * tag a phone lays the page out 980 px wide, and the frame then shows the wide page.
 */
const HOST_PAGE =
  '<!doctype html><meta name="viewport" content="width=device-width, initial-scale=1"><body style="margin:0"><iframe src="/preview/" style="border:0;width:100vw;height:100vh;display:block"></iframe></body>';

/** Open the chat page in a frame of a host page, as the Home Assistant app does; give back that frame. */
async function openInFrame(context, page) {
  await context.route(`${ORIGIN}/keyboard-host.html`, (route) =>
    route.fulfill({ contentType: "text/html", body: HOST_PAGE }),
  );
  await page.goto(`${ORIGIN}/keyboard-host.html`);
  await page.frameLocator("iframe").locator(".chat-row").first().waitFor({ state: "attached" });
  return page.frames().find((candidate) => candidate !== page.mainFrame());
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
  const page = await context.newPage();
  page.on("pageerror", (error) => errors.push(error.message));
  const chat = await openInFrame(context, page);
  chat.on("pageerror", (error) => errors.push(error.message));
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
  const offset = await chat.evaluate(() => {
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

/** Where the message box, its row and the list of messages are, once the page has answered the change of size. */
function boxPlace(page) {
  return page.evaluate(async () => {
    // chat-unread.js moves the list after the next drawing.
    for (let frame = 0; frame < 2; frame++) await new Promise(requestAnimationFrame);
    const edges = (id) => document.getElementById(id).getBoundingClientRect();
    const list = document.getElementById("messages");
    return {
      top: edges("composer").top,
      bottom: Math.max(edges("composer").bottom, edges("send").bottom),
      height: edges("message").height,
      belowView: list.scrollHeight - list.scrollTop - list.clientHeight,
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
    assert(Math.abs(tall.belowView) <= 1, `${label}: the tall box hides the last ${tall.belowView} px of the chat`);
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

// Where the list of commands stays: [name, viewport, the text size saved on this device, in a frame, keyboard
// covered, a photo attached, expanded message box].
// A 250 px keyboard on the smaller phone exercises the short layout.
const SLASH_SCREENS = [
  ["phone", { width: 390, height: 844 }, "", false, KEYBOARD, false],
  ["phone in the frame", { width: 390, height: 844 }, "", true, KEYBOARD, false],
  ["phone with a photo attached", { width: 390, height: 844 }, "", false, KEYBOARD, true],
  ["tablet with the message box expanded", IPAD, "", false, KEYBOARD, false, true],
  ["320 px at the largest text", { width: 320, height: 568 }, "largest", false, 250, false],
  ["320 px at the largest text, in the frame", { width: 320, height: 568 }, "largest", true, 250, false],
];
// A photo for the pending row above the message box. The bytes need not be a picture the browser can decode: the page
// keeps the row, and its image is 40 px by the page's CSS whatever the bytes hold, and this check measures the row.
const PHOTO = { name: "photo.gif", mimeType: "image/gif", buffer: Buffer.from("a photo for the pending row") };
// A saved chat of the fixture that is idle, so the list holds every command of the page.
const SLASH_CHAT = "preview-01";
// The share of the page the list takes with no keyboard, and the most of it (chat-dialogs.css).
const SLASH_SHARE = 0.45;
const SLASH_MAX = 320;

/** Where the list of commands is, and how its rows are, in the coordinates of the page it is in. */
function slashPlace(view) {
  return view.evaluate(() => {
    const list = document.getElementById("slash-popover");
    const box = list.getBoundingClientRect();
    const first = list.firstElementChild;
    return {
      top: box.top,
      bottom: box.bottom,
      height: box.height,
      rows: list.children.length,
      row: first ? first.getBoundingClientRect().height : 0,
      scrolls: list.scrollHeight > list.clientHeight,
      boxTop: document.getElementById("message").getBoundingClientRect().top,
    };
  });
}

/** Scroll the list to its first or its last row, and say whether the whole row is in the list's own box. */
function slashRowInSight(view, last) {
  return view.evaluate((last) => {
    const list = document.getElementById("slash-popover");
    const row = last ? list.lastElementChild : list.firstElementChild;
    list.scrollTop = last ? list.scrollHeight : 0;
    const box = list.getBoundingClientRect();
    const place = row.getBoundingClientRect();
    return place.top >= box.top - 0.5 && place.bottom <= box.bottom + 0.5;
  }, last);
}

/** The height 100dvh gives on this page, in CSS pixels: the height the list takes its share of. */
function pageHeight(view) {
  return view.evaluate(() => {
    const probe = document.createElement("div");
    probe.style.cssText = "position:absolute;visibility:hidden;height:100dvh";
    document.body.append(probe);
    const height = probe.getBoundingClientRect().height;
    probe.remove();
    return height;
  });
}

/**
 * The list of commands above the message box, with a keyboard open, also with a photo attached: it stays on the page,
 * above the message box, and it scrolls inside itself down to its first and its last row. With the keyboard closed it
 * is as high as before.
 */
async function checkSlashFits(browser, errors) {
  for (const [name, viewport, size, inFrame, covered, photo, expanded] of SLASH_SCREENS) {
    const label = `${name}, ${covered} px of keyboard`;
    const context = await browser.newContext({ viewport, hasTouch: true, isMobile: viewport.width < 800 });
    await context.addInitScript(fakeViewport, inFrame);
    // A device keeps the text size it chose; a touch screen starts at Larger, so only the 320 px row saves one.
    if (size) await context.addInitScript((saved) => localStorage.setItem("codex-text-size", saved), size);
    // The hint of a missing AGENTS.md is a block of its own above the message box; with the instructions in place the
    // message box is all the room the list has to leave.
    await context.route("**/agents", (route) =>
      route.fulfill({ json: { ok: true, exists: true, content: "", notice: "" } }),
    );
    const page = await context.newPage();
    page.on("pageerror", (error) => errors.push(error.message));
    let view = page;
    if (inFrame) {
      view = await openInFrame(context, page);
      view.on("pageerror", (error) => errors.push(error.message));
    } else {
      await page.goto(`${ORIGIN}/preview/`);
      await page.locator(".chat-row").first().waitFor({ state: "attached" });
    }
    const wide = await view.evaluate(() => document.documentElement.clientWidth);
    assert.equal(wide, viewport.width, `${label}: the page is ${wide} px wide, not as wide as the phone`);
    await view.waitForFunction(
      () => !document.getElementById("picker-button").disabled && state.chats.length,
    );
    await view.evaluate((id) => selectChat(id), SLASH_CHAT);
    await view.waitForFunction(() => chatIdle() && !state.busy && !state.loading);

    // The page hides the message box until the sign-in status of the visit comes back.
    await view.locator("#message").waitFor();
    await view.locator("#message").focus();
    if (photo) {
      await view.locator("#file-input").setInputFiles(PHOTO);
      // The row of a photo still being read has the same height, so wait for the one that holds the picture.
      await view.locator("#pending-files .pending-file img").waitFor();
    }
    await page.evaluate((covered) => window.openKeyboard(covered), covered);
    if (expanded) await view.locator("#message-size").click();
    await view.locator("#message").fill("/");
    const open = await slashPlace(view);
    assert(open.top >= 0, `${label}: the list starts above the page, at ${open.top}`);
    assert(open.bottom <= open.boxTop, `${label}: the list ends below the message box, at ${open.bottom}`);
    assert(open.rows >= 5, `${label}: the list holds ${open.rows} commands`);
    assert(open.height >= 3 * open.row, `${label}: the list is ${open.height} px, less than three rows`);
    assert(open.scrolls, `${label}: the list of ${open.rows} rows does not scroll inside itself`);
    assert.equal(await slashRowInSight(view, false), true, `${label}: the first command is out of sight`);
    assert.equal(await slashRowInSight(view, true), true, `${label}: the last command is out of sight`);

    if (viewport.width === 390 && !photo) {
      await view.locator("#slash-new").tap();
      assert.equal(await view.locator("#slash-popover").isHidden(), true, `${label}: the command list stayed open`);
      assert.equal(await view.locator("#message").inputValue(), "", `${label}: the command did not clear the field`);
      assert.equal(
        await view.evaluate(() => document.activeElement === document.getElementById("message")),
        true,
        `${label}: the tap took focus from the message box`,
      );
      // The tap opened a new chat, whose list has fewer commands. Go back to the chat with the whole list.
      await view.evaluate((id) => selectChat(id), SLASH_CHAT);
      await view.waitForFunction(() => chatIdle() && !state.busy && !state.loading);
      await view.locator("#message").fill("/");
    }
    await page.evaluate(() => window.openKeyboard(0));
    const closed = await slashPlace(view);
    // With no keyboard the list is as high as before: 320 px, or 45 % of the page when that is less.
    const today = Math.min(SLASH_MAX, SLASH_SHARE * (await pageHeight(view)));
    assert(
      Math.abs(closed.height - today) < 1.5,
      `${label}: with no keyboard the list is ${closed.height} px, not the ${today} px of today`,
    );
    await context.close();
  }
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

// [name, viewport, the text size saved on this device, its --text-scale, a touch screen]. A phone zooms the page
// into a field whose text is small, so each row on a phone names the text size it measures; the last row is a wide
// window with a mouse.
const FIELD_SCREENS = [
  ["phone at Normal", { width: 390, height: 844 }, "normal", 1, true],
  ["phone at Larger", { width: 390, height: 844 }, "larger", 1.15, true],
  ["phone at Largest", { width: 390, height: 844 }, "largest", 1.3, true],
  ["wide window with a mouse", { width: 1440, height: 950 }, "", 1, false],
];
// The unscaled size a field has today, in CSS pixels: the fields of the two windows take the page's own 14 px; the
// Instructions box keeps its own 12 px, and the shared-lines field takes the 12 px of the label it sits in.
const TODAY_SIZE = (id) => (id === "agents" || id === "share-lines" ? 12 : 14);
// The least size of a field on a phone, in CSS pixels.
const PHONE_FIELD_SIZE = 16;

/**
 * The computed size, in CSS pixels, of every text field, text box and choice list that chat-dialogs.css covers: the
 * fields of Settings and of the studio-sheet windows, the Instructions box and the shared-lines field. The query takes
 * them from the page, so a field added to one of those scopes is measured too.
 */
function fieldSizes(page) {
  return page.evaluate(() => {
    const field =
      ':is(input:not([type="checkbox"], [type="radio"], [type="hidden"], [type="file"]), select, textarea)';
    const found = document.querySelectorAll(
      `:is(#settings, .studio-sheet) ${field}:not(#agents), #agents, #share-lines`,
    );
    return [...found].map((node) => [
      node.id || node.tagName.toLowerCase(),
      node.tagName.toLowerCase(),
      parseFloat(getComputedStyle(node).fontSize),
    ]);
  });
}

/**
 * Each of those fields is 16 px or more on a phone at all three text sizes; on a wide window with a mouse each keeps
 * the size it has today.
 */
async function checkFieldSizes(browser, errors) {
  for (const [name, viewport, text, scale, touch] of FIELD_SCREENS) {
    const context = await browser.newContext({ viewport, hasTouch: touch });
    const page = await context.newPage();
    page.on("pageerror", (error) => errors.push(error.message));
    // A device keeps the text size it chose; a touch screen starts at Larger, so every row saves the size it names.
    if (text) await context.addInitScript((saved) => localStorage.setItem("codex-text-size", saved), text);
    await page.goto(`${ORIGIN}/preview/`);
    await page.locator(".chat-row").first().waitFor({ state: "attached" });
    const fields = await fieldSizes(page);
    assert.ok(fields.length >= 10, `${name}: only ${fields.length} fields were measured`);
    const ids = fields.map(([id]) => id);
    assert.ok(
      ids.includes("agents") && ids.includes("share-lines"),
      `${name}: the two fields outside the windows are not measured: ${ids}`,
    );
    // A text field, a text box and a choice list are all measured, or the query covers one kind only.
    const kinds = new Set(fields.map(([, tag]) => tag));
    assert.ok(
      ["input", "textarea", "select"].every((tag) => kinds.has(tag)),
      `${name}: the fields measured are of one kind only: ${[...kinds]}`,
    );
    for (const [id, , size] of fields) {
      const today = Math.round(TODAY_SIZE(id) * scale * 100) / 100;
      if (!touch) {
        assert(Math.abs(size - today) < 0.05, `${name}: ${id} is ${size} px, not the ${today} px of today`);
        continue;
      }
      // A phone never zooms the page into a field: the size is 16 px or more, and keeps its scaled size above 16 px.
      assert(size >= PHONE_FIELD_SIZE - 0.05, `${name}: ${id} is ${size} px, under ${PHONE_FIELD_SIZE} px`);
      const expected = Math.max(PHONE_FIELD_SIZE, today);
      assert(
        Math.abs(size - expected) < 0.05,
        `${name}: ${id} is ${size} px, not the expected ${expected} px`,
      );
    }
    await context.close();
  }
}

module.exports = async function testKeyboard(browser, output, errors) {
  await checkPage(browser, output, errors);
  await checkTallBox(browser, output, errors);
  await checkSlashFits(browser, errors);
  await checkEnter(browser, errors);
  await checkFieldSizes(browser, errors);
  await checkFrame(browser, output, errors);
};
