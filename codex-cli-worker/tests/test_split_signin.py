"""The split of the Codex device sign-in: worker_signin.py never imports server, and every name server.py
passes to it is read at the moment of the call, so a replaced name on server is the one the moved code uses.
"""
from __future__ import annotations

import io
import subprocess
import sys
import tempfile
import threading
import types
import unittest
from contextlib import ExitStack
from pathlib import Path
from unittest.mock import patch

from test_server import server  # First: it puts the worker's folder on sys.path.

import worker_signin  # after test_server, which puts the worker folder on the path

WORKER = Path(__file__).resolve().parents[1]

# The moved names that need no name of the worker: server holds the module's own object for each.
PURE_NAMES = ("CLEARED_SIGN_IN_CODE", "SIGN_IN_EXPIRED_MESSAGE", "SIGN_IN_EXPIRED_SUMMARY", "SIGN_IN_PENDING",
              "SIGN_IN_REJECTED_RE", "_SIGNATURE_NOW", "code_expiry_updates", "login_qr_svg", "sign_in_rejected")
# Every moved name, and the names of the functions that read the worker's names at the moment of the call.
MOVED_NAMES = PURE_NAMES + ("_auth_signature", "auth_reader_thread", "auth_status_payload",
                            "auto_start_login_if_needed", "cancel_codex_login", "codex_local_login_status",
                            "codex_login_status", "logout_codex", "notify_codex_login_ready", "parse_login_output",
                            "record_sign_in_check", "run_codex_device_login", "sign_in_failure_reason",
                            "sign_in_server_state", "start_codex_login_flow", "update_auth_state")


class Process:
    """Stands in for the `codex login` process: it prints nothing and it stops when Cancel asks."""

    def __init__(self):
        self.stdout = io.StringIO("")
        self.stopped = threading.Event()

    def poll(self):
        return -15 if self.stopped.is_set() else None

    def terminate(self):
        self.stopped.set()

    def wait(self, timeout=None):
        self.stopped.wait(min(timeout, 5) if timeout is not None else 5)
        return -15


class Running:
    """Stands in for the sign-in process while it runs: poll says it has not ended."""

    def poll(self):
        return None


