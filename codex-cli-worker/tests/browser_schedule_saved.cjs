// Run with web_fixture.py on port 9137 and CODEX_FIXTURE_TERMINAL=on.
// Pass "core" to check the Read only behavior without Playwright.
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");

const PAGE = "http://127.0.0.1:9137/preview/";
// What a saved schedule looks like in the answers of the browser check, so its row can be opened from Settings.
const ROW = {id: "invented", name: "Invented check", prompt: "Report the invented sensor.", mode: "default",
  model: null, chat_id: "", author: "owner", approved: true, enabled: true, revision: "r1",
  spec: {kind: "interval", seconds: 3600}, next_due: null};

/**
 * One element of a stubbed page: plain fields, the few methods the page code calls, and the properties the schedule
 * editor reads. `id` joins the page's registry, so an element the page makes and then names is the element a lookup
 * by that name returns. `selectedOptions` answers from `value`, and falls back to the first option the way the
 * editor reads a select whose value matches nothing. `after` records the node placed behind it.
 */
function makeElement(tag, id, registry) {
  const element = {
    tagName: String(tag).toUpperCase(),
    textContent: "",
    innerHTML: "",
    className: "",
    hidden: false,
    value: "",
    disabled: false,
    checked: false,
    open: false,
    dataset: {},
    style: {},
    children: [],
    following: null,
    classList: {add() {}, remove() {}, toggle() { return false; }, contains: () => false},
    onclick: null, onchange: null, oninput: null, onsubmit: null,
    append(...nodes) { this.children.push(...nodes); },
    appendChild(node) { this.children.push(node); return node; },
    replaceChildren(...nodes) { this.children = [...nodes]; },
    addEventListener() {}, removeEventListener() {},
    setAttribute(name, value) { this[name] = value; },
    getAttribute(name) { return this[name] ?? null; },
    removeAttribute(name) { delete this[name]; },
    contains() { return false; },
    closest() { return null; },
    querySelector() { return makeElement("button", "", registry); },
    querySelectorAll() { return []; },
    reset() {}, focus() {},
    showModal() { this.open = true; },
    close() { this.open = false; },
    after(node) { this.following = node; },
  };
  Object.defineProperty(element, "id", {
    get() { return this._id || ""; },
    set(value) { this._id = value; if (!registry.has(value)) registry.set(value, element); },
  });
  Object.defineProperty(element, "selectedOptions", {
    get() {
      const found = this.children.filter((option) => option.value === this.value);
      return found.length ? found : this.children.slice(0, 1);
    },
  });
  if (id) element.id = id;
  return element;
}

/**
 * Load the real schedules.js in node:vm against a stubbed page: the globals it calls from the other files of the
 * page (api, state, chatById, and the three notices) stand in for the files that own them, and the elements are the
 * ones above. The four choices under "When?" come back by name, as the page's markup answers them.
 * The worker answers the schedules it is given, a chat by the title it holds, and holds the answer for a chat it
 * does not hold until the check lets it through, so the editor can be read while that title is still being asked for.
 */
