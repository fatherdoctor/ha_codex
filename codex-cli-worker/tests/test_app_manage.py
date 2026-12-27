"""The app tools of home_assistant_call: what reaches the Supervisor, what never does, and what Codex gets back.

A stand-in for the Supervisor takes the place of requests.post and requests.get in ha_call and records each
request, as the fake Home Assistant of test_ha_call.py does. The tests assert the exact requests it received, not
only the tool's answer. No real Supervisor runs here: a real install is tried in a lab before a release.
"""
from __future__ import annotations

import json
import os
import tempfile
import unittest
from itertools import pairwise
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from test_server import server  # First: it puts the worker's folder on sys.path.
from chat_stores import chat_store

# isort: split
import ha_call
import ha_call_mcp
import tool_threads
from ha_call import HomeAssistantCall

# The worker's own access, invented and made at run time.
ACCESS = "x" * 40
BEARER = {"Authorization": "Bearer " + ACCESS}
THREAD = "44444444-2222-4333-8444-555555555555"
SLUG = "example_app"
# One app as the Supervisor describes it, with fields that no answer may pass on.
INFO = {"name": "Example app", "slug": SLUG, "description": "An invented app", "repository": "example_repository",
        "version": "1.2.0", "version_latest": "1.3.0", "update_available": True, "state": "started", "boot": "auto",
        "auto_update": False, "options": {"note": "private-option"}, "hostname": "example-host"}
READ_BACK = {"name": "Example app", "slug": SLUG, "version": "1.2.0", "version_latest": "1.3.0", "state": "started"}
CHANGES = ("install", "update", "start", "stop", "restart")
# Every action of the "app" tool: the changes that read the app's info back, then the removal.
ACTIONS = CHANGES + ("uninstall",)


def ok(data):
    """A Supervisor answer that worked, with this data."""
    return 200, {"result": "ok", "data": data}


class FakeSupervisor:
    """Stands in for requests.post and requests.get in ha_call: records each request and answers by method and path.

    An answer is (status, body): a body of bytes is sent as it is, any other as JSON, and an exception is raised,
    as requests does when no answer comes. No socket is opened.
    """

    def __init__(self):
        self.requests = []
        self.answers = {("GET", f"/addons/{SLUG}/info"): ok(INFO)}

    def answer(self, method, url, **options):
        self.requests.append({"method": method, "url": url, **options})
        status, body = self.answers.get((method, url.removeprefix(ha_call.SUPERVISOR_URL)), ok({}))
        if isinstance(body, Exception):
            raise body
        content = body if isinstance(body, bytes) else json.dumps(body).encode()
        return SimpleNamespace(status_code=status, content=content, text=content.decode("utf-8", "replace"),
                               json=lambda: json.loads(content))

    def post(self, url, **options):
        return self.answer("POST", url, **options)

    def get(self, url, **options):
        return self.answer("GET", url, **options)


def request(method, path, seconds, **body):
    """One request as the Supervisor must receive it: the worker's access, one wait, no redirect."""
    return {"method": method, "url": "http://supervisor" + path, "headers": BEARER, "timeout": seconds,
            "allow_redirects": False, **body}


class AppTestCase(unittest.TestCase):
    """A chat with a running exchange, and a stand-in Supervisor in place of ha_call's requests."""

    def setUp(self):
        self.fake = FakeSupervisor()
        for name in ("post", "get"):
            patcher = patch.object(ha_call.requests, name, getattr(self.fake, name))
            patcher.start()
            self.addCleanup(patcher.stop)
        self.calls = HomeAssistantCall(chat_store({"t1": {"task_id": "t1", "status": "running"}}), lambda: ACCESS)
        tool_threads.CHATS.bind("t1", THREAD)
        self.addCleanup(tool_threads.CHATS.release, "t1")
        self.calls.begin("t1")

    def dispatch(self, payload):
        """Send one request as the bridge does; no answer may hold the worker's access."""
        result = self.calls.dispatch(payload)
        self.assertNotIn(ACCESS, json.dumps(result))
        return result

    def ask(self, tool, **arguments):
        return self.dispatch({"tool": tool, "thread_id": THREAD, "arguments": arguments})

    def assert_nothing_sent(self, result, status):
        self.assertEqual(result["status"], status)
        self.assertEqual(self.fake.requests, [])


