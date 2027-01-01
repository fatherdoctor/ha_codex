"""Remote Control is back after its pause: the page shows it, the owner's saved choice starts Codex's own host again, a
sign-out stops the host, and config.toml gives the host what the page passes as options.

No Codex runs here: FakeCodex answers the host's commands. test_remote_host.py checks the host itself.
"""
from __future__ import annotations

import contextlib
import inspect
import io
import json
import secrets
import stat
import sys
import tempfile
import threading
import time
import tomllib
import unittest
from dataclasses import replace
from itertools import pairwise
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from app_folders import isolated_app_folders
from chat_stores import fresh_data, own_runners
from test_server import server  # First: it puts the worker's folder on sys.path.

# isort: split
import codex_host
import hass_mcp
import remote_host
from ha_data import DataError

ADMIN = ({"user_id": "rivet-id"}, "")
OTHER_PERSON = (None, "Only a Home Assistant administrator can do this.")
HOUSE_ACCESS = ("HA_TOKEN", "HA_URL")
SUPERVISOR_ACCESS = "SUPERVISOR_TOKEN"


def flat_servers(config: dict) -> dict:
    """Return every mcp_servers value of a parsed config.toml, as "mcp_servers.<server>.<key>" keys."""
    found = {}

    def walk(key: str, value) -> None:
        if isinstance(value, dict):
            for name, item in value.items():
                walk(f"{key}.{name}", item)
        else:
            found[key] = value

    for name, block in (config.get("mcp_servers") or {}).items():
        walk(f"mcp_servers.{name}", block)
    return found


def page_server_settings() -> dict:
    """Return the settings build_app_server_args passes to the page's process, as "mcp_servers.<server>.<key>" keys."""
    found = {}
    for flag, entry in pairwise(server.build_app_server_args()):
        if flag == "--config" and entry.startswith("mcp_servers."):
            key, value = entry.split("=", 1)
            found[key] = json.loads(value)
    return found


@contextlib.contextmanager
def addon_version(value: str | None):
    """Set ADDON_VERSION to `value`, or take the variable out when `value` is None."""
    with patch.dict(server.os.environ, {}, clear=False):
        if value is None:
            server.os.environ.pop("ADDON_VERSION", None)
        else:
            server.os.environ["ADDON_VERSION"] = value
        yield


class FakeCodex:
    """Answer the host's commands as Codex does, and keep each command in `commands`."""

    def __init__(self, stop_code: int = 0) -> None:
        self.stop_code = stop_code
        self.commands: list[str] = []

    def __call__(self, arguments, **_options):
        command = " ".join(arguments)
        self.commands.append(command)
        if "stop" in arguments:
            return self.stop_code, json.dumps({"status": "stopped"}) if self.stop_code == 0 else ""
        if "start" in arguments:
            return 0, json.dumps({"status": "connected", "serverName": "Home Assistant"})
        return 0, json.dumps({"status": "running"})


class RemoteCase(unittest.TestCase):
    """A worker on temporary folders, with a new host on FakeCodex in the place of the real one."""

    def setUp(self) -> None:
        self.enterContext(patch.object(server.state, "shared_handoff_error", ""))
        self.enterContext(patch.object(server.state, "shared_handoff", ""))
        self.enterContext(patch.object(server, "begin_shared_handoff"))  # FakeCodex has no page socket.
        self.base = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.enterContext(isolated_app_folders(server, self.base))
        (self.base / "media").mkdir()
        self.enterContext(patch.dict(server.state.working_folder_choice, {"folder": None}))
        self.enterContext(patch.multiple(
            server.paths, media_root=self.base / "media", codex_workdir=self.base / "media" / ".agents" / "codex"))
        self.enterContext(patch.object(remote_host, "socket_folder", return_value=self.base / "socket"))
        self.enterContext(patch.object(server, "api_token", return_value="fixture"))
        self.codex = FakeCodex()
        self.new_host()

    def new_host(self, choice: bool | None = None, stop_code: int = 0):
        """Put a new host in the worker, with this saved choice; None saves nothing."""
        self.codex = FakeCodex(stop_code)
        host = server.make_remote_host()
        host.run = self.codex
        host.signed_in = lambda: True
        host.state_path.unlink(missing_ok=True)
        if choice is not None:
            # The file as versions since 0.5.0 wrote it, the paused ones included.
            host.state_path.write_text(json.dumps({"enabled": choice}), encoding="utf-8")
        self.enterContext(patch.object(server, "remote_control_supervisor", host))
        return host

    def wait_until_ready(self, host) -> None:
        deadline = time.monotonic() + 10
        while host.snapshot()["state"] == "starting" and time.monotonic() < deadline:
            time.sleep(0.01)
        self.assertEqual(host.snapshot()["state"], "ready")

    def wait_for_state(self, host, state: str) -> None:
        """Wait for a state that another thread brings, from any state before it."""
        deadline = time.monotonic() + 10
        while host.snapshot()["state"] != state and time.monotonic() < deadline:
            time.sleep(0.01)
        self.assertEqual(host.snapshot()["state"], state)


