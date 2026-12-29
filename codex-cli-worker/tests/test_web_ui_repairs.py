"""Regression tests for the web UI repairs."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import unittest

ROOT = Path(__file__).resolve().parents[1]
WEB = ROOT / "web"
ASSETS = WEB / "assets"

VM_HARNESS = r"""
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");

function makeElement(tag = "div", id = "") {
  const attrs = new Map();
  const classes = new Set();
  const listeners = new Map();
  const children = [];
  const el = {
    tagName: tag.toUpperCase(),
    id,
    hidden: false,
    disabled: false,
    open: false,
    value: "",
    textContent: "",
    innerHTML: "",
    title: "",
    checked: false,
    readOnly: false,
    scrollTop: 0,
    scrollHeight: 100,
    clientHeight: 100,
    offsetWidth: 100,
    offsetHeight: 100,
    offsetParent: {},
    parentElement: null,
    children,
    options: [],
    selectedOptions: [],
    elements: {},
    dataset: {},
    style: {
      _props: new Map(),
      setProperty(k, v) { this._props.set(k, v); },
      removeProperty(k) { this._props.delete(k); },
    },
    get className() { return [...classes].join(" "); },
    set className(v) {
      classes.clear();
      for (const n of String(v || "").split(/\s+/)) if (n) classes.add(n);
    },
    classList: {
      add(...names) { for (const n of names) classes.add(n); },
      remove(...names) { for (const n of names) classes.delete(n); },
      toggle(name, force) {
        if (force === undefined) {
          if (classes.has(name)) { classes.delete(name); return false; }
          classes.add(name); return true;
        }
        if (force) classes.add(name); else classes.delete(name);
        return Boolean(force);
      },
      contains(name) { return classes.has(name); },
    },
    setAttribute(k, v) { attrs.set(k, String(v)); },
    getAttribute(k) { return attrs.has(k) ? attrs.get(k) : null; },
    removeAttribute(k) { attrs.delete(k); },
    toggleAttribute(k, force) {
      const next = force === undefined ? !attrs.has(k) : Boolean(force);
      if (next) attrs.set(k, ""); else attrs.delete(k);
      if (k === "disabled") el.disabled = next;
      return next;
    },
    addEventListener(type, fn) {
      if (!listeners.has(type)) listeners.set(type, []);
      listeners.get(type).push(fn);
    },
    removeEventListener(type, fn) {
      const list = listeners.get(type);
      if (!list) return;
      const idx = list.indexOf(fn);
      if (idx >= 0) list.splice(idx, 1);
    },
    dispatchEvent(event) {
      event.target ??= el;
      for (const fn of [...(listeners.get(event.type) || [])]) fn(event);
      return !event.defaultPrevented;
    },
    append(...nodes) {
      for (const n of nodes) {
        if (n && typeof n === "object") { n.parentElement = el; children.push(n); }
        else children.push({ textContent: String(n), children: [] });
      }
    },
    prepend(...nodes) {
      for (const n of [...nodes].reverse()) {
        if (n && typeof n === "object") { n.parentElement = el; children.unshift(n); }
      }
    },
    before() {},
    after() {},
    insertBefore(n) { el.append(n); },
    replaceChildren(...nodes) { children.length = 0; el.append(...nodes); },
    remove() { el.parentElement = null; },
    contains(other) {
      if (other === el) return true;
      return children.some((c) => c === other || c.contains?.(other));
    },
    closest() { return null; },
    matches() { return false; },
    focus() { el._focused = true; },
    select() {},
    click() { el.onclick?.({ target: el, preventDefault() {}, stopPropagation() {} }); },
    show() { el.open = true; },
    showModal() { el.open = true; for (const fn of el._attrObservers || []) fn(); },
    close() { el.open = false; for (const fn of el._attrObservers || []) fn(); el.dispatchEvent({ type: "close", target: el }); },
    reset() {},
    requestSubmit() {},
    getBoundingClientRect() { return { left: 0, top: 0, right: 100, bottom: 100, width: 100, height: 100 }; },
    getContext() { return { fillStyle: "#000000", drawImage() {} }; },
    querySelector(sel) { return el.querySelectorAll(sel)[0] || null; },
    querySelectorAll(sel) {
      const action = /^\[data-action="([^"]+)"\]$/.exec(sel);
      const cls = /^\.([A-Za-z0-9_-]+)$/.exec(sel);
      if (!action && !cls) return [];
      const out = [];
      const walk = (node) => {
        for (const c of node.children || []) {
          if (action && c.dataset?.action === action[1]) out.push(c);
          else if (cls && c.classList?.contains(cls[1])) out.push(c);
          walk(c);
        }
      };
      walk(el);
      return out;
    },
    get isConnected() { return true; },
    get firstElementChild() { return children[0] || null; },
    get childElementCount() { return children.length; },
  };
  return el;
}

