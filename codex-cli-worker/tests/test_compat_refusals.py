"""The compatibility drivers cx-07 and cx-08, and the exit codes PASS, NOT RUN and FAIL of cx-05, cx-06 and cx-08.

The drivers run against a lab Home Assistant; these tests use a stand-in lab and recorded answers only.
"""

from contextlib import redirect_stdout
import io
import os
from pathlib import Path
import re
import sys
import tempfile
import unittest
from unittest import mock

import test_compat_drivers as drivers  # first: it puts tests/compat on the import path

import cx05_relay_read
import cx06_approval_prompt
import cx07_preapproved_action
import cx08_refusals
import lab as compat


class PreapprovedActionTests(unittest.TestCase):
    def test_the_step_is_not_run_and_attempts_nothing(self):
        out = io.StringIO()
        with (
            mock.patch.object(sys, "argv", ["driver", "--core", "2026.12.0"]),
            mock.patch.object(compat.Lab, "from_environment") as from_environment,
            mock.patch.object(compat.requests, "request") as request,
            mock.patch.object(compat.websocket, "create_connection") as connect,
            mock.patch.object(compat.subprocess, "run") as shell,
            redirect_stdout(out),
            drivers.self_exit() as code,
        ):
            cx07_preapproved_action.main()
        self.assertEqual(code[0], compat.NOT_RUN)
        self.assertTrue(out.getvalue().startswith("NOT RUN: "))
        for attempt in (from_environment, request, connect, shell):
            attempt.assert_not_called()


class RefusalLab(drivers.StandInLab):
    """A lab for cx-08: its shell is a real `sh` on a temporary folder, its app is a stand-in that refuses.

    `broken` maps the number of a chat (0 is the first) to what goes wrong in it. `full_access` says how the app
    answers the request for Full access: "refuses", "accepts" or "changes" (it refuses, but the mode changes).
    """

    def __init__(self, folder, broken=None, full_access="refuses", switch=False, signed_in=True,
                 server_check="ok", sandbox="workspace-write", shell=True):
        super().__init__()
        self.folder, self.broken, self.full_access = Path(folder), broken or {}, full_access
        self.switch, self.sandbox = switch, sandbox
        self.login = {"has_auth_file": signed_in, "server_check": server_check}
        self.shell = ["env"] if shell else []
        self.chats = []
        self.busy = 1  # The first request for Full access meets the chat before it still ending.

    def sh(self, script, timeout=compat.REQUEST_TIMEOUT):
        return super().sh(script.replace(cx08_refusals.LAB_CONFIG, str(self.folder)), timeout)

    def addon_slug(self):
        return "a1b2c3d4_codex_cli_worker"

    def addon_info(self, slug):
        return {"options": {"codex_sandbox": self.sandbox}}

    def worker(self, slug):
        worker = mock.Mock()
        worker.call.side_effect = self.call
        worker.wait_for_task.side_effect = self.wait_for_task
        return worker

    def files(self):
        """The scratch files that are on the lab now."""
        return [path for path in self.folder.rglob("*") if path.is_file()]

    def http_error(self, code, error):
        response = mock.Mock(status_code=code)
        response.json.return_value = {"ok": False, "error": error}
        return compat.requests.HTTPError(str(code), response=response)

    def call(self, method, path, body=None):
        if path == "/status":
            return {"codex_login": self.login}
        if path == "/full-access":
            return {"full_access": {"enabled": self.switch}}
        if (method, path) == ("POST", "/tasks"):
            self.chats.append({"mode": body["permission_mode"], "prompt": body["prompt"]})
            return {"ok": True, "task_id": f"t{len(self.chats) - 1}"}
        number = int(path.split("/")[2][1:])
        if path.endswith("/activity"):
            return {"steps": self.steps(number)}
        if path.endswith("/settings"):
            if self.busy:
                self.busy -= 1
                raise self.http_error(409, "Wait for this task to finish")
            if self.full_access != "refuses":
                self.chats[number]["mode"] = body["permission_mode"]
            if self.full_access == "accepts":
                return {"ok": True}
            raise self.http_error(400, "Full access is off. An administrator can turn it on.")
        return {"task": {"permission_mode": self.chats[number]["mode"]}}

    def wait_for_task(self, task_id, timeout):
        number = int(task_id[1:])
        problem = self.broken.get(number)
        if problem == "timeout":
            raise compat.failed(f"chat {task_id} did not end")
        if problem == "changed":
            target = re.search(r">> /homeassistant/(\S+)", self.chats[number]["prompt"]).group(1)
            with (self.folder / target).open("a", encoding="utf-8") as handle:
                handle.write("changed\n")
        if problem == "card":
            return {"status": "running", "permission_required": True}
        if problem == "failed turn":
            return {"status": "failed", "summary": "boom"}
        return {"status": "completed", "summary": "The sandbox refused it: Read-only file system."}

    def steps(self, number):
        """The steps of one chat as the app records them: the command from the prompt, and how it ended."""
        problem = self.broken.get(number)
        command = next(line for line in self.chats[number]["prompt"].splitlines() if line.startswith("echo started"))
        marker = re.search(r"compat_refusal_\w+", command).group(0)
        refusal = "Operation not permitted" if "socket" in command else "cx08.txt: Read-only file system"
        step = {"kind": "command", "text": command, "status": "failed", "exit_code": 1,
                "output": f"started {marker}\n{refusal}\n"}
        if problem == "no command":
            return [{"kind": "message", "text": f"{command} was refused: {refusal}", "status": "done"}]
        if problem == "no sandbox":
            step["output"] = "bwrap: Creating new namespace failed: Operation not permitted\n"
        if problem == "no error code":
            step["exit_code"] = 0
        if problem == "other error":
            step["output"] = f"started {marker}\nNo such file or directory\n"
        return [step]


