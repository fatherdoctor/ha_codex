// Where the page says a schedule was saved, and what a chat set to Read only does to a run set to Ask for approval.
// The words of the save and the sentence under Permissions are checked against the real schedules.js in node:vm,
// with the page's own globals stubbed, so this needs no browser, no fixture and no Playwright:
//   node codex-cli-worker/tests/browser_schedule_saved.cjs core
// Without that argument the check runs in a browser against web_fixture.py as well, on phone and desktop widths.
// Every chat, schedule and name here is invented; no message is sent and no Home Assistant request is made.
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");

const SAVED = "Schedule saved and approved.";
// The words the editor shows under Permissions when a Read only chat narrows a run set to Ask for approval.
const NARROWS = /set to Read only/;
// The settings of a new chat the fixture starts with, kept by the browser check so it can put them back.
const NOTHING = {model: null, reasoning_effort: null, fast: null};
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

/**
 * The words of a save and the sentence under Permissions, against the real page code and without a browser.
 * Each of these turns red when the line that does it is taken out or turned around.
 */
async function checkSchedulesInNode() {
  const page = loadSchedules();
  const {el, state, worker, held, document} = page;
  const note = () => el("schedule-mode-note");
  /** Open the editor the way Schedule in a chat's menu does, and let the page finish opening it. */
  const openFor = async (id) => {
    document.dispatchEvent({type: "thread-action", detail: {action: "schedule", id}});
    await settle();
  };
  /** One schedule of a chat, saved and enabled, so the editor opens on it and its chat can be one the worker lost. */
  const ownSchedule = (id, chatId) => {
    worker.schedules = [{id, name: "Invented check", prompt: "Report the invented sensor.", mode: "default",
      model: null, chat_id: chatId, author: "owner", approved: true, enabled: true, revision: "r1",
      spec: {kind: "cron", expression: "0 7 * * *"}, next_due: null}];
  };
  const save = async () => {
    await el("schedule-form").onsubmit({preventDefault() {}});
    await settle();
  };
  /** The button of a row the Settings list holds, found by the words it shows. */
  const listButton = (label) => {
    const walk = (node) => {
      if (node.textContent === label && node.onclick) return node;
      for (const child of node.children || []) { const found = walk(child); if (found) return found; }
      return null;
    };
    const button = walk(el("schedule-list"));
    assert.ok(button, `the Settings list has a ${label} button`);
    return button;
  };

  // 1. The sentence stands behind Permissions, and follows the chat the run goes to and the mode of the run.
  state.task.permission_mode = "read-only";
  ownSchedule("s-open", "c-open");
  await openFor("c-open");
  assert.equal(el("schedule-mode").following === note(), true, "the sentence stands behind Permissions");
  // The editor says it as soon as it opens: this chat is Read only and its run is set to Ask for approval.
  assert.equal(note().hidden, false, "the sentence stands as the editor opens");
  assert.match(note().textContent, NARROWS, "as the editor opens");
  // One row each: the mode of the chat, the mode of the run, and whether the sentence is there.
  for (const [label, chat, chatIsReadonly, runMode, shown] of [
    ["a Read only chat, Ask for approval", "c-open", true, "default", true],
    ["a Read only chat, Approve for me for the run", "c-open", true, "auto-review", false],
    ["a Read only chat, Read only for the run", "c-open", true, "read-only", false],
    ["a chat that is not Read only, Ask for approval", "c-open", false, "default", false],
    ["a new chat each run, a Read only chat behind it", "", true, "default", false],
  ]) {
    state.task.permission_mode = chatIsReadonly ? "read-only" : "default";
    el("schedule-chat").value = chat;
    el("schedule-chat").onchange();
    el("schedule-mode").value = runMode;
    el("schedule-mode").onchange();
    assert.equal(note().hidden, !shown, `the sentence of ${label}`);
    if (shown) assert.match(note().textContent, NARROWS, label);
  }
  // Full access narrows like Ask for approval while its switch is off, and not while it is on.
  state.task.permission_mode = "read-only";
  el("schedule-chat").value = "c-open";
  el("schedule-mode").value = "full-access";
  for (const [setting, shown] of [["off", true], ["on", false]]) {
    document.body.dataset.fullAccess = setting;
    el("schedule-mode").onchange();
    assert.equal(note().hidden, !shown, `a run set to Full access while the switch is ${setting}`);
  }
  // A chat the page has not opened: its mode is asked of the worker.
  worker.chats["c-unseen"] = "An unseen chat";
  worker.modes = {"c-unseen": "read-only"};
  ownSchedule("s-unseen", "c-unseen");
  await openFor("c-unseen");
  assert.equal(note().hidden, false, "the sentence of a Read only chat the page has not opened");
  // The same choice moves the row of the editor that says where the answers come.
  el("schedule-chat").value = "";
  el("schedule-chat").onchange();
  assert.equal(el("schedule-answers").textContent, "Each run opens a new chat", "the row follows the choice");

  // 2. A chat the worker no longer has: its run opens a new chat, so the sentence goes even for Ask for approval.
  // The page holds Read only for that chat, and the editor says so while the title of the chat is still being asked.
  ownSchedule("s-gone", "c-gone");
  state.permissionModes.set("c-gone", "read-only");
  document.dispatchEvent({type: "thread-action", detail: {action: "schedule", id: "c-gone"}});
  await settle();
  assert.equal(note().hidden, false, "the sentence stands while the chat is still being looked for");
  for (const release of held.splice(0)) release();
  await settle();
  assert.equal(el("schedule-chat").selectedOptions[0].dataset.gone, "true", "the worker has no such chat");
  assert.equal(el("schedule-answers").textContent, "The next run opens a new chat", "the run of a chat that is gone");
  assert.equal(el("schedule-answers-note").textContent, "This chat was not found.");
  assert.equal(note().hidden, true, "a run that opens a new chat is not narrowed");

  // 3. The words of a save stand above the composer while Settings is closed, and not in the closed Settings.
  el("settings").open = false;
  el("notice").textContent = "Answer the question above first.";
  el("notice").hidden = false;
  el("schedule-result").textContent = "";
  // The list lies over the chat, as on a phone after Schedule in the menu of a list row.
  el("scrim").hidden = false;
  await save();
  assert.equal(el("scrim").hidden, true, "the list no longer covers the words");
  assert.equal(el("notice").textContent, `Answer the question above first. ${SAVED}`, "the save keeps the existing instruction");
  assert.equal(el("notice").hidden, false, "the line above the composer is shown");
  assert.equal(el("schedule-result").textContent, "", "nothing is written in the closed Settings");

  // 4. The message box draws its own line after every read of the chat, and then sends chat-view.
  el("notice").textContent = "";
  el("notice").hidden = true;
  document.dispatchEvent({type: "chat-view"});
  assert.equal(el("notice").textContent, SAVED, "the words stand after the message box drew its line");
  // Words of the message box itself are about the chat, and stay.
  el("notice").textContent = "Another chat is working.";
  document.dispatchEvent({type: "chat-view"});
  assert.equal(el("notice").textContent, `Another chat is working. ${SAVED}`, "the message box keeps its own words");
  document.dispatchEvent({type: "chat-view"});
  assert.equal(el("notice").textContent, `Another chat is working. ${SAVED}`, "the words are not repeated");
  // Another chat open: the words of a save belong to the chat they were made in.
  el("notice").textContent = "";
  el("notice").hidden = true;
  state.id = "c-other";
  document.dispatchEvent({type: "chat-view"});
  assert.equal(el("notice").textContent, "", "the words of another chat's save are not shown here");
  state.id = "c-open";

  // 5. Opening the editor again is done with the words of the last save.
  el("notice").textContent = "";
  el("notice").hidden = true;
  document.dispatchEvent({type: "chat-view"});
  assert.equal(el("notice").textContent, SAVED, "the words stand before the editor opens again");
  await openFor("c-open");
  assert.equal(el("notice").textContent, "", "the words are gone when the editor opens again");
  assert.equal(el("notice").hidden, true, "the line above the composer is the message box's again");

  // 6. A save made from Settings says it in the Settings list, and not above the composer. The list holds the
  // schedule of another chat, which the page knows to be Read only and the worker has.
  worker.chats["c-other"] = "The other chat";
  ownSchedule("s-other", "c-other");
  state.permissionModes.set("c-other", "read-only");
  el("notice").textContent = "The message box has its own words.";
  el("notice").hidden = false;
  el("schedule-mode").value = "read-only";
  el("settings").open = true;
  await save();
  assert.equal(el("schedule-result").textContent, SAVED, "Settings says it where it was");
  assert.equal(el("notice").textContent, "The message box has its own words.", "the composer says nothing");

  // 6b. The same schedule opened from Settings, so Runs in offers another chat: the sentence still names the chat
  // the runs go to, and the row above says the answers come to another chat.
  await listButton("Edit").onclick();
  await settle();
  assert.equal(el("schedule-chat").selectedOptions[0].textContent, "Another chat: The other chat",
    "Runs in offers the chat of the schedule");
  assert.equal(el("schedule-answers").textContent, "Answers come to another chat", "the row says another chat");
  assert.equal(note().hidden, false, "the sentence of another Read only chat");
  assert.match(note().textContent, NARROWS, "another Read only chat");
  assert.doesNotMatch(note().textContent, /This chat is set/, "the words are not of this chat");

  // 7. Each Done sent one schedule, carrying the mode the run was set to.
  const sent = page.asked.filter((request) => request.method === "POST" || request.method === "PATCH");
  assert.deepEqual(sent.map((request) => request.body.mode), ["default", "read-only"], "each Done sent the mode of the run");
}