class ExactRequestTests(AppTestCase):

    def test_each_change_sends_one_request_and_reads_the_info_back(self):
        long, short = ha_call.APP_LONG_TIMEOUT_SECONDS, ha_call.APP_SHORT_TIMEOUT_SECONDS
        cases = (  # action, the other arguments, the path, the wait, the body
            ("install", {}, f"/store/addons/{SLUG}/install", long, None),
            ("update", {}, f"/store/addons/{SLUG}/update", long, None),
            ("update", {"backup": True}, f"/store/addons/{SLUG}/update", long, {"backup": True}),
            ("update", {"backup": False}, f"/store/addons/{SLUG}/update", long, {"backup": False}),
            ("start", {}, f"/addons/{SLUG}/start", short, None),
            ("stop", {}, f"/addons/{SLUG}/stop", short, None),
            ("restart", {}, f"/addons/{SLUG}/restart", short, None),
        )
        self.assertEqual({case[0] for case in cases}, set(CHANGES))
        for action, extra, path, seconds, body in cases:
            with self.subTest(action=action, extra=extra):
                self.fake.requests.clear()
                result = self.ask("app", action=action, slug=SLUG, **extra)
                self.assertEqual(self.fake.requests, [
                    request("POST", path, seconds, json=body),
                    request("GET", f"/addons/{SLUG}/info", ha_call.APP_READBACK_TIMEOUT_SECONDS)])
                self.assertEqual(result, {"status": "ok", "action": action, "slug": SLUG, "info": READ_BACK})

    def test_each_read_sends_one_request(self):
        wait = ha_call.APP_READ_TIMEOUT_SECONDS
        store = [{**INFO, "installed": True},
                 {**INFO, "slug": "other_app", "name": "Other app", "version": None, "installed": False}]
        self.fake.answers[("GET", "/store/addons")] = ok({"addons": store})
        self.fake.answers[("GET", f"/addons/{SLUG}/logs")] = (200, b"first line\nlast line\n")
        rows = [{"slug": SLUG, "name": "Example app", "repository": "example_repository", "version": "1.2.0",
                 "version_latest": "1.3.0"},
                {"slug": "other_app", "name": "Other app", "repository": "example_repository", "version": None,
                 "version_latest": "1.3.0"}]
        shown = {key: INFO[key] for key in ("name", "slug", "description", "repository", "version", "version_latest",
                                            "update_available", "state", "boot", "auto_update")}
        cases = (  # the arguments, the path, the answer
            ({"action": "list"}, "/store/addons", {"status": "ok", "action": "list", "total": 2, "apps": rows}),
            ({"action": "info", "slug": SLUG}, f"/addons/{SLUG}/info",
             {"status": "ok", "action": "info", "info": shown}),
            ({"action": "logs", "slug": SLUG}, f"/addons/{SLUG}/logs",
             {"status": "ok", "action": "logs", "slug": SLUG, "logs": "first line\nlast line\n"}),
        )
        for arguments, path, answer in cases:
            with self.subTest(arguments=arguments):
                self.fake.requests.clear()
                self.assertEqual(self.ask("app_read", **arguments), answer)
                self.assertEqual(self.fake.requests, [request("GET", path, wait)])

    def test_a_request_with_no_tool_name_is_the_call_tool(self):
        result = self.dispatch({"thread_id": THREAD, "arguments": {"service": "automation.reload"}})
        self.assertEqual(result["status"], "ok")
        self.assertEqual([(item["method"], item["url"]) for item in self.fake.requests],
                         [("POST", "http://supervisor/core/api/services/automation/reload")])


