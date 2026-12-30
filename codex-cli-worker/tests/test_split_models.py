"""The split of the model list and its usage read: model_usage.py never imports server, and every name server.py
passes to it is read at the moment of the call, so a replaced name on server is the one the moved code uses.
"""
from __future__ import annotations

import json
import os
import queue
import stat
import subprocess
import sys
import tempfile
import textwrap
import threading
import time
import unittest
from contextlib import ExitStack
from pathlib import Path
from unittest.mock import patch

from test_server import server  # First: it puts the worker's folder on sys.path.

import model_usage  # noqa: E402  (after test_server, which puts the worker folder on the path)

WORKER = Path(__file__).resolve().parents[1]

# An invented model the built-in list does not have, the levels its entry offers, and the ChatModel they parse to.
NEW_MODEL = "gpt-9.9-nova"
LEVELS = ("low", "medium", "high")
PARSED = (server.ChatModel(NEW_MODEL, "GPT-9.9 Nova", LEVELS),)
EMPTY_LIST = {"models": None, "default": None, "read_at": None, "tried_at": None, "reading": False}
# The moved names that need no name of the worker: server holds the module's own object for each.
PURE_NAMES = ("CodexDefault", "FIVE_HOUR_WINDOW_MAX_MINUTES", "NO_REMOTE_CONTROL_ENV", "USAGE_DEFERRED",
              "USAGE_FAILURE_MESSAGES", "USAGE_UNAVAILABLE", "WEEKLY_WINDOW_MIN_MINUTES", "_queue_app_server_lines",
              "_read_app_server_reply", "_window_reset", "parse_codex_default", "usage_error_text",
              "usage_from_rate_limits", "usage_unavailable", "without_remote_control")
# Every moved name, and the names of the functions that read the worker's names at the moment of the call.
MOVED_NAMES = PURE_NAMES + ("_refresh_usage_worker", "_update_usage_state", "chat_models", "fetch_codex_usage",
                            "forget_default_model", "known_efforts", "live_default", "live_models", "model_efforts",
                            "model_fast", "parse_codex_models", "parse_fast_tier", "read_codex_models",
                            "read_codex_rate_limits", "refresh_models", "refresh_usage_status_async",
                            "usage_status_payload")


def entry(model: str = NEW_MODEL, label: str = "GPT-9.9 Nova") -> dict:
    """Return one `model/list` entry in the shape of app-server-protocol rust-v0.166.0 (an invented model)."""
    return {"id": model, "displayName": label, "hidden": False, "isDefault": False,
            "supportedReasoningEfforts": [{"reasoningEffort": level} for level in LEVELS]}


def usage_result() -> dict:
    """Return an `account/rateLimits/read` result with one weekly window a quarter used."""
    return {"rateLimits": {"primary": {"windowDurationMins": 10080, "usedPercent": 25}}}


# A stand-in for `codex app-server`: it answers initialize, then sends the model list in two pages and writes
# every cursor it was given to the file the test names, so a test can read the requests it was asked. The two
# entries go in as Python literals (repr), not as JSON text: `false` in JSON is not a Python name.
FAKE_APP_SERVER = textwrap.dedent('''\
    #!{python}
    import json, sys
    pages = {{None: ([{first}], "page-2"), "page-2": ([{second}], None)}}
    seen = []
    for line in sys.stdin:
        message = json.loads(line)
        if "id" not in message:
            continue
        if message["method"] == "initialize":
            result = {{"userAgent": "stand-in"}}
        elif message["method"] == "model/list":
            cursor = message["params"].get("cursor")
            seen.append(cursor)
            with open({record!r}, "w") as handle:
                handle.write(json.dumps(seen))
            data, next_cursor = pages[cursor]
            result = {{"data": data, "nextCursor": next_cursor}}
        else:
            continue
        print(json.dumps({{"id": message["id"], "result": result}}), flush=True)
''')


class ImportTests(unittest.TestCase):
    """The module stands on its own."""

    def test_importing_the_module_does_not_load_server(self):
        """In a fresh process, importing model_usage leaves the name server out of sys.modules."""
        code = ("import sys; sys.path.insert(0, %r); import model_usage; "
                "raise SystemExit(1 if 'server' in sys.modules else 0)") % str(WORKER)
        result = subprocess.run([sys.executable, "-B", "-c", code], capture_output=True, text=True)
        self.assertEqual((result.returncode, result.stdout + result.stderr), (0, ""))


class MovedNameTests(unittest.TestCase):
    """Every moved name stays reachable on server, as the tests and the image read it."""

    def test_the_moved_names_are_still_server_names(self):
        for name in MOVED_NAMES:
            with self.subTest(name=name):
                self.assertTrue(hasattr(server, name), f"server.{name} is gone")

    def test_the_names_that_need_nothing_of_the_worker_are_the_module_s_own(self):
        for name in PURE_NAMES:
            with self.subTest(name=name):
                self.assertIs(getattr(server, name), getattr(model_usage, name))


