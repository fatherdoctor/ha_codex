// Check that an on-screen keyboard does not cover the message box or the GitHub token field.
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

module.exports = async function testKeyboard(browser, output, errors) {
  await checkPage(browser, output, errors);
  await checkFrame(browser, output, errors);
};