class NothingSentTests(AppTestCase):

    def test_a_bad_slug_an_unknown_action_or_an_unknown_field_sends_nothing(self):
        bad_slugs = ("Example_app", "example app", "example/app", "../example", "example.app", "example?x=1",
                     "example#", "example\n", " example", "\u0435xample", "", None, 5, ["example"])
        cases = [("app", {"action": action, "slug": slug}) for slug in bad_slugs for action in ACTIONS]
        cases += [("app_read", {"action": action, "slug": slug}) for slug in bad_slugs for action in ("info", "logs")]
        cases += [("app", {"action": action, "slug": SLUG})
                  for action in ("rebuild", "Install", "", None, ["install"], "list", "info")]
        cases += [("app_read", {"action": action, "slug": SLUG}) for action in ("install", "restart", "stats", None)]
        cases += [
            ("app", {"slug": SLUG}), ("app", {"action": "install"}),
            ("app", {"action": "install", "slug": SLUG, "backup": True}),
            ("app", {"action": "update", "slug": SLUG, "backup": "yes"}),
            ("app", {"action": "start", "slug": SLUG, "path": "/addons"}),
            ("app", {"action": "uninstall", "slug": SLUG, "backup": True}),
            ("app_read", {"action": "list", "slug": SLUG}), ("app_read", {"action": "list", "search": 5}),
            ("app_read", {"action": "info", "slug": SLUG, "search": "example"}),
            ("app", "install"), ("app_read", None),
            ("backup", {"action": "install", "slug": SLUG}), (5, {"action": "install", "slug": SLUG}),
        ]
        for tool, arguments in cases:
            with self.subTest(tool=tool, arguments=arguments):
                self.assert_nothing_sent(
                    self.dispatch({"tool": tool, "thread_id": THREAD, "arguments": arguments}), "refused")

    def test_a_chat_with_no_running_exchange_sends_nothing(self):
        requests = [("app", {"action": action, "slug": SLUG}) for action in ACTIONS]
        requests += [("app_read", {"action": "list"}), ("app_read", {"action": "info", "slug": SLUG})]
        endings = {
            "the exchange ended": lambda: self.calls.end("t1"),
            "the chat is canceled": lambda: self.calls.store.tasks["t1"].update(cancellation_requested=True),
            "the chat is not running": lambda: self.calls.store.tasks["t1"].update(status="completed"),
            "the thread is released": lambda: tool_threads.CHATS.release("t1"),
        }
        for name, end in endings.items():
            self.setUp()
            end()
            for tool, arguments in requests:
                with self.subTest(ending=name, tool=tool, arguments=arguments):
                    self.assert_nothing_sent(self.ask(tool, **arguments), "unavailable")
        self.setUp()
        for thread in ("", "99999999-2222-4333-8444-555555555555", None):
            with self.subTest(thread=thread):
                self.assert_nothing_sent(self.dispatch(
                    {"tool": "app", "thread_id": thread, "arguments": {"action": "install", "slug": SLUG}}),
                    "unavailable")

    def test_without_the_workers_access_nothing_is_sent(self):
        self.calls.ha_token = lambda: ""
        for tool, arguments in (("app", {"action": "install", "slug": SLUG}), ("app_read", {"action": "list"})):
            with self.subTest(tool=tool):
                self.assert_nothing_sent(self.ask(tool, **arguments), "failed")