class WiringTests(unittest.TestCase):
    """The names of server that read the worker are the module's own functions, and each one is handed the names."""

    def test_a_name_of_server_reaches_the_module_function_with_the_names_of_the_worker(self):
        """Each row calls one such name on server once and expects the function of the module to run, handed the
        WorkerNames server builds. A copy of the old code left on server would answer here, and this would be red.
        """
        cases = (
            # the name on server, the arguments of the call, the name of the function in the module
            ("refresh_models", (), "refresh_models"),
            ("chat_models", (), "chat_models"),
            ("live_models", (True,), "live_models"),
            ("usage_status_payload", (), "usage_status_payload"),
            ("model_fast", ("gpt-6-sol",), "model_fast"),
        )
        for label, args, name in cases:
            with self.subTest(case=label), ExitStack() as stack:
                calls: list[tuple[str, tuple]] = []

                def record(worker, *rest):
                    calls.append((type(worker).__name__, rest))

                stack.enter_context(patch.object(model_usage, name, record))
                getattr(server, label)(*args)
            self.assertEqual([item[0] for item in calls], ["WorkerNames"])
            if label == "live_models":
                self.assertEqual(calls[0][1], (True,))


class ReplacedNameTests(unittest.TestCase):
    """A replaced name on server is the one the moved code uses, in one table of like cases."""

    def read_the_list(self) -> object:
        """Read the model list once with the names server holds, and return what the page is then offered.

        No background read starts: the list is read here, in this test.
        """
        with (patch.dict(server.state.model_list_state, EMPTY_LIST, clear=True),
              patch.object(server.threading, "Thread")):
            server.refresh_models()
            return server.chat_models()

    def read_the_usage(self) -> dict:
        """Make one usage read with the names server holds; no process may start."""
        with (patch.object(server.account_access, "observe_metadata"),
              patch.object(server, "record_sign_in_check")):
            return server.fetch_codex_usage()

    def test_each_replaced_name_reaches_the_moved_code(self):
        """Each row replaces one or more names on server, calls the moved code once and expects the answer of the
        replaced names, not of the ones the module was built with.
        """
        cases = (
            # label, the replacements, what to call, the expected answer
            ("the CLI is gone, so no read is made", (("codex_binary_path", lambda: ""),), "models", server.CHAT_MODELS),
            ("the model list read the worker names", (("codex_binary_path", lambda: "synthetic-codex"),
                                                      ("read_codex_models", lambda codex: [entry()])), "models",
             PARSED),
            ("the usage read the worker names", (("codex_binary_path", lambda: "synthetic-codex"),
                                                 ("codex_login_status", lambda: {"status_ok": True}),
                                                 ("active_task_id", lambda: None),
                                                 ("read_codex_rate_limits", lambda codex: usage_result())), "usage",
             "75"),
        )
        for label, replacements, call, expected in cases:
            with self.subTest(case=label), ExitStack() as stack:
                for name, replacement in replacements:
                    stack.enter_context(patch.object(server, name, replacement))
                answer = self.read_the_list() if call == "models" else self.read_the_usage()
                got = answer if call == "models" else answer["weekly_percent"]
                self.assertEqual(got, expected)


class UsageStateTests(unittest.TestCase):
    """The usage state stays in server.py, and what the moved status shows is what it holds at the moment of the call."""

    def test_a_change_of_the_usage_state_shows_in_the_status(self):
        """Each row changes server.state.usage_state and expects the status of the moved code to show it, and to leave
        out what it must not.
        """
        cases = (
            # label, the change, what the status must show, what it must leave out
            ("a figure", {"status": "ok", "weekly_percent": "70", "source": "rate_limits"},
             {"status": "ok", "weekly_percent": "70", "source": "rate_limits"}, ()),
            ("a failure the worker cached", {"rate_limits_error": "upstream text", "rate_limits_error_category": ""},
             {"rate_limits_error": server.USAGE_FAILURE_MESSAGES["unavailable"], "raw_excerpt": ""}, ()),
            ("a field of the worker's own", {"_refreshing": True}, {}, ("_refreshing",)),
        )
        for label, changes, expected, absent in cases:
            with self.subTest(case=label), patch.dict(server.state.usage_state, changes, clear=True):
                payload = server.usage_status_payload()
                for key, value in expected.items():
                    self.assertEqual(payload.get(key), value, key)
                for key in absent:
                    self.assertNotIn(key, payload)