class PageTests(unittest.TestCase):
    def test_the_page_has_every_remote_part_and_no_mark_that_hides_them(self) -> None:
        page = server.render_index()
        self.assertNotIn("data-remote-paused", page)
        for part in ("remote-status-row", "app-pairing-section", "connection-dialog", "remote-control-section"):
            with self.subTest(part=part):
                self.assertIn(f'id="{part}"', page)


class StartTests(RemoteCase):
    def test_the_start_follows_the_saved_choice_and_the_sign_in_and_always_watches(self) -> None:
        yes = {"status_ok": True, "status_known": True}
        no = {"status_ok": False, "status_known": True}
        unfinished = {"status_ok": False, "status_known": False}
        cases = (  # name, saved choice, what the sign-in check says, whether the host starts
            ("on since before the pause", True, yes, True),
            ("on, signed out", True, no, False),
            ("on, the check did not finish", True, unfinished, True),
            ("off", False, yes, False),
            ("off, signed out", False, no, False),
            ("off, the check did not finish", False, unfinished, False),
            ("never chosen", None, yes, False),
        )
        for name, choice, login, starts in cases:
            with self.subTest(name), patch.object(server, "codex_login_status", return_value=login):
                host = self.new_host(choice)
                host.signed_in = server.make_remote_host().signed_in  # The worker's own reading of the check.
                watching = threading.Event()
                with patch.object(host, "watch", side_effect=watching.set):
                    server.resume_remote_control()
                    self.assertTrue(watching.wait(10))
                if starts:
                    self.wait_until_ready(host)
                    self.assertIn(" ".join(remote_host.START), self.codex.commands)
                else:
                    self.assertEqual((host.snapshot()["state"], self.codex.commands), ("off", []))
                self.assertEqual(host.enabled(), bool(choice))

    def test_the_worker_starts_it_in_one_place(self) -> None:
        main = inspect.getsource(server.main)
        self.assertEqual(main.count("resume_remote_control()"), 1)
        self.assertNotIn("remote_control_supervisor", main)


