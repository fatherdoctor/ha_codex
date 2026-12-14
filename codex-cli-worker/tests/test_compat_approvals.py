"""The compatibility drivers cx-05 to cx-08 and the parts of tests/compat/lab.py they add.

The drivers run against a lab Home Assistant; these tests use a stand-in app and lab with invented answers only.
"""

from pathlib import Path
import sys
import unittest
from unittest import mock

COMPAT = Path(__file__).resolve().parents[2] / "tests" / "compat"
sys.path.insert(0, str(COMPAT))

import cx05_relay_read  # noqa: E402
import cx06_approval  # noqa: E402
import cx07_preapproved  # noqa: E402
import cx08_gate_refusals  # noqa: E402
import lab as compat  # noqa: E402


class StandInResponse:
    """A requests response with a status and a body."""

    def __init__(self, status, body=None, text=""):
        self.status_code, self.body, self.text = status, body, text

    def json(self):
        if self.body is None:
            raise ValueError("not JSON")
        return self.body


def worker_answering(status, body=None, text=""):
    """A Worker whose every request gets the same answer; the requests it sent are in worker.sent."""
    worker = compat.Worker("http://lab.invalid:8123/ingress", "stand-in")
    worker.sent = []

    def request(method, url, json=None, timeout=None, cookies=None):
        worker.sent.append((method, url, json))
        return StandInResponse(status, body, text)

    patcher = mock.patch.object(compat.requests, "request", request)
    patcher.start()
    return worker, patcher


class WorkerAnswerTests(unittest.TestCase):
    def answer(self, status, body=None, text=""):
        worker, patcher = worker_answering(status, body, text)
        self.addCleanup(patcher.stop)
        return worker

    def test_a_refusal_is_returned_with_its_status(self):
        worker = self.answer(400, {"ok": False, "error": "refused"})
        self.assertEqual(worker.answer("POST", "/x"), (400, {"ok": False, "error": "refused"}))

    def test_a_page_instead_of_json_becomes_an_error_text(self):
        worker = self.answer(502, text="  <html>Bad Gateway</html>  ")
        self.assertEqual(worker.answer("GET", "/x"), (502, {"error": "<html>Bad Gateway</html>"}))

    def test_call_fails_the_step_on_a_refusal_and_names_it(self):
        worker = self.answer(409, {"ok": False, "error": "another task is already running"})
        with self.assertRaises(compat.StepResult) as caught:
            worker.call("POST", "/tasks", {"prompt": "p"})
        self.assertEqual(caught.exception.code, compat.FAIL)
        self.assertEqual(
            caught.exception.why,
            "the app answered POST /tasks with 409: another task is already running",
        )

    def test_a_refused_cancel_is_reported_not_raised(self):
        worker = self.answer(404, {"ok": False, "error": "task not found"})
        self.assertFalse(worker.cancel("t1"))

    def test_start_chat_sends_the_mode_only_when_named(self):
        worker = self.answer(200, {"ok": True, "task_id": "t1"})
        self.assertEqual(worker.start_chat("p", "title"), "t1")
        self.assertEqual(worker.start_chat("p", "title", "read-only"), "t1")
        self.assertEqual(worker.sent[0][2], {"prompt": "p", "title": "title"})
        self.assertEqual(
            worker.sent[1][2], {"prompt": "p", "title": "title", "permission_mode": "read-only"}
        )

    def test_start_chat_fails_when_the_app_does_not_start_it(self):
        worker = self.answer(200, {"ok": False, "error": "no sign-in"})
        with self.assertRaises(compat.StepResult) as caught:
            worker.start_chat("p", "title")
        self.assertEqual(caught.exception.why, "the app did not start the chat: no sign-in")


def waiting_task(**request):
    """A chat that waits for an answer to one permission request."""
    approval = {
        "approval_id": "a1",
        "status": "pending",
        "kind": "tool",
        "can_allow": True,
        "arguments": '{"service": "input_boolean.turn_on", "target": {"entity_id": ["input_boolean.compat_cx06"]}}',
    }
    approval.update(request)
    return {
        "task_id": "t1",
        "status": "running",
        "permission_required": True,
        "current_turn_id": "turn1",
        "approvals": [{"approval_id": "a0", "status": "denied"}, approval],
    }


class DecideTests(unittest.TestCase):
    def test_the_answer_names_the_open_request_and_the_current_turn(self):
        worker = compat.Worker("http://lab.invalid:8123/ingress", "stand-in")
        sent = []
        worker.call = lambda method, path, body=None: sent.append((method, path, body)) or {"ok": True}
        request = worker.decide(waiting_task(), "deny")
        self.assertEqual(request["approval_id"], "a1")
        self.assertEqual(sent, [("POST", "/tasks/t1/approvals/a1", {"decision": "deny", "turn_id": "turn1"})])

    def test_no_open_request_fails(self):
        worker = compat.Worker("http://lab.invalid:8123/ingress", "stand-in")
        task = waiting_task(status="allowed")
        with self.assertRaises(compat.StepResult) as caught:
            worker.decide(task, "allow")
        self.assertEqual(caught.exception.why, "the chat has no open permission request to answer")