class RetiredModelTests(unittest.TestCase):
    """A retired model answers from its own entry, whatever the live list holds, and a model no list knows is None."""

    def test_a_model_outside_the_live_list_answers_from_the_lists_that_remain(self):
        """Each row asks for one model's levels and Fast state with an empty live list; no background read may start."""
        retired = ("low", "medium", "high", "xhigh", "max", "ultra")
        cases = (
            # label, the model, the expected levels, the expected Fast state
            ("a retired model", "gpt-5.6-sol", retired, False),
            ("a model of the built-in list", "gpt-6-sol", ("low", "medium", "high", "xhigh", "max", "ultra"), True),
            ("a model no list knows", "gpt-not-real", None, None),
            ("no model at all", None, None, None),
        )
        for label, model, efforts, fast in cases:
            with (self.subTest(case=label),
                  patch.dict(server.state.model_list_state, dict(EMPTY_LIST, tried_at=time.monotonic()), clear=True),
                  patch.object(server.threading, "Thread") as thread):
                self.assertEqual(server.model_efforts(model), efforts)
                self.assertIs(server.model_fast(model), fast)
            thread.assert_not_called()


@unittest.skipIf(os.name == "nt", "the stand-in for Codex is a script with a shebang line")
class ReadModelListTests(unittest.TestCase):
    """The model list read asks for every page with the cursor of the answer before it, and no further."""

    def test_each_page_is_asked_for_with_the_cursor_the_answer_before_named(self):
        """A stand-in answers two pages and writes the cursor of every request it was given; the read must ask
        once without a cursor and once with the cursor the first answer named.
        """
        with tempfile.TemporaryDirectory() as folder:
            script = Path(folder) / "codex"
            record = Path(folder) / "cursors.json"
            script.write_text(FAKE_APP_SERVER.format(python=sys.executable, record=str(record),
                                                     first=repr(entry("gpt-8.1-a", "GPT-8.1 A")),
                                                     second=repr(entry("gpt-8.2-b", "GPT-8.2 B"))),
                              encoding="utf-8")
            script.chmod(script.stat().st_mode | stat.S_IXUSR)
            with (patch.object(server, "codex_workdir", return_value=folder),
                  patch.object(server, "codex_env", return_value=dict(os.environ))):
                entries = server.read_codex_models(str(script))
            self.assertEqual([item["id"] for item in entries], ["gpt-8.1-a", "gpt-8.2-b"])
            self.assertEqual(json.loads(record.read_text(encoding="utf-8")), [None, "page-2"])


class AppServerReplyTests(unittest.TestCase):
    """One reply of an app-server read: a notice before the answer is skipped, an answer ends the wait, and a
    closed connection, an error reply or no answer at all each raises its own fixed text.
    """

    def test_each_kind_of_line_is_answered_in_its_own_way(self):
        cases = (
            # label, the lines that arrive, the error and the text it must hold, or the result the call returns
            ("the connection closes", [None], RuntimeError, "Codex closed the usage connection", None),
            ("a notice, then the answer", ['{"method": "account/updated"}', '{"id": 2, "result": {"used": 40}}'],
             None, "", {"used": 40}),
            ("an error reply", ['{"id": 2, "error": {"message": "not signed in"}}'], RuntimeError,
             "not signed in", None),
            ("no answer at all", [], TimeoutError, "did not answer the usage read in time", None),
        )
        for label, lines, error, text, result in cases:
            with self.subTest(case=label):
                pending = queue.Queue()
                for line in lines:
                    pending.put(line)
                if error is None:
                    self.assertEqual(server._read_app_server_reply(pending, 2, time.monotonic() + 0.5), result)
                else:
                    with self.assertRaisesRegex(error, text):
                        server._read_app_server_reply(pending, 2, time.monotonic() + 0.05)


