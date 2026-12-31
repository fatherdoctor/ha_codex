"""Compatibility tests for file edits, installation, and waiting for a task."""

import unittest

import test_compat_drivers as drivers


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
        return drivers.cx04_file_edit.SCRATCH_TEXT + extra + self.LINE + "\n"

    def judge(self, task, text=None):
        return drivers.cx04_file_edit.judge(
            task, self.text() if text is None else text, self.LINE
        )

    def test_pass(self):
        self.assertEqual(self.judge(self.finished())[0], drivers.compat.PASS)

    def test_a_permission_request_fails(self):
        self.assertIn(
            "asked for permission",
            self.judge(self.finished(permission_required=True))[1],
        )

    def test_a_failed_turn_fails(self):
        self.assertEqual(self.judge(self.finished(status="failed"))[0], drivers.compat.FAIL)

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
                self.assertEqual(self.judge(task)[0], drivers.compat.FAIL)

    def test_the_line_must_be_in_the_file(self):
        self.assertEqual(
            self.judge(self.finished(), drivers.cx04_file_edit.SCRATCH_TEXT)[1],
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
            ("at the start", self.LINE + "\n" + drivers.cx04_file_edit.SCRATCH_TEXT),
        ):
            with self.subTest(name):
                self.assertEqual(self.judge(self.finished(), text)[0], drivers.compat.FAIL)

    def test_scratch_script_writes_only_under_config_compat(self):
        lab = drivers.StandInLab()
        with drivers.mock.patch.object(lab, "sh") as sh:
            drivers.cx04_file_edit.write_scratch(lab)
        script = sh.call_args.args[0]
        self.assertTrue(
            script.startswith(
                "mkdir -p /config/compat && cat > /config/compat/scratch.yaml <<'SCRATCH'\n"
            )
        )
        self.assertIn(drivers.cx04_file_edit.SCRATCH_TEXT, script)


class InstallLab(drivers.StandInLab):
    """A lab that answers the calls of cx-01 from recorded values; each test changes one of them."""

    SLUG = "a1b2c3d4_codex_cli_worker"

    def __init__(self, **answers):
        super().__init__()
        self.installed = answers.get("installed", False)
        self.flows = answers.get(
            "flows", [{"handler": drivers.compat.INTEGRATION_DOMAIN, "flow_id": "f1"}]
        )
        self.flow_answer = answers.get("flow_answer", {"type": "create_entry"})
        self.entries = answers.get("entries", [{"state": "loaded"}])
        self.logs = list(answers.get("logs", ["", "INFO started\n"]))
        self.system_log = answers.get("system_log", [])
        self.calls = []

    def addon_slug(self):
        return self.SLUG

    def supervisor(self, method, endpoint, data=None, timeout=drivers.compat.REQUEST_TIMEOUT):
        self.calls.append((method, endpoint))
        if endpoint == f"/store/addons/{self.SLUG}":
            return {"installed": self.installed}
        return {}

    def addon_info(self, slug):
        return {"state": "started", "version": "0.0.0-test"}

    def addon_log(self, slug):
        return self.logs.pop(0)

    def worker(self, slug):
        worker = drivers.mock.Mock()
        worker.call.return_value = {"integration": {"state": "installed"}}
        return worker

    def ws(self, message_type, timeout=drivers.compat.REQUEST_TIMEOUT, **fields):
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
            patcher = drivers.mock.patch.object(drivers.cx01_install, name, 0)
            patcher.start()
            self.addCleanup(patcher.stop)
        patcher = drivers.mock.patch.object(drivers.cx01_install.time, "sleep")
        patcher.start()
        self.addCleanup(patcher.stop)

    def step(self, lab):
        args = drivers.mock.Mock(core="2026.12.0")
        with drivers.redirect_stdout(drivers.io.StringIO()):
            return drivers.cx01_install.step(lab, args)

    def assert_fails(self, lab, text):
        with self.assertRaises(drivers.compat.StepResult) as caught:
            self.step(lab)
        self.assertEqual(caught.exception.code, drivers.compat.FAIL)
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
            drivers.cx01_install.new_error_lines(before, after), ["[ERROR] a", "[ERROR] d"]
        )


class WaitForTaskTests(unittest.TestCase):
    """Worker.wait_for_task: when a chat counts as ended, and what a timeout leaves behind."""

    def worker(self, *tasks, cancel_fails=False):
        worker = drivers.compat.Worker("http://lab.invalid:8123/ingress", "stand-in")
        answers = iter(tasks)
        self.cancels = []

        def call(method, path, body=None):
            if path.endswith("/cancel"):
                self.cancels.append(path)
                if cancel_fails:
                    raise drivers.compat.requests.HTTPError("502 Bad Gateway")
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
        with drivers.mock.patch.object(drivers.compat.time, "sleep"):
            task = worker.wait_for_task("t1", timeout=60)
        self.assertEqual(task["status"], "completed")
        self.assertEqual(self.cancels, [])

    def test_a_timeout_fails_and_cancels_the_chat(self):
        worker = self.worker({"status": "running"})
        with self.assertRaises(drivers.compat.StepResult) as caught:
            worker.wait_for_task("t1", timeout=0)
        self.assertEqual(caught.exception.code, drivers.compat.FAIL)
        self.assertEqual(caught.exception.why, "chat t1 did not end within 0 seconds")
        self.assertEqual(self.cancels, ["/tasks/t1/cancel"])

    def test_a_failed_cancel_keeps_the_timeout_reason(self):
        worker = self.worker({"status": "running"}, cancel_fails=True)
        with self.assertRaises(drivers.compat.StepResult) as caught:
            worker.wait_for_task("t1", timeout=0)
        self.assertEqual(
            caught.exception.why,
            "chat t1 did not end within 0 seconds; the cancel request failed too",
        )
