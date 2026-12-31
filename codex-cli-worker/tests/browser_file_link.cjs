// Check that a link to a file Codex saved in the chat's files folder downloads it, against
// web_fixture.py. The fixture answers "Make two reports ..." with two links that share one name in
// different year folders, and links that must stay text. The card code is also checked in node
// without a browser or a fixture: "node browser_file_link.cjs core" loads the real page scripts and
// checks the cards; without the argument the browser check runs as well.
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");

// The desktop asks for the reports; the phone then reopens that chat as the last one used.
const SCREENS = [
  ["desktop", { width: 1440, height: 950 }, false],
  ["phone", { width: 390, height: 844 }, true],
];

// The two reports share one name. Each card shows the words the link wrote for itself and the year folder
// of its path, and downloads its own bytes under the file's own name.
const REPORTS = [
  { year: "2024", label: "The 2024 report", bytes: "PK\x03\x04 invented report for 2024" },
  { year: "2025", label: "The 2025 report", bytes: "PK\x03\x04 invented report for 2025" },
];

/**
 * Load the real page scripts that draw a download card in a small stubbed page (node:vm), without a
 * browser, a fixture or Playwright. Use the bundled parser and plain objects as elements.
 * Load the scripts in the order the card code needs, starting with chat-core.js before chat-thread.js, so fileCard and chatFileLinks see textNode and
 * offerAppSave and the load-time poll() registration sees poll; then chat-thread.js; then markdown.js,
 * with the __card export appended after all three. Returns the functions the browser check reaches
 * through the page.
 */
function loadCardCode() {
  const assets = path.join(__dirname, "..", "web", "assets");
  const makeElement = (tag) => ({
    tagName: String(tag).toUpperCase(),
    textContent: "",
    innerHTML: "",
    className: "",
    hidden: false,
    classList: { add() {}, remove() {}, toggle() { return false; }, contains: () => false },
    style: { setProperty() {}, removeProperty() {} },
    dataset: {},
    children: [],
    append(...nodes) { this.children.push(...nodes); },
    appendChild(node) { this.children.push(node); return node; },
    setAttribute(name, value) { this[name] = value; },
    getAttribute(name) { return this[name] ?? null; },
    removeAttribute(name) { delete this[name]; },
    addEventListener() {},
    removeEventListener() {},
    closest() { return null; },
    getContext: () => ({}),
    focus() {},
  });
  const context = vm.createContext({
    console,
    document: {
      documentElement: { hasAttribute: () => false, style: { setProperty() {}, removeProperty() {} }, dataset: {} },
      getElementById: () => makeElement("div"),
      createElement: (tag) => makeElement(tag),
      createElementNS: (_namespace, tag) => makeElement(tag),
      addEventListener() {},
      removeEventListener() {},
      activeElement: null,
    },
    navigator: { userAgent: "node-check" },
    window: {
      parent: {
        document: { querySelector: () => ({ hass: { callWS: () => new Promise(() => {}) } }) },
        location: { pathname: "/preview/" },
      },
      addEventListener() {},
      removeEventListener() {},
    },
    performance: { now: () => 0 },
    setTimeout,
    clearTimeout,
    AbortController,
    fetch: () => new Promise(() => {}),
    marked: require(path.join(assets, "vendor", "marked.umd.js")),
  });
  const load = (name, extra = "") =>
    vm.runInContext(fs.readFileSync(path.join(assets, name), "utf8") + extra, context, { filename: name });
  load("chat-core.js");
  load("chat-thread.js");
  load("markdown.js", "\n;globalThis.__card = { fileCard, chatFileLinks, markdownLinkLabel, markdownFileCard, renderMarkdown };");
  return context.__card;
}

/**
 * The download cards of the real page code, checked without a browser: the words a link or an image
 * writes for itself; markdownFileCard handing the address and those words to the page's fileLink, and
 * staying out of a link already inside one; and the page's own cards — two files that share one name
 * each read their path in the files folder and keep the link's words, a file with a name of its own
 * reads its bare name, a card whose link wrote no words carries no title, and the saved name and the
 * address stay the file's own in every case. Each of these turns red when the line that does it is
 * taken out or turned around.
 */
