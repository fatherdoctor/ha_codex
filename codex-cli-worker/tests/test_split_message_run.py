"""The split of the message run lifecycle into message_session.py, message_session_parts.py, message_stop.py,
and message_run.py: none imports server or another of the split message modules, every moved name stays reachable
on server, state stays in server.py, and every replaced server.NAME takes effect at the moment of the call.
"""
from __future__ import annotations

import ast
import io
import subprocess
import sys
import tempfile
import types
import unittest
import uuid
from pathlib import Path
from unittest.mock import patch

from test_server import server  # First: it puts the worker's folder on sys.path.

import exchange_types
import message_run
import message_session
import message_session_parts
import task_records

WORKER = Path(__file__).resolve().parents[1]

SESSION_NAMES = (
    "reader_thread",
    "count_new_prompts",
    "build_app_server_args",
    "bind_chat_thread",
    "is_live_summary_update",
    "shared_policy_fields",
    "turn_policy",
    "thread_load_params",
    "create_approval_session",
    "turn_model",
    "turn_service_tier",
    "status_call",
    "exchange_unattended",
    "clean_choices",
    "live_tool_programs",
    "_rule_file_text",
    "live_fingerprint_rows",
    "spawn_live_process",
    "remote_control_allowed",
    "live_host_wiring",
    "make_live_codex",
    "sign_in_identity",
    "host_input_rows",
    "write_host_inputs",
    "check_host_restart",
    "begin_shared_handoff",
    "_joined_host",
    "_shared_handoff",
    "host_state",
    "fail_shared_handoff",
    "schedule_shared_retry",
    "retry_shared_handoff",
    "hold_for_remote_stop",
    "close_shared_line",
    "finish_shared_host",
    "live_host_for",
    "ExchangeEnd",
    "run_live_exchange",
    "release_live_chat",
    "let_go_of_old_rules",
    "live_thread",
    "end_live_turn",
)

STOP_NAMES = (
    "close_stopped_session",
    "save_stopped_task",
    "request_task_cancellation",
    "publish_cancelled_task_outcome",
    "note_task_sign_in",
    "take_task_sign_in",
    "task_log_error_text",
    "task_failed_on_sign_in",
    "fail_task_launch",
    "record_background_start_failure",
    "fail_phone_holds_chat",
)

RUN_NAMES = (
    "Cancelled",
    "LaunchRefused",
    "PhoneHolds",
    "checkpoint",
    "PreparedExchange",
    "begin_exchange",
    "record_before_state",
    "make_backup_dir",
    "reset_final_file",
    "write_exchange_message",
    "check_model_pin",
    "prepare_exchange",
    "start_launch",
    "start_codex_process",
    "run_process_exchange",
    "launch_exchange",
    "run_task",
    "publish_safety_block",
    "_run_background_task",
    "start_background_task",
    "open_task",
    "open_turn",
)

RUN_MODULES = ("message_session", "message_session_parts", "message_stop", "message_run")
ALL_MESSAGE_MODULES = (*RUN_MODULES, "message_queue")