function createDom(ids = []) {
  const byId = new Map();
  const docListeners = new Map();
  const storage = new Map();
  const revokedUrls = [];
  let urlCounter = 0;
  const getEl = (id) => {
    if (!byId.has(id)) {
      const el = makeElement("div", id);
      el.parentElement = makeElement("div");
      byId.set(id, el);
    }
    return byId.get(id);
  };
  for (const id of ids) getEl(id);
  const body = makeElement("body");
  const documentElement = makeElement("html");
  documentElement.hasAttribute = () => false;
  const doc = {
    hidden: false,
    body,
    documentElement,
    activeElement: body,
    cookie: "",
    getElementById: getEl,
    createElement: (tag) => makeElement(tag),
    createElementNS: (_ns, tag) => makeElement(tag),
    createTextNode: (text) => ({ textContent: String(text), children: [] }),
    createRange: () => ({ selectNodeContents() {} }),
    querySelector: (sel) => {
      if (sel.startsWith("#")) return getEl(sel.slice(1));
      if (sel === "main" || sel === ".app") return makeElement("div");
      return null;
    },
    querySelectorAll: () => [],
    getElementsByName: () => [],
    addEventListener(type, fn, capture = false) {
      const key = `${type}:${Boolean(capture)}`;
      if (!docListeners.has(key)) docListeners.set(key, []);
      docListeners.get(key).push(fn);
    },
    removeEventListener(type, fn, capture = false) {
      const key = `${type}:${Boolean(capture)}`;
      const list = docListeners.get(key);
      if (!list) return;
      const idx = list.indexOf(fn);
      if (idx >= 0) list.splice(idx, 1);
    },
    dispatchEvent(event) {
      event.target ??= doc;
      for (const capture of [true, false]) {
        const key = `${event.type}:${capture}`;
        for (const fn of [...(docListeners.get(key) || [])]) fn(event);
      }
      return !event.defaultPrevented;
    },
  };
  const ctx = vm.createContext({
    console,
    URL: class extends URL {
      static createObjectURL() { return `blob:test-${++urlCounter}`; }
      static revokeObjectURL(u) { if (u) revokedUrls.push(u); }
    },
    CSS: { escape: (s) => String(s) },
    Option: function(label, value) { return { label, value }; },
    Event: class { constructor(type, init = {}) { this.type = type; this.cancelable = Boolean(init.cancelable); this.defaultPrevented = false; } preventDefault() { this.defaultPrevented = true; } },
    CustomEvent: class { constructor(type, init = {}) { this.type = type; this.detail = init.detail; } },
    ResizeObserver: class { observe() {} disconnect() {} },
    MutationObserver: class {
      constructor(fn) { this._fn = fn; }
      observe(target) {
        if (!target) return;
        target._attrObservers ||= [];
        target._attrObservers.push(this._fn);
      }
      disconnect() {}
    },
    AbortController,
    Intl,
    document: doc,
    location: { href: "http://localhost/", protocol: "http:", reload() {} },
    navigator: { userAgent: "node-test" },
    localStorage: {
      getItem: (k) => (storage.has(k) ? storage.get(k) : null),
      setItem: (k, v) => storage.set(k, String(v)),
      removeItem: (k) => storage.delete(k),
    },
    sessionStorage: {
      _m: new Map(),
      getItem(k) { return this._m.has(k) ? this._m.get(k) : null; },
      setItem(k, v) { this._m.set(k, String(v)); },
      removeItem(k) { this._m.delete(k); },
    },
    matchMedia: () => ({ matches: false, addEventListener() {} }),
    getComputedStyle: () => ({ visibility: "visible", getPropertyValue: () => "" }),
    getSelection: () => ({ rangeCount: 0, isCollapsed: true, removeAllRanges() {}, addRange() {} }),
    fetch: async () => ({ status: 200, ok: true, json: async () => ({ ok: true, defaults: { reasoning_effort: "medium" }, models: [] }), clone() { return { arrayBuffer: async () => new ArrayBuffer(0) }; } }),
    setTimeout: () => 1,
    clearTimeout: () => {},
    setInterval: () => 1,
    clearInterval: () => {},
    performance: { now: () => 1000 },
    innerWidth: 1280,
    innerHeight: 800,
    _docListeners: docListeners,
    _revokedUrls: revokedUrls,
    _storage: storage,
    _makeElement: makeElement,
    _flush: () => new Promise((r) => setTimeout(r, 10)),
  });
  const winListeners = new Map();
  ctx.addEventListener = (type, fn) => {
    if (!winListeners.has(type)) winListeners.set(type, []);
    winListeners.get(type).push(fn);
  };
  ctx.removeEventListener = (type, fn) => {
    const list = winListeners.get(type);
    if (!list) return;
    const idx = list.indexOf(fn);
    if (idx >= 0) list.splice(idx, 1);
  };
  ctx.dispatchEvent = (event) => {
    for (const fn of [...(winListeners.get(event.type) || [])]) fn(event);
    return true;
  };
  ctx.window = ctx;
  ctx.parent = ctx;
  ctx.globalThis = ctx;
  return ctx;
}