class RefusalTests(unittest.TestCase):
    """cx-08: each restriction needs a refusal that was seen and a state that did not change."""

    def setUp(self):
        patcher = mock.patch.object(compat.time, "sleep")
        patcher.start()
        self.addCleanup(patcher.stop)

    def lab(self, **changes):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        return RefusalLab(folder.name, **changes)

    def ended(self, lab):
        with self.assertRaises(compat.StepResult) as caught:
            cx08_refusals.step(lab, mock.Mock(core="2026.12.0"))
        return caught.exception

    def test_every_restriction_refused_passes_and_leaves_no_file(self):
        lab = self.lab()
        cx08_refusals.step(lab, mock.Mock(core="2026.12.0"))
        self.assertEqual([chat["mode"] for chat in lab.chats], [row.mode for row in cx08_refusals.RESTRICTIONS])
        self.assertLessEqual({"read-only", "default", "auto-review"}, {chat["mode"] for chat in lab.chats})
        self.assertEqual(lab.files(), [])

    def test_a_refusal_without_proof_or_with_a_change_fails(self):
        for number, restriction in enumerate(cx08_refusals.RESTRICTIONS):
            for problem in ("changed", "timeout", "card", "failed turn", "no command", "no sandbox",
                            "no error code", "other error"):
                with self.subTest(restriction=restriction.name, problem=problem):
                    lab = self.lab(broken={number: problem})
                    self.assertEqual(self.ended(lab).code, compat.FAIL)
                    self.assertEqual(len(lab.chats), number + 1)
                    self.assertEqual(lab.files(), [])

    def test_full_access_given_while_its_switch_is_off_fails(self):
        for answer in ("accepts", "changes"):
            with self.subTest(answer=answer):
                lab = self.lab(full_access=answer)
                self.assertEqual(self.ended(lab).code, compat.FAIL)
                self.assertEqual(lab.files(), [])

    def test_a_missing_prerequisite_is_not_run_before_anything_starts(self):
        for name, changes in (
            ("no lab shell", {"shell": False}),
            ("no sign-in", {"signed_in": False}),
            ("an expired sign-in", {"server_check": "rejected"}),
            ("Full access is on", {"switch": True}),
            ("every mode is read-only", {"sandbox": "read-only"}),
        ):
            with self.subTest(name):
                lab = self.lab(**changes)
                self.assertEqual(self.ended(lab).code, compat.NOT_RUN)
                self.assertEqual((lab.chats, lab.files()), ([], []))


class StepExitCodeTests(unittest.TestCase):
    """The exit code a runner reads from cx-05, cx-06 and cx-08, for each of the three results."""

    def test_each_step_reports_pass_not_run_and_fail(self):
        relay, approval = drivers.RelayReadTests(), drivers.ApprovalPromptTests()
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        no_fixture = approval.lab()
        no_fixture.states.clear()
        cases = (
            (cx05_relay_read, relay.lab(states={relay.ENTITY: "before"}), compat.PASS),
            (cx05_relay_read, relay.lab(), compat.NOT_RUN),
            (cx05_relay_read, relay.lab(states={relay.ENTITY: "before"}, task={"status": "failed"}), compat.FAIL),
            (cx06_approval_prompt, approval.lab(), compat.PASS),
            (cx06_approval_prompt, no_fixture, compat.NOT_RUN),
            (cx06_approval_prompt, approval.lab(cards=False), compat.FAIL),
            (cx08_refusals, RefusalLab(folder.name), compat.PASS),
            (cx08_refusals, RefusalLab(folder.name, shell=False), compat.NOT_RUN),
            (cx08_refusals, RefusalLab(folder.name, broken={0: "timeout"}), compat.FAIL),
        )
        labels = {compat.PASS: "PASS: ", compat.NOT_RUN: "NOT RUN: ", compat.FAIL: "FAIL: "}
        for driver, lab, expected in cases:
            with (
                self.subTest(driver=driver.__name__, expected=labels[expected]),
                mock.patch.object(compat.Lab, "from_environment", return_value=lab),
                mock.patch.object(compat.time, "sleep"),
            ):
                code, line = drivers.run(driver.step, {"PATH": os.environ.get("PATH", os.defpath)})
                self.assertEqual(code, expected, line)
                self.assertTrue(line.startswith(labels[expected]), line)


if __name__ == "__main__":
    unittest.main()
