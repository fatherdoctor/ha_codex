// Exercise the chat page text size setting against web_fixture.py. browser_smoke.cjs runs this file; it also runs alone.
const assert = require("node:assert/strict");
const path = require("node:path");

const SIZES = { normal: 1, larger: 1.15, largest: 1.3 };
const SCREENS = [
  ["phone", { width: 390, height: 844 }, true],
  ["small-phone", { width: 320, height: 568 }, true],
  ["ipad", { width: 820, height: 1180 }, true],
  ["desktop", { width: 1440, height: 950 }, false],
];

/** Return the font size in pixels of the first element a selector matches. */
function fontSize(page, selector) {
  return page
    .locator(selector)
    .first()
    .evaluate((el) => parseFloat(getComputedStyle(el).fontSize));
}

const PARTS = [
  ["message", "#messages .message"],
  ["code", "#messages pre code"],
  ["send", "#send"],
  ["chat list", ".chat-row"],
  // studio.css styles these two, so they prove its sizes scale too.
  ["message box", "#message"],
  ["dialog title", "#schedule-title"],
];

/** Parts of Settings and of the schedule form: a section header, the sign-in text, two selects and a round choice. */
const SETTINGS_PARTS = [
  ["settings header", "#text-size-section .settings-title"],
  ["sign-in text", "#login-status"],
  ["schedule mode", "#schedule-mode"],
  ["schedule kind", "#schedule-kind"],
  ["schedule choice", ".schedule-choice"],
];

/**
 * Open a saved chat by its id the way a returning visit does: the page
 * reopens the last chat, so this works however far down the list it is.
 */
async function openChat(page, id) {
  await page.evaluate(
    (task) => localStorage.setItem("codex-last-chat", task),
    id,
  );
  await page.reload();
  await page.locator(".chat-row").first().waitFor({ state: "attached" });
  await page.locator("#messages .message").first().waitFor();
}

/** True when the page needs no sideways scroll at its current width. */
function fits(page) {
  return page.evaluate(
    () => document.documentElement.scrollWidth <= innerWidth,
  );
}

/** The size's label as the page shows it: Normal, Larger or Largest. */
function label(size) {
  return size[0].toUpperCase() + size.slice(1);
}

/** Open Settings the way a person does; on a phone, Settings is in the chats drawer. */
async function openSettings(page) {
  const drawer = page.getByRole("button", { name: "Open conversations", exact: true });
  if (await drawer.first().isVisible()) await drawer.first().click();
  await page.locator("#settings-button").click();
  await page.locator("#settings").waitFor();
}

/** Pick a size the way a person does, on every screen: Settings, Text size, the choice. */
async function pickSize(page, size) {
  await openSettings(page);
  const toggle = page.locator("#text-size-section .settings-toggle");
  if ((await toggle.getAttribute("aria-expanded")) !== "true") await toggle.click();
  await page.locator("#settings").getByLabel(label(size)).check();
  await page.locator("#close-settings").click();
}

/** The page's text size and the send button's sides in pixels, rounded, once the chat list is there. */
async function measure(page) {
  await page.locator(".chat-row").first().waitFor({ state: "attached" });
  return page.evaluate(() => {
    const send = document.querySelector("#send").getBoundingClientRect();
    return {
      text: Math.round(parseFloat(getComputedStyle(document.body).fontSize)),
      send: [Math.round(send.width), Math.round(send.height)],
    };
  });
}

/** Every button now on the page that is smaller than a finger, by id or class. */
function smallButtons(page) {
  return page.evaluate(() =>
    [...document.querySelectorAll("button")]
      .map((button) => [button.id || button.className, button.getBoundingClientRect()])
      .filter(([, box]) => box.width && (box.width < 43.9 || box.height < 43.9))
      .map(([name, box]) => `${name} ${box.width} x ${box.height}`),
  );
}

/**
 * Check what a device gets before anyone chooses: a touch screen has 16 px
 * text and buttons of 44 px or more, a desktop with a mouse keeps 14 px and
 * its 34 px send button. Normal, once saved, wins on a touch screen after a
 * reload. The mode and model pills never push the send button out of the
 * message box.
 */