class AnswerTests(AppTestCase):

    def test_a_supervisor_error_comes_back_with_its_text_and_is_not_sent_again(self):
        refusal = (400, {"result": "error", "message": "An invented refusal of the Supervisor"})
        cases = (("app", {"action": "install", "slug": SLUG}, ("POST", f"/store/addons/{SLUG}/install")),
                 ("app", {"action": "stop", "slug": SLUG}, ("POST", f"/addons/{SLUG}/stop")),
                 ("app_read", {"action": "info", "slug": SLUG}, ("GET", f"/addons/{SLUG}/info")),
                 ("app_read", {"action": "logs", "slug": SLUG}, ("GET", f"/addons/{SLUG}/logs")))
        for tool, arguments, route in cases:
            with self.subTest(tool=tool, arguments=arguments):
                self.fake.requests.clear()
                self.fake.answers[route] = refusal
                result = self.ask(tool, **arguments)
                self.assertEqual((result["status"], result["http_status"]), ("failed", 400))
                self.assertIn("An invented refusal of the Supervisor", result["message"])
                self.assertEqual(len(self.fake.requests), 1)

    def test_no_answer_in_time_says_to_read_the_info_first_and_is_not_sent_again(self):
        for action in CHANGES:
            with self.subTest(action=action):
                self.fake.requests.clear()
                route = ("POST", ha_call.APP_CHANGE_PATHS[action].format(slug=SLUG))
                self.fake.answers[route] = (None, ha_call.requests.Timeout("invented"))
                result = self.ask("app", action=action, slug=SLUG)
                self.assertEqual(result["status"], "timeout")
                self.assertIn("may still go on", result["message"])
                self.assertIn("app_read", result["message"])
                self.assertEqual(len(self.fake.requests), 1)

    def test_a_lost_connection_or_a_slow_read_is_a_failure_and_is_not_sent_again(self):
        cases = (("app", {"action": "start", "slug": SLUG}, ("POST", f"/addons/{SLUG}/start"),
                  ha_call.requests.ConnectionError("invented")),
                 ("app_read", {"action": "list"}, ("GET", "/store/addons"), ha_call.requests.Timeout("invented")))
        for tool, arguments, route, error in cases:
            with self.subTest(tool=tool):
                self.fake.requests.clear()
                self.fake.answers[route] = (None, error)
                self.assertEqual(self.ask(tool, **arguments)["status"], "failed")
                self.assertEqual(len(self.fake.requests), 1)

    def test_a_change_whose_readback_fails_still_says_it_worked_and_asks_for_a_read(self):
        self.fake.answers[("GET", f"/addons/{SLUG}/info")] = (None, ha_call.requests.Timeout("invented"))
        result = self.ask("app", action="install", slug=SLUG)
        self.assertEqual(result["status"], "ok")
        self.assertNotIn("info", result)
        self.assertIn("app_read", result["message"])
        self.assertEqual([item["method"] for item in self.fake.requests], ["POST", "GET"])

    def test_only_a_stop_that_ends_in_the_error_state_is_explained(self):
        """The Supervisor's state stays in the answer; after a start or a restart, error is a real error."""
        cases = (("stop", "error", True), ("stop", "stopped", False), ("start", "error", False),
                 ("restart", "error", False))
        for action, state, explained in cases:
            with self.subTest(action=action, state=state):
                self.fake.answers[("GET", f"/addons/{SLUG}/info")] = ok({**INFO, "state": state})
                result = self.ask("app", action=action, slug=SLUG)
                self.assertEqual((result["status"], result["info"]["state"]), ("ok", state))
                self.assertEqual("not running any more" in result.get("message", ""), explained)
                self.assertEqual("message" in result, explained)

    def test_the_log_is_cut_at_the_limit_and_says_so(self):
        route = ("GET", f"/addons/{SLUG}/logs")
        self.fake.answers[route] = (200, b"an old line\n" * 5000 + b"the last line\n")
        result = self.ask("app_read", action="logs", slug=SLUG)
        self.assertTrue(result["logs"].endswith("the last line\n"))
        self.assertEqual(len(result["logs"].encode()), ha_call.MAX_LOG_BYTES)
        self.assertEqual(ha_call.MAX_LOG_BYTES, 20000)
        self.assertIs(result["logs_cut"], True)
        # Color codes grow six times in a JSON string: the answer still fits the bridge's 64 KiB line.
        self.fake.answers[route] = (200, b"\x1b" * 30000 + b"the last line\n")
        result = self.ask("app_read", action="logs", slug=SLUG)
        self.assertTrue(result["logs"].endswith("the last line\n"))
        self.assertIs(result["logs_cut"], True)
        self.assertLess(len(json.dumps(result)), 64 * 1024)

    def test_a_long_list_is_cut_and_says_so_and_a_search_narrows_it(self):
        store = [{"slug": f"example_{number}", "name": f"Example app {number}", "repository": "example_repository",
                  "version": None, "version_latest": "1.0.0", "description": "x" * 300} for number in range(3000)]
        store.append({"slug": "other_app", "name": "The Needle", "repository": "example_repository",
                      "version": "2.0.0", "version_latest": "2.0.0"})
        self.fake.answers[("GET", "/store/addons")] = ok({"addons": store})
        whole = self.ask("app_read", action="list")
        self.assertIs(whole["list_cut"], True)
        self.assertEqual(whole["total"], 3001)
        self.assertLess(len(whole["apps"]), 3001)
        self.assertEqual([row["slug"] for row in whole["apps"][:2]], ["example_0", "example_1"])
        self.assertIn("search", whole["message"])
        self.assertLess(len(json.dumps(whole)), 64 * 1024)
        for word in ("needle", "other_"):
            with self.subTest(search=word):
                found = self.ask("app_read", action="list", search=word)
                self.assertEqual(found, {"status": "ok", "action": "list", "total": 1, "apps": [
                    {"slug": "other_app", "name": "The Needle", "repository": "example_repository",
                     "version": "2.0.0", "version_latest": "2.0.0"}]})