class LiveListTests(unittest.TestCase):
    """When the live list is read: once when a read is due, in the background unless the caller waits and has
    no list yet, and never when a read is not due.
    """

    def test_a_read_is_made_only_when_one_is_due(self):
        """Each row sets the list the worker holds and asks for it once; `what` is what the moved code must do,
        and the answer must follow from it. No read may start a process: the list is read with a stand-in.
        """
        fresh = dict(EMPTY_LIST, models=PARSED, read_at=time.monotonic(), tried_at=time.monotonic())
        stale = dict(EMPTY_LIST, models=PARSED, read_at=time.monotonic() - 3700, tried_at=time.monotonic() - 3700)
        running = dict(EMPTY_LIST, reading=True, tried_at=time.monotonic())
        recent = dict(EMPTY_LIST, tried_at=time.monotonic())
        cases = (
            # label, the list, wait, taken as it is, reading after the call, what the code does, the answer
            ("no list yet and the caller waits", EMPTY_LIST, True, False, False, "reads now", PARSED),
            ("no list yet and the caller does not wait", EMPTY_LIST, False, False, True, "starts one read", None),
            ("a list read within the hour", fresh, False, False, False, "reads nothing", PARSED),
            ("a list read within the hour and the caller waits", fresh, True, False, False, "reads nothing", PARSED),
            ("a stale list and the caller waits", stale, True, False, True, "starts one read", PARSED),
            ("a read is already running", running, False, False, True, "reads nothing", None),
            ("the list is taken as it is", EMPTY_LIST, False, True, False, "reads nothing", None),
            ("a read failed not long ago", recent, False, False, False, "reads nothing", None),
            ("a read failed not long ago and the caller waits", recent, True, False, False, "reads nothing", None),
        )
        for label, state, wait, as_is, reading_after, what, expected in cases:
            with self.subTest(case=label), ExitStack() as stack:
                stack.enter_context(patch.dict(server.state.model_list_state, state, clear=True))
                thread = stack.enter_context(patch.object(server.threading, "Thread"))
                stack.enter_context(patch.object(server, "codex_binary_path", return_value="synthetic-codex"))
                reads: list[str] = []
                stack.enter_context(patch.object(server, "read_codex_models",
                                                 lambda codex: reads.append(codex) or [entry()]))
                token = server.state.model_list_as_is.set(as_is)
                try:
                    answer = server.live_models(wait)
                finally:
                    server.state.model_list_as_is.reset(token)
                self.assertEqual(answer, expected)
                self.assertIs(server.state.model_list_state["reading"], reading_after)
                if what == "starts one read":
                    thread.assert_called_once()
                else:
                    thread.assert_not_called()
                if what == "reads now":
                    self.assertEqual(reads, ["synthetic-codex"])
                else:
                    self.assertEqual(reads, [])


class ModelUsagePipeCleanupTests(unittest.TestCase):
    """read_codex_rate_limits and read_codex_models close child pipes when safe without blocking."""

    def _run_with_fake_proc(self, call, reply_result, block_eof: threading.Event | None = None):
        class FakeStdin:
            def __init__(self):
                self.closed = False
                self.messages = []

            def write(self, data):
                self.messages.append(json.loads(data))

            def flush(self):
                pass

            def close(self):
                self.closed = True

        class FakeStdout:
            def __init__(self, lines):
                self._lines = iter(lines)
                self.closed = False

            def __iter__(self):
                return self

            def __next__(self):
                try:
                    return next(self._lines)
                except StopIteration:
                    if block_eof is not None:
                        block_eof.wait(timeout=5)
                    raise

            def close(self):
                if block_eof is not None and not block_eof.is_set():
                    block_eof.wait(timeout=5)
                self.closed = True

        class FakeProc:
            def __init__(self, lines):
                self.stdin = FakeStdin()
                self.stdout = FakeStdout(lines)

            def poll(self):
                return 0

            def wait(self, timeout=None):
                return 0

        lines = [
            json.dumps({"id": 1, "result": {"userAgent": "fake"}}) + "\n",
            json.dumps({"id": 2, "result": reply_result}) + "\n",
        ]
        proc = FakeProc(lines)
        with (tempfile.TemporaryDirectory() as folder,
              patch.object(model_usage.subprocess, "Popen", return_value=proc),
              patch.object(server, "codex_workdir", return_value=folder),
              patch.object(server, "codex_env", return_value={})):
            result = call()
        return result, proc

    def test_rate_limits_and_models_close_pipes_after_completion(self):
        rate_result, rate_proc = self._run_with_fake_proc(
            lambda: server.read_codex_rate_limits("codex"),
            {"rateLimits": {}},
        )
        self.assertEqual(rate_result, {"rateLimits": {}})
        self.assertTrue(rate_proc.stdin.closed)
        self.assertTrue(rate_proc.stdout.closed)

        models_result, models_proc = self._run_with_fake_proc(
            lambda: server.read_codex_models("codex"),
            {"data": [{"id": "gpt-6-sol"}], "nextCursor": None},
        )
        self.assertEqual(models_result, [{"id": "gpt-6-sol"}])
        self.assertTrue(models_proc.stdin.closed)
        self.assertTrue(models_proc.stdout.closed)

    def test_hanging_reader_skips_stdout_close_and_returns(self):
        release_reader = threading.Event()
        self.addCleanup(release_reader.set)
        started = time.monotonic()
        rate_result, rate_proc = self._run_with_fake_proc(
            lambda: server.read_codex_rate_limits("codex"),
            {"rateLimits": {}},
            block_eof=release_reader,
        )
        elapsed = time.monotonic() - started
        self.assertEqual(rate_result, {"rateLimits": {}})
        self.assertTrue(rate_proc.stdin.closed)
        self.assertFalse(rate_proc.stdout.closed)
        self.assertLess(elapsed, 3.0)


if __name__ == "__main__":
    unittest.main()
