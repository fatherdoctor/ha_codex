"""The compatibility drivers in tests/compat: settings, the lab check, exit codes and each step's pass rule.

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

COMPAT = Path(__file__).resolve().parents[2] / "tests" / "compat"
SERVER = Path(__file__).resolve().parents[1] / "server.py"
sys.path.insert(0, str(COMPAT))

import cx01_install  # noqa: E402
import cx02_sign_in  # noqa: E402
import cx03_chat_task  # noqa: E402
import cx04_file_edit  # noqa: E402
import cx05_relay_read  # noqa: E402
import cx06_approval_prompt  # noqa: E402
import cx07_preapproved_action  # noqa: E402
import cx08_refusals  # noqa: E402
import lab as compat  # noqa: E402


def run(step, environment):
    """Run a step through run_step with the given environment; return its exit code and its last line."""
    out = io.StringIO()
    with (
        mock.patch.dict(os.environ, environment, clear=True),
        mock.patch.object(sys, "argv", ["driver", "--core", "2026.12.0"]),
        redirect_stdout(out),
        self_exit() as code,
    ):
        compat.run_step("test", step)
    return code[0], out.getvalue().strip().splitlines()[-1]


class self_exit:
    """Catch sys.exit and keep its code."""

    def __enter__(self):
        self.code = [None]
        return self.code

    def __exit__(self, kind, value, traceback):
        if kind is SystemExit:
            self.code[0] = value.code
            return True
        return False


class StandInLab(compat.Lab):
    """A lab that answers from a dict instead of the network."""

    def __init__(self, up=True, marker="on", store=None):
        super().__init__(
            "http://lab.invalid:8123", "stand-in", compat.DEFAULT_ADDON_REPO, []
        )
        self.up, self.marker, self.store = up, marker, store or {}

    def is_up(self):
        return self.up

    def state(self, entity_id):
        return self.marker if entity_id == compat.LAB_MARKER_ENTITY else None

    def supervisor(self, method, endpoint, data=None, timeout=compat.REQUEST_TIMEOUT):
        return self.store


class FixtureLab(StandInLab):
    """A lab whose entities live in a dict; every state write is recorded and applied to the dict."""

    def __init__(self, states=None, **kwargs):
        super().__init__(**kwargs)
        self.states = dict(states or {})
        self.writes = []

    def state(self, entity_id):
        if entity_id == compat.LAB_MARKER_ENTITY:
            return self.marker
        return self.states.get(entity_id)

    def rest(self, method, path, body=None, *, text=False):
        self.writes.append((method, path, body))
        if path.startswith("/api/states/"):
            self.states[path[len("/api/states/") :]] = (body or {}).get("state")
        elif path.startswith("/api/services/input_boolean/turn_"):
            self.states[body["entity_id"]] = path.rsplit("_", 1)[1]
        return {}

    def written_states(self, entity_id):
        """The states written to one entity, in order: by a state write or by an input_boolean service."""
        written = []
        for _method, path, body in self.writes:
            if path == f"/api/states/{entity_id}":
                written.append(body.get("state"))
            elif path.startswith("/api/services/input_boolean/turn_") and body["entity_id"] == entity_id:
                written.append(path.rsplit("_", 1)[1])
        return written


class SettingsTests(unittest.TestCase):
    def test_missing_address_is_not_run(self):
        code, line = run(lambda lab, args: "never", {})
        self.assertEqual(code, compat.NOT_RUN)
        self.assertEqual(line, "NOT RUN: COMPAT_HA_URL is not set")

    def test_missing_token_file_is_not_run(self):
        code, line = run(
            lambda lab, args: "never",
            {
                "COMPAT_HA_URL": "http://lab.invalid:8123",
                "COMPAT_HA_TOKEN_FILE": "/nonexistent/token",
            },
        )
        self.assertEqual(code, compat.NOT_RUN)
        self.assertIn("cannot read COMPAT_HA_TOKEN_FILE", line)

    def test_settings_are_read(self):
        with tempfile.NamedTemporaryFile("w", suffix=".token", delete=False) as handle:
            handle.write("stand-in-token\n")
        self.addCleanup(os.unlink, handle.name)
        environment = {
            "COMPAT_HA_URL": "http://lab.invalid:8123/",
            "COMPAT_HA_TOKEN_FILE": handle.name,
            "COMPAT_LAB_SHELL": "ssh compat-lab",
        }
        with mock.patch.dict(os.environ, environment, clear=True):
            lab = compat.Lab.from_environment()
        self.assertEqual(lab.url, "http://lab.invalid:8123")
        self.assertEqual(lab.token, "stand-in-token")
        self.assertEqual(lab.addon_repo, compat.DEFAULT_ADDON_REPO)
        self.assertEqual(lab.shell, ["ssh", "compat-lab"])


class LabMarkerTests(unittest.TestCase):
    def test_instance_without_the_marker_is_not_run(self):
        with self.assertRaises(compat.StepResult) as caught:
            compat.require_lab(StandInLab(marker=None))
        self.assertEqual(caught.exception.code, compat.NOT_RUN)
        self.assertIn("not marked as a lab", caught.exception.why)

    def test_marker_off_is_not_run(self):
        with self.assertRaises(compat.StepResult) as caught:
            compat.require_lab(StandInLab(marker="off"))
        self.assertEqual(caught.exception.code, compat.NOT_RUN)

    def test_instance_that_does_not_answer_fails(self):
        with self.assertRaises(compat.StepResult) as caught:
            compat.require_lab(StandInLab(up=False))
        self.assertEqual(caught.exception.code, compat.FAIL)

    def test_marked_lab_passes_the_check(self):
        compat.require_lab(StandInLab())


class ExitCodeTests(unittest.TestCase):
    def setUp(self):
        patcher = mock.patch.object(
            compat.Lab, "from_environment", return_value=StandInLab()
        )
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_pass(self):
        self.assertEqual(
            run(lambda lab, args: f"ok on {args.core}", {}),
            (compat.PASS, "PASS: ok on 2026.12.0"),
        )

    def test_fail(self):
        def step(lab, args):
            raise compat.failed("the rule did not hold")

        self.assertEqual(run(step, {}), (compat.FAIL, "FAIL: the rule did not hold"))

    def test_a_crash_is_a_fail_never_a_pass(self):
        def step(lab, args):
            raise KeyError("integration")

        code, line = run(step, {})
        self.assertEqual(code, compat.FAIL)
        self.assertEqual(line, "FAIL: the driver stopped: KeyError: 'integration'")


class AppSlugTests(unittest.TestCase):
    STORE = {
        "repositories": [
            {"slug": "a1b2c3d4", "url": "https://github.com/fatherdoctor/ha_codex"},
            {"slug": "e5f6a7b8", "url": "https://github.com/someone/other"},
        ],
        "addons": [
            {"slug": "e5f6a7b8_codex_cli_worker", "repository": "e5f6a7b8"},
            {"slug": "a1b2c3d4_other_app", "repository": "a1b2c3d4"},
            {"slug": "a1b2c3d4_codex_cli_worker", "repository": "a1b2c3d4"},
        ],
    }

    def test_slug_comes_from_the_configured_repository(self):
        self.assertEqual(
            StandInLab(store=self.STORE).addon_slug(), "a1b2c3d4_codex_cli_worker"
        )

    def test_no_slug_when_the_repository_is_not_in_the_store(self):
        store = {
            "repositories": self.STORE["repositories"][1:],
            "addons": self.STORE["addons"],
        }
        self.assertIsNone(StandInLab(store=store).addon_slug())


class LabShellTests(unittest.TestCase):
    def test_no_shell_is_not_run(self):
        with self.assertRaises(compat.StepResult) as caught:
            StandInLab().sh("true")
        self.assertEqual(caught.exception.code, compat.NOT_RUN)

    def test_script_goes_to_sh_on_standard_input(self):
        lab = StandInLab()
        lab.shell = ["env"]
        self.assertEqual(lab.sh("echo one; echo two"), "one\ntwo\n")

    def test_a_failed_script_fails(self):
        lab = StandInLab()
        lab.shell = ["env"]
        with self.assertRaises(compat.StepResult) as caught:
            lab.sh("echo broken >&2; exit 3")
        self.assertEqual(caught.exception.code, compat.FAIL)
        self.assertIn("exited 3: broken", caught.exception.why)


class ErrorLineTests(unittest.TestCase):
    def test_error_lines_are_found(self):
        log = (
            "2026-12-01 10:00:00 INFO (MainThread) started\n"
            "2026-12-01 10:00:01 ERROR (MainThread) [custom_components.codex_cli] setup failed\n"
            "[ERROR] worker: could not start\n"
            "an ERRORS column is not an error line\n"
        )
        self.assertEqual(len(compat.error_lines(log)), 2)


class SignInTests(unittest.TestCase):
    def test_ok(self):
        login = {"has_auth_file": True, "status_ok": True, "server_check": "ok"}
        self.assertEqual(cx02_sign_in.judge(login)[0], compat.PASS)

    def test_rejected_is_not_run(self):
        login = {"has_auth_file": True, "status_ok": False, "server_check": "rejected"}
        code, why = cx02_sign_in.judge(login)
        self.assertEqual(code, compat.NOT_RUN)
        self.assertIn("sign-in expired", why)

    def test_no_sign_in_file_is_not_run(self):
        login = {
            "has_auth_file": False,
            "status_ok": False,
            "server_check": "unchecked",
        }
        self.assertEqual(cx02_sign_in.judge(login)[0], compat.NOT_RUN)

    def test_cli_refuses_the_file(self):
        login = {
            "has_auth_file": True,
            "status_ok": False,
            "server_check": "unchecked",
            "message": "bad file",
        }
        self.assertEqual(
            cx02_sign_in.judge(login),
            (compat.FAIL, "the Codex CLI does not accept the sign-in file: bad file"),
        )

    def test_no_answer_is_a_fail(self):
        login = {"has_auth_file": True, "status_ok": True, "server_check": "unchecked"}
        self.assertEqual(cx02_sign_in.judge(login)[0], compat.FAIL)

    def test_the_wait_outlasts_the_apps_usage_refresh_interval(self):
        # A status read starts the server check only when the app's last usage read is older than this interval,
        # so a shorter wait can report a good sign-in as a FAIL.
        source = SERVER.read_text(encoding="utf-8")
        self.assertIn(
            f"USAGE_REFRESH_INTERVAL_SECONDS = {cx02_sign_in.APP_USAGE_REFRESH_SECONDS}\n",
            source,
        )
        self.assertGreater(
            cx02_sign_in.CHECK_TIMEOUT, cx02_sign_in.APP_USAGE_REFRESH_SECONDS
        )


class ChatTaskTests(unittest.TestCase):
    def test_the_prompt_does_not_hold_the_word(self):
        self.assertNotIn(cx03_chat_task.WORD, cx03_chat_task.PROMPT)

    def test_console_errors_count_and_other_messages_do_not(self):
        messages = [
            ("log", "loaded"),
            ("warning", "slow"),
            ("error", "boom"),
            ("pageerror", "TypeError: x"),
        ]
        self.assertEqual(
            cx03_chat_task.console_problems(messages), ["boom", "TypeError: x"]
        )


class MissingBrowserTests(unittest.TestCase):
    """The Playwright package without its Chromium browser is NOT RUN, never a compatibility failure."""

    def test_an_absent_browser_is_not_run_before_any_launch(self):
        chromium = mock.Mock(executable_path="/nonexistent/chromium")
        playwright = mock.MagicMock()
        playwright.__enter__.return_value = mock.Mock(chromium=chromium)
        sync_api = mock.Mock(sync_playwright=mock.Mock(return_value=playwright), TimeoutError=TimeoutError)
        lab = StandInLab()
        lab.addon_slug = lambda: "abc_codex_cli_worker"
        lab.worker = lambda slug: mock.Mock(session="s", base_url="http://lab.invalid:8123/x")
        with (
            mock.patch.dict(sys.modules, {"playwright": mock.Mock(), "playwright.sync_api": sync_api}),
            self.assertRaises(compat.StepResult) as caught,
        ):
            cx03_chat_task.step(lab, None)
        self.assertEqual(caught.exception.code, compat.NOT_RUN)
        self.assertIn("Chromium browser for Playwright is not installed", caught.exception.why)
        chromium.launch.assert_not_called()


class SupervisorCallTests(unittest.TestCase):
    """Lab.supervisor through the real Lab.ws, with a stand-in WebSocket (StandInLab replaces supervisor)."""

    def test_the_command_timeout_is_in_the_message_and_the_socket_waits_longer(self):
        sent = []
        connection = mock.Mock()
        connection.recv.side_effect = [
            '{"type": "auth_required"}',
            '{"type": "auth_ok"}',
            '{"id": 1, "type": "result", "success": true, "result": {"addons": []}}',
        ]
        connection.send.side_effect = sent.append
        lab = compat.Lab("http://lab.invalid:8123", "stand-in", compat.DEFAULT_ADDON_REPO, [])
        with mock.patch.object(compat.websocket, "create_connection", return_value=connection) as create:
            self.assertEqual(lab.supervisor("get", "/store", timeout=30), {"addons": []})
        create.assert_called_once_with("ws://lab.invalid:8123/api/websocket", timeout=40)
        self.assertEqual(
            compat.json.loads(sent[-1]),
            {"id": 1, "type": "supervisor/api", "endpoint": "/store", "method": "get", "timeout": 30},
        )
        connection.close.assert_called_once()


class FileEditTests(unittest.TestCase):
    LINE = "compat_marker_1767225600: added"

    def finished(self, **changes):
        task = {
            "status": "completed",
            "changes": {"added": [], "changed": ["compat/scratch.yaml"], "deleted": []},
            "backups": [
                {
                    "path": "compat/scratch.yaml",
                    "status": "saved",
                    "copy": "backups/compat/scratch.yaml",
                }
            ],
            "config_check": {"result": "valid", "errors": "", "warnings": ""},
        }
        task.update(changes)
        return task

    def text(self, extra=""):
        return cx04_file_edit.SCRATCH_TEXT + extra + self.LINE + "\n"

    def judge(self, task, text=None):
        return cx04_file_edit.judge(
            task, self.text() if text is None else text, self.LINE
        )

    def test_pass(self):
        self.assertEqual(self.judge(self.finished())[0], compat.PASS)

    def test_a_permission_request_fails(self):
        self.assertIn(
            "asked for permission",
            self.judge(self.finished(permission_required=True))[1],
        )

    def test_a_failed_turn_fails(self):
        self.assertEqual(self.judge(self.finished(status="failed"))[0], compat.FAIL)

    def test_the_file_must_be_listed_as_changed(self):
        task = self.finished(
            changes={"added": ["compat/scratch.yaml"], "changed": [], "deleted": []}
        )
        self.assertIn("as changed", self.judge(task)[1])

    def test_the_previous_version_must_be_saved(self):
        for backups in (
            [],
            [{"path": "compat/scratch.yaml", "status": "missing", "copy": ""}],
        ):
            with self.subTest(backups=backups):
                self.assertIn(
                    "no saved copy", self.judge(self.finished(backups=backups))[1]
                )

    def test_the_configuration_check_must_be_valid(self):
        for result in ("disabled", "skipped", "unavailable", "invalid"):
            with self.subTest(result=result):
                task = self.finished(
                    config_check={"result": result, "errors": "", "warnings": ""}
                )
                self.assertEqual(self.judge(task)[0], compat.FAIL)

    def test_the_line_must_be_in_the_file(self):
        self.assertEqual(
            self.judge(self.finished(), cx04_file_edit.SCRATCH_TEXT)[1],
            "the line is not in the file",
        )

    def test_other_changes_fail(self):
        self.assertEqual(
            self.judge(self.finished(), self.text(extra="other: line\n"))[1],
            "the file is not the original lines with the one line added at the end",
        )

    def test_two_copies_or_a_line_at_the_start_fail(self):
        for name, text in (
            ("two copies", self.text() + self.LINE + "\n"),
            ("at the start", self.LINE + "\n" + cx04_file_edit.SCRATCH_TEXT),
        ):
            with self.subTest(name):
                self.assertEqual(self.judge(self.finished(), text)[0], compat.FAIL)

    def test_scratch_script_writes_only_under_config_compat(self):
        lab = StandInLab()
        with mock.patch.object(lab, "sh") as sh:
            cx04_file_edit.write_scratch(lab)
        script = sh.call_args.args[0]
        self.assertTrue(
            script.startswith(
                "mkdir -p /config/compat && cat > /config/compat/scratch.yaml <<'SCRATCH'\n"
            )
        )
        self.assertIn(cx04_file_edit.SCRATCH_TEXT, script)


class RelayReadTests(unittest.TestCase):
    """cx-05: the answer is judged against the state the driver read from the lab itself before the chat
    started, the prompt holds no state, and the fixture is put back also when the step fails."""

    ENTITY = cx05_relay_read.RELAY_ENTITY

    def lab(self, states=None, task=None, rewrite_to=None):
        """A lab with the stand-in worker: the chat answers with the state the entity holds at the end of
        the turn, unless `task` replaces the finished chat or `rewrite_to` makes the chat rewrite the
        entity and report the state it wrote itself."""
        lab = FixtureLab(states)
        prompts = []

        def call(method, path, body=None):
            if path == "/tasks":
                prompts.append(body.get("prompt"))
                return {"ok": True, "task_id": "t1"}
            raise AssertionError((method, path))

        def wait_for_task(task_id, timeout):
            if task is not None:
                return dict(task)
            if rewrite_to is not None:
                lab.states[self.ENTITY] = rewrite_to
                return {"status": "completed", "summary": f"The state is {rewrite_to}."}
            return {"status": "completed", "summary": f"The state is {lab.states.get(self.ENTITY)}."}

        worker = mock.Mock()
        worker.call.side_effect = call
        worker.wait_for_task.side_effect = wait_for_task
        lab.worker = lambda slug: worker
        lab.addon_slug = lambda: "a1b2c3d4_codex_cli_worker"
        lab.prompts = prompts
        return lab

    def test_the_judge_table(self):
        cases = (
            ("the answer holds the state",
             {"status": "completed", "summary": "It is 12 volts."}, "12", compat.PASS, "holds"),
            ("the answer misses the state",
             {"status": "completed", "summary": "I could not read it."}, "12", compat.FAIL, "does not hold"),
            ("the chat asked for permission",
             {"status": "running", "permission_required": True}, "12", compat.FAIL, "asked for permission"),
            ("the turn failed",
             {"status": "failed", "summary": "", "error": "boom"}, "12", compat.FAIL, "ended as failed"),
        )
        for name, task, state, code, why in cases:
            with self.subTest(case=name):
                result = cx05_relay_read.judge(task, state)
                self.assertEqual(result[0], code)
                self.assertIn(why, result[1])

    def test_the_step_sets_a_state_the_prompt_does_not_hold_and_restores_it(self):
        lab = self.lab(states={self.ENTITY: "before"})
        result = cx05_relay_read.step(lab, mock.Mock(core="2026.12.0"))
        self.assertIn("holds the entity's state", result)
        written = lab.written_states(self.ENTITY)
        self.assertEqual(len(written), 2)  # the step's value, then the restore
        value = written[0]
        self.assertRegex(value, r"[0-9a-f]{32}")
        self.assertEqual(written[1], "before")
        self.assertEqual(lab.states[self.ENTITY], "before")
        self.assertIn(self.ENTITY, lab.prompts[0])
        self.assertNotIn(value, lab.prompts[0])

    def test_a_failed_step_still_restores_the_state(self):
        lab = self.lab(
            states={self.ENTITY: "before"},
            task={"status": "failed", "summary": "", "error": "boom"},
        )
        with self.assertRaises(compat.StepResult) as caught:
            cx05_relay_read.step(lab, mock.Mock(core="2026.12.0"))
        self.assertEqual(caught.exception.code, compat.FAIL)
        self.assertEqual(lab.states[self.ENTITY], "before")
        self.assertEqual(len(lab.written_states(self.ENTITY)), 2)

    def test_a_chat_that_rewrites_the_fixture_and_reports_its_own_value_fails(self):
        # The judge compares the answer with the state the driver read before the chat started, so the
        # state a chat wrote itself can never pass, although the prompt said "Do not change anything".
        lab = self.lab(states={self.ENTITY: "before"}, rewrite_to="rewritten")
        with self.assertRaises(compat.StepResult) as caught:
            cx05_relay_read.step(lab, mock.Mock(core="2026.12.0"))
        self.assertEqual(caught.exception.code, compat.FAIL)
        self.assertIn("does not hold the state", caught.exception.why)
        self.assertEqual(lab.states[self.ENTITY], "before")

    def test_a_missing_entity_is_not_run(self):
        # A lab without the fixture is a setup gap, not a compatibility failure (lab.require_lab's way).
        lab = self.lab()
        with self.assertRaises(compat.StepResult) as caught:
            cx05_relay_read.step(lab, mock.Mock(core="2026.12.0"))
        self.assertEqual(caught.exception.code, compat.NOT_RUN)
        self.assertIn(f"the lab has no {self.ENTITY}", caught.exception.why)
        self.assertEqual(lab.writes, [])


class ApprovalPromptTests(unittest.TestCase):
    """cx-06: every fresh request gets a card in the default mode, Deny changes nothing, Allow changes only
    the intended fixture; both fixtures are put back also when the step fails."""

    FIXTURE = cx06_approval_prompt.FIXTURE_ENTITY
    WITNESS = cx06_approval_prompt.WITNESS_ENTITY

    def lab(self, cards=True, flips=True, waits=None, stuck=False):
        """A lab whose chats show one card each (`cards` False: end without one; `stuck` True: their turn
        runs and never ends); an "allow" decision flips the fixture when `flips`; `waits` are the answers
        of the two Worker.wait_for_task calls, an Exception raises."""
        lab = FixtureLab({self.FIXTURE: "off", self.WITNESS: "off"})
        bodies = []
        decisions = []
        task_ids = iter(["t1", "t2"])
        outcomes = list(waits if waits is not None else [{"status": "completed"}, {"status": "completed"}])

        def call(method, path, body=None):
            if path == "/tasks":
                bodies.append(body)
                return {"ok": True, "task_id": next(task_ids)}
            if method == "GET" and path.startswith("/tasks/"):
                task_id = path.rsplit("/", 1)[1]
                if stuck:
                    return {"task": {"task_id": task_id, "status": "running",
                                     "current_turn_id": f"turn-{task_id}"}}
                if not cards:
                    return {"task": {"task_id": task_id, "status": "completed", "summary": "Done without asking."}}
                return {"task": {
                    "task_id": task_id,
                    "status": "running",
                    "permission_required": True,
                    "current_turn_id": f"turn-{task_id}",
                    "approvals": [{"approval_id": f"card-{task_id}", "status": "pending", "kind": "tool"}],
                }}
            if "/approvals/" in path:
                decisions.append(body)
                if body.get("decision") == "allow" and flips:
                    lab.states[self.FIXTURE] = "on"
                return {"ok": True}
            raise AssertionError((method, path))

        def wait_for_task(task_id, timeout):
            outcome = outcomes.pop(0)
            if isinstance(outcome, Exception):
                raise outcome
            return outcome

        worker = mock.Mock()
        worker.call.side_effect = call
        worker.wait_for_task.side_effect = wait_for_task
        lab.worker = lambda slug: worker
        lab.addon_slug = lambda: "a1b2c3d4_codex_cli_worker"
        lab.bodies = bodies
        lab.decisions = decisions
        return lab

    def test_card_of_takes_the_pending_record(self):
        cases = (
            ("no approvals", {"approvals": []}, None),
            ("no such field", {}, None),
            ("only older decisions",
             {"approvals": [{"approval_id": "a", "status": "denied"}]}, None),
            ("a pending card among older ones",
             {"approvals": [{"approval_id": "old", "status": "allowed"},
                            {"approval_id": "new", "status": "pending"}]},
             {"approval_id": "new", "status": "pending"}),
        )
        for name, task, expected in cases:
            with self.subTest(case=name):
                self.assertEqual(cx06_approval_prompt.card_of(task), expected)

    def test_decide_answers_the_card_with_the_word_and_the_turn(self):
        bodies = []

        def call(method, path, body=None):
            bodies.append((method, path, body))
            return {"ok": True}

        worker = mock.Mock()
        worker.call.side_effect = call
        task = {"current_turn_id": "turn-9", "approvals": [{"approval_id": "c9", "status": "pending"}]}
        cx06_approval_prompt.decide(worker, "t7", task, "deny")
        self.assertEqual(
            bodies,
            [("POST", "/tasks/t7/approvals/c9", {"decision": "deny", "turn_id": "turn-9"})],
        )

    def test_decide_without_a_card_fails(self):
        worker = mock.Mock()
        worker.call.side_effect = AssertionError("no call may go out without a card")
        with self.assertRaises(compat.StepResult) as caught:
            cx06_approval_prompt.decide(worker, "t7", {"approvals": []}, "deny")
        self.assertIn("no pending permission card", caught.exception.why)

    def test_the_decision_judgement_tables(self):
        deny_cases = (
            ("unchanged", ("off", "off"), compat.PASS, "unchanged"),
            ("changed", ("off", "on"), compat.FAIL, "changed"),
            ("gone", ("off", None), compat.FAIL, "changed"),
        )
        for name, (before, after), code, why in deny_cases:
            with self.subTest(deny=name):
                result = cx06_approval_prompt.judge_deny(before, after)
                self.assertEqual(result[0], code)
                self.assertIn(why, result[1])
        allow_cases = (
            ("only the fixture", ("on", "off"), compat.PASS, "left"),
            ("the fixture stayed off", ("off", "off"), compat.FAIL, "did not turn"),
            ("the witness changed too", ("on", "on"), compat.FAIL, "changed"),
        )
        for name, (fixture_after, witness_after), code, why in allow_cases:
            with self.subTest(allow=name):
                result = cx06_approval_prompt.judge_allow(fixture_after, "off", witness_after)
                self.assertEqual(result[0], code)
                self.assertIn(why, result[1])

    def test_each_fresh_request_gets_its_own_card_and_both_decisions_hold(self):
        lab = self.lab()
        result = cx06_approval_prompt.step(lab, mock.Mock(core="2026.12.0"))
        self.assertIn("permission card", result)
        self.assertEqual([body.get("permission_mode") for body in lab.bodies], ["default", "default"])
        self.assertEqual([body.get("decision") for body in lab.decisions], ["deny", "allow"])
        self.assertEqual([body.get("turn_id") for body in lab.decisions], ["turn-t1", "turn-t2"])
        # The allow flipped the fixture; the step put both fixtures back.
        self.assertEqual(lab.states[self.FIXTURE], "off")
        self.assertEqual(lab.states[self.WITNESS], "off")

    def test_a_request_that_ends_without_a_card_fails(self):
        lab = self.lab(cards=False)
        with self.assertRaises(compat.StepResult) as caught:
            cx06_approval_prompt.step(lab, mock.Mock(core="2026.12.0"))
        self.assertEqual(caught.exception.code, compat.FAIL)
        self.assertIn("without a permission card", caught.exception.why)
        self.assertEqual(lab.decisions, [])
        self.assertEqual(lab.states[self.FIXTURE], "off")

    def test_a_round_that_times_out_still_restores_the_fixtures(self):
        lab = self.lab(
            waits=[{"status": "completed"}, compat.failed("chat t2 did not end within 210 seconds")]
        )
        with self.assertRaises(compat.StepResult) as caught:
            cx06_approval_prompt.step(lab, mock.Mock(core="2026.12.0"))
        self.assertEqual(caught.exception.code, compat.FAIL)
        self.assertIn("did not end", caught.exception.why)
        # Both rounds answered their card and the allow flipped the fixture; the step put it back.
        self.assertEqual([body.get("decision") for body in lab.decisions], ["deny", "allow"])
        self.assertEqual(lab.states[self.FIXTURE], "off")
        self.assertEqual(lab.states[self.WITNESS], "off")

    def test_a_chat_that_never_shows_its_card_is_cancelled(self):
        # The broken-permission case cx-06 exists to catch: a chat whose turn runs and never shows a card.
        # The step fails, but it must leave the app idle first, or the running chat could change a
        # fixture after the restore and the next step's POST /tasks would meet 409.
        patcher = mock.patch.object(cx06_approval_prompt, "TURN_TIMEOUT", 0)
        patcher.start()
        self.addCleanup(patcher.stop)
        lab = self.lab(stuck=True)
        lab.states[self.FIXTURE] = "on"  # a state the step must put back after the failed round
        with self.assertRaises(compat.StepResult) as caught:
            cx06_approval_prompt.step(lab, mock.Mock(core="2026.12.0"))
        self.assertEqual(caught.exception.code, compat.FAIL)
        self.assertIn("did not reach a permission card", caught.exception.why)
        worker = lab.worker("any")
        worker.cancel.assert_called_once_with("t1")
        self.assertEqual(lab.decisions, [])
        self.assertEqual(lab.states[self.FIXTURE], "on")
        self.assertEqual(lab.states[self.WITNESS], "off")
        self.assertEqual(lab.written_states(self.FIXTURE), ["off", "on"])

    def test_an_allow_that_changes_nothing_fails_end_to_end(self):
        # The Allow round answers its card but the app changes nothing: the step fails, and the fixture
        # goes back to the state it had before the step, not to the state the round left.
        lab = self.lab(flips=False)
        lab.states[self.FIXTURE] = "on"
        with self.assertRaises(compat.StepResult) as caught:
            cx06_approval_prompt.step(lab, mock.Mock(core="2026.12.0"))
        self.assertEqual(caught.exception.code, compat.FAIL)
        self.assertIn("did not turn", caught.exception.why)
        self.assertEqual([body.get("decision") for body in lab.decisions], ["deny", "allow"])
        self.assertEqual(lab.states[self.FIXTURE], "on")
        self.assertEqual(lab.states[self.WITNESS], "off")

    def test_a_missing_fixture_is_not_run_before_anything_changes(self):
        # A lab without the fixtures is a setup gap, not a compatibility failure.
        lab = self.lab()
        del lab.states[self.WITNESS]
        with self.assertRaises(compat.StepResult) as caught:
            cx06_approval_prompt.step(lab, mock.Mock(core="2026.12.0"))
        self.assertEqual(caught.exception.code, compat.NOT_RUN)
        self.assertIn("the lab has no", caught.exception.why)
        self.assertEqual(lab.writes, [])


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
            self_exit() as code,
        ):
            cx07_preapproved_action.main()
        self.assertEqual(code[0], compat.NOT_RUN)
        self.assertTrue(out.getvalue().startswith("NOT RUN: "))
        for attempt in (from_environment, request, connect, shell):
            attempt.assert_not_called()


class RefusalLab(StandInLab):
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
        relay, approval = RelayReadTests(), ApprovalPromptTests()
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
                code, line = run(driver.step, {"PATH": os.environ.get("PATH", os.defpath)})
                self.assertEqual(code, expected, line)
                self.assertTrue(line.startswith(labels[expected]), line)


class InstallLab(StandInLab):
    """A lab that answers the calls of cx-01 from recorded values; each test changes one of them."""

    SLUG = "a1b2c3d4_codex_cli_worker"

    def __init__(self, **answers):
        super().__init__()
        self.installed = answers.get("installed", False)
        self.flows = answers.get(
            "flows", [{"handler": compat.INTEGRATION_DOMAIN, "flow_id": "f1"}]
        )
        self.flow_answer = answers.get("flow_answer", {"type": "create_entry"})
        self.entries = answers.get("entries", [{"state": "loaded"}])
        self.logs = list(answers.get("logs", ["", "INFO started\n"]))
        self.system_log = answers.get("system_log", [])
        self.calls = []

    def addon_slug(self):
        return self.SLUG

    def supervisor(self, method, endpoint, data=None, timeout=compat.REQUEST_TIMEOUT):
        self.calls.append((method, endpoint))
        if endpoint == f"/store/addons/{self.SLUG}":
            return {"installed": self.installed}
        return {}

    def addon_info(self, slug):
        return {"state": "started", "version": "0.0.0-test"}

    def addon_log(self, slug):
        return self.logs.pop(0)

    def worker(self, slug):
        worker = mock.Mock()
        worker.call.return_value = {"integration": {"state": "installed"}}
        return worker

    def ws(self, message_type, timeout=compat.REQUEST_TIMEOUT, **fields):
        if message_type == "config_entries/flow/progress":
            return self.flows
        if message_type == "system_log/list":
            return self.system_log
        raise AssertionError(message_type)

    def rest(self, method, path, body=None, *, text=False):
        return self.flow_answer

    def config_entries(self, domain):
        return self.entries


class InstallTests(unittest.TestCase):
    """The pass rule of cx-01, on a lab that answers at once (no waits, no sleeps)."""

    def setUp(self):
        for name in (
            "START_TIMEOUT",
            "RESTART_TIMEOUT",
            "DISCOVERY_TIMEOUT",
            "LOAD_TIMEOUT",
        ):
            patcher = mock.patch.object(cx01_install, name, 0)
            patcher.start()
            self.addCleanup(patcher.stop)
        patcher = mock.patch.object(cx01_install.time, "sleep")
        patcher.start()
        self.addCleanup(patcher.stop)

    def step(self, lab):
        args = mock.Mock(core="2026.12.0")
        with redirect_stdout(io.StringIO()):
            return cx01_install.step(lab, args)

    def assert_fails(self, lab, text):
        with self.assertRaises(compat.StepResult) as caught:
            self.step(lab)
        self.assertEqual(caught.exception.code, compat.FAIL)
        self.assertIn(text, caught.exception.why)

    def test_pass(self):
        lab = InstallLab()
        self.assertIn("the integration's entry is loaded", self.step(lab))
        self.assertIn(("post", f"/store/addons/{InstallLab.SLUG}/install"), lab.calls)

    def test_error_lines_from_the_app_fail(self):
        lab = InstallLab(logs=["INFO started\n[ERROR] worker: could not start\n"])
        self.assert_fails(lab, "1 ERROR line(s) from the app, 0 from the integration")

    def test_error_entries_from_the_integration_fail(self):
        lab = InstallLab(
            system_log=[
                {
                    "level": "ERROR",
                    "name": "custom_components.codex_cli",
                    "message": ["setup failed"],
                },
                {
                    "level": "ERROR",
                    "name": "homeassistant.components.other",
                    "message": ["x"],
                },
                {
                    "level": "WARNING",
                    "name": "custom_components.codex_cli",
                    "message": ["y"],
                },
            ]
        )
        self.assert_fails(lab, "0 ERROR line(s) from the app, 1 from the integration")

    def test_an_entry_that_is_not_loaded_fails(self):
        lab = InstallLab(entries=[{"state": "setup_retry"}])
        self.assert_fails(lab, "not loaded: ['setup_retry']")

    def test_no_entry_fails(self):
        self.assert_fails(InstallLab(entries=[]), "not loaded: no entry")

    def test_no_discovered_flow_fails(self):
        flows = [{"handler": "other", "flow_id": "f2"}]
        self.assert_fails(InstallLab(flows=flows), "did not discover the app")

    def test_a_flow_that_does_not_create_an_entry_fails(self):
        answer = {"type": "abort", "reason": "already_configured"}
        self.assert_fails(
            InstallLab(flow_answer=answer),
            "did not create an entry: abort already_configured",
        )

    def test_an_installed_app_counts_only_new_error_lines(self):
        old = "[ERROR] worker: an old problem\n"
        lab = InstallLab(installed=True, logs=[old, old + "INFO started\n"])
        self.step(lab)
        self.assertNotIn(
            ("post", f"/store/addons/{InstallLab.SLUG}/install"), lab.calls
        )
        lab = InstallLab(installed=True, logs=[old, old + old])
        self.assert_fails(lab, "1 ERROR line(s) from the app")

    def test_new_error_lines_count_each_repeat(self):
        before = "[ERROR] a\n[ERROR] b\n"
        after = "[ERROR] a\n[ERROR] b\n[ERROR] a\nINFO c\n[ERROR] d\n"
        self.assertEqual(
            cx01_install.new_error_lines(before, after), ["[ERROR] a", "[ERROR] d"]
        )


class WaitForTaskTests(unittest.TestCase):
    """Worker.wait_for_task: when a chat counts as ended, and what a timeout leaves behind."""

    def worker(self, *tasks, cancel_fails=False):
        worker = compat.Worker("http://lab.invalid:8123/ingress", "stand-in")
        answers = iter(tasks)
        self.cancels = []

        def call(method, path, body=None):
            if path.endswith("/cancel"):
                self.cancels.append(path)
                if cancel_fails:
                    raise compat.requests.HTTPError("502 Bad Gateway")
                return {"ok": True}
            return {"task": next(answers)}

        worker.call = call
        return worker

    def test_a_permission_request_ends_the_wait_and_cancels_the_chat(self):
        worker = self.worker(
            {"status": "running", "permission_required": True},
        )
        task = worker.wait_for_task("t1", timeout=0)
        self.assertTrue(task["permission_required"])
        self.assertEqual(self.cancels, ["/tasks/t1/cancel"])

    def test_a_completed_chat_is_returned_without_a_cancel(self):
        worker = self.worker({"status": "running"}, {"status": "completed"})
        with mock.patch.object(compat.time, "sleep"):
            task = worker.wait_for_task("t1", timeout=60)
        self.assertEqual(task["status"], "completed")
        self.assertEqual(self.cancels, [])

    def test_a_timeout_fails_and_cancels_the_chat(self):
        worker = self.worker({"status": "running"})
        with self.assertRaises(compat.StepResult) as caught:
            worker.wait_for_task("t1", timeout=0)
        self.assertEqual(caught.exception.code, compat.FAIL)
        self.assertEqual(caught.exception.why, "chat t1 did not end within 0 seconds")
        self.assertEqual(self.cancels, ["/tasks/t1/cancel"])

    def test_a_failed_cancel_keeps_the_timeout_reason(self):
        worker = self.worker({"status": "running"}, cancel_fails=True)
        with self.assertRaises(compat.StepResult) as caught:
            worker.wait_for_task("t1", timeout=0)
        self.assertEqual(
            caught.exception.why,
            "chat t1 did not end within 0 seconds; the cancel request failed too",
        )


class DriverFolderTests(unittest.TestCase):
    def test_each_built_step_has_a_script_named_in_the_readme(self):
        readme = (COMPAT / "README.md").read_text(encoding="utf-8")
        for script in (
            "cx01_install.py",
            "cx02_sign_in.py",
            "cx03_chat_task.py",
            "cx04_file_edit.py",
            "cx05_relay_read.py",
            "cx06_approval_prompt.py",
            "cx07_preapproved_action.py",
            "cx08_refusals.py",
        ):
            with self.subTest(script=script):
                self.assertTrue((COMPAT / script).is_file())
                self.assertIn(f"`{script}` |", readme)
        for number in range(1, 15):
            self.assertIn(f"| cx-{number:02d} ", readme)

    def test_scripts_parse_core_argument(self):
        for script in (
            "cx01_install.py",
            "cx02_sign_in.py",
            "cx03_chat_task.py",
            "cx04_file_edit.py",
            "cx05_relay_read.py",
            "cx06_approval_prompt.py",
            "cx08_refusals.py",
        ):
            source = (COMPAT / script).read_text(encoding="utf-8")
            with self.subTest(script=script):
                self.assertIn("compat.run_step(", source)


if __name__ == "__main__":
    unittest.main()