class ImportTests(unittest.TestCase):
    """The module stands on its own."""

    def test_importing_the_module_does_not_load_server(self):
        """In a fresh process, importing worker_signin leaves the name server out of sys.modules."""
        code = ("import sys; sys.path.insert(0, %r); import worker_signin; "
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
                self.assertIs(getattr(server, name), getattr(worker_signin, name))


class WiringTests(unittest.TestCase):
    """The names of server that read the worker are the module's own functions, and each one is handed the names."""

    def test_a_name_of_server_reaches_the_module_function_with_the_names_of_the_worker(self):
        """Each row calls one such name on server once and expects the function of the module to run, handed the
        WorkerNames server builds. A copy of the old code left on server would answer here, and this would be red.
        """
        cases = (
            # the name on server, the arguments of the call, the name of the function in the module
            ("cancel_codex_login", (), "cancel_codex_login"),
            ("auth_status_payload", (), "auth_status_payload"),
            ("parse_login_output", ("value",), "parse_login_output"),
            ("sign_in_failure_reason", (1,), "sign_in_failure_reason"),
            ("update_auth_state", (), "update_auth_state"),
            ("logout_codex", (), "logout_codex"),
            ("start_codex_login_flow", (True,), "start_codex_login_flow"),
            ("auto_start_login_if_needed", (), "auto_start_login_if_needed"),
            ("record_sign_in_check", ("rejected",), "record_sign_in_check"),
            ("codex_login_status", (), "codex_login_status"),
            ("auth_reader_thread", (io.StringIO(""),), "auth_reader_thread"),
        )
        for label, args, name in cases:
            with self.subTest(case=label), ExitStack() as stack:
                calls: list[tuple[str, tuple]] = []

                def record(worker, *rest):
                    calls.append((type(worker).__name__, rest))

                stack.enter_context(patch.object(worker_signin, name, record))
                getattr(server, label)(*args)
            self.assertEqual([item[0] for item in calls], ["WorkerNames"])


class StateTests(unittest.TestCase):
    """The state stays in server.py, and the module never keeps a copy of it."""

    def test_the_state_readers_return_what_server_holds(self):
        worker = server.signin_worker
        self.assertIs(worker.paths, server.paths)
        self.assertIs(worker.state, server.state)
        self.assertIs(worker.state.auth_state, server.state.auth_state)
        self.assertIs(worker.state.auth_lock, server.state.auth_lock)
        self.assertIs(worker.state.sign_in_check, server.state.sign_in_check)
        self.assertIs(worker.state.sign_in_check_lock, server.state.sign_in_check_lock)

    def test_the_process_set_on_state_is_the_one_the_worker_reads(self):
        """A value set on server.state.auth_process is the one the moved code sees."""
        process = Process()
        worker = server.signin_worker
        with patch.object(server.state, "auth_process", None):
            server.state.auth_process = process
            try:
                self.assertIs(worker.state.auth_process, process)
                with patch.object(server, "codex_login_status", return_value={"status_ok": False}):
                    self.assertTrue(server.auth_status_payload()["process_running"])
            finally:
                server.state.auth_process = None
            self.assertIsNone(worker.state.auth_process)


class ReplacedNameTests(unittest.TestCase):
    """A replaced name on server is the one the moved code uses, in one table of like cases."""

    def test_a_replaced_codex_login_status_reaches_the_moved_code(self):
        """Each row replaces codex_login_status on server, calls one moved name and expects the replaced answer."""
        value = "x" * 40  # An invented value, made at run time; never a text that looks like a key.
        cases = (
            # label, the replaced status, what to call, the expected answer
            ("the start at start-up reads it", {"status_ok": True, "message": value}, "start", value),
            ("the payload shows it", {"status_ok": False, "message": value}, "payload", value),
        )
        for label, status, call, expected in cases:
            with self.subTest(case=label), ExitStack() as stack:
                stack.enter_context(patch.object(server, "codex_login_status", return_value=status))
                stack.enter_context(patch.object(server, "notify"))
                stack.enter_context(patch.object(server, "dismiss_persistent_notification"))
                if call == "start":
                    folder = Path(stack.enter_context(tempfile.TemporaryDirectory()))
                    stack.enter_context(patch.object(server.paths, "auto_sign_in_mark", folder / "no-such-mark"))
                    updates: list[dict] = []
                    refreshes: list[bool] = []
                    stack.enter_context(patch.object(server, "update_auth_state",
                                                     side_effect=lambda **kw: updates.append(kw)))
                    stack.enter_context(patch.object(server, "refresh_usage_status_async",
                                                     side_effect=lambda force=False: refreshes.append(force)))
                    server.auto_start_login_if_needed()
                    self.assertEqual(updates, [{"status": "authenticated", "message": expected}])
                    self.assertEqual(refreshes, [False])
                else:
                    stack.enter_context(patch.object(server.state, "auth_process", None))
                    stack.enter_context(patch.dict(server.state.auth_state, {"status": "waiting_for_user"}, clear=True))
                    payload = server.auth_status_payload()
                    self.assertEqual(payload["codex_login"]["message"], expected)
                    self.assertFalse(payload["pending"])

    def test_a_replaced_auth_signature_reaches_the_moved_code(self):
        """Each row records an answer under one auth.json signature and answers a live read with another; the
        answer stands only when the two match.
        """
        cases = (
            # label, the recorded signature, the live signature, whether it was kept, the expected state
            ("the file matches the record", (11, 22), (11, 22), True, "rejected"),
            ("the file changed after the record", (11, 22), (33, 44), False, "unchecked"),
        )
        for label, recorded, live, kept, expected in cases:
            with self.subTest(case=label), \
                    patch.dict(server.state.sign_in_check,
                               {"result": "", "auth_signature": None, "checked_at": ""}, clear=True), \
                    patch.object(server, "_auth_signature", return_value=live):
                self.assertIs(server.record_sign_in_check("rejected", recorded), kept)
                self.assertEqual(server.sign_in_server_state()["result"], expected)


class CancelTests(unittest.TestCase):
    """Cancel reaches the moved code: it stops the process server holds, and a cancel at the start wins."""

    def test_a_value_set_as_state_auth_process_is_the_one_cancel_stops(self):
        process = Process()
        with (patch.object(server.state, "auth_process", process),
              patch.dict(server.state.auth_state, {"login_id": "L1", "status": "waiting_for_user"}, clear=True),
              patch.object(server, "codex_login_status",
                           return_value={"status_ok": False, "server_check": "unchecked"}),
              patch.object(server, "dismiss_persistent_notification")):
            answer = server.cancel_codex_login()
            self.assertTrue(process.stopped.is_set(), "Cancel stopped the process server held")
            self.assertIsNone(server.state.auth_process)
            self.assertEqual(server.state.auth_state["canceled_login_id"], "L1")
        self.assertEqual(answer["status"], "canceled")
        self.assertEqual(answer["user_code"], "")

    def test_a_cancel_during_the_start_leaves_the_state_canceled(self):
        """Cancel waits for the start's lock, then stops the process the start stored; no failure is reported."""
        process = Process()
        cancels = []

        def start(*args, **kwargs):
            cancel = threading.Thread(target=server.cancel_codex_login, daemon=True)
            cancels.append(cancel)
            cancel.start()
            cancel.join(timeout=0.2)  # The start still holds the lock; Cancel waits for it.
            return process

        with (patch.object(server.subprocess, "Popen", side_effect=start),
              patch.object(server.state, "auth_process", None),
              patch.dict(server.state.auth_state, {"status": "queued", "login_id": "L1"}, clear=True),
              patch.object(server, "codex_login_status", return_value={"status_ok": False}),
              patch.object(server, "dismiss_persistent_notification"),
              patch.object(server, "notify") as notify):
            try:
                server.run_codex_device_login("L1")
            finally:
                for cancel in cancels:
                    cancel.join(timeout=10)
            self.assertFalse(any(cancel.is_alive() for cancel in cancels))
            self.assertTrue(process.stopped.is_set())
            self.assertEqual(server.state.auth_state["status"], "canceled")
            self.assertIsNone(server.state.auth_process)
            notify.assert_not_called()


class MovedBehaviourTests(unittest.TestCase):
    """The moved code itself, in one table of like cases per function; each row turns red under the mutation
    the check found no test for."""

    def test_parse_login_output_reads_the_link_the_code_and_the_lifetime(self):
        """Each row parses one sign-in output line and expects the link, the code and the lifetime in minutes.

        The row without a lifetime turns red when the lifetime condition is turned around: the empty branch then
        calls group on no match.
        """
        full = "Visit https://sign-in.example/value and enter the code ABCD-EFGH2 (expires in 15 minutes)\n"
        cases = (
            # label, the line, the expected link, code and lifetime in minutes
            ("the line holds a link, a code and a lifetime", full,
             "https://sign-in.example/value", "ABCD-EFGH2", "15"),
            ("the line has no lifetime", "Visit https://sign-in.example/value and enter the code ABCD-EFGH2\n",
             "https://sign-in.example/value", "ABCD-EFGH2", ""),
            ("the line has no code and no lifetime", "Visit https://sign-in.example/value\n",
             "https://sign-in.example/value", "", ""),
        )
        for label, given, url, code, minutes in cases:
            with self.subTest(case=label):
                parsed = server.parse_login_output(given)
                self.assertEqual(parsed, {"url": url, "code": code, "minutes": minutes})

    def test_the_notice_text_follows_the_code(self):
        """Each row sends one sign-in notice and expects the title and text that belong to a known code or to none."""
        cases = (
            # label, the code, the expected title, the text the notice must hold, the text it must not hold
            ("a code is known", "value", "Codex CLI sign-in code",
             "OpenAI will ask for this code", "Waiting for Codex CLI"),
            ("no code yet", "", "Codex CLI sign-in",
             "Waiting for Codex CLI to print the one-time code", "OpenAI will ask for this code"),
        )
        for label, code, title, holds, not_holds in cases:
            with self.subTest(case=label), patch.object(server, "create_persistent_notification") as notice:
                self.assertEqual(server.notify_codex_login_ready("L1", "https://sign-in.example/value", code), "")
            notice.assert_called_once()
            sent_title, sent_message, sent_id = notice.call_args.args
            self.assertEqual(sent_title, title)
            self.assertEqual(sent_id, server.AUTH_NOTIFY_ID)
            self.assertIn(holds, sent_message)
            self.assertNotIn(not_holds, sent_message)
            if code:
                self.assertIn(f"**`{code}`**", sent_message)

    def test_the_reader_notifies_with_the_code_and_keeps_the_first_one(self):
        """Each row feeds the reader and expects the notices and the shown code of that output.

        The notice counts turn red when the reader's notify condition is turned around: the reader then never
        notifies, and the shown code alone cannot tell the two apart.
        """
        first = "Visit https://sign-in.example/value and enter the code ABCD-EFGH2 (expires in 15 minutes)\n"
        later = "Code refreshed: WXYZ-12345\n"
        link_only = "Visit https://sign-in.example/value\n"
        code_line = "Enter the code ABCD-EFGH2 (expires in 15 minutes)\n"
        cases = (
            # label, the lines, the expected number of notices, the expected shown code
            ("the code arrives with the link, and a later code never replaces it", [first, later], 1, "ABCD-EFGH2"),
            ("the code arrives after the link", [link_only, code_line], 2, "ABCD-EFGH2"),
        )
        for label, lines, count, code in cases:
            with (self.subTest(case=label),
                  patch.object(server, "create_persistent_notification") as notice,
                  patch.object(server, "write_task_log"),
                  patch.dict(server.state.auth_state, {"login_id": "L1"}, clear=True)):
                handle = io.StringIO("".join(lines))
                server.auth_reader_thread(handle)
                # The state is read while the patch holds it; patch.dict puts the old contents back on exit.
                self.assertEqual(notice.call_count, count)
                self.assertEqual(server.state.auth_state["status"], "waiting_for_user")
                self.assertEqual(server.state.auth_state["user_code"], code)
                self.assertEqual(server.state.auth_state["login_id"], "L1")
                if count == 1:
                    self.assertIn("**`ABCD-EFGH2`**", notice.call_args.args[1])
                else:
                    self.assertIn("Waiting for Codex CLI to print the one-time code", notice.call_args_list[0].args[1])
                    self.assertIn("**`ABCD-EFGH2`**", notice.call_args_list[1].args[1])

    def test_a_second_start_does_not_replace_a_running_sign_in(self):
        """Each row starts a sign-in and expects the running one kept or a new one started.

        The running row turns red when the start's "already running" condition is turned around: a new sign-in
        would then start and overwrite the state. The empty row turns red when the condition turns around the
        other way: no sign-in would start at all.
        """
        cases = (
            # label, the process the server holds, whether a new sign-in must start
            ("a sign-in is already running", Running(), False),
            ("nothing is running", None, True),
        )
        for label, process, starts in cases:
            with (self.subTest(case=label),
                  patch.object(server.state, "auth_process", process),
                  patch.dict(server.state.auth_state,
                             {"login_id": "L1", "status": "waiting_for_user", "user_code": "ABCD-EFGH2"}
                             if not starts else {}, clear=True),
                  patch.object(server.threading, "Thread") as thread,
                  patch.object(server, "codex_login_status", return_value={"status_ok": False})):
                payload = server.start_codex_login_flow()
                # The state is read while the patch holds it; patch.dict puts the old contents back on exit.
                if starts:
                    thread.assert_called_once()
                    self.assertEqual(server.state.auth_state["status"], "queued")
                    self.assertTrue(server.state.auth_state["login_id"])
                    self.assertFalse(payload["process_running"])
                else:
                    thread.assert_not_called()
                    self.assertEqual(server.state.auth_state["login_id"], "L1")
                    self.assertEqual(server.state.auth_state["user_code"], "ABCD-EFGH2")
                    self.assertTrue(payload["pending"])

    def test_logout_stops_only_a_running_sign_in(self):
        """Each row signs out and expects the running sign-in stopped, or none stopped without an error.

        The empty row turns red when the stop condition is turned around: the code then calls terminate on no
        process. The running row turns red the same way: the process would never be stopped.
        """
        for label, process, stopped in (("no sign-in is running", None, None),
                                        ("a sign-in is running", Process(), True)):
            with (self.subTest(case=label),
                  patch.object(server.state, "auth_process", process),
                  patch.dict(server.state.auth_state, {}, clear=True),
                  patch.object(server.subprocess, "run",
                               return_value=types.SimpleNamespace(returncode=0, stdout="", stderr="")),
                  patch.object(server, "codex_login_status", return_value={"status_ok": False}),
                  patch.object(server, "active_task_id", return_value=None),
                  patch.object(server, "stop_remote_control_for_sign_out"),
                  patch.object(server, "dismiss_persistent_notification"),
                  patch.object(server, "forget_default_model"),
                  patch.object(server, "notify"),
                  patch.object(server, "refresh_usage_status_async")):
                answer = server.logout_codex()
                # The state is read while the patches hold it; patch.dict and patch.object put the old
                # contents back on exit.
                self.assertTrue(answer["ok"], answer.get("error"))
                self.assertEqual(server.state.auth_state["status"], "logged_out")
                self.assertIsNone(server.state.auth_process)
                if stopped is not None:
                    self.assertTrue(process.stopped.is_set(), "the running sign-in was stopped")


class EndedSignInTextTests(unittest.TestCase):
    """The words an ended sign-in leaves: they say where to sign in again, in the person's own words only."""

    def test_a_failed_turn_says_where_to_sign_in_again(self):
        """Each row fails one launch and expects the one sentence the task ends with.

        The first row's failure is a refusal by OpenAI, so the ended sign-in's sentence takes the place of the
        launch's own; the row holds that sentence whole, so it is red on the sentence that sent the person to "the
        worker page", a name of the worker's own that no screen shows. Both rows turn red on any word of the worker's
        own: its own name, or a `returncode=` line. The second row keeps the launch's own sentence when the failure
        is not about the sign-in, and so holds no word of the ended sign-in.
        """
        refused = "workspace routing discovery unauthorized (401)"
        ended = "Your ChatGPT sign-in has expired or was revoked. Sign in again in the Codex app."
        cases = (
            # label, what Codex gave, the whole sentence the task must end with (None: the launch keeps its own),
            # the words that sentence must hold, the words it must not hold
            ("OpenAI refused the sign-in", refused, ended, ("sign in again", "the Codex app"),
             ("worker page", "worker", "returncode")),
            ("the launch failed for another reason", "no such file or directory", None, ("Could not start",),
             ("worker page", "worker", "returncode", "the Codex app", "expired")),
        )
        for label, failure, sentence, holds, not_holds in cases:
            with self.subTest(case=label), ExitStack() as stack:
                summaries: list[str] = []
                stack.enter_context(patch.object(server, "record_diagnostic"))
                stack.enter_context(patch.object(server, "task_cancellation_requested", return_value=False))
                stack.enter_context(patch.object(server, "write_task_log"))
                stack.enter_context(patch.object(
                    server, "update_task",
                    side_effect=lambda _task_id, **fields: summaries.append(str(fields["summary"])) or True))
                stack.enter_context(patch.object(server, "fire_ha_event", return_value=(True, "")))
                stack.enter_context(patch.object(server, "notify_task_outcome"))
                stack.enter_context(patch.object(server, "refresh_usage_status_async"))
                stack.enter_context(patch.dict(server.state.sign_in_check,
                                               {"result": "", "auth_signature": None, "checked_at": ""}, clear=True))
                # The summary the task ends with is what the chat shows and what the codex_cli_task_result event
                # carries. A failed turn sends no notice: notices.py sends one only for a question.
                server.fail_task_launch("20261229T000000Z-t000001", RuntimeError(failure))
                self.assertEqual(len(summaries), 1, summaries)
                text = summaries[0]
                if sentence is not None:
                    # The summary is the whole sentence of the row, with none of the launch's own words in it.
                    self.assertEqual(text, sentence)
                lowered = text.casefold()
                for word in holds:
                    self.assertIn(word.casefold(), lowered)
                for word in not_holds:
                    self.assertNotIn(word, lowered)


class WorkerSignInReaderRaceTests(unittest.TestCase):
    """A canceled or replaced login reader never restores codes or leaves a stale notice."""

    def test_reader_canceled_during_notify_clears_state_and_dismisses_notice(self):
        events: list[str] = []

        def cancel_on_notify(title, message, notify_id):
            events.append("notify")
            server.cancel_codex_login()
            return True

        def record_dismiss(notify_id):
            events.append("dismiss")

        line = "Visit https://sign-in.example/value and enter the code ABCD-EFGH2 (expires in 15 minutes)\n"
        with ExitStack() as stack:
            stack.enter_context(patch.object(server.state, "auth_process", None))
            stack.enter_context(patch.dict(server.state.auth_state, {"login_id": "L1", "status": "starting"}, clear=True))
            stack.enter_context(patch.object(server, "codex_login_status", return_value={"status_ok": False}))
            stack.enter_context(patch.object(server, "write_task_log"))
            stack.enter_context(patch.object(server, "create_persistent_notification", side_effect=cancel_on_notify))
            stack.enter_context(patch.object(server, "dismiss_persistent_notification", side_effect=record_dismiss))

            server.auth_reader_thread(io.StringIO(line), "L1")

            self.assertEqual(server.state.auth_state["status"], "canceled")
            self.assertEqual(server.state.auth_state["user_code"], "")
            self.assertEqual(server.state.auth_state["verification_url"], "")
            self.assertEqual(events, ["notify", "dismiss", "dismiss"])

    def test_reader_does_not_write_old_code_into_replacement_login(self):
        def replace_login(*_args):
            with server.state.auth_lock:
                server.state.auth_state.clear()
                server.state.auth_state.update(
                    login_id="L2", status="queued", verification_url="", user_code="", output=""
                )

        line = "Visit https://sign-in.example/value and enter the code ABCD-EFGH2 (expires in 15 minutes)\n"
        with ExitStack() as stack:
            stack.enter_context(patch.object(server.state, "auth_process", None))
            stack.enter_context(patch.dict(server.state.auth_state, {"login_id": "L1", "status": "starting"}, clear=True))
            stack.enter_context(patch.object(server, "write_task_log", side_effect=replace_login))
            notify = stack.enter_context(patch.object(server, "create_persistent_notification"))
            dismiss = stack.enter_context(patch.object(server, "dismiss_persistent_notification"))

            server.auth_reader_thread(io.StringIO(line), "L1")

            notify.assert_not_called()
            dismiss.assert_not_called()
            self.assertEqual(server.state.auth_state["login_id"], "L2")
            self.assertEqual(server.state.auth_state["status"], "queued")
            self.assertEqual(server.state.auth_state["user_code"], "")
            self.assertEqual(server.state.auth_state["verification_url"], "")

    def test_reader_else_branch_does_not_write_output_after_cancel(self):
        calls = 0

        def cancel_on_second_redact(text):
            nonlocal calls
            calls += 1
            if calls == 2:
                server.cancel_codex_login()
            return text

        lines = "Visit https://sign-in.example/value\nwaiting for code\n"
        with ExitStack() as stack:
            stack.enter_context(patch.object(server.state, "auth_process", None))
            stack.enter_context(patch.dict(server.state.auth_state, {"login_id": "L1", "status": "starting"}, clear=True))
            stack.enter_context(patch.object(server, "codex_login_status", return_value={"status_ok": False}))
            stack.enter_context(patch.object(server, "write_task_log"))
            stack.enter_context(patch.object(server, "create_persistent_notification", return_value=True))
            stack.enter_context(patch.object(server, "dismiss_persistent_notification"))
            stack.enter_context(patch.object(server, "redact", side_effect=cancel_on_second_redact))

            server.auth_reader_thread(io.StringIO(lines), "L1")

            self.assertEqual(server.state.auth_state["status"], "canceled")
            self.assertEqual(server.state.auth_state["output"], "")


if __name__ == "__main__":
    unittest.main()