class SignOutTests(RemoteCase):
    def sign_out(self):
        """Sign out with a `codex logout` that works; return the reply and the commands the host got before it."""
        before = []

        def codex_logout(*_args, **_options):
            before.append(list(self.codex.commands))
            server.remote_control_supervisor.signed_in = lambda: False  # As the sign-in check answers from now on.
            return SimpleNamespace(returncode=0, stdout="", stderr="")

        with patch.multiple(server, active_task_id=lambda: None, auth_status_payload=lambda: {},
                            codex_login_status=lambda: {"status_ok": False},
                            dismiss_persistent_notification=MagicMock(), forget_default_model=MagicMock(),
                            notify=MagicMock(), refresh_usage_status_async=MagicMock()), \
                patch.object(server.state, "auth_process", None), \
                patch.object(server.state, "auth_state", {}), \
                patch.object(server.subprocess, "run", side_effect=codex_logout), \
                contextlib.redirect_stdout(io.StringIO()):
            reply = server.logout_codex()
        self.assertEqual(len(before), 1)
        return reply, before[0]

    def test_a_sign_out_stops_the_host_and_keeps_the_choice(self) -> None:
        cases = (  # name, saved choice, exit code of the stop, whether the stop runs
            ("on", True, 0, True),
            ("on, the stop fails", True, 1, True),
            ("off", False, 0, False),
        )
        for name, choice, stop_code, stops in cases:
            with self.subTest(name):
                host = self.new_host(choice, stop_code)
                reply, before = self.sign_out()
                self.assertTrue(reply["ok"])
                self.assertEqual(before, [], "the host runs until the sign-out is done")
                self.assertEqual(self.codex.commands, [" ".join(remote_host.STOP)] if stops else [])
                self.assertEqual(host.enabled(), choice)

    def test_after_a_sign_out_the_summary_says_signed_out_at_once(self) -> None:
        host = self.new_host(True)
        host.start()
        self.wait_until_ready(host)
        reply, _ = self.sign_out()
        self.assertTrue(reply["ok"])
        self.assertEqual(server.remote_control_summary(),
                         {"enabled": True, "state": "error", "down_reason": "signed_out"})
        self.assertTrue(host.snapshot()["down_since"], "the day is set, so the watch looks each hour")

    def test_a_sign_out_goes_on_when_the_stop_breaks(self) -> None:
        host = self.new_host(True)
        with patch.object(host, "stop_keeping_choice", side_effect=OSError("fixture")):
            reply, _ = self.sign_out()
        self.assertTrue(reply["ok"])
        self.assertTrue(host.enabled())

    def test_a_running_task_refuses_the_sign_out_before_the_stop(self) -> None:
        self.new_host(True)
        with patch.multiple(server, active_task_id=lambda: "task", auth_status_payload=lambda: {}):
            self.assertFalse(server.logout_codex()["ok"])
        self.assertEqual(self.codex.commands, [])


class ConfigTests(RemoteCase):
    """config.toml and the socket's folders, as the start leaves them."""

    def written(self, **options) -> tuple[str, dict]:
        """Run the start's file step with these options; return config.toml as text and as TOML."""
        with patch.object(server, "read_options", return_value={**server.state.default_options, **options}):
            server.ensure_runtime_files()
        text = server.paths.codex_config_path.read_text(encoding="utf-8")
        return text, tomllib.loads(text)

    def test_the_folders_of_the_socket_exist_and_are_private(self) -> None:
        self.written()
        for folder in (server.paths.codex_home / "app-server-control", self.base / "socket"):
            with self.subTest(folder=folder.name):
                self.assertEqual(stat.S_IMODE(folder.stat().st_mode), 0o700)

    def test_the_writable_folders_are_the_pages_and_the_memory(self) -> None:
        _, config = self.written()
        roots = config["sandbox_workspace_write"]["writable_roots"]
        self.assertEqual(roots, [*server.TASK_WRITABLE_ROOTS, str(server.memory_home.home(server.paths.config_root))])
        self.assertLessEqual({"/homeassistant", "/share"}, set(roots))

    def test_a_folder_with_any_letters_leaves_the_file_readable(self) -> None:
        folder = '/share/a "quoted" h\u00f4use \U0001f3e0'
        with patch.object(server.start_files_engine, "task_writable_roots", return_value=[folder]):
            _, config = self.written()
        self.assertEqual(config["sandbox_workspace_write"]["writable_roots"][0], folder)

    def test_remote_chats_get_the_built_in_instructions(self) -> None:
        _, config = self.written()
        self.assertEqual(config["developer_instructions"], server.builtin_instructions())

    def test_the_home_assistant_tools_follow_the_option(self) -> None:
        _, config = self.written(home_assistant_mcp=True)
        block = config["mcp_servers"].pop(hass_mcp.SERVER_NAME)
        tools = block.pop("tools")
        found = {**block, **{f"tools.{tool}.{key}": value for tool, values in tools.items() for key, value in values.items()}}
        self.assertEqual(found, hass_mcp.settings(sys.executable))
        # The page's own tool servers stay in the file whatever this option says.
        self.assertEqual(set(config["mcp_servers"]), {"home_assistant_data", "codex_scheduling", "codex_github"})
        _, config = self.written(home_assistant_mcp=False)
        self.assertNotIn(hass_mcp.SERVER_NAME, config["mcp_servers"])

    def test_the_page_tools_are_optional_on_the_host_in_every_version(self) -> None:
        value = secrets.token_hex(16)
        for version in ("0.8.0-beta.1", "0.8.0"):
            for enabled in (False, True):
                with self.subTest(version=version, home_assistant_mcp=enabled), \
                        patch.dict(server.os.environ, {"ADDON_VERSION": version}):
                    options = {HOUSE_ACCESS[0]: value, "home_assistant_mcp": enabled}
                    with patch.object(server, "read_options", return_value={**server.state.default_options, **options}):
                        page = page_server_settings()
                    text, config = self.written(**options)
                    self.assertEqual(flat_servers(config), {
                        key: False if key.endswith(".required") else setting for key, setting in page.items()
                    })
                    self.assertNotIn(value, text)

    def test_the_file_holds_no_credential(self) -> None:
        for source in (HOUSE_ACCESS[0], "worker", SUPERVISOR_ACCESS):
            with self.subTest(source=source), contextlib.ExitStack() as stack:
                value = secrets.token_hex(16)
                options = {"home_assistant_mcp": True}
                if source == HOUSE_ACCESS[0]:
                    options[source] = value
                elif source == "worker":
                    stack.enter_context(patch.object(server, "api_token", return_value=value))
                else:
                    stack.enter_context(patch.object(server, "ha_token", return_value=value))
                    stack.enter_context(patch.dict(server.os.environ, {SUPERVISOR_ACCESS: value}))
                text, _ = self.written(**options)
                self.assertNotIn(value, text)