class UninstallTests(AppTestCase):
    """The one action whose readback is the store's own entry, and the one app the worker will not remove."""

    STORE = ("GET", "/store/addons")

    def store(self, *entries):
        """Answer the store's list with these apps, in this order."""
        self.fake.answers[self.STORE] = ok({"addons": list(entries)})

    def test_an_uninstall_sends_one_request_and_reports_ok_only_from_the_readback(self):
        installed = {"slug": SLUG, "name": "Example app", "installed": True}
        cases = (  # What the store's answer holds after the call, the status, the installed field of the answer
            ([{**installed, "installed": False}], "ok", False),
            ([installed], "failed", True),
            ([{"slug": "other_app", "name": "Other app", "installed": True}], "unknown", None),
            ([], "unknown", None),
            # An entry of the app without the field says nothing about it, so it is no success either.
            ([{"slug": SLUG, "name": "Example app"}], "unknown", None),
        )
        for entries, status, shown in cases:
            with self.subTest(entries=entries):
                self.fake.requests.clear()
                self.store(*entries)
                result = self.ask("app", action="uninstall", slug=SLUG)
                self.assertEqual(self.fake.requests, [
                    request("POST", f"/addons/{SLUG}/uninstall", ha_call.APP_SHORT_TIMEOUT_SECONDS, json=None),
                    request("GET", "/store/addons", ha_call.APP_READBACK_TIMEOUT_SECONDS)])
                self.assertEqual((result["status"], result["installed"]), (status, shown))
                self.assertEqual((result["action"], result["slug"]), ("uninstall", SLUG))
                if status != "ok":
                    self.assertIn("app_read", result["message"])
                else:
                    self.assertNotIn("message", result)

    def test_a_removal_that_gets_no_answer_or_a_refusal_is_sent_once(self):
        refusal = {"result": "error", "message": "An invented refusal of the Supervisor"}
        lost = (None, ha_call.requests.Timeout("invented"))
        cases = ((lost, "timeout", "The uninstall may still go on"),
                 ((400, {"result": "error", **refusal}), "failed", refusal["message"]))
        for answer, status, held in cases:
            with self.subTest(status=status):
                self.fake.requests.clear()
                self.store({"slug": SLUG, "installed": False})
                self.fake.answers[("POST", f"/addons/{SLUG}/uninstall")] = answer
                result = self.ask("app", action="uninstall", slug=SLUG)
                self.assertEqual(result["status"], status)
                self.assertIn(held, result["message"])
                self.assertEqual(len(self.fake.requests), 1)
                if status == "timeout":
                    # The readback of a removal is the store's list, not the app's info: the app is gone from it.
                    self.assertIn("read the store with app_read", result["message"])
                    self.assertNotIn("info", result["message"])

    def test_a_readback_that_cannot_be_read_is_no_success(self):
        self.store({"slug": SLUG, "installed": True})
        self.fake.answers[self.STORE] = (None, ha_call.requests.Timeout("invented"))
        result = self.ask("app", action="uninstall", slug=SLUG)
        self.assertEqual((result["status"], result["installed"]), ("unknown", None))
        self.assertIn("app_read", result["message"])
        self.assertEqual([item["method"] for item in self.fake.requests], ["POST", "GET"])

    def test_this_app_itself_is_refused_in_one_sentence_and_nothing_is_sent(self):
        # "self" is the Supervisor's own word for the app that sends the request.
        for slug in ("codex_cli_worker", "local_codex_cli_worker", "self"):
            with self.subTest(slug=slug):
                answer = self.ask("app", action="uninstall", slug=slug)
                self.assert_nothing_sent(answer, "refused")
                self.assertIn("cannot remove itself", answer["message"])
                self.assertEqual(answer["message"].count("."), 1)  # One plain sentence, and nothing else.
        # Only the removal of this app is refused: another app, and any other action on this one, go on as usual.
        for action, slug in (("stop", "other_app"), ("stop", "codex_cli_worker"),
                             ("restart", "local_codex_cli_worker")):
            with self.subTest(action=action, slug=slug):
                self.fake.requests.clear()
                self.assertEqual(self.ask("app", action=action, slug=slug)["status"], "ok")
                self.assertEqual(self.fake.requests[0]["url"], f"http://supervisor/addons/{slug}/{action}")