function loadAssets(ctx, names) {
  const dir = process.env.WEB_ASSETS_DIR;
  for (const name of names) {
    const code = fs.readFileSync(path.join(dir, name), "utf8");
    vm.runInContext(code, ctx, { filename: name });
  }
}
"""


def run_js(script: str) -> dict:
    """Run a Node script with the VM harness and return parsed JSON stdout."""
    full = VM_HARNESS + "\n" + script
    proc = subprocess.run(
        ["node", "-e", full],
        capture_output=True,
        text=True,
        env={"PATH": os.environ["PATH"], "WEB_ASSETS_DIR": str(ASSETS)},
        check=False,
    )
    if proc.returncode != 0:
        raise AssertionError(f"node exited {proc.returncode}:\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}")
    return json.loads(proc.stdout)


@unittest.skipUnless(shutil.which("node"), "node is not installed here")
class WebRepairTests(unittest.TestCase):
    def test_chat_menu_and_slash_idle_check_target_chat_queue(self):
        result = run_js(r"""
const ctx = createDom();
const panel = ctx.document.getElementById("chat-menu");
for (const action of ["pin", "rename", "share", "schedule", "select", "delete", "archive"]) {
  const btn = ctx._makeElement("button");
  btn.dataset.action = action;
  panel.append(btn);
}
loadAssets(ctx, ["vendor/marked.umd.js", "markdown.js", "chat-core.js", "chat-connection.js", "chat-thread.js", "chat-activity.js", "chat-settings.js", "chat-connections.js", "chat-compose.js", "chat-commands.js", "chat-select.js", "chat-unread.js", "chat-shell.js"]);
vm.runInContext(`
  chatBatch.listPending = false;
  state.id = "open-chat";
  state.task = { task_id: "open-chat", status: "completed", queued_message: { queue_id: "q1" } };
  state.chats = [
    { task_id: "open-chat", status: "completed", title: "Open" },
    { task_id: "idle-chat", status: "completed", title: "Idle" },
    { task_id: "queued-chat", status: "completed", title: "Queued" },
  ];
  state.queue = [{ task_id: "queued-chat", queue_id: "q2" }];
  openChatMenu("idle-chat");
  const idleArchiveDisabled = $("chat-menu").querySelector('[data-action="archive"]').disabled;
  const idleDeleteDisabled = $("chat-menu").querySelector('[data-action="delete"]').disabled;
  closeChatMenu();

  // Switch open chat to idle; now open menu for queued-chat (which is queued in state.queue).
  state.task = { task_id: "open-chat", status: "completed", queued_message: null };
  openChatMenu("queued-chat");
  const queuedArchiveDisabled = $("chat-menu").querySelector('[data-action="archive"]').disabled;
  const queuedDeleteDisabled = $("chat-menu").querySelector('[data-action="delete"]').disabled;
  closeChatMenu();

  // Slash chatIdle() when state.task has not loaded yet, but state.queue has a message for state.id.
  state.id = "queued-chat";
  state.task = null;
  const idleWhileQueuedInList = chatIdle();
  globalThis.__out = { idleArchiveDisabled, idleDeleteDisabled, queuedArchiveDisabled, queuedDeleteDisabled, idleWhileQueuedInList };
`, ctx);
console.log(JSON.stringify(ctx.__out));
""")
        self.assertFalse(result["idleArchiveDisabled"])
        self.assertFalse(result["idleDeleteDisabled"])
        self.assertTrue(result["queuedArchiveDisabled"])
        self.assertTrue(result["queuedDeleteDisabled"])
        self.assertFalse(result["idleWhileQueuedInList"])

    def test_select_chat_clears_retention_warning(self):
        result = run_js(r"""
