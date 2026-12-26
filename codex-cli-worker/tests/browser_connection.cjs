// The page says when it lost the connection: one line in the chat and in the list, the buttons of a permission card
// and of a question card off, and everything back without a tap. An answer that got lost says that it could not be
// confirmed. Run with tests/web_fixture.py serving the page; browser_smoke.cjs runs this file, and it also runs alone.
// Every chat and message here is invented.
const assert = require("node:assert/strict");
const path = require("node:path");
const fs = require("node:fs");
const os = require("node:os");

const LINE = "Connection lost. Reconnecting…";
const badGateway = (route) => route.fulfill({ status: 502, contentType: "text/plain", body: "502: Bad Gateway" });
// How the reads of the page go wrong. A held read gets its answer only when the connection is back.
const LOST_READS = [
  { name: "lost", fail: (route) => route.abort() },
  { name: "refused on the way", fail: badGateway },
  { name: "late", fail: (route, held) => held.push(route) },
];
const LOST_ANSWERS = [
  { name: "answer lost", fail: (route) => route.abort() },
  { name: "answer refused on the way", fail: badGateway },
];
// The two cards, the button that answers each one, and what shows that the worker took the answer.
const CARDS = [
  { name: "permission", message: "Request permission to read sensor history", buttons: ".permission-action",
    answer: "Deny", done: (page) => page.locator(".permission-card strong").filter({ hasText: /^Denied$/ }) },
  { name: "question", message: "Ask me before you remove the duplicate automation.", buttons: ".choice",
    answer: "Go ahead", done: (page) => page.locator("#messages .answer").getByText("Preview response: Go ahead", { exact: true }) },
];

/** Wait until the card shows its buttons and every one of them is on, or off. */
function buttonsAre(page, selector, on) {
  return page.waitForFunction(([query, enabled]) => {
    const buttons = [...document.querySelectorAll(`#messages ${query}`)];
    return buttons.length > 0 && buttons.every((button) => button.disabled !== enabled);
  }, [selector, on]);
}

/** One card on a phone: each way to lose the reads and an answer, and then an answer that arrives. */
async function checkCard(browser, output, errors, card) {
  const context = await browser.newContext({ viewport: { width: 390, height: 844 }, hasTouch: true, isMobile: true });
  const page = await context.newPage();
  page.on("pageerror", (error) => errors.push(error.message));
  const world = { read: null, answer: null, held: [] };
  await page.route(/\/preview\/tasks(?:[/?]|$)/, (route) => {
    const fail = route.request().method() === "GET" ? world.read : world.answer;
    return fail ? fail(route, world.held) : route.continue();
  });
  await page.goto("http://127.0.0.1:9137/preview/");
  await page.locator(".chat-row").first().waitFor({ state: "attached" });
  await page.locator("#message").fill(card.message);
  await page.waitForFunction(() => !document.querySelector("#send").disabled);
  await page.locator("#send").click();
  await buttonsAre(page, card.buttons, true);
  const chatLine = page.locator("#chat-connection");
  const listLine = page.locator("#list-connection");
  const error = page.locator("#error");

  for (const { name, fail } of LOST_READS) {
    const label = `${card.name}, ${name}`;
    world.read = fail;
    await page.evaluate(() => { polls.refresh.run(); }); // An idle chat is read every 12 seconds; do not wait for that.
    await chatLine.waitFor();
    assert.equal(await chatLine.textContent(), LINE, label);
    await buttonsAre(page, card.buttons, false);
    assert.equal(await error.isHidden(), true, `${label}: the line is the only message`);
    await page.screenshot({
      path: path.join(output, `connection-${card.name}-${name.replaceAll(" ", "-")}.png`), animations: "disabled",
    });
    await page.getByRole("button", { name: "Open conversations", exact: true }).click();
    await listLine.waitFor();
    assert.equal(await listLine.textContent(), LINE, label);
    await page.locator("#close-sidebar").click();
    // The connection is back: nobody touches the page.
    world.read = null;
    for (const route of world.held.splice(0))
      await route.continue().catch(() => {}); // The page may have ended this read at its own limit.
    await chatLine.waitFor({ state: "hidden" });
    await listLine.waitFor({ state: "hidden" });
    await buttonsAre(page, card.buttons, true);
    assert.equal(await error.isHidden(), true, `${label}: nothing is left behind`);
  }

  const button = page.locator("#messages").getByRole("button", { name: card.answer, exact: true });
  for (const { name, fail } of LOST_ANSWERS) {
    const label = `${card.name}, ${name}`;
    world.answer = fail;
    await button.click();
    await error.waitFor();
    assert.match(await error.textContent(), /could not be confirmed.*look at this chat again/i, label);
    assert.doesNotMatch(await error.textContent(), /fetch|HTTP|gateway/i, label);
    world.answer = null;
    await buttonsAre(page, card.buttons, true);
  }
  await button.click();
  await card.done(page).waitFor();
  assert.equal(await error.isHidden(), true, `${card.name}: an answer that arrives leaves no error`);
  await context.close();
}

async function testConnection(browser, output, errors) {
  for (const card of CARDS) await checkCard(browser, output, errors, card);
}

module.exports = testConnection;

/** Run these checks on their own; the pictures of the lost state go to the output folder. */
async function main() {
  const { chromium } = require("playwright");
  const output = process.env.CODEX_CHAT_QA_DIR || path.join(os.tmpdir(), "codex-chat-qa");
  fs.mkdirSync(output, { recursive: true });
  const browser = await chromium.launch(
    process.env.CODEX_CHAT_BROWSER ? { channel: process.env.CODEX_CHAT_BROWSER } : {});
  try {
    const errors = [];
    await testConnection(browser, output, errors);
    assert.deepEqual(errors, []);
    console.log("PASS: a lost, a refused and a late read show one line and switch the answer buttons off, all comes back by itself, and a lost answer says that it could not be confirmed.");
  } finally {
    await browser.close();
  }
}
if (require.main === module) main().catch((error) => { console.error(error); process.exit(1); });