def call_settings(args):
    """Return the settings of the home_assistant_call server on a Codex command line, as {setting: value}."""
    prefix = "mcp_servers.home_assistant_call."
    return {key.removeprefix(prefix): json.loads(value) for key, _, value in
            (item.partition("=") for flag, item in pairwise(args) if flag == "--config") if key.startswith(prefix)}


class LaunchTests(unittest.TestCase):
    """How long each part waits for an install.

    The approval mode of each tool is checked for each launch in test_ha_call.py and test_sched_parity.py.
    """

    def test_each_wait_ends_before_the_one_around_it_and_all_before_the_stall_limit(self):
        self.assertEqual((ha_call.APP_LONG_TIMEOUT_SECONDS, ha_call.APP_SHORT_TIMEOUT_SECONDS,
                          ha_call.APP_READ_TIMEOUT_SECONDS, ha_call.CALL_TIMEOUT_SECONDS), (540, 120, 60, 60))
        readback = ha_call.APP_READBACK_TIMEOUT_SECONDS
        tool_wait = call_settings(server.call_mcp_args())["tool_timeout_sec"]
        waits = (  # the tool, the worker's longest wait for it, the bridge's wait
            ("call", ha_call.CALL_TIMEOUT_SECONDS, 80),
            ("app_read", ha_call.APP_READ_TIMEOUT_SECONDS, ha_call_mcp.WAIT_SECONDS["app_read"]),
            ("app", ha_call.APP_LONG_TIMEOUT_SECONDS + readback, ha_call_mcp.WAIT_SECONDS["app"]),
        )
        for tool, worker, bridge in waits:
            with self.subTest(tool=tool):
                self.assertEqual(ha_call_mcp.WAIT_SECONDS[tool], bridge)
                self.assertLess(worker, bridge)
                self.assertLess(bridge, tool_wait)
                self.assertLessEqual(worker, ha_call.LONGEST_WAIT_SECONDS)
        self.assertLess(tool_wait, server.DEFAULT_OPTIONS["task_stall_seconds"])