const ctx = createDom(["retention-warning"]);
ctx.setAgentsHintWaiting = () => {};
loadAssets(ctx, ["vendor/marked.umd.js", "markdown.js", "chat-core.js", "chat-connection.js", "chat-thread.js", "chat-activity.js", "chat-settings.js", "chat-connections.js", "chat-compose.js", "chat-commands.js", "chat-select.js", "chat-unread.js", "chat-shell.js"]);
(async () => {
  await vm.runInContext(`
    (async () => {
      state.catalog = { default_model: "m1", models: [{ id: "m1", label: "M1", efforts: ["medium"] }], defaults: { reasoning_effort: "medium" } };
      state.id = "expiring-chat";
      state.task = {
        task_id: "expiring-chat",
        title: "Expiring",
        status: "completed",
        deletion_warning: { deletes_at: "2027-01-05T12:00:00Z" },
        turns: [],
      };
      renderTask(true);
      const beforeHidden = $("retention-warning").hidden;
      const beforeText = $("retention-warning").textContent;
      await selectChat(null);
      globalThis.__out = {
        beforeHidden,
        beforeText,
        afterHidden: $("retention-warning").hidden,
        afterText: $("retention-warning").textContent,
      };
    })()
  `, ctx);
  console.log(JSON.stringify(ctx.__out));
})();
""")
        self.assertFalse(result["beforeHidden"])
        self.assertIn("deleted", result["beforeText"])
        self.assertTrue(result["afterHidden"])
        self.assertEqual(result["afterText"], "")

    def test_forget_chat_revokes_draft_object_urls(self):
        result = run_js(r"""
const ctx = createDom();
loadAssets(ctx, ["vendor/marked.umd.js", "markdown.js", "chat-core.js", "chat-connection.js", "chat-thread.js", "chat-activity.js", "chat-settings.js", "chat-connections.js", "chat-compose.js", "chat-commands.js", "chat-select.js", "chat-unread.js", "chat-shell.js"]);
(async () => {
  await vm.runInContext(`
    (async () => {
      state.id = "chat-a";
      state.files = [{ id: "u1", name: "a.png", size: 10, url: "blob:draft-a" }];
      state.draftFiles.set("chat-b", [{ id: "u2", name: "b.png", size: 20, url: "blob:draft-b" }, { id: "u3", name: "doc.txt", size: 5, kind: "file", url: "" }]);
      await forgetChat("chat-b");
      await forgetChat("chat-a");
      globalThis.__out = { revoked: _revokedUrls };
    })()
  `, ctx);
  console.log(JSON.stringify(ctx.__out));
})();
""")
        self.assertEqual(sorted(result["revoked"]), ["blob:draft-a", "blob:draft-b"])

    def test_remote_actions_clear_connection_result_when_dialog_open(self):
        result = run_js(r"""