class SharedToolTests(RemoteCase):
    def test_only_the_page_turn_opens_tools_for_a_follow_up(self) -> None:
        task_id = "page-follow-up"
        thread_id = "11111111-2222-4333-8444-555555555555"
        server.update_task(task_id, status="queued", session_id=thread_id, current_turn_id="page-turn")
        data = fresh_data(server, self.base / "exports")
        schedules = server.schedule_api.Service(replace(
            server.schedule_service.worker, ha_data=data, data_root=lambda: self.base, schedule_timezone=lambda: "UTC",
        ))
        github = server.github_access.GitHubService(
            self.base / "github", find_task=lambda thread: server.github_access.find_task_by_thread(data, thread),
        )
        self.addCleanup(server.tool_threads.CHATS.release, task_id)
        self.enterContext(patch.object(server, "ha_data", data))
        self.enterContext(patch.object(github, "can_work", return_value=True))
        self.enterContext(patch.object(github, "status", return_value={"account": None, "repositories": []}))
        self.enterContext(patch.object(github, "connected_repositories", return_value=[]))

        def read_data():
            try:
                return data.dispatch({"operation": "exchange_info", "thread_id": thread_id})["status"] == "observed"
            except DataError:
                return False

        def request(operation):
            return json.dumps({"operation": operation, "thread_id": thread_id, "arguments": {}}).encode()

        def check(stage, accepted):
            for name, call in (
                ("data", read_data),
                ("scheduling", lambda: schedules.answer(request("list_schedules"))["ok"]),
                ("GitHub", lambda: github.answer(request("repos"))["ok"]),
            ):
                with self.subTest(stage=stage, tool=name):
                    self.assertEqual(call(), accepted)

        class Prepared(Exception):
            pass

        def snapshot(*_args):
            data.set_exchange_info(task_id, {"backup_folder": "fixture-folder"})
            check("preparing", False)
            raise Prepared

        def run(task, prompt, thread, reply):
            with self.assertRaises(Prepared):
                server.prepare_exchange(task, prompt, thread, reply)
            session = server.create_approval_session(
                task, MagicMock(), prompt, self.base / "final", thread, {"session_id": thread}, server.state.default_options,
            )
            session.on_event({"type": "thread.started", "thread_id": thread})
            check("page turn", True)

        self.enterContext(patch.object(server, "record_before_state", side_effect=snapshot))
        self.enterContext(patch.object(server, "run_task", side_effect=run))
        self.enterContext(patch.object(server, "start_next_queued"))
        server._run_background_task(task_id, "Check again", thread_id, None)
        check("ended", False)


