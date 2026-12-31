// Check that a download link saves through the share sheet inside the Home Assistant app, against web_fixture.py.
// The app's web view ignores downloads, so a tap there shares the file; a browser still downloads.
const assert = require("node:assert/strict");
const path = require("node:path");

// An invented user agent in the shape of the Home Assistant app on an iPad.
const APP_AGENT =
  "Mozilla/5.0 (iPad; CPU OS 18_0 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) Mobile/15E148 " +
  "Home Assistant/2026.11 (io.example.HomeAssistant; build:1; iOS 18.0.0) Mobile/HomeAssistant, like Safari";

/**
 * Stand in for the web view's share sheet and count the fetches of a download. `sheet.mode` picks what share()
 * does: "ok" records the files, "refuse" throws NotAllowedError (a tap too old), "close" throws AbortError (the
 * user closed the sheet), "cannot" makes canShare say no. `sheet.hold` names the step, "fetch" or "share", that
 * waits until sheet.release() is called. With `sheet.changing`, every fetch finds a newer copy of the file.
 */
function stubShare() {
  const sheet = (window.sheet = { mode: "ok", hold: "", changing: false, release: null, fetches: 0, shares: 0, shared: [] });
  const held = (step) => sheet.hold === step && new Promise((resolve) => { sheet.release = resolve; });
  const pageFetch = window.fetch;
  window.fetch = async (url, options) => {
    if (!/\?download=1$|\/files\//.test(String(url))) return pageFetch(url, options);
    sheet.fetches += 1;
    const copy = `copy ${sheet.fetches}`;
    await held("fetch");
    return sheet.changing ? new Response(copy) : pageFetch(url, options);
  };
  navigator.canShare = (data) => sheet.mode !== "cannot" && Array.isArray(data?.files);
  navigator.share = async ({ files }) => {
    sheet.shares += 1;
    await held("share");
    if (sheet.mode === "refuse") throw new DOMException("The request is not allowed.", "NotAllowedError");
    if (sheet.mode === "close") throw new DOMException("The share was canceled.", "AbortError");
    for (const file of files)
      sheet.shared.push({ name: file.name, type: file.type, text: new TextDecoder("latin1").decode(await file.arrayBuffer()) });
  };
}

/** Start a check with the given settings of the share sheet and nothing counted yet. */
function setSheet(page, settings) {
  return page.evaluate((settings) => {
    Object.assign(window.sheet,
      { mode: "ok", hold: "", changing: true, release: null, fetches: 0, shares: 0, shared: [] }, settings);
  }, settings);
}

/** Wait until this many files were shared, and return them. */
async function sharedFiles(page, count) {
  await page.waitForFunction((count) => window.sheet.shared.length === count, count);
  return page.evaluate(() => window.sheet.shared);
}

/** How often the page fetched a download and opened the share sheet. */
function counts(page) {
  return page.evaluate(() => [window.sheet.fetches, window.sheet.shares]);
}

/** Return the Download link of the fixture's generated image (other steps of the smoke run add more images). */
function imageLink(page, text) {
  return page.locator("#messages figure.attachment", { hasText: "codex-image-5f1d3c9e.png" })
    .locator("figcaption a", text ? { hasText: text } : {});
}

// What a tap on the image's Download link does after the first save.
const TAP_CASES = [
  {
    name: "a tap that is too old asks for a second tap, which shares the fetched file",
    async run(page, link) {
      await setSheet(page, { mode: "refuse" });
      await link.click();
      await imageLink(page, "Tap again to save").waitFor();
      await page.evaluate(() => { window.sheet.mode = "ok"; });
      await link.click();
      assert.equal((await sharedFiles(page, 1))[0].text, "copy 1");
      await imageLink(page, "Download").waitFor();
      assert.deepEqual(await counts(page), [1, 2]);
    },
  },
  {
    name: "a second save fetches the file again",
    async run(page, link) {
      await setSheet(page, {});
      await link.click();
      await sharedFiles(page, 1);
      await link.click();
      assert.deepEqual((await sharedFiles(page, 2)).map((file) => file.text), ["copy 1", "copy 2"]);
    },
  },
  ...["fetch", "share"].map((hold) => ({
    name: `a second tap while a ${hold} runs does nothing`,
    async run(page, link) {
      await setSheet(page, { hold });
      await link.click();
      await page.waitForFunction(() => window.sheet.release);
      const before = await counts(page);
      await link.click(); // The page's handler starts a fetch or a share within the tap, so the counts are final.
      assert.deepEqual(await counts(page), before);
      await page.evaluate(() => window.sheet.release());
      await sharedFiles(page, 1);
      assert.deepEqual(await counts(page), [1, 1]);
    },
  })),
  {
    name: "closing the share sheet gives the link its label back",
    async run(page, link) {
      await setSheet(page, { mode: "refuse" });
      await link.click();
      await imageLink(page, "Tap again to save").waitFor();
      await page.evaluate(() => { window.sheet.mode = "close"; });
      await link.click();
      await imageLink(page, "Download").waitFor();
    },
  },
];

// The fixture's chat that holds the generated image.
const IMAGE_CHAT = "preview-02";

/**
 * Open a new page in the given context, at the chat page, and open the chat with the image. It is opened by its id,
 * not by its row: the list first shows the 20 newest chats, and the earlier steps of the smoke run start so many
 * that this one is no longer among them.
 */
async function openPage(context, errors) {
  await context.addInitScript(stubShare);
  const page = await context.newPage();
  page.on("pageerror", (error) => errors.push(error.message));
  await page.goto("http://127.0.0.1:9137/preview/");
  await page.locator(".chat-row").first().waitFor({ state: "attached" });
  await page.evaluate((id) => selectChat(id), IMAGE_CHAT);
  await imageLink(page).waitFor();
  return page;
}

/** In the app: the image's Download link and a chat file card share the file with its name and a real type. */
async function testInApp(browser, output, errors) {
  const context = await browser.newContext({
    viewport: { width: 820, height: 1180 }, hasTouch: true, isMobile: true, userAgent: APP_AGENT,
  });
  const page = await openPage(context, errors);
  const link = imageLink(page);
  await link.click();
  const [image] = await sharedFiles(page, 1);
  assert.deepEqual([image.name, image.type, image.text.slice(1, 4)], ["codex-image-5f1d3c9e.png", "image/png", "PNG"]);
  assert.equal(page.url(), "http://127.0.0.1:9137/preview/"); // The tap did not leave the chat.

  for (const { name, run } of TAP_CASES) {
    try {
      await run(page, link);
      assert.equal(await page.locator("#error").isHidden(), true);
    } catch (error) {
      throw new Error(name, { cause: error });
    }
  }

  // A chat file of a type the page does not know: shared as octet-stream, as the files route answers.
  await setSheet(page, { changing: false });
  await page.getByRole("button", { name: "New chat", exact: false }).click();
  await page.locator("#message").fill("Make a spreadsheet of park visits.");
  await page.getByRole("button", { name: "Send message", exact: true }).click();
  const card = page.locator("#messages .answer .document-attachment");
  await card.click();
  assert.deepEqual(await sharedFiles(page, 1),
    [{ name: "park visits.xlsx", type: "application/octet-stream", text: "PK\x03\x04 invented workbook" }]);

  // No share sheet for this file: the page says what to do instead of failing in silence.
  await setSheet(page, { mode: "cannot" });
  await card.click();
  await page.locator("#error", { hasText: "web browser" }).waitFor();
  await page.screenshot({ path: path.join(output, "app-save-ipad.png"), animations: "disabled" });
  await context.close();
}

/** A tap on an uploaded PDF either shares it or tells the owner how to recover. */
async function testUploadedPdf(browser, errors) {
  const context = await browser.newContext({
    viewport: { width: 390, height: 844 }, hasTouch: true, isMobile: true, userAgent: APP_AGENT,
  });
  try {
    const page = await openPage(context, errors);
    const name = "park map.pdf";
    const pdf = "%PDF-1.7\nsynthetic\n";
    await page.getByRole("button", { name: "Open conversations", exact: true }).click();
    await page.getByRole("button", { name: "New chat", exact: false }).click();
    await page.locator("#document-input").setInputFiles({
      name, mimeType: "application/pdf", buffer: Buffer.from(pdf),
    });
    await page.locator(".pending-name", { hasText: name }).waitFor();
    await page.locator("#message").fill("Check this map.");
    await page.locator("#send").click();
    const card = page.locator("#messages .user-attachments a.document-attachment", { hasText: name });
    const url = new URL(await card.getAttribute("href"), page.url()).href;
    const error = page.locator("#error");
    const cases = [
      { status: 200 },
      { status: 500, advice: /try again/i },
      { status: 410, advice: /attach.*original/i },
    ];
    for (const { status, advice } of cases) {
      await setSheet(page, { changing: false });
      if (advice) await page.route(url, (route) => route.fulfill({ status }));
      await card.click();
      if (advice) {
        await error.waitFor();
        assert.match(await error.textContent(), advice, `HTTP ${status} recovery advice`);
        await page.unroute(url);
      } else {
        assert.deepEqual(await sharedFiles(page, 1), [{ name, type: "application/pdf", text: pdf }]);
        assert.equal(await error.isHidden(), true);
      }
      assert.equal((await counts(page))[1], advice ? 0 : 1, `HTTP ${status} share sheet calls`);
    }
  } finally {
    await context.close();
  }
}

/** In a desktop browser that also has a share sheet, the Download link still downloads and never shares. */
async function testInBrowser(browser, errors) {
  const context = await browser.newContext({ viewport: { width: 1440, height: 950 }, acceptDownloads: true });
  const page = await openPage(context, errors);
  const [file] = await Promise.all([page.waitForEvent("download"), imageLink(page).click()]);
  assert.equal(file.suggestedFilename(), "codex-image-5f1d3c9e.png");
  assert.deepEqual(await counts(page), [0, 0]);
  await context.close();
}

/** Run both checks. */
async function testAppSave(browser, output, errors) {
  await testUploadedPdf(browser, errors);
  await testInApp(browser, output, errors);
  await testInBrowser(browser, errors);
}

module.exports = testAppSave;

if (require.main === module) {
  const { chromium } = require("playwright");
  (async () => {
    const browser = await chromium.launch();
    const errors = [];
    const output = process.env.CODEX_CHAT_QA_DIR || require("node:os").tmpdir();
    try {
      await testAppSave(browser, output, errors);
      assert.deepEqual(errors, []);
      console.log("browser_app_save PASS");
    } finally {
      await browser.close();
    }
  })().catch((error) => {
    console.error(error);
    process.exit(1);
  });
}