function checkCardsInNode() {
  const { fileCard, chatFileLinks, markdownLinkLabel, markdownFileCard, renderMarkdown } = loadCardCode();
  // 1. The words a link or an image writes for itself: the text of a link's label, an image's alt text.
  assert.equal(markdownLinkLabel({ type: "link", tokens: [{ type: "text", text: "The 2024 report" }] }),
    "The 2024 report");
  assert.equal(markdownLinkLabel({ type: "image", text: "  The picture  " }), "The picture");
  assert.equal(
    markdownLinkLabel({ type: "link", tokens: [
      { type: "strong", tokens: [{ type: "text", text: "Bold" }] }, { type: "text", text: " report" }] }),
    "Bold report",
  );
  // 2. markdownFileCard hands the address and the words to the fileLink, and returns nothing when the
  // link sits inside another link.
  const calls = [];
  const spy = (href, label) => { calls.push([href, label]); return null; };
  const token = { type: "link", href: "/f/2024/park visits.xlsx", tokens: [{ type: "text", text: "The 2024 report" }] };
  assert.equal(markdownFileCard(token, { closest: () => null }, spy), null);
  assert.deepEqual(calls, [["/f/2024/park visits.xlsx", "The 2024 report"]]);
  assert.equal(markdownFileCard(token, { closest: () => ({}) }, spy), null);
  assert.equal(calls.length, 1, "a link inside a link asked for a second card");
  // 3. The page's own cards: two files that share one name, beside one with a name of its own.
  const task = { task_id: "t1", chat_files: { folder: "/f/", files: [
    { path: "2024/park visits.xlsx", size: 29 },
    { path: "2025/park visits.xlsx", size: 29 },
    { path: "2025/other.xlsx", size: 5 },
  ] } };
  const links = chatFileLinks(task);
  for (const separator of ["\n", "<br>"]) {
    const message = renderMarkdown(`[Park${separator}visits](/f/2025/other.xlsx)`, "message", links);
    assert.match(message.children[0].children[0].textContent, /Park visits/);
  }
  const card = links("/f/2024/park visits.xlsx", "The 2024 report");
  assert.equal(card.textContent, "The 2024 report · 2024/park visits.xlsx · 1 KB ↓");
  assert.equal(card.title, "The 2024 report");
  assert.equal(card.download, "park visits.xlsx");
  assert.equal(card.href, "tasks/t1/files/2024/park%20visits.xlsx");
  const other = links("/f/2025/park visits.xlsx", "The 2025 report");
  assert.equal(other.textContent, "The 2025 report · 2025/park visits.xlsx · 1 KB ↓");
  assert.equal(other.download, "park visits.xlsx");
  const unique = links("/f/2025/other.xlsx", "The other");
  assert.equal(unique.textContent, "The other · other.xlsx · 1 KB ↓");
  assert.equal(unique.title, "The other");
  assert.equal(unique.href, "tasks/t1/files/2025/other.xlsx");
  const bare = links("/f/2025/park visits.xlsx");
  assert.equal(bare.title, undefined, "a card whose link wrote no words carries no title");
  // A link that wrote exactly the words the card shows gets no title of its own, so the guard's second
  // half (title !== label) is covered beside the first (a title that is there at all).
  const sameWords = links("/f/2025/other.xlsx", "other.xlsx");
  assert.equal(sameWords.textContent, "other.xlsx · 1 KB ↓");
  assert.equal(sameWords.title, undefined, "words equal to the label are not set as a title");
  // 4. fileCard on its own, as an uploaded attachment draws it: the bare name, and no title.
  const own = fileCard("notes.txt", 5, "tasks/t1/files/notes.txt");
  assert.equal(own.textContent, "notes.txt · 1 KB ↓");
  assert.equal(own.download, "notes.txt");
  assert.equal(own.title, undefined);
}

// Run the node check as soon as this file loads, whether it is run alone, run as "core", or required
// by browser_smoke.cjs. It needs no browser, no fixture and no Playwright, so a card mutation turns the
// load itself red even in an environment where the browser check below cannot start.
checkCardsInNode();

/** Send one message in a new chat and wait for the fixture's answer file cards. On a phone the list
 * drawer opens first, so the New chat button is there to press. */
async function askFor(page, prompt) {
  const conversations = page.getByRole("button", { name: "Open conversations", exact: true });
  if (await conversations.isVisible()) await conversations.click();
  await page.getByRole("button", { name: "New chat", exact: false }).click();
  await page.locator("#message").fill(prompt);
  await page.getByRole("button", { name: "Send message", exact: true }).click();
  await page.locator("#messages .answer .document-attachment").first().waitFor();
}

/**
 * The two linked reports show as two cards, each reading its year folder beside the shared name, so the cards can
 * be told apart; each downloads its own bytes under the file's own name, and the link's words stay with the card.
 * A chat with one file of a name shows the bare name instead. Links to a file outside the folder, a hidden file, a
 * missing file and a path that climbs out keep their label only; the worker refuses those paths and any other
 * chat's folder when asked directly. A file list that left an eligible file out of its cap gets the line that says
 * so and suggests the way out; a complete list gets none.
 */
