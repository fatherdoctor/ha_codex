"""The walk of tests/compat/first_day.py, in a real browser on a local stand-in for the Home Assistant pages.

The stand-in has the element names of the Home Assistant frontend and nothing else of it, so a pass here says that the
driver counts, stops and reports correctly. It says nothing about a real install. ci/first-day.yml runs this first.
"""

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import sys
import threading
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "tests" / "compat"))

import first_day  # noqa: E402
import lab as compat  # noqa: E402

try:
    from playwright.sync_api import sync_playwright
except ImportError:
    sync_playwright = None

SLUG = "a1b2c3d4_codex_cli_worker"
VERSION = "1.2.3"
FRAME = ('<section id="signin-page" data-step="1">'
         '<a class="signin-go" href="https://chatgpt.com/#settings/Security">Open</a></section>')
PAGE = """<!doctype html><nav></nav><main></main><script>
const {slug, name, stalled, automatic} = CONFIG;
let app = localStorage.app || "new";
const set = value => { app = localStorage.app = value; draw(); };
const go = path => { history.pushState({}, "", path); draw(); };
const add = (parent, tag, text, press) => {
  const item = parent.appendChild(document.createElement(tag));
  item.textContent = text;
  item.onclick = press;
  return item;
};
function draw() {
  const [nav, main] = ["nav", "main"].map(tag => document.querySelector(tag));
  nav.replaceChildren();
  main.replaceChildren();
  add(nav, "button", "Overview", () => go("/")).id = "sidebar-panel-home";
  if (localStorage.shown || (automatic && app !== "new"))
    add(nav, "button", name, () => go(`/app/${slug}`)).id = `sidebar-panel-${slug}`;
  const path = location.pathname;
  if (path.startsWith("/_my_redirect/"))
    add(add(main, "dialog-box", ""), "button", "Add", () => go("/config/apps/available"));
  else if (path === "/config/apps/available")
    add(main, "supervisor-apps-card-content", name, () => go(`/config/app/${slug}/info?store=true`));
  else if (path.startsWith("/config/app/")) {
    if (app === "new") return add(main, "button", "Install", () => set("stopped"));
    if (app === "stopped") add(main, "button", "Start", () => stalled || set("started"));
    else add(main, "button", "Open Web UI", () => go(`/app/${slug}`));
    add(main, "ha-list-item-switch", "Show in sidebar", () => { localStorage.shown = 1; draw(); });
  } else if (path.startsWith("/app/"))
    Object.assign(add(main, "iframe", ""), {title: name, src: "/frame"});
}
draw();
</script>"""

INSTALLED = {"repository": 2, "app": 1, "install": 1}
STARTED = {**INSTALLED, "start": 1, "sign-in": 1}
# What the stand-in does; then how the walk ends, its last completed stage, automatic visibility and the actions.
CASES = [
    ("hidden in the sidebar", {}, "pass", "reopen", False, {**STARTED, "show in sidebar": 1, "reopen": 1}),
    ("in the sidebar by itself", {"automatic": True}, "pass", "reopen", True, {**STARTED, "reopen": 1}),
    ("a start that stalls", {"stalled": True}, "TimeoutError", "install", None, {**INSTALLED, "start": 1}),
    ("another version in the store", {"offered": "1.2.2"}, compat.NOT_RUN, "repository", None,
     {"repository": 2, "app": 1}),
    ("another repository", {"source": "https://example.invalid/other"}, compat.FAIL, "repository", None,
     {"repository": 2, "app": 1}),
    ("a generic ChatGPT link", {"generic_link": True}, compat.FAIL, "start", None, STARTED),
]


class StandInLab(compat.Lab):
    """The two Supervisor answers that the walk reads."""

    def __init__(self, url, offered=VERSION, source=compat.DEFAULT_ADDON_REPO):
        super().__init__(url, "stand-in", compat.DEFAULT_ADDON_REPO, [])
        self.offered, self.source = offered, source

    def supervisor(self, method, endpoint, data=None, timeout=compat.REQUEST_TIMEOUT):
        if endpoint == "/store":
            return {"repositories": [{"slug": "a1b2c3d4", "source": self.source}]}
        return {"repository": "a1b2c3d4", "version": self.offered, "version_latest": self.offered}


def serve(config):
    """Serve the stand-in pages on a free local port."""
    frame = FRAME.replace("#settings/Security", "") if config["generic_link"] else FRAME
    page = PAGE.replace("CONFIG", json.dumps({"slug": SLUG, "name": first_day.APP_NAME, **config}), 1)

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.end_headers()
            self.wfile.write((frame if self.path == "/frame" else page).encode())

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


@unittest.skipUnless(sync_playwright, "Playwright for Python is not installed")
class WalkTests(unittest.TestCase):
    def walk(self, browser, setup):
        """Walk through one stand-in; return how it ended and the report."""
        lab_answers = {key: setup[key] for key in ("offered", "source") if key in setup}
        server = serve({key: setup.get(key, False) for key in ("stalled", "automatic", "generic_link")})
        context = browser.new_context()
        trace = first_day.Trace()
        try:
            lab = StandInLab(f"http://127.0.0.1:{server.server_port}", **lab_answers)
            first_day.walk(context.new_page(), lab, trace, VERSION)
            return "pass", trace.report
        except compat.StepResult as result:
            return result.code, trace.report
        except Exception as exc:  # noqa: BLE001 - the driver reports any other error by its type too
            return type(exc).__name__, trace.report
        finally:
            context.close()
            server.shutdown()
            server.server_close()

    def test_each_stand_in(self):
        with sync_playwright() as playwright, mock.patch.multiple(first_day, START_TIMEOUT=5, UI_TIMEOUT=5):
            browser = playwright.chromium.launch()
            for name, setup, ending, completed, automatic, actions in CASES:
                with self.subTest(name):
                    ended, report = self.walk(browser, setup)
                    self.assertEqual(ended, ending)
                    self.assertEqual(report["last_completed"], completed)
                    self.assertEqual(report["sidebar_automatic"], automatic)
                    self.assertEqual(report["actions"], actions)
            browser.close()


if __name__ == "__main__":
    unittest.main()