def imported_module_names(path: Path) -> set[str]:
    """Return every top-level module name imported anywhere inside path."""
    tree = ast.parse(path.read_text(encoding="utf-8"))
    names: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names.update(alias.name.split(".")[0] for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module and not node.level:
            names.add(node.module.split(".")[0])
    return names


class ImportTests(unittest.TestCase):
    """Each module stands on its own: none loads server or any sibling message module."""

    def test_importing_each_module_loads_neither_server_nor_siblings(self) -> None:
        for mod in RUN_MODULES:
            forbidden = sorted({"server", *ALL_MESSAGE_MODULES} - {mod})
            with self.subTest(module=mod):
                code = (
                    "import sys, types; sys.path.insert(0, %r); "
                    "sys.modules.setdefault('websocket', types.ModuleType('websocket')); "
                    "import %s; "
                    "bad = [m for m in %r if m in sys.modules]; "
                    "raise SystemExit(1 if bad else 0)"
                ) % (str(WORKER), mod, forbidden)
                result = subprocess.run([sys.executable, "-B", "-c", code], capture_output=True, text=True)
                self.assertEqual((result.returncode, result.stdout + result.stderr), (0, ""))

    def test_no_module_has_static_or_lazy_import_of_server_or_siblings(self) -> None:
        for mod in RUN_MODULES:
            forbidden = {"server", *ALL_MESSAGE_MODULES} - {mod}
            with self.subTest(module=mod):
                imports = imported_module_names(WORKER / f"{mod}.py")
                self.assertEqual(sorted(imports & forbidden), [])


class MovedNameTests(unittest.TestCase):
    """Every moved name and shared type remains reachable on server."""

    def test_all_moved_names_are_reachable_on_server(self) -> None:
        for name in (*SESSION_NAMES, *STOP_NAMES, *RUN_NAMES):
            with self.subTest(name=name):
                self.assertTrue(hasattr(server, name), f"server.{name} is missing")

    def test_shared_types_keep_identity_on_server(self) -> None:
        self.assertIs(server.ExchangeEnd, message_session.ExchangeEnd)
        for name in ("Cancelled", "LaunchRefused", "PhoneHolds", "PreparedExchange"):
            with self.subTest(name=name):
                self.assertIs(getattr(server, name), getattr(message_run, name))
        self.assertIs(server.message_session_parts_engine.__class__, message_session_parts.MessageSessionParts)


class ReplacedSessionTests(unittest.TestCase):
    """Replaced server names take effect inside message_session.py and message_session_parts.py."""

    def test_replaced_names_reach_message_session(self) -> None:
        value = uuid.uuid4().hex
        task_id = "20261229T000000Z-sess0001"

        # 1. reader_thread calls replaced write_task_log
        logged: list[tuple[str, str, str]] = []
        with patch.object(server, "write_task_log", side_effect=lambda tid, stream, line: logged.append((tid, stream, line))):
            server.reader_thread(task_id, "stderr", io.StringIO(f"err-{value}\n"))
        self.assertEqual(logged, [(task_id, "stderr", f"err-{value}\n")])

        # 2. build_app_server_args reads replaced CODEX_BINARY and data_mcp_args
        with (
            patch.object(server, "CODEX_BINARY", f"codex-{value[:6]}"),
            patch.object(server, "data_mcp_args", return_value=["--data", value]),
            patch.object(server, "scheduling_mcp_args", return_value=[]),
            patch.object(server, "github_mcp_args", return_value=[]),
            patch.object(server, "read_options", return_value={**server.state.default_options, "ha_mcp_enabled": False}),
        ):
            args = server.build_app_server_args()
            self.assertEqual(args[0], f"codex-{value[:6]}")
            self.assertIn(value, args)

        # 3. exchange_unattended reads replaced tasks
        with patch.dict(server.state.tasks, {task_id: {"task_source": "schedule"}}, clear=True):
            self.assertTrue(server.exchange_unattended(task_id))

        # 4. turn_model reads replaced codex_default_model and model_efforts
        with (
            patch.object(server.model_settings_engine, "codex_default_model", return_value=f"model-{value[:6]}"),
            patch.object(server, "model_efforts", return_value=("low", "high")),
        ):
            self.assertEqual(server.turn_model("default"), {"model": f"model-{value[:6]}"})

        # 5. run_live_exchange reads replaced live_codex on state
        fake_host = types.SimpleNamespace(ready_for_message=lambda: False)
        with patch.object(server.state, "live_codex", fake_host):
            self.assertIsNone(server.run_live_exchange(task_id, "hi", Path("/tmp/final.json"), None, {}, {}, [], 10, 0))

        # 6. end_live_turn calls replaced drop_credential_backups, get_run_dir, write_task_log
        dropped: list[Path] = []
        fake_session = types.SimpleNamespace(turn_running=False, close=lambda: None)
        end_host = types.SimpleNamespace(cancel=lambda tid: True, wait_ended=lambda tid: None)
        with (
            patch.object(server, "task_cancellation_requested", return_value=True),
            patch.object(server, "get_run_dir", return_value=Path(f"/tmp/run-{value[:8]}")),
            patch.object(server, "drop_credential_backups", side_effect=dropped.append),
            patch.object(server, "write_task_log"),
        ):
            server.end_live_turn(end_host, task_id, fake_session, "finished", 10)
            self.assertEqual(dropped, [Path(f"/tmp/run-{value[:8]}")])

        # 7. remote_control_allowed reads replaced remote_control_supervisor and remote_control_refusal
        with (
            patch.object(server, "remote_control_supervisor", types.SimpleNamespace(enabled=lambda: True)),
            patch.object(server, "remote_control_refusal", return_value=""),
        ):
            self.assertTrue(server.remote_control_allowed())

        # 8. write_host_inputs in message_session_parts reads replaced CODEX_CONFIG_PATH, runtime_config_text, and updates server.state.host_inputs
        with tempfile.TemporaryDirectory() as temporary:
            cfg = Path(temporary) / "config.toml"
            with (
                patch.object(server.paths, "codex_home", Path(temporary)),
                patch.object(server.paths, "codex_config_path", cfg),
                patch.object(server, "remote_host_env", return_value={"K": value}),
                patch.object(server, "runtime_config_text", return_value=f"cfg = '{value}'\n"),
                patch.object(server.state, "host_inputs", {}),
            ):
                server.write_host_inputs()
                self.assertEqual(cfg.read_text(encoding="utf-8"), f"cfg = '{value}'\n")
                self.assertIn("config", server.state.host_inputs)


class ReplacedStopTests(unittest.TestCase):
    """Replaced server names take effect inside message_stop.py, and state stays in server.py."""

    def test_replaced_names_reach_message_stop(self) -> None:
        value = uuid.uuid4().hex
        task_id = "20261229T000000Z-stop0001"

        # 1. request_task_cancellation reads replaced tasks and calls replaced store/save_task_index/dismiss_wait_notice_async
        dismissed: list[str] = []
        written: list[str] = []
        fake_store = types.SimpleNamespace(write_task=lambda tid, _t: written.append(tid))
        task_record = {
            "task_id": task_id,
            "status": "running",
            "approvals": [{"status": "pending"}],
        }
        with (
            patch.dict(server.state.tasks, {task_id: task_record}, clear=True),
            patch.object(server.state, "approval_sessions", {}),
            patch.object(server.state, "running_processes", {}),
            patch.object(server, "store", fake_store),
            patch.object(server, "save_task_index"),
            patch.object(server, "dismiss_wait_notice_async", side_effect=dismissed.append),
        ):
            accepted, proc, err = server.request_task_cancellation(task_id)
            self.assertTrue(accepted)
            self.assertIsNone(proc)
            self.assertEqual(err, "")
            self.assertEqual(written, [task_id])
            self.assertEqual(dismissed, [task_id])

        # 2. publish_cancelled_task_outcome calls replaced fire_ha_event and refresh_usage_status_async
        events: list[tuple[str, dict]] = []
        refreshed: list[bool] = []
        with (
            patch.dict(server.state.tasks, {task_id: {"task_id": task_id, "cancellation_requested": True}}, clear=True),
            patch.object(server, "store", fake_store),
            patch.object(server, "save_task_index"),
            patch.object(server, "fire_ha_event", side_effect=lambda name, data: events.append((name, data)) or (True, "")),
            patch.object(server, "refresh_usage_status_async", side_effect=lambda force=False: refreshed.append(force)),
        ):
            self.assertTrue(server.publish_cancelled_task_outcome(task_id, 1))
            self.assertEqual(len(events), 1)
            self.assertEqual(events[0][0], "codex_cli_task_result")
            self.assertEqual(refreshed, [True])

        # 3. note_task_sign_in and take_task_sign_in use server.state.task_sign_in_signatures and server.state.task_log_starts
        with tempfile.TemporaryDirectory() as temporary:
            task_dir = Path(temporary) / task_id
            task_dir.mkdir(parents=True)
            (task_dir / "codex.log").write_text("line\n", encoding="utf-8")
            sigs: dict[str, object] = {}
            starts: dict[str, int] = {}
            with (
                patch.object(server.state, "task_sign_in_signatures", sigs),
                patch.object(server.state, "task_log_starts", starts),
                patch.object(server, "get_task_dir", return_value=task_dir),
                patch.object(server, "_auth_signature", return_value=(10, 20)),
            ):
                server.note_task_sign_in(task_id)
                self.assertEqual(sigs[task_id], (10, 20))
                self.assertEqual(starts[task_id], 5)
                self.assertEqual(server.take_task_sign_in(task_id), (10, 20))
                self.assertEqual(sigs, {})
                self.assertEqual(starts, {})

        # 4. fail_task_launch calls replaced write_task_log, update_task, fire_ha_event, notify_task_outcome
        logs: list[str] = []
        notified: list[tuple[str, str, str]] = []
        with (
            patch.object(server, "task_cancellation_requested", return_value=False),
            patch.object(server, "task_failed_on_sign_in", return_value=False),
            patch.object(server, "CODEX_BINARY", f"codex-{value[:6]}"),
            patch.object(server, "write_task_log", side_effect=lambda _tid, _stream, text: logs.append(text)),
            patch.object(server, "update_task", return_value=True),
            patch.object(server, "fire_ha_event", return_value=(True, "")),
            patch.object(server, "notify_task_outcome", side_effect=lambda tid, status, summary: notified.append((tid, status, summary))),
            patch.object(server, "refresh_usage_status_async"),
        ):
            server.fail_task_launch(task_id, RuntimeError("boom"))
            self.assertIn(f"codex-{value[:6]}", logs[0])
            self.assertEqual(notified[0][:2], (task_id, "failed"))


class ReplacedRunTests(unittest.TestCase):
    """Replaced server names take effect inside message_run.py."""

    def test_replaced_names_reach_message_run(self) -> None:
        value = uuid.uuid4().hex
        task_id = "20261229T000000Z-run00001"

        # 1. checkpoint raises replaced message_run.Cancelled
        class CustomCancelled(Exception):
            pass

        with (
            patch.object(message_run, "Cancelled", CustomCancelled),
            patch.object(server, "task_cancellation_requested", return_value=True),
        ):
            with self.assertRaises(CustomCancelled):
                server.checkpoint(task_id)

        # 2. run_process_exchange constructs replaced server.ExchangeEnd
        class CustomEnd(tuple):
            def __new__(cls, *args):
                return super().__new__(cls, args)

        fake_proc = types.SimpleNamespace(
            stdin=io.StringIO(),
            stdout=io.StringIO(""),
            stderr=io.StringIO(""),
            returncode=0,
        )
        class FakeSession:
            returncode = 0
            error = None

            def read(self, stream):
                return None

            def start(self):
                return None

            def close(self):
                return None

        fake_session = FakeSession()
        with (
            patch.object(server, "ExchangeEnd", CustomEnd),
            patch.object(server, "wait_for_exchange", return_value="finished"),
            patch.object(server, "reap_approval_process", return_value=True),
            patch.object(server.state, "approval_sessions", {}),
            patch.object(server.state, "running_processes", {}),
        ):
            ended = server.run_process_exchange(task_id, fake_proc, fake_session, 10, 0)
            self.assertIsInstance(ended, CustomEnd)

        # 3. publish_safety_block calls replaced write_task_log, fire_ha_event, notify
        notes: list[tuple[str, str]] = []
        logs: list[str] = []
        with (
            patch.object(server, "write_task_log", side_effect=lambda tid, _s, text: logs.append(f"{tid}:{text}")),
            patch.object(server, "fire_ha_event", return_value=(True, "")),
            patch.object(server, "notify", side_effect=lambda title, msg, **kw: notes.append((title, msg))),
        ):
            server.publish_safety_block(task_id, "t" * 32)
            self.assertEqual(len(logs), 1)
            self.assertIn(task_id, notes[0][1])

        # 4. _run_background_task calls replaced run_task, finish_activity, start_next_queued, start_host_after_take_back
        order: list[str] = []
        with (
            patch.dict(server.state.tasks, {task_id: {"task_id": task_id, "status": "completed"}}, clear=True),
            patch.object(server, "run_task", side_effect=lambda *_a: order.append("run_task")),
            patch.object(server, "take_task_sign_in"),
            patch.object(server, "finish_activity", side_effect=lambda _tid: order.append("finish_activity")),
            patch.object(server, "get_run_dir", return_value=Path(f"/tmp/none-{value[:6]}")),
            patch.object(server, "remove_run_artifacts"),
            patch.object(server, "start_next_queued", side_effect=lambda **_kw: order.append("start_next_queued")),
            patch.object(server, "start_host_after_take_back", side_effect=lambda _tid: order.append("start_host")),
            patch.object(server, "cleanup_backups"),
        ):
            server._run_background_task(task_id, "hi", None, None)
            self.assertEqual(order, ["run_task", "finish_activity", "start_next_queued", "start_host"])

        # 5. open_task writes user-prompt.txt in replaced get_task_dir and calls replaced update_task
        with tempfile.TemporaryDirectory() as temporary:
            tdir = Path(temporary) / task_id
            tdir.mkdir(parents=True)
            updates: list[dict] = []
            with (
                patch.object(server, "get_task_dir", return_value=tdir),
                patch.object(server, "update_task", side_effect=lambda tid, **kw: updates.append(kw)),
            ):
                server.open_task(task_id, "Title", f"prompt-{value}", {"model": "default"}, {"turn_id": "a" * 32})
                self.assertEqual((tdir / "user-prompt.txt").read_text(encoding="utf-8"), f"prompt-{value}")
                self.assertEqual(updates[0]["prompt"], f"prompt-{value}")


class TaskTimeoutTests(unittest.TestCase):
    """The run time limit of an exchange: every number the owner saved is kept, and no number never fails a task."""

    def test_every_saved_time_limit_reaches_the_launch_and_no_number_leaves_the_shipped_limit(self) -> None:
        task_id = "20261229T000000Z-time0001"
        shipped = server.state.default_options["task_timeout_seconds"]

        class ReachedLaunch(Exception):
            """Carry the limit the launch was asked for out of run_task, which stops here."""

            def __init__(self, timeout):
                super().__init__(timeout)
                self.timeout = timeout

        def stop_at_the_launch(_task_id, _args, _prepared, _session_id, _holder, _status_calls, timeout,
                               _stall_seconds):
            raise ReachedLaunch(timeout)

        # (what the owner saved, the limit the launch is asked for). No number and no length both leave the shipped one.
        cases = (
            ("a whole number", {"task_timeout_seconds": 1800}, 1800),
            ("a number in text", {"task_timeout_seconds": "1800"}, 1800),
            ("a fraction", {"task_timeout_seconds": 12.5}, 12),
            ("zero", {"task_timeout_seconds": 0}, shipped),
            ("no value", {"task_timeout_seconds": None}, shipped),
            ("no option", {}, shipped),
            ("words", {"task_timeout_seconds": "bad"}, shipped),
            ("a boolean", {"task_timeout_seconds": True}, shipped),
            ("infinity", {"task_timeout_seconds": float("inf")}, shipped),
            ("a list", {"task_timeout_seconds": []}, shipped),
            ("an object", {"task_timeout_seconds": {"seconds": 30}}, shipped),
        )
        for saved, options, expected in cases:
            with self.subTest(value=saved):
                with (
                    patch.object(server, "read_options", return_value=options),
                    patch.object(server, "prepare_exchange", return_value=types.SimpleNamespace()),
                    patch.object(server, "start_launch", return_value=[]),
                    patch.object(server, "image_generation_items", return_value=[]),
                    patch.object(server, "launch_exchange", side_effect=stop_at_the_launch),
                ):
                    with self.assertRaises(ReachedLaunch) as reached:
                        server.run_task(task_id, "Rename the automation")
                self.assertEqual(reached.exception.timeout, expected)


class ExchangeTypesTests(unittest.TestCase):
    """Shared exchange types live in exchange_types.py with one class identity across modules."""

    def test_exchange_types_standalone_and_shared_identity(self) -> None:
        forbidden = {"server", "task_records", *ALL_MESSAGE_MODULES}
        self.assertEqual(sorted(imported_module_names(WORKER / "exchange_types.py") & forbidden), [])

        identities = (
            ("Cancelled", (exchange_types, message_run, server)),
            ("LaunchRefused", (exchange_types, task_records, message_run, server)),
            ("PhoneHolds", (exchange_types, message_run, server)),
            ("PreparedExchange", (exchange_types, message_run, server)),
        )
        for name, modules in identities:
            expected = getattr(exchange_types, name)
            for mod in modules:
                with self.subTest(name=name, module=mod.__name__):
                    self.assertIs(getattr(mod, name), expected)

        task_id = "20261229T000000Z-exch0001"
        review_task = {
            "task_id": task_id,
            "permission_mode": "read-only",
            "current_turn_id": "t1",
            "turns": [{"turn_id": "t1", "command": "review"}],
        }

        class CustomLaunchRefused(Exception):
            pass

        with patch.dict(server.state.tasks, {task_id: review_task}, clear=True):
            with self.assertRaises(exchange_types.LaunchRefused):
                server.check_command(task_id, dict(server.state.default_options))
            with patch.object(task_records, "LaunchRefused", CustomLaunchRefused):
                with self.assertRaises(CustomLaunchRefused):
                    server.check_command(task_id, dict(server.state.default_options))


if __name__ == "__main__":
    unittest.main()