class EnvironmentTests(RemoteCase):
    """The host gets what a chat gets, and no other app-server of the worker offers the house."""

    def test_the_host_gets_the_environment_of_a_chat(self) -> None:
        value = "x" * 40
        with patch.dict(server.os.environ, {SUPERVISOR_ACCESS: value}):
            environment = server.remote_host_env()
            self.assertEqual(environment, server.codex_env())
        self.assertEqual([environment[name] for name in HOUSE_ACCESS], [value, "http://supervisor/core"])
        self.assertNotIn(server.NO_REMOTE_CONTROL_ENV, server.codex_env())

    def test_each_app_server_of_the_worker_keeps_remote_control_out(self) -> None:
        self.assertEqual(server.NO_REMOTE_CONTROL_ENV, "CODEX_INTERNAL_APP_SERVER_REMOTE_CONTROL_DISABLED")
        starts = {
            "the live process": lambda: server.spawn_live_process(["codex"], {"HOME": "/data"}),
            "one message": lambda: server.start_codex_process("task", ["codex"]),
        }
        for name, start in starts.items():
            with self.subTest(name), patch.object(server.subprocess, "Popen") as popen, \
                    patch.object(server, "codex_env", return_value={"HOME": "/data"}), \
                    patch.object(server, "write_task_log"), patch.dict(server.state.running_processes):
                start()
                self.assertEqual(popen.call_args.kwargs["env"], {"HOME": "/data", server.NO_REMOTE_CONTROL_ENV: "1"})