class BridgeTests(AppTestCase):
    """The bridge lists the three tools and names the tool in its request; the worker behind the socket decides."""

    def setUp(self):
        super().setUp()
        if os.environ.get("PYTEST_CURRENT_TEST"):
            # The Home Assistant test plugin blocks sockets: allow the Unix socket only, the network stays blocked.
            import pytest_socket
            pytest_socket.socket_allow_hosts([], allow_unix_socket=True)
        sock = Path(tempfile.mkdtemp(dir="/tmp")) / "call.sock"
        self.addCleanup(lambda: (sock.unlink(missing_ok=True), sock.parent.rmdir()))
        socket_server = self.calls.serve(sock)
        self.addCleanup(socket_server.server_close)
        self.addCleanup(socket_server.shutdown)
        environment = patch.dict("os.environ", {"HA_CALL_SOCKET": str(sock)})
        environment.start()
        self.addCleanup(environment.stop)

    def tool_call(self, name, arguments, thread=THREAD):
        answer = ha_call_mcp.respond({"method": "tools/call", "params": {
            "name": name, "arguments": arguments, "_meta": {"threadId": thread}}})
        self.assertNotIn(ACCESS, answer["content"][0]["text"])
        return answer["isError"], json.loads(answer["content"][0]["text"])

    def test_the_change_tool_is_marked_as_one_that_changes_things_and_the_read_tool_as_a_read(self):
        tools = {tool["name"]: tool for tool in ha_call_mcp.respond({"method": "tools/list"})["tools"]}
        self.assertEqual(list(tools), ["call", "app", "app_read"])
        self.assertEqual((tools["app"]["annotations"]["readOnlyHint"], tools["app"]["annotations"]["destructiveHint"]),
                         (False, True))
        self.assertTrue(tools["app_read"]["annotations"]["readOnlyHint"])
        self.assertEqual(tools["app"]["inputSchema"]["properties"]["action"]["enum"], list(ACTIONS))
        # The description says what to read after a timeout of any action, including a removal's.
        self.assertIn("the store's list after a removal", tools["app"]["description"])
        self.assertEqual(tools["app_read"]["inputSchema"]["properties"]["action"]["enum"], ["list", "info", "logs"])

    def test_the_bridge_names_both_reads_when_the_worker_does_not_answer(self):
        """When the worker cannot be reached at all, the bridge has no answer to pass on and names both reads."""
        no_worker = {"HA_CALL_SOCKET": str(Path(tempfile.gettempdir()) / "ha-call-no-worker.sock")}
        with patch.dict("os.environ", no_worker):
            error, result = self.tool_call("app", {"action": "uninstall", "slug": SLUG})
        self.assertTrue(error)
        self.assertEqual(result["status"], "unavailable")
        self.assertIn("the app's info", result["message"])
        self.assertIn("the store's list after a removal", result["message"])

    def test_each_tool_through_the_bridge_reaches_its_own_path(self):
        cases = (("app", {"action": "update", "slug": SLUG, "backup": True},
                  [("POST", f"/store/addons/{SLUG}/update"), ("GET", f"/addons/{SLUG}/info")]),
                 ("app", {"action": "uninstall", "slug": SLUG},
                  [("POST", f"/addons/{SLUG}/uninstall"), ("GET", "/store/addons")]),
                 ("app_read", {"action": "info", "slug": SLUG}, [("GET", f"/addons/{SLUG}/info")]),
                 ("call", {"service": "automation.reload"}, [("POST", "/core/api/services/automation/reload")]))
        self.fake.answers[("GET", "/store/addons")] = ok({"addons": [{"slug": SLUG, "installed": False}]})
        for name, arguments, routes in cases:
            with self.subTest(tool=name):
                self.fake.requests.clear()
                error, result = self.tool_call(name, arguments)
                self.assertFalse(error)
                self.assertEqual(result["status"], "ok")
                self.assertEqual([(item["method"], item["url"].removeprefix("http://supervisor"))
                                  for item in self.fake.requests], routes)

    def test_a_refused_request_or_another_chats_thread_through_the_bridge_sends_nothing(self):
        cases = (("app", {"action": "install", "slug": "../example"}, THREAD, "refused"),
                 ("app", {"action": "install", "slug": SLUG}, "99999999-2222-4333-8444-555555555555", "unavailable"),
                 ("app_uninstall", {"slug": SLUG}, THREAD, "unavailable"))
        for name, arguments, thread, status in cases:
            with self.subTest(tool=name, thread=thread):
                error, result = self.tool_call(name, arguments, thread)
                self.assertTrue(error)
                self.assertEqual(result["status"], status)
        self.assertEqual(self.fake.requests, [])


if __name__ == "__main__":
    unittest.main()