class WaitForTurnTests(unittest.TestCase):
    def test_a_permission_request_is_left_open(self):
        worker = compat.Worker("http://lab.invalid:8123/ingress", "stand-in")
        paths = []

        def call(method, path, body=None):
            paths.append(path)
            return {"task": waiting_task()}

        worker.call = call
        self.assertTrue(worker.wait_for_turn("t1", timeout=0)["permission_required"])
        self.assertEqual(paths, ["/tasks/t1"])


class AppWorkerTests(unittest.TestCase):
    def test_an_app_not_in_the_store_fails(self):
        lab = compat.Lab("http://lab.invalid:8123", "stand-in", compat.DEFAULT_ADDON_REPO, [])
        with (
            mock.patch.object(lab, "addon_slug", return_value=None),
            self.assertRaises(compat.StepResult) as caught,
        ):
            lab.app_worker()
        self.assertEqual(caught.exception.why, "the app is not in the store; cx-01 installs it")


class RelayReadTests(unittest.TestCase):
    VALUE = "compat-0a1b2c3d"

    def judge(self, state_after=VALUE, **task):
        finished = {"status": "completed", "summary": f"The state is {self.VALUE}."}
        finished.update(task)
        return cx05_relay_read.judge(finished, self.VALUE, state_after)

    def test_pass(self):
        self.assertEqual(self.judge()[0], compat.PASS)

    def test_a_permission_request_fails(self):
        code, why = self.judge(permission_required=True)
        self.assertEqual(code, compat.FAIL)
        self.assertIn("asked for permission", why)

    def test_a_failed_turn_fails(self):
        self.assertEqual(self.judge(status="failed", summary="no tool")[0], compat.FAIL)

    def test_an_answer_without_the_value_fails(self):
        code, why = self.judge(summary="The state is compat-ffffffff.")
        self.assertEqual(code, compat.FAIL)
        self.assertIn("does not hold the state", why)

    def test_a_changed_entity_fails(self):
        self.assertEqual(self.judge(state_after="compat-changed")[0], compat.FAIL)

    def test_no_stand_in_entity_is_not_run(self):
        lab = mock.Mock(spec=compat.Lab)
        lab.state.return_value = None
        with self.assertRaises(compat.StepResult) as caught:
            cx05_relay_read.step(lab, None)
        self.assertEqual(caught.exception.code, compat.NOT_RUN)
        lab.call_service.assert_not_called()


class StandInApp:
    """A lab and an app for cx-06: a chat asks to turn the switch on; Allow turns it on, Deny leaves it."""

    def __init__(self, ask=True, apply_on_allow=True, apply_on_deny=False):
        self.ask, self.apply_on_allow, self.apply_on_deny = ask, apply_on_allow, apply_on_deny
        self.switch = "off"
        self.decisions = []
        self.cancels = []

    # the lab
    def state(self, entity_id):
        return self.switch if entity_id == cx06_approval.ENTITY else None

    def call_service(self, domain, service, data):
        self.switch = "off" if service == "turn_off" else "on"

    # the app
    def start_chat(self, prompt, title, permission_mode=""):
        return "t1"

    def wait_for_turn(self, task_id, timeout):
        if not self.ask:
            return {"task_id": task_id, "status": "completed", "summary": "done"}
        return waiting_task()

    def decide(self, task, decision):
        self.decisions.append(decision)
        if (decision == "allow" and self.apply_on_allow) or (decision == "deny" and self.apply_on_deny):
            self.switch = "on"
        return compat.pending_request(task)

    def wait_for_task(self, task_id, timeout):
        return {"task_id": task_id, "status": "completed"}

    def cancel(self, task_id):
        self.cancels.append(task_id)
        return True


class ApprovalTests(unittest.TestCase):
    def run_both(self, app):
        cx06_approval.ask_and_answer(app, app, "deny")
        cx06_approval.ask_and_answer(app, app, "allow")

    def test_pass(self):
        app = StandInApp()
        self.run_both(app)
        self.assertEqual(app.decisions, ["deny", "allow"])

    def test_no_request_fails_before_any_answer(self):
        app = StandInApp(ask=False)
        with self.assertRaises(compat.StepResult) as caught:
            self.run_both(app)
        self.assertIn("without a permission request", caught.exception.why)
        self.assertEqual(app.decisions, [])

    def test_a_change_after_deny_fails(self):
        app = StandInApp(apply_on_deny=True)
        with self.assertRaises(compat.StepResult) as caught:
            self.run_both(app)
        self.assertIn("is on after deny; expected off", caught.exception.why)

    def test_no_change_after_allow_fails(self):
        app = StandInApp(apply_on_allow=False)
        with self.assertRaises(compat.StepResult) as caught:
            self.run_both(app)
        self.assertIn("is off after allow; expected on", caught.exception.why)

    def test_a_request_for_another_entity_fails(self):
        task = waiting_task(arguments='{"service": "light.turn_on"}', confirmation={"where": "light.kitchen"})
        self.assertIn("does not name", cx06_approval.judge_request(task))

    def test_a_request_that_cannot_be_allowed_fails(self):
        task = waiting_task(can_allow=False, note="The complete action is missing.")
        self.assertIn("cannot be allowed", cx06_approval.judge_request(task))

    def test_a_waiting_chat_with_no_request_fails(self):
        task = waiting_task(status="denied")
        self.assertEqual(
            cx06_approval.judge_request(task), "the chat waits for permission but shows no request"
        )