class RouteTests(RemoteCase):
    def setUp(self) -> None:
        super().setUp()
        self.admin = self.enterContext(patch.object(server, "ingress_admin", return_value=ADMIN))
        self.client = server.app.test_client()
        self.page = {"headers": {"X-Ingress-Path": "/api/hassio_ingress/test"},
                     "environ_overrides": {"REMOTE_ADDR": server.INGRESS_PROXY_IP}}
        self.by_token = {"headers": {"Authorization": "Bearer fixture"}}

    def test_the_version_holds_nothing_back(self) -> None:
        """Each row: the ADDON_VERSION value, or None to take the variable out. In all of them the host is there:
        it runs after a restart with the saved choice, the page turns it on, pairs it and turns it off, and a
        choice that is off stays off."""
        rows = (("a full release", "0.7.0"), ("a beta", "0.7.0-beta.7"), ("empty", ""), ("missing", None))
        for name, version in rows:
            with self.subTest(version=name), addon_version(version):
                host = self.new_host(True)
                with patch.object(host, "watch"):
                    server.resume_remote_control()
                self.wait_until_ready(host)
                self.assertIn(" ".join(remote_host.START), self.codex.commands)
                self.codex.commands.clear()
                # FakeCodex has no host socket, so no host is asked for its work.
                with patch.object(server.full_access, "set_enabled"), \
                        patch.object(server.full_access, "write_requirements"), \
                        patch.object(server, "host_works", return_value=False):
                    changed = self.client.post("/full-access", **self.page, json={
                        "enabled": True, "confirm": server.full_access.WARNING_ID,
                    })
                self.assertEqual(changed.status_code, 200)
                self.wait_until_ready(host)
                self.assertIn(" ".join(remote_host.STOP), self.codex.commands)
                self.assertIn(" ".join(remote_host.START), self.codex.commands)
                state = self.client.get("/remote-control", **self.page).get_json()["remote_control"]
                self.assertIs(state["available"], True)
                self.assertIs(server.remote_control_summary()["enabled"], True)

                start = self.client.post("/remote-control/start", json={}, **self.page)
                self.assertEqual(start.status_code, 200)
                self.wait_until_ready(host)
                value = secrets.token_hex(4)
                answer = json.dumps({"manualPairingCode": value, "expiresAt": time.time() + 600})
                run = host.run
                host.run = lambda args, **options: (0, answer) if tuple(args) == remote_host.PAIR else run(args, **options)
                pair = self.client.post("/remote-control/pair", json={}, **self.page)
                self.assertEqual(pair.status_code, 200)
                self.assertEqual(pair.get_json()["remote_control"]["pairing_code"], value)

                stop = self.client.post("/remote-control/stop", json={}, **self.page)
                self.assertEqual(stop.status_code, 200)
                self.assertFalse(json.loads(host.state_path.read_bytes())["enabled"])
                self.codex.commands.clear()
                with patch.object(host, "watch"):
                    server.resume_remote_control()
                self.assertEqual((host.snapshot()["state"], self.codex.commands), ("off", []), "the off choice stays")

    def test_only_an_administrator_on_the_page_can_change_it(self) -> None:
        cases = (  # name, the request, what the check of the person answers, can_change
            ("administrator", self.page, ADMIN, True),
            ("another person", self.page, OTHER_PERSON, False),
            ("token", self.by_token, ADMIN, False),
        )
        for name, request, answer, expected in cases:
            with self.subTest(name):
                self.new_host(False)
                self.admin.return_value = answer
                reply = self.client.get("/remote-control", **request)
                self.assertEqual(reply.status_code, 200)
                self.assertNotIn("paused", reply.get_json())
                state = reply.get_json()["remote_control"]
                self.assertIs(state["can_change"], expected)
                self.assertEqual("pairing_code" in state, expected)
                refused = self.client.post("/remote-control/stop", json={}, **request).status_code
                self.assertEqual(refused, 200 if expected else 403)

    def test_take_back_stops_the_host_sends_the_message_and_starts_the_host_after_the_answer(self) -> None:
        """Only an administrator on the page may press it. A host that does not stop keeps the message unsent."""
        start, stop = " ".join(remote_host.START), " ".join(remote_host.STOP)
        cases = (  # name, the request, the person, whether the phone holds the chat, exit code of the stop, the status
            ("the host stops in good order", self.page, ADMIN, True, 0, 200),
            ("the host does not stop in time", self.page, ADMIN, True, remote_host.NO_ANSWER, 409),
            ("the phone does not hold the chat", self.page, ADMIN, False, 0, 409),
            ("another person", self.page, OTHER_PERSON, True, 0, 403),
            ("the worker token", self.by_token, ADMIN, True, 0, 403),
            ("a chat that does not exist", self.page, ADMIN, True, 0, 404),
        )
        picture = {"attachment_id": "a" * 32, "kind": "image", "path": "lamp.png"}
        for index, (name, request, person, held, stop_code, status) in enumerate(cases):
            with self.subTest(name), own_runners(server), patch.dict(server.state.tasks, clear=True), \
                    patch.object(server, "cleanup_backups"):
                host = self.new_host(True, stop_code)
                self.admin.return_value = person
                task_id = f"chat-{index}"
                if status != 404:
                    server.update_task(
                        task_id, title="A chat", status="failed", phone_holds_chat=held, session_id="session",
                        prompt="first", current_turn_id="t2", turns=[
                            {"turn_id": "t1", "message": "first"},
                            {"turn_id": "t2", "message": "kept", "prompt_attachments": [picture]}])
                ran, answer = [], threading.Event()

                def exchange(*arguments, ran=ran, answer=answer):
                    """An exchange that works until the test lets it end; it notes what the host did before it."""
                    ran.append((arguments, list(self.codex.commands)))
                    answer.wait(10)
                    server.update_task(arguments[0], status="completed", summary="Done")

                with patch.object(server, "run_task", side_effect=exchange):
                    reply = self.client.post(f"/tasks/{task_id}/take-back", json={}, **request)
                    self.assertEqual((reply.status_code, reply.get_json()["ok"]), (status, status == 200))
                    if status == 200:
                        self.assertNotIn(start, self.codex.commands, "the host waits for the answer")
                        answer.set()
                        self.wait_for_state(host, "ready")
                        self.assertEqual(ran, [((task_id, "first", "session", "kept"), [stop])])
                        turns = server.state.tasks[task_id]["turns"]
                        self.assertEqual([turn["message"] for turn in turns], ["first", "kept"])
                        self.assertEqual(turns[-1]["prompt_attachments"], [picture])
                        self.assertIn("cut off for", " ".join(host.snapshot()["log"]))
                    elif stop_code:
                        self.assertEqual(reply.get_json()["error"], server.PHONE_NOT_STOPPED)
                        self.assertEqual(host.snapshot()["state"], "error")
                        self.assertEqual(self.codex.commands, [stop])
                        self.assertTrue(server.state.tasks[task_id]["phone_holds_chat"])
                    else:
                        self.assertEqual(self.codex.commands, [], "a refused press stops nothing")
                    if status != 200:
                        self.assertEqual(ran, [])
                    # The runner tidies up after it started the host: let it end inside this test's folders.
                    for thread in threading.enumerate():
                        if "_run_background_task" in thread.name:
                            thread.join(10)
                self.assertTrue(host.enabled(), "the saved choice stays")
                self.assertEqual((server.state.taken_back, server.state.active_task_runners), (set(), set()))

    def test_a_step_that_fails_answers_409_with_its_line(self) -> None:
        host = self.new_host(True, stop_code=1)
        reply = self.client.post("/remote-control/stop", json={}, **self.page)
        self.assertEqual((reply.status_code, reply.get_json()["error"]), (409, remote_host.STOP_FAILED))
        with patch.object(host, "start") as start:
            reply = self.client.post("/remote-control/start", json={}, **self.page)
        self.assertEqual(reply.status_code, 409)
        start.assert_not_called()
        with patch.object(host, "stop", return_value={"error": "It did not work."}):
            reply = self.client.post("/remote-control/stop", json={}, **self.page)
        self.assertEqual((reply.status_code, reply.get_json()["error"]), (409, "It did not work."))

    def test_the_read_only_option_keeps_the_host_away_and_stop_still_works(self) -> None:
        """The host's own settings let a chat write, and a command allowed on the phone leaves the sandbox."""
        def post(action):
            return lambda: self.client.post(f"/remote-control/{action}", json={}, **self.page)

        cases = (  # name, saved choice, the step, its status code or None, the choice after it
            ("start", False, post("start"), 409, False),
            ("pair", True, post("pair"), 409, True),
            ("the app starts", True, server.resume_remote_control, None, True),
            ("Full access changed", True, server.restart_remote_control, None, True),
        )
        options = {**server.state.default_options, "codex_sandbox": "read-only"}
        with patch.object(server, "read_options", return_value=options):
            for name, choice, step, status, choice_after in cases:
                with self.subTest(name):
                    host = self.new_host(choice)
                    with patch.object(host, "watch"):
                        reply = step()
                    if status is not None:
                        self.assertEqual((reply.status_code, reply.get_json()["ok"]), (status, False))
                        self.assertIn("read-only", reply.get_json()["error"])
                    self.assertEqual((host.snapshot()["state"], self.codex.commands), ("off", []))
                    self.assertEqual(host.enabled(), choice_after)
            with self.subTest("stop"):
                host = self.new_host(True)
                host.zone = lambda: None
                host.run = lambda arguments, **_options: (1, "")  # As after the app's restart: no host.
                host.check()
                host.run = self.codex
                state = self.client.get("/remote-control", **self.page).get_json()["remote_control"]
                self.assertIn("read-only", state["policy_warning"])
                self.assertNotIn("off and on", state["message"])
                self.assertEqual(post("stop")().status_code, 200)
                self.assertEqual(self.codex.commands, [" ".join(remote_host.STOP)])
                self.assertFalse(host.enabled())

    def test_each_good_save_of_the_name_gives_a_notice(self) -> None:
        self.new_host(False)
        for applied, words in ((True, "another name"), (False, "after the app restarts")):
            with self.subTest(applied=applied), patch.object(server, "save_remote_control_name", return_value=applied):
                reply = self.client.post("/remote-control/name", json={"name": "Lake house"}, **self.page)
                self.assertEqual(reply.status_code, 200)
                self.assertIn("The name is saved.", reply.get_json()["notice"])
                self.assertIn(words, reply.get_json()["notice"])

    def test_the_summary_says_why_the_app_cannot_reach_the_house(self) -> None:
        host = self.new_host(True)
        host.signed_in = lambda: False
        self.assertTrue(host.check())
        self.assertEqual(server.remote_control_summary(),
                         {"enabled": True, "state": "error", "down_reason": "signed_out"})