async function testDeviceDefaults(browser, errors) {
  for (const [name, viewport, touch] of SCREENS) {
    const context = await browser.newContext({
      viewport,
      hasTouch: touch,
      isMobile: touch && viewport.width < 800,
    });
    const page = await context.newPage();
    page.on("pageerror", (error) => errors.push(error.message));
    await page.goto("http://127.0.0.1:9137/preview/");
    const fresh = await measure(page);
    assert.equal(
      await page.evaluate(() => matchMedia("(pointer: coarse)").matches),
      touch,
      `${name}: the browser reports the right pointer`,
    );
    assert.equal(fresh.text, touch ? 16 : 14, `${name}: text with nothing saved`);
    if (!touch) {
      assert.deepEqual(fresh.send, [34, 34], `${name}: the send button keeps its size`);
      await context.close();
      continue;
    }
    // The menu of the plus button is open, so its items are measured too.
    await page.locator("#attach").click();
    await page.locator("#upload-document").waitFor();
    assert.deepEqual(await smallButtons(page), [], `${name}: buttons smaller than 44 px`);
    const edges = await page.evaluate(() => {
      const box = (selector) => document.querySelector(selector).getBoundingClientRect();
      return [
        box("#attach").right,
        box("#permission-button").left,
        box("#permission-button").right,
        box("#picker-button").left,
        box("#picker-button").right,
        box("#send").left,
        box("#send").right,
        box("#composer").right,
      ];
    });
    // On a tablet the pills may take a second line, so the order along one line is a phone's.
    if (viewport.width <= 700)
      assert.deepEqual(edges, [...edges].sort((a, b) => a - b), `${name}: the message box row overlaps or runs out`);
    assert.equal(await fits(page), true, `${name} scrolls sideways`);
    await page.reload();
    await measure(page);
    await pickSize(page, "normal");
    await page.reload();
    const saved = await measure(page);
    assert.equal(saved.text, 14, `${name}: a saved Normal wins`);
    assert.ok(Math.min(...saved.send) >= 44, `${name}: the send button at Normal`);
    await context.close();
  }
}

/**
 * Check the three sizes, chosen in Settings on every screen: the title row
 * holds no text size button; every part scales together (messages, code,
 * buttons, the chat list, the message box, a dialog title, the activity list,
 * Settings with the sign-in text and the schedule selects), the choice is
 * kept per device and ticked in Settings, and the page fits a phone with no
 * sideways scroll at Largest.
 * Screenshots of each size on a phone and an iPad go to the output folder.
 */