// Run the node check as soon as this file loads, whether it is run alone, run as "core", or required by another
// check. It needs no browser, no fixture and no Playwright, so a change turns the load itself red even in an
// environment where the browser check below cannot start. A failure is reported here and marks the run red.
const nodeCheck = checkSchedulesInNode().then(() => null, (error) => {
  console.error(error);
  process.exitCode = 1;
  return error;
});

/**
 * The same promises in a browser against web_fixture.py, on a phone and on a desktop: a schedule saved from a
 * chat's menu says it above the composer, the one saved from Settings says it in the Scheduled runs part of
 * Settings, and the editor says when a Read only chat narrows a run set to Ask for approval.
 */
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
    if (!(await page.locator("#schedule-dialog").count())) {
      console.log(`browser_schedule_saved: ${width}: scheduled runs off, skipped`);
      await page.close();
      continue;
    }
    // A chat that has finished, so its Permissions button can be pressed; the fixture holds finished chats.
    const chatId = await page.evaluate(async () => {
      const {tasks} = await api("tasks?summary=true");
      return tasks.find((task) => task.status === "completed")?.task_id;
    });
    assert.ok(chatId, `${width}: the fixture has a finished chat`);
    const editor = page.locator("#schedule-dialog");
    const more = page.locator("#schedule-advanced");
    const note = page.locator("#schedule-mode-note");
    const composer = page.locator("#notice");
    const settings = page.locator("#settings");
    /** Send a request to the worker as the page does. */
    const worker = (url, body) => page.evaluate(([url, body]) => api(url, body), [url, body ?? undefined]);
    const before = await worker("chat-options");
    const wasMode = (await worker(`tasks/${chatId}`)).task.permission_mode || "default";
    /** Open the chat of this check and wait until its Permissions button can be pressed. */
    const openChat = async () => {
      await page.evaluate((id) => selectChat(id), chatId);
      await page.waitForFunction((id) => state.id === id && state.task?.task_id === id
        && !document.querySelector("#permission-button").disabled, chatId);
    };
    /** Set the open chat's mode with the page's own Permissions button, which uses the real route. */
    const setChatMode = async (mode) => {
      await openChat();
      await page.locator("#permission-button").click();
      await page.locator(`#permissions-dialog [data-mode="${mode}"]`).click();
      await page.waitForFunction((mode) => !document.querySelector("#permissions-dialog").open
        && !state.settingsBusy && state.task?.permission_mode === mode, mode);
    };
    /** Open the editor from the open chat's menu, as a person does. */
    const openFromChat = async () => {
      await page.locator(".title-menu:visible").click();
      await page.locator("#chat-menu").getByRole("menuitem", {name: "Schedule", exact: true}).click();
      await editor.waitFor({state: "visible"});
    };
    /** More options holds Permissions and the sentence under it, so open it. */
    const openMore = async () => {
      if (!(await more.evaluate((node) => node.open))) await more.locator("summary").click();
    };
    /** Settings opens from the button at the foot of the list; on a phone the list slides over the chat first. */
    const openSettings = async () => {
      const conversations = page.getByRole("button", {name: "Open conversations", exact: true});
      const open = await page.evaluate(() => document.body.classList.contains("sidebar-open"));
      if (await conversations.isVisible() && !open) await conversations.click();
      await page.getByRole("button", {name: "Open settings", exact: true}).click();
      await settings.waitFor({state: "visible"});
      // The sections of Settings start closed, and a section stays open once it was opened.
      const toggle = page.locator("#scheduled-work .settings-toggle");
      if (await toggle.getAttribute("aria-expanded") === "false") await toggle.click();
    };
    try {
      // What the editor says under Permissions for each chat mode and each mode of the run, in one table.
      for (const [label, mode, runIn, choice, shown] of [
        ["a Read only chat, Ask for approval", "read-only", "chat", "default", true],
        ["a Read only chat, Approve for me for the run", "read-only", "chat", "auto-review", false],
        ["a Read only chat, Read only for the run", "read-only", "chat", "read-only", false],
        ["a chat that is not Read only, Ask for approval", "default", "chat", "default", false],
        ["a Read only chat that a run opens anew", "read-only", "new", "default", false],
      ]) {
        await setChatMode(mode);
        await openFromChat();
        await openMore();
        if (runIn === "new") await page.locator("#schedule-chat").selectOption("");
        await page.locator("#schedule-mode").selectOption(choice);
        assert.equal(await note.isVisible(), shown, `${width}: ${label}`);
        if (shown) assert.match(await note.innerText(), NARROWS, `${width}: ${label}`);
        await page.locator("#schedule-save").click();
        await editor.waitFor({state: "hidden"});
      }
      assert.equal(saved, 5, `${width}: every Done sent one schedule`);

      // A chat's menu opened the editor, so the words of the save stand above the composer, not in closed Settings.
      await openFromChat();
      await page.locator("#schedule-save").click();
      await editor.waitFor({state: "hidden"});
      assert.equal(await composer.isVisible(), true, `${width}: the words are where the person is`);
      assert.equal(await composer.innerText(), SAVED, `${width}: the words are the page's own`);
      assert.equal(await page.locator("#schedule-result").textContent(), "", `${width}: nothing is written in closed Settings`);
      assert.equal(await settings.evaluate((node) => node.open), false, `${width}: Settings stays closed`);
      assert.equal(saved, 6, `${width}: the save from a chat sent one schedule too`);

      // The menu of a list row opens the editor too. On a phone that list lies over the chat and makes it inert.
      const conversations = page.getByRole("button", {name: "Open conversations", exact: true});
      if (await conversations.isVisible()) await conversations.click();
      await page.locator(`.chat-row:has([data-menu-for="${chatId}"])`).hover();
      await page.locator(`[data-menu-for="${chatId}"]`).click();
      await page.locator("#chat-menu").getByRole("menuitem", {name: "Schedule", exact: true}).click();
      await editor.waitFor({state: "visible"});
      await page.locator("#schedule-save").click();
      await editor.waitFor({state: "hidden"});
      assert.equal(await composer.innerText(), SAVED, `${width}: the words after a save from the list`);
      assert.equal(await page.evaluate(() => document.querySelector("main").inert), false, `${width}: nothing covers the words`);
      assert.equal(saved, 7, `${width}: the save from the list sent one schedule too`);

      // The same save made from Settings says it in the Scheduled runs part of Settings, and not above the composer.
      await openSettings();
      // The list is read while Settings opens, and the schedule of the last save is in it.
      await page.waitForFunction(() => document.querySelector("#schedule-list").children.length > 0);
      await page.locator("#schedule-list").getByRole("button", {name: "Edit", exact: true}).click();
      await editor.waitFor({state: "visible"});
      await page.locator("#schedule-save").click();
      await editor.waitFor({state: "hidden"});
      assert.notEqual(await composer.innerText(), SAVED, `${width}: the composer says nothing while Settings is open`);
      assert.equal(await page.locator("#schedule-result").innerText(), SAVED, `${width}: Settings says it where it was`);
      assert.equal(saved, 8, `${width}: the save from Settings sent one schedule too`);
      assert.deepEqual(errors, [], `${width}: no page error`);
    } finally {
      // Put the chat's mode and the choice for new chats back, as this check found them.
      await page.evaluate(async ([id, mode]) => { await api(`tasks/${id}/settings`, {permission_mode: mode}); },
        [chatId, wasMode]).catch(() => {});
      await worker("chat-options/new-chat", {
        chat_settings: before.new_chat_settings || NOTHING,
        permission_mode: before.new_chat_permission_mode,
      }).catch(() => {});
      await page.close();
    }
  }
  console.log("browser_schedule_saved: PASS (node, 390, 1280)");
}

module.exports = testScheduleSaved;

if (require.main === module) {
  // The node check ran when this file loaded, so it has run by the time we get here.
  // "node browser_schedule_saved.cjs core" waits for it and stops; without the argument the browser check runs as
  // well, which needs a browser, a fixture and Playwright.
  const run = async () => {
    if (await nodeCheck) { console.error("the node check of this file failed"); process.exit(1); }
    if (process.argv[2] === "core") {
      console.log("core: the words of a save and the sentence under Permissions follow the real page code");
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