class PhoneHoldsTests(RemoteCase):
    """The phone holds a chat's thread: the worker records the page's sentence in place of the raw error, a new
    exchange clears the stale hold, and the live process tells a held thread apart from another failure."""

    def test_a_phone_held_chat_is_recorded_with_the_sentence_not_the_raw_error(self) -> None:
        held = RuntimeError("thread/resume: thread 123 already has an active writer")
        for cancelled in (False, True):
            with self.subTest(cancelled=cancelled):
                task_id = f"held-{int(cancelled)}"
                server.update_task(task_id, title="A chat", status="running",
                                   turns=[{"turn_id": "t1", "created_at": "2026-01-01T00:00:00Z", "message": "first"}])
                if cancelled:
                    server.state.tasks[task_id]["cancellation_requested"] = True
                with patch.object(server, "record_diagnostic") as diag, patch.object(server, "write_task_log") as log:
                    server.fail_phone_holds_chat(task_id, held)
                # The raw error is noted in diagnostics whatever the race; it is kept in the task log, never shown.
                diag.assert_called_once_with("event", task_id, {"kind": "error", "type": "RuntimeError"})
                if cancelled:
                    log.assert_not_called()
                    self.assertEqual(server.state.tasks[task_id]["status"], "running", "cancellation won the race")
                else:
                    task = server.state.tasks[task_id]
                    self.assertEqual(task["status"], "failed")
                    self.assertEqual(task["summary"], server.PHONE_HAS_CHAT)
                    self.assertTrue(task["phone_holds_chat"])
                    self.assertEqual(task["error"], "")
                    self.assertIn("already has an active writer", log.call_args[0][2])

    def test_the_page_and_the_worker_have_the_same_sentence(self) -> None:
        page = Path(__file__).resolve().parents[1] / "web/assets/chat-thread.js"
        self.assertIn(f"const PHONE_HAS_CHAT = {json.dumps(server.PHONE_HAS_CHAT)};", page.read_text(encoding="utf-8"))

    def test_opening_a_new_exchange_clears_a_stale_phone_hold(self) -> None:
        """Take back sends the kept message; the new exchange clears the hold so a later failure of its own does not
        show the phone note again."""
        task_id = "held-open"
        server.update_task(task_id, title="A chat", status="failed", phone_holds_chat=True,
                           turns=[{"turn_id": "t1", "created_at": "2026-01-01T00:00:00Z", "message": "first"}])
        self.assertTrue(server.state.tasks[task_id]["phone_holds_chat"])
        turn = {"turn_id": "t2", "created_at": "2026-01-02T00:00:00Z", "message": "take it back"}
        server.open_turn(task_id, server.state.tasks[task_id], turn, {})
        self.assertFalse(server.state.tasks[task_id]["phone_holds_chat"])
        self.assertEqual(server.state.tasks[task_id]["status"], "queued")

    def test_the_live_process_tells_a_phone_held_thread_apart_from_another_failure(self) -> None:
        """An active-writer error means the phone holds the chat, so run_task records the sentence; any other failure
        of taking the message falls back to a process of its own."""
        for message, phone_holds in (("thread/resume: thread 123 already has an active writer", True),
                                     ("thread/start failed", False)):
            with self.subTest(message=message):
                error = codex_host.HostError(message)
                with patch.object(server.state.live_codex, "ready_for_message", return_value=True), \
                     patch.object(server.state.live_codex, "follow", side_effect=error), \
                     patch.object(server, "write_task_log"):
                    if phone_holds:
                        with self.assertRaises(server.PhoneHolds):
                            server.run_live_exchange("held-live", "hello", Path("/tmp/final"),
                                                     "session", {}, {}, [], 1.0, 1.0)
                    else:
                        self.assertIsNone(server.run_live_exchange("held-live", "hello", Path("/tmp/final"),
                                                                   "session", {}, {}, [], 1.0, 1.0))


if __name__ == "__main__":
    unittest.main()