async function testTextSize(browser, output, errors) {
  await testDeviceDefaults(browser, errors);
  for (const [name, viewport, touch] of SCREENS) {
    const context = await browser.newContext({
      viewport,
      hasTouch: touch,
      isMobile: touch && viewport.width < 800,
    });
    const page = await context.newPage();
    page.on("pageerror", (error) => errors.push(error.message));
    await page.goto("http://127.0.0.1:9137/preview/");
    await page.locator(".chat-row").first().waitFor({ state: "attached" });
    // A touch screen starts at Larger; the sizes below are measured from Normal.
    if (touch) await pickSize(page, "normal");
    // The steps of the last run, in the first chat, at the normal size.
    await openChat(page, "preview-00");
    await page.locator("#messages .activity-toggle").first().waitFor();
    const activity = await fontSize(page, "#messages .activity-toggle");
    // The chat with Markdown, code and a table.
    await openChat(page, "preview-04");
    await page.locator("#messages pre code").first().waitFor();
    const base = {};
    for (const [part, selector] of PARTS)
      base[part] = await fontSize(page, selector);
    // The thin title row holds the title and the chat menu only.
    assert.equal(await page.locator(".chat-header #text-size-button").count(), 0, `${name}: no text size button`);
    for (const [size, scale] of Object.entries(SIZES)) {
      await pickSize(page, size);
      assert.equal(
        await page.evaluate(
          () => document.documentElement.dataset.textSize || "normal",
        ),
        size,
      );
      for (const [part, selector] of PARTS)
        assert(
          Math.abs((await fontSize(page, selector)) - base[part] * scale) < 0.6,
          `${name} ${size}: ${part} is not ${scale}x`,
        );
      // The page needs no sideways scroll.
      assert.equal(await fits(page), true, `${name} ${size} scrolls sideways`);
      if (touch)
        await page.screenshot({
          path: path.join(output, `text-size-${name}-${size}.png`),
          animations: "disabled",
        });
    }
    // The activity list scales too, and still fits.
    await openChat(page, "preview-00");
    await page.locator("#messages .activity-toggle").first().waitFor();
    assert(
      Math.abs(
        (await fontSize(page, "#messages .activity-toggle")) - activity * 1.3,
      ) < 0.6,
      `${name}: the activity list does not scale`,
    );
    assert.equal(await fits(page), true, `${name} activity scrolls sideways`);
    // Largest is kept on this device and ticked in Settings too.
    await page.reload();
    await page.locator(".chat-row").first().waitFor({ state: "attached" });
    assert.equal(
      await page.evaluate(() => document.documentElement.dataset.textSize),
      "largest",
    );
    assert.equal(await fits(page), true, `${name} reload scrolls sideways`);
    await openSettings(page);
    assert.equal(
      await page.locator("#settings").getByLabel("Largest").isChecked(),
      true,
    );
    // The Text size header names the size in use.
    assert.equal(
      await page.locator("#text-size-section .settings-status").textContent(),
      "Largest",
    );
    // Settings scales with the rest: a header, the sign-in text, the schedule selects.
    const largest = {};
    for (const [part, selector] of SETTINGS_PARTS)
      largest[part] = await fontSize(page, selector);
    const toggle = page.locator("#text-size-section .settings-toggle");
    if ((await toggle.getAttribute("aria-expanded")) !== "true") await toggle.click();
    // A choice in Settings applies at once and is saved.
    await page.locator("#settings").getByLabel("Larger").check();
    assert.equal(
      await page.evaluate(() => localStorage.getItem("codex-text-size")),
      "larger",
    );
    if (touch)
      await page.screenshot({
        path: path.join(output, `text-size-${name}-settings.png`),
        animations: "disabled",
      });
    await page.locator("#settings").getByLabel("Normal").check();
    for (const [part, selector] of SETTINGS_PARTS) {
      // On a touch screen a field is never under 16 px, so that a phone does not zoom into it.
      const isField = await page.locator(selector).first().evaluate((el) => el.matches("input, select, textarea"));
      const normal = Math.max(touch && isField ? 16 : 0, largest[part] / 1.3);
      const shown = await fontSize(page, selector);
      assert(Math.abs(shown - normal) < 0.5, `${name}: the ${part} is ${shown} px at Normal, not ${normal} px`);
    }
    assert.equal(
      await page.evaluate(() => localStorage.getItem("codex-text-size")),
      "normal",
    );
    await page.locator("#close-settings").click();
    // Closing Settings keeps the size as chosen.
    await pickSize(page, "larger");
    assert.equal(
      await page.evaluate(() => document.documentElement.dataset.textSize),
      "larger",
    );
    await context.close();
  }
}

module.exports = testTextSize;

if (require.main === module) {
  const fs = require("node:fs");
  const os = require("node:os");
  const { chromium } = require("playwright");
  (async () => {
    const output = process.env.CODEX_CHAT_QA_DIR || path.join(os.tmpdir(), "codex-chat-qa");
    fs.mkdirSync(output, { recursive: true });
    const browser = await chromium.launch({ headless: true });
    try {
      const errors = [];
      await testTextSize(browser, output, errors);
      assert.deepEqual(errors, []);
      console.log(`PASS: text size and button size by device, and the three sizes. Screenshots: ${output}`);
    } finally {
      await browser.close();
    }
  })().catch((error) => {
    console.error(error);
    process.exitCode = 1;
  });
}