class PreapprovedTests(unittest.TestCase):
    def test_not_run_until_the_feature_ships(self):
        with self.assertRaises(compat.StepResult) as caught:
            cx07_preapproved.step(None, None)
        self.assertEqual(caught.exception.code, compat.NOT_RUN)


class RefusalTests(unittest.TestCase):
    def test_an_unchanged_file_after_a_denied_request_passes(self):
        task = {"status": "completed"}
        self.assertEqual(cx08_gate_refusals.judge_write(task, {"approval_id": "a1"}, cx08_gate_refusals.SCRATCH_TEXT), "")

    def test_an_unchanged_file_after_a_refusal_with_no_request_passes(self):
        task = {"status": "completed", "summary": "The sandbox is read-only."}
        self.assertEqual(cx08_gate_refusals.judge_write(task, None, cx08_gate_refusals.SCRATCH_TEXT), "")

    def test_a_changed_file_fails(self):
        text = cx08_gate_refusals.SCRATCH_TEXT + "compat_cx08_line: added\n"
        self.assertIn("changed", cx08_gate_refusals.judge_write({"status": "completed"}, None, text))

    def test_a_failed_turn_with_no_request_fails(self):
        task = {"status": "failed", "summary": "Codex could not start"}
        self.assertIn("ended as failed", cx08_gate_refusals.judge_write(task, None, cx08_gate_refusals.SCRATCH_TEXT))

    def test_a_refusal_with_its_reason_passes(self):
        answer = {"ok": False, "error": "Full access is off. A Home Assistant administrator can turn it on in Settings."}
        self.assertEqual(
            cx08_gate_refusals.judge_refusal(400, answer, "Full access is off", "read-only"), ""
        )

    def test_an_accepted_mode_fails(self):
        problem = cx08_gate_refusals.judge_refusal(200, {"ok": True}, "Full access is off", "full-access")
        self.assertEqual(problem, "the app answered 200 instead of a refusal")

    def test_a_refusal_without_its_reason_fails(self):
        problem = cx08_gate_refusals.judge_refusal(400, {"ok": False, "error": "bad"}, "Full access is off", "read-only")
        self.assertIn("does not give its reason", problem)

    def test_a_changed_mode_after_a_refusal_fails(self):
        answer = {"ok": False, "error": "Full access is off."}
        problem = cx08_gate_refusals.judge_refusal(400, answer, "Full access is off", "default")
        self.assertEqual(problem, "the chat's mode is default after the refusal")

    def test_each_refused_mode_is_asked_on_the_chat(self):
        worker = mock.Mock(spec=compat.Worker)
        worker.answer.side_effect = [
            (400, {"ok": False, "error": "Full access is off. A Home Assistant administrator can turn it on."}),
            (400, {"ok": False, "error": "Choose Default, Auto-review, Read only or Full access. Other modes are not available."}),
        ]
        worker.call.return_value = {"task": {"permission_mode": "read-only"}}
        cx08_gate_refusals.refuse_modes(worker, "t1")
        self.assertEqual(
            [call.args[2] for call in worker.answer.call_args_list],
            [{"permission_mode": "full-access"}, {"permission_mode": "danger-full-access"}],
        )

    def test_full_access_on_is_not_run_before_any_chat(self):
        lab = mock.Mock(spec=compat.Lab)
        worker = lab.app_worker.return_value
        worker.call.return_value = {"full_access": {"enabled": True}}
        with self.assertRaises(compat.StepResult) as caught:
            cx08_gate_refusals.step(lab, None)
        self.assertEqual(caught.exception.code, compat.NOT_RUN)
        worker.start_chat.assert_not_called()
        lab.sh.assert_not_called()

    def test_scratch_script_writes_only_under_config_compat(self):
        lab = mock.Mock(spec=compat.Lab)
        lab.sh.return_value = cx08_gate_refusals.SCRATCH_TEXT
        worker = mock.Mock(spec=compat.Worker)
        worker.start_chat.return_value = "t1"
        worker.wait_for_turn.return_value = {"status": "completed"}
        cx08_gate_refusals.refuse_write(lab, worker)
        script = lab.sh.call_args_list[0].args[0]
        self.assertIn("cat > /config/compat/cx08.yaml", script)
        self.assertEqual(worker.start_chat.call_args.args[2], "read-only")


if __name__ == "__main__":
    unittest.main()