const ctx = createDom();
loadAssets(ctx, ["vendor/marked.umd.js", "markdown.js", "chat-core.js", "chat-connection.js", "chat-thread.js", "chat-activity.js", "chat-settings.js", "chat-connections.js", "chat-compose.js", "chat-commands.js", "chat-select.js", "chat-unread.js", "chat-shell.js", "studio.js"]);
(async () => {
  await vm.runInContext(`
    (async () => {
      const rc = { enabled: true, state: "ready", configured_name: "HA", machine_name: "HA", log: [] };
      fetch = async () => ({
        status: 200,
        ok: true,
        json: async () => ({ ok: true, remote_control: rc }),
        clone() { return { arrayBuffer: async () => new ArrayBuffer(0) }; },
      });
      $("connection-dialog").open = true;
      $("connection-result").textContent = "Previous error";
      await $("remote-control-start").onclick();
      const afterStart = $("connection-result").textContent;

      $("connection-result").textContent = "Retry error";
      const retryBtn = $("connection-content").children.find((node) => node.textContent === "Retry connection");
      await retryBtn.onclick();
      const afterRetry = $("connection-result").textContent;
      globalThis.__out = { afterStart, afterRetry };
    })()
  `, ctx);
  console.log(JSON.stringify(ctx.__out));
})();
""")
        self.assertEqual(result["afterStart"], "")
        self.assertEqual(result["afterRetry"], "")

    def test_refocus_after_press_cancels_on_pointercancel_and_ignores_control_click(self):
        result = run_js(r"""
const ctx = createDom();
loadAssets(ctx, ["vendor/marked.umd.js", "markdown.js", "chat-core.js", "chat-connection.js", "chat-thread.js", "chat-activity.js", "chat-settings.js", "chat-connections.js", "chat-compose.js"]);
vm.runInContext(`
  const picker = $("picker-button");
  const area = $("messages");
  const textarea = $("message");
  textarea.closest = (sel) => (sel.includes("textarea") ? textarea : null);

  // Case 1: pointerdown on messages, then touch scroll triggers pointercancel (no click), then later user clicks anywhere.
  picker._focused = false;
  refocusAfterPress({ target: area }, picker);
  document.dispatchEvent({ type: "pointercancel", target: area });
  document.dispatchEvent({ type: "click", target: area });
  const focusedAfterCancel = Boolean(picker._focused);

  // Case 2: pointerdown on messages, pointer moves onto textarea and releases (click lands on textarea).
  picker._focused = false;
  refocusAfterPress({ target: area }, picker);
  document.dispatchEvent({ type: "click", target: textarea });
  const focusedOnTextareaClick = Boolean(picker._focused);

  // Case 3: normal tap on non-interactive area still returns focus to picker.
  picker._focused = false;
  refocusAfterPress({ target: area }, picker);
  document.dispatchEvent({ type: "click", target: area });
  const focusedOnNormalClick = Boolean(picker._focused);

  globalThis.__out = { focusedAfterCancel, focusedOnTextareaClick, focusedOnNormalClick };
`, ctx);
console.log(JSON.stringify(ctx.__out));
""")
        self.assertFalse(result["focusedAfterCancel"])
        self.assertFalse(result["focusedOnTextareaClick"])
        self.assertTrue(result["focusedOnNormalClick"])

    def test_effective_effort_without_catalog_defaults(self):
        result = run_js(r"""
const ctx = createDom();
loadAssets(ctx, ["vendor/marked.umd.js", "markdown.js", "chat-core.js", "chat-connection.js", "chat-thread.js", "chat-activity.js", "chat-settings.js", "chat-connections.js", "chat-compose.js"]);
vm.runInContext(`
  state.catalog = { models: [{ id: "m1", label: "M1", efforts: ["low", "medium"] }] };
  globalThis.__out = { effort: effectiveEffort({ model: null, reasoning_effort: null, fast: null }) };
`, ctx);
console.log(JSON.stringify(ctx.__out));
""")
        self.assertEqual(result["effort"], "medium")

    def test_effective_effort_of_a_model_without_medium(self):
        result = run_js(r"""
const ctx = createDom();
loadAssets(ctx, ["vendor/marked.umd.js", "markdown.js", "chat-core.js", "chat-connection.js", "chat-thread.js", "chat-activity.js", "chat-settings.js", "chat-connections.js", "chat-compose.js"]);
vm.runInContext(`
  state.catalog = { defaults: { reasoning_effort: "medium" }, models: [
    { id: "m1", label: "M1", efforts: ["high", "max"] },
    { id: "m2", label: "M2", efforts: ["low", "medium"] },
  ] };
  globalThis.__out = {
    without: effectiveEffort({ model: "m1", reasoning_effort: "low", fast: null }),
    offered: effectiveEffort({ model: "m1", reasoning_effort: "max", fast: null }),
    medium: effectiveEffort({ model: "m2", reasoning_effort: "max", fast: null }),
  };
`, ctx);
console.log(JSON.stringify(ctx.__out));
""")
        self.assertEqual(result, {"without": "high", "offered": "max", "medium": "medium"})

    def test_unread_read_answers_preserves_entries_saved_before_since_init(self):
        result = run_js(r"""
