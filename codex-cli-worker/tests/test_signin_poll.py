"""One failed read on the sign-in code screen does not slow or stop the next one.

poll() in chat-core.js gives the delay rule a second argument, true when its read failed, so a failed read
tries again at the short step: the ChatGPT code screen no longer waits five minutes after one failed read,
and the Remote Control settings poll no longer ends. Each row of the table below runs the real poll in a node
VM page: the read is stubbed, the delay the poll asks for is captured, and a good read keeps its step.
"""
import shutil
import unittest

from test_web_ui_repairs import run_js  # The runner and the page harness stay in the first file.

# One row per case, in one table: the case name, the poll, whether the settings dialog is open, the read the
# stub answers with, one extra setup statement, and the delay the poll must ask for (None: no repeat).
CASES = (
    ("login-fails-with-a-code-waiting", "login", False, "fail()", "signinPage.auth = pending;", 3000),
    ("login-fails-while-signed-out", "login", False, "fail()", "signinPage.auth = signedOut;", 3000),
    ("login-fails-while-signed-in", "login", False, "fail()", "signinPage.auth = signedIn;", 3000),
    ("login-answers-with-a-code-waiting", "login", False, "pending", "", 3000),
    ("login-answers-signed-out", "login", False, "signedOut", "", 30000),
    ("login-answers-signed-in", "login", False, "signedIn", "", 300000),
    ("remote-fails-with-the-dialog-open", "remote", True, "fail()", "", 5000),
    ("remote-answers-with-remote-on", "remote", True, "rcOn", "", 5000),
    ("remote-answers-with-remote-off", "remote", True, "rcOff", "", 15000),
    ("remote-fails-with-the-dialog-closed", "remote", False, "fail()", "", None),
    ("remote-answers-with-the-dialog-closed", "remote", False, "rcOn", "", None),
)

ROWS = ",\n    ".join(
    '{ name: "%s", poll: "%s", open: %s, setup: () => { %s__read = %s; } }'
    % (name, poll, "true" if open_ else "false", extra, read)
    for name, poll, open_, read, extra, _ in CASES
)


@unittest.skipUnless(shutil.which("node"), "node is not installed here")
class SigninPollTests(unittest.TestCase):
    def test_a_failed_read_tries_again_at_the_short_step(self):
        result = run_js(r"""
const ctx = createDom();
loadAssets(ctx, ["vendor/marked.umd.js", "markdown.js", "chat-core.js", "chat-connection.js", "chat-thread.js", "chat-activity.js", "chat-helpers.js", "chat-settings.js", "chat-settings_parts.js", "chat-connections.js", "chat-connections_parts.js", "chat-compose.js"]);
vm.runInContext(`
  controls = () => {}; // The chat controls live in later files; the delay rules never need them.
  let asked; // The delay the poll last asked for through setTimeout; null from the rule schedules none.
  setTimeout = (fn, delay) => { asked = delay; return 1; };
  globalThis.__read = null; // What the stubbed api() answers with, or the error it throws.
  api = async (path) => {
    if (path === "auth/status" || path === "remote-control") {
      if (globalThis.__read instanceof Error) throw globalThis.__read;
      return { [path === "auth/status" ? "auth" : "remote_control"]: globalThis.__read };
    }
    if (path.startsWith("tasks")) return { total: 0, tasks: [] };
    throw new Error("unexpected read: " + path);
  };
  const fail = () => new Error("the read failed");
  const pending = { pending: true, status: "queued", user_code: "value", expires_in: 600,
    codex_login: { status_ok: false } };
  const signedOut = { status: "none", pending: false, codex_login: { status_ok: false } };
  const signedIn = { status: "ok", codex_login: { status_ok: true, message: "Signed in to ChatGPT." } };
  const rcOn = { enabled: true, state: "ready", machine_name: "Home", configured_name: "Home", log: [] };
  const rcOff = { enabled: false, state: "stopped", configured_name: "Home", log: [] };
  globalThis.__cases = [
    %s
  ];
  (async () => {
    const out = [];
    for (const item of globalThis.__cases) {
      asked = undefined;
      $("settings").open = item.open;
      item.setup();
      try { await polls[item.poll].run(); } catch (_) { /* A failure reaches the caller, as poll() says. */ }
      out.push({ name: item.name, delay: asked === undefined ? null : asked });
    }
    console.log(JSON.stringify(out));
  })()
`, ctx);
""" % ROWS)
        expected = {name: delay for name, _, _, _, _, delay in CASES}
        self.assertEqual({row["name"]: row["delay"] for row in result}, expected)


if __name__ == "__main__":
    unittest.main()