function loadSchedules() {
  const assets = path.join(__dirname, "..", "web", "assets");
  const registry = new Map();
  const el = (id) => {
    if (!registry.has(id)) registry.set(id, makeElement("div", id, registry));
    return registry.get(id);
  };
  const when = ["daily", "weekdays", "weekly", "once"].map((value) => {
    const choice = makeElement("input", "", registry);
    choice.value = value;
    return choice;
  });
  const listeners = new Map();
  const document = {
    hidden: false,
    body: {dataset: {}},
    getElementById: el,
    createElement: (tag) => makeElement(tag, "", registry),
    createElementNS: (_namespace, tag) => makeElement(tag, "", registry),
    createTextNode: (text) => ({textContent: String(text)}),
    getElementsByName: (name) => (name === "schedule-when" ? when : []),
    addEventListener(type, fn) {
      if (!listeners.has(type)) listeners.set(type, []);
      listeners.get(type).push(fn);
    },
    removeEventListener() {},
    dispatchEvent(event) {
      for (const fn of [...(listeners.get(event.type) || [])]) fn(event);
      return true;
    },
  };
  const state = {
    id: "c-open", task: {task_id: "c-open", permission_mode: "default"}, chats: [],
    catalog: {models: []}, permissionModes: new Map(),
  };
  // What the worker answers, every request the page code sent, and the answers held back for a chat it lost.
  const asked = [];
  const held = [];
  const worker = {timezone: "America/Chicago", schedules: [], runs: [], chats: {"c-open": "The open chat"}};
  const api = async (url, body, method) => {
    const request = {url: String(url), body, method: method || "GET"};
    asked.push(request);
    if (request.url.startsWith("schedules")) {
      if (request.method === "GET") return {ok: true, timezone: worker.timezone, schedules: worker.schedules, runs: worker.runs};
      return {ok: true, schedule: {...(body || {}), id: "s-sent", approved: true, enabled: true, revision: "r2"}};
    }
    const id = request.url.replace(/^tasks\//, "");
    if (Object.hasOwn(worker.chats, id)) return {ok: true, task: {task_id: id, title: worker.chats[id], permission_mode: worker.modes?.[id], turns: [{message: "The first message."}]}};
    return new Promise((_resolve, reject) => held.push(() => {
      const error = new Error("This chat was not found.");
      error.status = 404;
      reject(error);
    }));
  };
  const context = vm.createContext({
    console,
    document,
    state,
    api,
    chatById: (id) => state.chats.find((chat) => chat.task_id === id),
    noteAttention() {},
    setSectionStatus() {},
    showError(error) { asked.push({showError: String(error?.message || error)}); },
    selectChat: async (id) => { state.id = id; },
    sidebar(open) { el("scrim").hidden = !open; },
    Event: class {
      constructor(type, init = {}) { this.type = type; this.detail = init.detail; this.defaultPrevented = false; }
      preventDefault() { this.defaultPrevented = true; }
    },
    CustomEvent: class {
      constructor(type, init = {}) { this.type = type; this.detail = init.detail; }
    },
    MutationObserver: class { observe() {} disconnect() {} },
    // The page reads the schedules once a minute; a check has no minute to wait for.
    setTimeout: () => 0, clearTimeout() {}, setInterval: () => 0, clearInterval() {},
  });
  vm.runInContext(fs.readFileSync(path.join(assets, "schedules.js"), "utf8"), context, {filename: "schedules.js"});
  return {el, state, worker, asked, held, document};
}

/** Let the requests and the promise chains of the page code finish. */
const settle = async () => { for (let index = 0; index < 8; index++) await new Promise((done) => setImmediate(done)); };

async function checkSchedulesInNode() {
  const {el, state, worker, held, document} = loadSchedules();
  const note = el("schedule-mode-note");
  worker.chats["c-unseen"] = "An unseen chat";
  worker.modes = {"c-unseen": "read-only"};
  state.permissionModes.set("c-gone", "read-only");

  for (const [label, id, chatMode, runInChat, mode, fullAccess, shown] of [
    ["Read only chat", "c-open", "read-only", true, "default", "off", true],
    ["Approve for me", "c-open", "read-only", true, "auto-review", "off", false],
    ["Read only run", "c-open", "read-only", true, "read-only", "off", false],
    ["Ask for approval chat", "c-open", "default", true, "default", "off", false],
    ["new chat each run", "c-open", "read-only", false, "default", "off", false],
    ["Full access disabled", "c-open", "read-only", true, "full-access", "off", true],
    ["Full access enabled", "c-open", "read-only", true, "full-access", "on", false],
    ["unopened Read only chat", "c-unseen", "default", true, "default", "off", true],
    ["deleted chat", "c-gone", "default", true, "default", "off", false],
  ]) {
    state.task.permission_mode = chatMode;
    document.body.dataset.fullAccess = fullAccess;
    worker.schedules = [{...ROW, chat_id: id, mode}];
    document.dispatchEvent({type: "thread-action", detail: {action: "schedule", id}});
    await settle();
    for (const release of held.splice(0)) release();
    await settle();
    if (!runInChat) {
      el("schedule-chat").value = "";
      el("schedule-chat").onchange();
    }
    assert.equal(note.hidden, !shown, label);
    if (shown) assert.ok(note.textContent.trim(), label);
  }
}

async function testScheduleSaved(browser) {
  const errors = [];
  for (const width of [390, 1280]) {
    const page = await browser.newPage({viewport: {width, height: 844}});
    page.on("pageerror", (error) => errors.push(error.message));
    // The schedules routes are answered here: no schedule of the fixture is touched, and each save is counted.
    // What the editor sent is kept as the saved schedule, so Settings has a row whose Edit opens the editor.
    let saved = 0, rows = [];
    await page.route("**/schedules**", (route) => {
      const request = route.request();
      if (/assets\//.test(request.url())) return route.continue();
      if (request.method() === "GET") return route.fulfill({json: {ok: true, timezone: "America/Chicago", schedules: rows, runs: []}});
      const sent = request.postDataJSON() || {};
      const row = rows.find((item) => item.id === sent.id) || ROW;
      saved++;
      rows = [{...row, ...sent, id: row.id, approved: true, enabled: true, revision: `r${saved}`}];
      return route.fulfill({json: {ok: true, schedule: {...rows[0]}}});
    });
    await page.goto(PAGE);
    await page.waitForFunction(() => typeof state !== "undefined" && document.querySelector(".chat-row"));
    // Use a completed fixture chat with a prompt to schedule.
    const chatId = await page.evaluate(async () => {
      const {tasks} = await api("tasks?summary=true");
      return tasks.find((task) => task.status === "completed")?.task_id;
    });
    assert.ok(chatId, `${width}: the fixture has a finished chat`);
    const editor = page.locator("#schedule-dialog");
    const form = editor.locator("form");
    const close = editor.getByRole("button", {name: "Close", exact: true});
    const settings = page.locator("#settings");
    const conversations = page.getByRole("button", {name: "Open conversations", exact: true});
    const openList = async () => {
      if (await conversations.isVisible() &&
          !(await page.evaluate(() => document.body.classList.contains("sidebar-open")))) {
        await conversations.click();
      }
    };
    const openFromRow = async () => {
      await openList();
      const menu = page.locator(`[data-menu-for="${chatId}"]`);
      await page.locator(`.chat-row:has([data-menu-for="${chatId}"])`).hover();
      await menu.click();
      await page.locator("#chat-menu").getByRole("menuitem", {name: "Schedule", exact: true}).click();
    };
    /** Settings opens from the button at the foot of the list; on a phone the list slides over the chat first. */
    const openSettings = async () => {
      await openList();
      await page.getByRole("button", {name: "Open settings", exact: true}).click();
      await settings.waitFor({state: "visible"});
      // The sections of Settings start closed, and a section stays open once it was opened.
      const toggle = page.locator("#scheduled-work .settings-toggle");
      if (await toggle.getAttribute("aria-expanded") === "false") await toggle.click();
    };
    try {
      await page.evaluate((id) => selectChat(id), chatId);
      await page.waitForFunction((id) => state.task?.task_id === id, chatId);
      for (const [label, openEditor, dismiss, desktopOnly] of [
        ["chat open", openFromRow, () => close.click()],
        ["Terminal open", async () => {
          await openList();
          await page.locator("#terminal-row").click();
          await page.locator("#terminal-section").waitFor();
          await openFromRow();
        }, () => page.keyboard.press("Escape"), true],
        ["Settings open", async () => {
          await openSettings();
          await page.locator("#schedule-list").getByRole("button", {name: "Edit", exact: true}).click();
        }, null],
      ]) {
        // Terminal covers the conversation-list control on phones.
        if (desktopOnly && width < 700) continue;
        const before = saved;
        await openEditor();
        await form.waitFor({state: "visible"});
        await form.getByRole("button", {name: "Done", exact: true}).click();
        if (dismiss) {
          await close.waitFor();
          await form.waitFor({state: "hidden"});
          assert.equal(await editor.getByRole("button").count(), 1, label);
          assert.ok(await editor.getByRole("heading", {name: /saved/i}).isVisible(), label);
          assert.equal(await close.evaluate((button) => button === document.activeElement), true, label);
          await dismiss();
        } else {
          const result = settings.getByRole("status").filter({hasText: /saved/i});
          await result.waitFor();
        }
        await editor.waitFor({state: "hidden"});
        assert.equal(saved, before + 1, `${label}: one save`);
      }
      assert.deepEqual(errors, [], `${width}: no page error`);
    } finally {
      await page.close();
    }
  }
  console.log("browser_schedule_saved: PASS (390, 1280)");
}

module.exports = testScheduleSaved;

if (require.main === module) {
  const run = async () => {
    await checkSchedulesInNode();
    if (process.argv[2] === "core") {
      console.log("browser_schedule_saved: Read only checks passed");
      return;
    }
    const {chromium} = require("playwright");
    const browser = await chromium.launch({headless: true});
    try {
      await testScheduleSaved(browser);
    } finally {
      await browser.close();
    }
  };
  run().catch((error) => { console.error(error); process.exit(1); });
}