async function testFileLink(browser, output, errors) {
  let chatId = "";
  for (const [name, viewport, touch] of SCREENS) {
    const context = await browser.newContext({
      viewport, hasTouch: touch, isMobile: touch, acceptDownloads: true,
    });
    const page = await context.newPage();
    page.on("pageerror", (error) => errors.push(error.message));
    if (chatId) await page.addInitScript((id) => localStorage.setItem("codex-last-chat", id), chatId);
    await page.goto("http://127.0.0.1:9137/preview/");
    await page.locator(".chat-row").first().waitFor({ state: "attached" });
    if (chatId) await page.locator("#messages .answer .document-attachment").first().waitFor();
    else await askFor(page, "Make two reports of park visits.");
    const answer = page.locator("#messages .answer").last();
    const cards = answer.locator(".document-attachment");
    // Two files with one name: the cards keep them apart, each showing the year folder of its path.
    assert.equal(await cards.count(), 2);
    for (const { year, label, bytes } of REPORTS) {
      const card = cards.filter({ hasText: year });
      assert.equal(await card.count(), 1, `one card shows ${year}`);
      assert.equal(await card.textContent(), `${label} · ${year}/park visits.xlsx · 1 KB ↓`);
      assert.equal(await card.getAttribute("title"), label);
      // The download name and the address stay the file's own.
      assert.equal(await card.getAttribute("download"), "park visits.xlsx");
      const href = await card.getAttribute("href");
      assert.match(href, new RegExp(`^tasks/[^/]+/files/${year}/park%20visits\\.xlsx$`));
      const [download] = await Promise.all([page.waitForEvent("download"), card.click()]);
      assert.equal(download.suggestedFilename(), "park visits.xlsx");
      assert.equal(fs.readFileSync(await download.path(), "latin1"), bytes);
    }
    // The other four links are text, not links.
    assert.equal(await answer.locator("a").count(), 2);
    assert.match(await answer.textContent(), /Not offered: secrets, hidden, missing and outside\./);
    const firstHref = await cards.first().getAttribute("href");
    const taskPath = firstHref.replace(/\/files\/.*$/, "");
    chatId = decodeURIComponent(taskPath.split("/")[1]);
    const statuses = await page.evaluate(async (base) => {
      const status = async (url) => (await fetch(url)).status;
      return [
        await status(`${base}/files/2024/park%20visits.xlsx`),
        await status(`${base}/files/2025/park%20visits.xlsx`),
        await status(`${base}/files/.notes.txt`),
        await status(`${base}/files/missing.xlsx`),
        await status(`${base}/files/2024/..%2F..%2Ftask.json`),
        await status(`${base}/files/%2E%2E/task.json`),
        await status("tasks/preview-01/files/2024/park%20visits.xlsx"),
      ];
    }, taskPath);
    assert.deepEqual(statuses, [200, 200, 404, 404, 404, 404, 404]);
    const headers = await page.evaluate(async (url) => {
      const response = await fetch(url);
      return [response.headers.get("content-type"), response.headers.get("content-disposition"),
        response.headers.get("x-content-type-options")];
    }, firstHref);
    assert.equal(headers[0], "application/octet-stream");
    assert.match(headers[1], /^attachment;/);
    assert.equal(headers[2], "nosniff");
    // The worker's list stops at its cap in order: a complete list shows no line, and one that left an eligible
    // file out says so and suggests asking Codex for a copy that sorts first in the files folder. The refresh
    // poll would read the chat again and turn the flag back, so it stops for this block.
    assert.equal(await page.locator("#messages .files-incomplete").count(), 0);
    await page.evaluate(() => {
      polls.refresh.stop();
      state.task.chat_files.complete = false;
      renderTask(true);
    });
    const incomplete = page.locator("#messages .files-incomplete");
    await incomplete.waitFor();
    assert.match(await incomplete.textContent(), /sorts first in the files folder/);
    assert.equal(await cards.count(), 2); // The listed files stay download cards beside the line.
    await page.screenshot({ path: path.join(output, `file-link-${name}.png`), animations: "disabled" });
    // A chat whose folder holds one file of a name: the card shows the link's words and the bare name, with
    // no path, and the workbook's own bytes download under its own name. The send reads the new chat itself, so the stopped
    // refresh poll above does not hold its answer back.
    await askFor(page, "Make a spreadsheet of park visits.");
    const single = page.locator("#messages .answer").last().locator(".document-attachment");
    assert.equal(await single.count(), 1);
    assert.equal(await single.textContent(), "Download the workbook · park visits.xlsx · 1 KB ↓");
    const [workbook] = await Promise.all([page.waitForEvent("download"), single.click()]);
    assert.equal(workbook.suggestedFilename(), "park visits.xlsx");
    assert.equal(fs.readFileSync(await workbook.path(), "latin1"), "PK\x03\x04 invented workbook");
    await context.close();
  }
}

module.exports = testFileLink;

if (require.main === module) {
  // checkCardsInNode already ran when this file loaded (see the call above), so it has run by the time
  // we get here. "node browser_file_link.cjs core" stops there, with no browser, fixture or Playwright;
  // without the argument the browser check runs too, which needs all three.
  const run = async () => {
    if (process.argv[2] === "core") {
      console.log("core: the cards of the real page code keep two files with one name apart");
      return;
    }
    const { chromium } = require("playwright");
    const browser = await chromium.launch();
    const errors = [];
    const output = process.env.CODEX_CHAT_QA_DIR || require("node:os").tmpdir();
    try {
      await testFileLink(browser, output, errors);
      assert.deepEqual(errors, []);
      console.log("browser_file_link PASS");
    } finally {
      await browser.close();
    }
  };
  run().catch((error) => {
    console.error(error);
    process.exit(1);
  });
}
