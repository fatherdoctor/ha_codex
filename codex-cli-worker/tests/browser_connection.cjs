// The page says when it lost the connection: one line in the chat and in the list, the buttons of a permission card
// and of a question card off, and everything back without a tap. An answer that got lost says that it could not be
// confirmed. A message that the network drops says so in plain words and stays in the box. Run with tests/web_fixture.py serving the page; browser_smoke.cjs runs this file, and it also runs alone.
// Every chat and message here is invented.
const assert = require("node:assert/strict");
const path = require("node:path");
const fs = require("node:fs");
const os = require("node:os");
const { pngBuffer } = require("./browser_send_timeout.cjs");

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

const reset = (route) => route.abort("connectionreset");
const hold = (route, held) => { held.push(route); };
const DROPPED = [
  /connection dropped/i, /know whether it arrived/i, /text and files.*in the box/i, /send again when.*line goes away/i,
];
// What happens to a message in the box, and what the user sees. `send` and `read` are how the requests go wrong, `says`
// is what the error line tells (null: it stays hidden), and `line` is whether the connection line shows. The reads of a
// reset send are held, so that only the send itself can bring the line at once. `times` is how often it fails in a row.
const EVENTS = [
  { name: "a text send is reset, twice", send: reset, read: hold, says: DROPPED, line: true, times: 2 },
  { name: "a send with a picture is reset, twice", picture: true, send: reset, read: hold, says: DROPPED, line: true, times: 2 },
  { name: "a send hangs past the limit", send: hold, read: null, line: false, times: 1,
    says: [/did not answer within 15 seconds/, /nobody knows whether it arrived/i] },
  { name: "a read fails while the worker is down", send: null, read: reset, says: null, line: true, times: 1 },
];

/** One event with a message in the box: what shows, what stays, and the one send after the connection is back. */
async function checkEvent(browser, output, errors, item) {
  const context = await browser.newContext({ viewport: { width: 1280, height: 900 } });
  const page = await context.newPage();
  page.on("pageerror", (error) => errors.push(error.message));
  const world = { read: null, send: null, heldReads: [], heldSends: [], sends: 0 };
  await page.route(/\/preview\/tasks(?:[/?]|$)/, (route) => {
    if (route.request().method() === "GET")
      return world.read ? world.read(route, world.heldReads) : route.continue();
    world.sends += 1;
    return world.send ? world.send(route, world.heldSends) : route.continue();
  });
  await page.goto("http://127.0.0.1:9137/preview/");
  await page.locator(".chat-row").first().waitFor({ state: "attached" });
  await page.evaluate(() => selectChat(null));
  const text = `A message on a weak network: ${item.name}.`;
  const picture = page.getByRole("button", { name: "Remove weak.png" });
  if (item.picture) {
    await page.locator("#file-input").setInputFiles({ name: "weak.png", mimeType: "image/png", buffer: pngBuffer() });
    await picture.waitFor();
  }
  await page.locator("#message").fill(text);
  const line = page.locator("#chat-connection");
  const error = page.locator("#error");
  const sendIsOn = () => page.waitForFunction(() => !document.querySelector("#send").disabled);
  /** The text and the picture are in the box, and the box can be used. */
  const boxIsWhole = async (when) => {
    assert.equal(await page.locator("#message").inputValue(), text, `${item.name}: the text, ${when}`);
    assert.equal(await page.locator("#message").isEditable(), true, `${item.name}: the box, ${when}`);
    assert.equal(await page.locator(".pending-file").count(), item.picture ? 1 : 0, `${item.name}: the files, ${when}`);
    if (item.picture) assert.equal(await picture.isVisible(), true, `${item.name}: the picture, ${when}`);
  };

  await sendIsOn();
  world.read = item.read;
  world.send = item.send;
  for (let time = 1; time <= item.times; time += 1) {
    const when = `failure ${time}`;
    if (item.send) {
      await sendIsOn();
      await page.locator("#send").click();
      await error.waitFor({ timeout: 30000 });
      // Read both at once: the line must come with the sentence, not with a later read.
      const shown = await page.evaluate(() => ({
        says: document.querySelector("#error").textContent, line: !document.querySelector("#chat-connection").hidden,
      }));
      for (const words of item.says) assert.match(shown.says, words, `${item.name}, ${when}`);
      assert.doesNotMatch(shown.says, /fetch|HTTP|TypeError/i, `${item.name}, ${when}`);
      assert.equal(shown.line, item.line, `${item.name}: the connection line, ${when}`);
    } else {
      await page.evaluate(() => { polls.refresh.run(); });
      await line.waitFor();
      assert.equal(await error.isHidden(), true, `${item.name}: the line is the only message`);
    }
    await boxIsWhole(when);
    assert.equal(world.sends, item.send ? time : 0, `${item.name}: sends after ${when}`);
  }
  await page.screenshot({
    path: path.join(output, `connection-${item.name.replace(/[^a-z]+/g, "-")}.png`), animations: "disabled",
  });

  if (item.send === reset) {
    // While the connection is still down, the page reads again without retrying the send.
    await page.waitForRequest((request) => request.method() === "GET" && request.url().includes("/preview/tasks?"));
    assert.equal(world.sends, item.times, `${item.name}: a reconnect read retried the send`);
  }

  // The connection is back: nobody touches the page, and the repeating reads take the line away.
  const failed = item.send ? item.times : 0;
  world.read = world.send = null;
  for (const route of world.heldReads.splice(0))
    await route.continue().catch(() => {}); // The page may have ended this read at its own limit.
  await line.waitFor({ state: "hidden" });
  await page.waitForTimeout(3500); // Longer than one round of the repeating reads.
  assert.equal(world.sends, failed, `${item.name}: the page sent something by itself`);
  await boxIsWhole("after the connection is back");
  await sendIsOn();
  await page.locator("#send").click();
  await page.locator("#messages").getByText(`Preview response: ${text}`, { exact: true }).waitFor();
  assert.equal(world.sends, failed + 1, `${item.name}: the next send did not go exactly once`);
  assert.equal(await error.isHidden(), true, `${item.name}: a message that arrives leaves no error`);
  await page.unrouteAll({ behavior: "ignoreErrors" });
  await context.close();
}

async function testConnection(browser, output, errors) {
  for (const card of CARDS) await checkCard(browser, output, errors, card);
  for (const item of EVENTS) await checkEvent(browser, output, errors, item);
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
    console.log("PASS: a lost, a refused and a late read show one line and switch the answer buttons off, all comes back by itself, and a lost answer says that it could not be confirmed; a dropped message says so in plain words with the line, stays in the box with its files, and goes once when it is sent again.");
  } finally {
    await browser.close();
  }
}
if (require.main === module) main().catch((error) => { console.error(error); process.exit(1); });