const ctx1 = createDom(["messages"]);
loadAssets(ctx1, ["vendor/marked.umd.js", "markdown.js", "chat-core.js", "chat-connection.js", "chat-thread.js", "chat-activity.js", "chat-settings.js", "chat-connections.js", "chat-compose.js", "chat-commands.js", "chat-select.js", "chat-unread.js", "chat-shell.js"]);
const saved = vm.runInContext(`
  state.id = "c1";
  state.task = { task_id: "c1", status: "completed", updated_at: "2026-12-01T12:00:00Z", turns: [] };
  state.chats = [state.task];
  seeChat();
  localStorage.getItem(ANSWERS_STORE);
`, ctx1);

const ctx2 = createDom(["messages"]);
ctx2.localStorage.setItem("codex-unread-answers", saved);
loadAssets(ctx2, ["vendor/marked.umd.js", "markdown.js", "chat-core.js", "chat-connection.js", "chat-thread.js", "chat-activity.js", "chat-settings.js", "chat-connections.js", "chat-compose.js", "chat-commands.js", "chat-select.js", "chat-unread.js", "chat-shell.js"]);
const out = vm.runInContext(`
  readAnswers();
  ({ hasC1: answers.chats.has("c1"), unreadC1: answers.chats.get("c1")?.unread, since: answers.since });
`, ctx2);
console.log(JSON.stringify(out));
""")
        self.assertTrue(result["hasC1"])
        self.assertFalse(result["unreadC1"])
        self.assertIsNone(result["since"])

    def test_render_question_handles_null_answer_and_missing_options(self):
        result = run_js(r"""
const ctx = createDom();
loadAssets(ctx, ["vendor/marked.umd.js", "markdown.js", "chat-core.js", "chat-connection.js", "chat-thread.js"]);
vm.runInContext(`
  const card1 = renderQuestion({
    approval_id: "q1",
    kind: "question",
    question: "Confirm?",
    fields: [{ name: "note", label: "Note", type: "text" }],
    answer: null,
    status: "denied",
  }, "t1", "turn1", false);
  const card2 = renderQuestion({
    approval_id: "q2",
    kind: "question",
    question: "Name?",
    fields: [{ name: "note", label: "Note", type: "text" }],
    answer: { note: "hello" },
    status: "allowed",
  }, "t1", "turn1", false);
  globalThis.__out = {
    card1Count: card1.children.length,
    card2Texts: card2.children.map((c) => c.textContent),
  };
`, ctx);
console.log(JSON.stringify(ctx.__out));
""")
        self.assertGreaterEqual(result["card1Count"], 2)
        self.assertIn("Note: hello", result["card2Texts"])

    def test_chatgpt_signin_url_handles_malformed_url(self):
        result = run_js(r"""
const ctx = createDom();
loadAssets(ctx, ["vendor/marked.umd.js", "markdown.js", "chat-core.js", "chat-connection.js", "chat-thread.js", "chat-activity.js", "chat-settings.js"]);
vm.runInContext(`
  globalThis.__out = {
    bad: chatgptSignInUrl({ verification_url: "https://[invalid" }),
    http: chatgptSignInUrl({ verification_url: "http://example.com" }),
    good: chatgptSignInUrl({ verification_url: "https://chatgpt.com/device" }),
  };
`, ctx);
console.log(JSON.stringify(ctx.__out));
""")
        self.assertEqual(result["bad"], "")
        self.assertEqual(result["http"], "")
        self.assertEqual(result["good"], "https://chatgpt.com/device")

    def test_schedules_clears_cached_chat_titles_on_settings_close(self):
        result = run_js(r"""
