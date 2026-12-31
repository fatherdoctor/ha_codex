"""Web UI repair regressions split out of test_web_ui_repairs.py.

The chat menu, the retention warning, the draft object URLs and the connection dialog tests stay in that file; this
file holds the rest of them. It takes the node runner and the assets folder from there, so that no test runs twice
and no moved test changes.
"""
import shutil
import unittest

from test_web_ui_repairs import ASSETS, run_js  # The runner and the assets folder stay in the first file.


@unittest.skipUnless(shutil.which("node"), "node is not installed here")
class WebRepairMoreTests(unittest.TestCase):
    def test_refocus_after_press_cancels_on_pointercancel_and_ignores_control_click(self):
        result = run_js(r"""
const ctx = createDom();
loadAssets(ctx, ["vendor/marked.umd.js", "markdown.js", "chat-core.js", "chat-connection.js", "chat-thread.js", "chat-activity.js", "chat-helpers.js", "chat-settings.js", "chat-settings_parts.js", "chat-connections.js", "chat-connections_parts.js", "chat-compose.js"]);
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
loadAssets(ctx, ["vendor/marked.umd.js", "markdown.js", "chat-core.js", "chat-connection.js", "chat-thread.js", "chat-activity.js", "chat-helpers.js", "chat-settings.js", "chat-settings_parts.js", "chat-connections.js", "chat-connections_parts.js", "chat-compose.js"]);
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
loadAssets(ctx, ["vendor/marked.umd.js", "markdown.js", "chat-core.js", "chat-connection.js", "chat-thread.js", "chat-activity.js", "chat-helpers.js", "chat-settings.js", "chat-settings_parts.js", "chat-connections.js", "chat-connections_parts.js", "chat-compose.js"]);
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
loadAssets(ctx1, ["vendor/marked.umd.js", "markdown.js", "chat-core.js", "chat-connection.js", "chat-thread.js", "chat-activity.js", "chat-helpers.js", "chat-settings.js", "chat-settings_parts.js", "chat-connections.js", "chat-connections_parts.js", "chat-compose.js", "chat-commands.js", "chat-select.js", "chat-unread.js", "chat-shell.js"]);
const saved = vm.runInContext(`
  state.id = "c1";
  state.task = { task_id: "c1", status: "completed", updated_at: "2026-12-01T12:00:00Z", turns: [] };
  state.chats = [state.task];
  seeChat();
  localStorage.getItem(ANSWERS_STORE);
`, ctx1);

const ctx2 = createDom(["messages"]);
ctx2.localStorage.setItem("codex-unread-answers", saved);
loadAssets(ctx2, ["vendor/marked.umd.js", "markdown.js", "chat-core.js", "chat-connection.js", "chat-thread.js", "chat-activity.js", "chat-helpers.js", "chat-settings.js", "chat-settings_parts.js", "chat-connections.js", "chat-connections_parts.js", "chat-compose.js", "chat-commands.js", "chat-select.js", "chat-unread.js", "chat-shell.js"]);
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
loadAssets(ctx, ["vendor/marked.umd.js", "markdown.js", "chat-core.js", "chat-connection.js", "chat-thread.js", "chat-activity.js", "chat-helpers.js", "chat-settings.js", "chat-settings_parts.js"]);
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
loadAssets(ctx, ["vendor/marked.umd.js", "markdown.js", "chat-core.js", "chat-connection.js", "chat-thread.js", "chat-activity.js", "chat-helpers.js", "chat-settings.js", "chat-settings_parts.js", "chat-connections.js", "chat-connections_parts.js", "chat-compose.js", "chat-commands.js", "chat-select.js", "chat-unread.js", "chat-shell.js"]);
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
        connections_js = (ASSETS / "chat-connections_parts.js").read_text(encoding="utf-8")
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
loadAssets(ctx, ["vendor/marked.umd.js", "markdown.js", "chat-core.js", "chat-connection.js", "chat-thread.js", "chat-activity.js", "chat-helpers.js", "chat-settings.js", "chat-settings_parts.js", "chat-connections.js", "chat-connections_parts.js", "chat-compose.js", "chat-commands.js"]);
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