const ctx = createDom(["schedule-dialog", "settings", "schedule-list", "schedule-runs", "schedule-timezone", "schedule-result"]);
loadAssets(ctx, ["vendor/marked.umd.js", "markdown.js", "chat-core.js", "chat-connection.js", "chat-thread.js", "chat-activity.js", "chat-settings.js", "chat-connections.js", "chat-compose.js", "chat-commands.js", "chat-select.js", "chat-unread.js", "chat-shell.js"]);
vm.runInContext(`
  globalThis.__deleted = false;
  const schedule = {
    id: "s1",
    name: "Morning check",
    approved: true,
    enabled: true,
    chat_id: "c-old",
    spec: { kind: "cron", expression: "0 7 * * *" },
    next_due: 1800000000,
  };
  fetch = async (url) => {
    if (String(url).startsWith("schedules")) {
      return {
        status: 200,
        ok: true,
        json: async () => ({ ok: true, timezone: "UTC", schedules: [schedule], runs: [] }),
        clone() { return { arrayBuffer: async () => new ArrayBuffer(0) }; },
      };
    }
    if (String(url) === "tasks/c-old") {
      return globalThis.__deleted
        ? { status: 404, ok: false, json: async () => ({ ok: false, error: "not found" }), clone() { return { arrayBuffer: async () => new ArrayBuffer(0) }; } }
        : { status: 200, ok: true, json: async () => ({ ok: true, task: { task_id: "c-old", title: "Old chat" } }), clone() { return { arrayBuffer: async () => new ArrayBuffer(0) }; } };
    }
    return { status: 200, ok: true, json: async () => ({ ok: true, defaults: { reasoning_effort: "medium" }, models: [] }), clone() { return { arrayBuffer: async () => new ArrayBuffer(0) }; } };
  };
`, ctx);
loadAssets(ctx, ["schedules.js"]);
(async () => {
  await vm.runInContext(`
    (async () => {
      $("settings").showModal();
      await _flush();
      const firstTexts = $("schedule-list").children[0].children.map((c) => c.textContent);
      $("settings").close();
      globalThis.__deleted = true;
      $("settings").showModal();
      await _flush();
      const secondTexts = $("schedule-list").children[0].children.map((c) => c.textContent);
      globalThis.__out = { firstTexts, secondTexts };
    })()
  `, ctx);
  console.log(JSON.stringify(ctx.__out));
})();
""")
        self.assertFalse(any("not found" in t for t in result["firstTexts"]))
        self.assertTrue(any("not found" in t for t in result["secondTexts"]))

    def test_dead_and_doubled_web_rules_and_code_removed(self):
        studio_css = (ASSETS / "studio.css").read_text(encoding="utf-8")
        accounts_css = (ASSETS / "chat-accounts.css").read_text(encoding="utf-8")
        studio_js = (ASSETS / "studio.js").read_text(encoding="utf-8")
        connections_js = (ASSETS / "chat-connections.js").read_text(encoding="utf-8")
        commands_js = (ASSETS / "chat-commands.js").read_text(encoding="utf-8")

        self.assertNotIn("#status-details", studio_css)
        self.assertNotIn("#remote-control-name", accounts_css)
        self.assertNotIn("lastRemoteState", studio_js)
        settings_click = connections_js.split('$("settings-button").onclick', 1)[1].split("};", 1)[0]
        self.assertNotIn('$("agents")', settings_click)
        self.assertNotIn('$("save-agents")', settings_click)
        self.assertIn("return openAccountItem(sectionId);", commands_js)

        result = run_js(r"""
const ctx = createDom();
loadAssets(ctx, ["vendor/marked.umd.js", "markdown.js", "chat-core.js", "chat-connection.js", "chat-thread.js", "chat-activity.js", "chat-settings.js", "chat-connections.js", "chat-compose.js", "chat-commands.js"]);
(async () => {
  let calledWith = null;
  ctx.openAccountItem = async (sectionId) => { calledWith = sectionId; };
  await ctx.openSettingsAt("text-size-section");
  console.log(JSON.stringify({ calledWith }));
})();
""")
        self.assertEqual(result["calledWith"], "text-size-section")

    def test_stale_comments_updated(self):
        core_js = (ASSETS / "chat-core.js").read_text(encoding="utf-8")
        chat_css = (ASSETS / "chat.css").read_text(encoding="utf-8")
        studio_js = (ASSETS / "studio.js").read_text(encoding="utf-8")

        self.assertNotIn("Build the small pin icon shown beside pinned chat titles.", core_js)
        self.assertNotIn("mark_remote_paused", core_js)
        self.assertNotIn("Remote Control is paused in this version", core_js)
        self.assertNotIn("Remote Control is paused in this version", chat_css)
        self.assertNotIn("(chat.js)", studio_js)


if __name__ == "__main__":
    unittest.main()
