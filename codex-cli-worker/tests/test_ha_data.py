"""The running exchange of a chat, the page's three tools, and the clean-up of history an earlier version left."""
from contextlib import ExitStack
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

from app_folders import isolated_app_folders
from test_server import server
from chat_stores import chat_store
import tool_threads
from ha_data import HomeAssistantData
from ha_data_mcp import respond

THREAD = "11111111-2222-4333-8444-555555555555"
RUN_THREAD = "22222222-2222-4333-8444-555555555555"
REMOVED_TOOLS = ("history", "statistics", "house_reference")


def data_engine(export_root, store=None):
    """Return the data tool over one chat with a running turn, without an HA installation.

    A restarted tool takes the store of the one it replaces.
    """
    return HomeAssistantData(
        store or chat_store({"chat": {"status": "running", "current_turn_id": "turn"}}), export_root,
        ha_token=Mock(), api_token=Mock(), read_options=Mock(), redact=Mock(),
    )


class ExchangeTests(unittest.TestCase):
    """Only the chat's own running exchange reads its details."""

    def setUp(self):
        """Begin an isolated exchange with recorded details."""
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.engine = data_engine(Path(temporary.name) / "exports")
        self.addCleanup(self.engine.end, "chat")
        tool_threads.CHATS.bind("chat", THREAD)
        self.addCleanup(tool_threads.CHATS.release, "chat")
        self.begin()

    def begin(self):
        """Begin the chat's exchange and record its details."""
        self.engine.begin("chat")
        self.engine.set_exchange_info("chat", {"backup_folder": "example-folder"})

    def read(self, **fields):
        """Send one exchange_info request as the bridge does."""
        return self.engine.dispatch({"operation": "exchange_info", "thread_id": THREAD, **fields})

    def test_ended_cancelled_completed_and_replaced_turns_cannot_read(self):
        """Refuse a stale exchange, even when an old task id is reused."""
        for outcome in ("ended", "cancelled", "completed", "new_turn", "restarted"):
            with self.subTest(outcome=outcome):
                self.engine.store.tasks["chat"] = {"status": "running", "current_turn_id": "turn"}
                self.begin()
                self.assertEqual(self.read()["status"], "observed")
                if outcome == "ended":
                    self.engine.end("chat")
                elif outcome == "cancelled":
                    self.engine.store.tasks["chat"]["cancellation_requested"] = True
                elif outcome == "completed":
                    self.engine.store.tasks["chat"]["status"] = "completed"
                elif outcome == "new_turn":
                    self.engine.store.tasks["chat"]["current_turn_id"] = "replacement"
                else:
                    self.engine = data_engine(self.engine.export_root, self.engine.store)
                with self.assertRaises(ValueError):
                    self.read()

    def test_missing_or_malformed_thread_ids_cannot_read(self):
        """Reject Unicode, non-string, unbound and malformed thread ids."""
        unbound = "99999999-2222-4333-8444-555555555555"
        lettered = "abcdefab-2222-4333-8444-555555555555"
        tool_threads.CHATS.bind("chat", lettered)
        for value in (None, "", "wrong", "שלום", [], 1, lettered.upper(), unbound):
            with self.subTest(value=value), self.assertRaises(ValueError):
                self.read(thread_id=value)
        with self.assertRaises(ValueError):
            self.engine.dispatch({"operation": "exchange_info"})
        self.assertIsNone(self.engine.exchange_info_read("chat"))

    def test_a_thread_is_refused_once_released_and_needs_a_begun_exchange(self):
        """A released thread, or a bound thread whose exchange never began, cannot read."""
        other = "99999999-2222-4333-8444-555555555555"
        tool_threads.CHATS.bind("other", other)
        self.addCleanup(tool_threads.CHATS.release, "other")
        with self.assertRaises(ValueError):
            self.read(thread_id=other)
        tool_threads.CHATS.release("chat")
        with self.assertRaises(ValueError):
            self.read()


class CleanupTests(unittest.TestCase):
    """The first start after an update removes the history files that a stopped worker left."""

    def setUp(self):
        """Name an export folder and a folder outside it that holds a file to keep."""
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.engine = data_engine(Path(temporary.name) / "exports")
        self.outside = Path(temporary.name) / "outside"
        self.kept = self.outside / "turn-keep" / "result.json"
        self.kept.parent.mkdir(parents=True)
        self.kept.write_text("private", encoding="utf-8")

    def test_a_left_over_folder_is_removed_at_a_start(self):
        """Every turn folder goes, with its files; anything else in the data folder stays."""
        self.engine.cleanup()  # A first installation has no folder yet.
        for name in ("turn-one", "turn-two", "other"):
            folder = self.engine.export_root / name
            folder.mkdir(parents=True)
            (folder / "result-one.json").write_text("private", encoding="utf-8")
        self.engine.cleanup()
        self.assertEqual([path.name for path in self.engine.export_root.iterdir()], ["other"])

    @unittest.skipUnless(os.name == "posix", "Unix symlink boundary")
    def test_a_link_in_place_of_a_folder_is_not_followed(self):
        """A link in place of a turn folder goes and its target stays; a link in place of the data folder stops all."""
        self.engine.export_root.mkdir()
        link = self.engine.export_root / "turn-orphan"
        link.symlink_to(self.kept.parent, target_is_directory=True)
        self.engine.cleanup()
        self.assertFalse(link.is_symlink())
        self.assertEqual(self.kept.read_text(encoding="utf-8"), "private")

        self.engine.export_root.rmdir()
        self.engine.export_root.symlink_to(self.outside, target_is_directory=True)
        with patch("ha_data.sys.stderr") as diagnostics:
            self.engine.cleanup()
        diagnostics.write.assert_any_call("Historical data storage was replaced; skipping cleanup")
        self.assertEqual(self.kept.read_text(encoding="utf-8"), "private")


class PageToolsTests(unittest.TestCase):
    """A page chat and a scheduled run call the page's tools through the bridge and the worker's real socket."""

    def setUp(self):
        """Begin one exchange of each kind and serve them on a private socket."""
        if os.environ.get("PYTEST_CURRENT_TEST"):
            # Match the Home Assistant pytest harness: permit Unix sockets, with every IP connection still blocked.
            import pytest_socket
            pytest_socket.socket_allow_hosts([], allow_unix_socket=True)
        folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.chats = {"page": THREAD, "run": RUN_THREAD}
        self.engine = data_engine(folder / "exports", chat_store({
            "page": {"status": "running", "current_turn_id": "turn-page"},
            "run": {"status": "running", "current_turn_id": "turn-run", "task_source": "schedule"},
        }))
        for task_id, thread_id in self.chats.items():
            self.engine.begin(task_id)
            self.engine.set_exchange_info(task_id, {"backup_folder": "folder-" + task_id})
            tool_threads.CHATS.bind(task_id, thread_id)
            self.addCleanup(tool_threads.CHATS.release, task_id)
        path = folder / "data.sock"
        service = self.engine.serve(path)
        self.addCleanup(service.server_close)
        self.addCleanup(service.shutdown)
        self.enterContext(patch.dict(os.environ, {"HA_DATA_SOCKET": str(path)}))

    def call(self, name, arguments, thread_id):
        """Send tools/call with the thread id in the place where Codex puts it; return the error flag and the text."""
        answer = respond({"method": "tools/call", "params": {
            "name": name, "arguments": arguments, "_meta": {"threadId": thread_id}}})
        return answer["isError"], answer["content"][0]["text"]

    def test_the_three_tools_answer_and_the_removed_ones_are_refused(self):
        """Each chat gets its own details and both status tools; a removed name is refused as an unknown one is."""
        for task_id, thread_id in self.chats.items():
            for name, arguments, expected in (
                ("exchange_info", {}, "folder-" + task_id),
                ("ask_owner", {"question": "Which lamp?", "choices": ["Porch", "Den"]}, "recorded"),
                ("report_failure", {"reason": "The lamp does not exist."}, "recorded"),
            ):
                with self.subTest(chat=task_id, tool=name):
                    failed, text = self.call(name, arguments, thread_id)
                    self.assertFalse(failed)
                    self.assertIn(expected, text)
            for name in REMOVED_TOOLS:
                with self.subTest(chat=task_id, removed=name):
                    self.assertEqual(self.call(name, {}, thread_id), self.call("unknown", {}, thread_id))
                    self.assertTrue(self.call(name, {}, thread_id)[0])
                    # The worker refuses the name too, whoever writes to its socket.
                    answers = [self.engine.dispatch({"operation": operation, "thread_id": thread_id})
                               for operation in (name, "unknown")]
                    self.assertEqual(answers[0]["status"], "unavailable")
                    self.assertEqual(answers[0], answers[1])


class DataMcpTests(unittest.TestCase):
    """The trusted bridge exposes only the page's tools and requires no model-visible credentials."""

    def test_stdio_discovery_and_protocol_errors(self):
        """Discover read-only tools through real JSON-RPC and reject malformed input without diagnostics on stdout."""
        requests = [{"jsonrpc": "2.0", "id": index, "method": method} for index, method in enumerate(
            ("initialize", "tools/list", "ping", "unknown"))]
        result = subprocess.run([sys.executable, str(Path(server.__file__).with_name("ha_data_mcp.py"))],
                                input="\n".join(json.dumps(request) for request in requests) + "\n{invalid}\n",
                                capture_output=True, text=True, timeout=5)
        self.assertEqual(result.returncode, 0)
        self.assertEqual(result.stderr, "")
        replies = [json.loads(line) for line in result.stdout.splitlines()]
        self.assertEqual({tool["name"] for tool in replies[1]["result"]["tools"]},
                         {"exchange_info", "ask_owner", "report_failure"})
        self.assertTrue(all(tool["annotations"]["readOnlyHint"] for tool in replies[1]["result"]["tools"]))
        self.assertEqual(replies[3]["error"]["code"], -32601)
        self.assertEqual(replies[4]["error"]["code"], -32700)

    def test_stdio_rejects_oversized_lines(self):
        """Stop an oversized protocol request instead of accepting another chunk as a new request."""
        result = subprocess.run([sys.executable, str(Path(server.__file__).with_name("ha_data_mcp.py"))],
                                input=b"x" * 65537, capture_output=True, timeout=5)
        self.assertEqual(result.returncode, 1)
        self.assertEqual(result.stdout, b"")

    def test_tools_refuse_arbitrary_operations_and_capability_overrides(self):
        """Reject tools and privileged arguments supplied by the model before connecting to the worker."""
        with patch("ha_data_mcp.socket.socket") as connect:
            for name, arguments in (("call_service", {}), ("exchange_info", {"capability": "chosen"}),
                                    ("exchange_info", {"thread_id": THREAD}), ("exchange_info", {"operation": "sql"}),
                                    ("exchange_info", {"url": "http://example.test"}), ("exchange_info", [])):
                with self.subTest(name=name, arguments=arguments):
                    result = respond({"method": "tools/call", "params": {"name": name, "arguments": arguments}})
                    self.assertTrue(result["isError"])
        connect.assert_not_called()

    def test_missing_bridge_is_an_mcp_tool_error_without_transport_details(self):
        """Return an actionable tool failure rather than leaking socket paths or network diagnostics."""
        with patch("ha_data_mcp.fetch", side_effect=OSError("private-socket-path")):
            result = respond({"method": "tools/call", "params": {"name": "exchange_info", "arguments": {}}})
        self.assertTrue(result["isError"])
        self.assertNotIn("private", json.dumps(result))

    def test_worker_strips_inherited_credentials_and_redacts_tool_capabilities(self):
        """Keep inherited tool access and a saved HA_TOKEN option out of Codex's environment, and capabilities out of logs."""
        value, saved = "x" * 40, "y" * 40
        with patch.dict(os.environ, {"SUPERVISOR_TOKEN": value, "HASSIO_TOKEN": "supervisor-legacy",
                                   "HA_DATA_CAPABILITY": "inherited", "HA_DATA_SOCKET": "/untrusted.sock"}), \
             patch.object(server, "read_options", return_value={"HA_TOKEN": saved}):
            environment = server.codex_env()
            # The option has no effect, but a value that is still saved stays hidden in what the worker writes.
            self.assertNotIn(saved, server.redact(f"saved {saved}"))
        for key in ("HASSIO_TOKEN", "HA_DATA_CAPABILITY", "HA_DATA_SOCKET"):
            self.assertNotIn(key, environment)
        self.assertNotIn(saved, environment.values())
        self.assertEqual({environment["SUPERVISOR_TOKEN"], environment["HA_TOKEN"]}, {value})
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        engine = data_engine(Path(temporary.name) / "exports")
        self.addCleanup(engine.end, "chat")
        capability = engine.begin("chat")
        with patch.object(server, "ha_data", engine):
            self.assertEqual(server.redact("temporary " + capability), "temporary [redacted]")

    def test_worker_revokes_data_access_on_success_and_startup_failure(self):
        """Exercise the background runner's cleanup and refuse its old exchange after either outcome."""
        for failure in (None, RuntimeError("Fixture startup failure")):
            with self.subTest(failure=failure), ExitStack() as stack:
                temporary = stack.enter_context(tempfile.TemporaryDirectory())
                stack.enter_context(isolated_app_folders(server, Path(temporary) / "app"))
                engine = data_engine(Path(temporary) / "exports")
                tool_threads.CHATS.bind("chat", THREAD)
                stack.callback(tool_threads.CHATS.release, "chat")
                engine.begin("chat")
                engine.set_exchange_info("chat", {"backup_folder": "example-folder"})
                request = {"operation": "exchange_info", "thread_id": THREAD}
                self.assertEqual(engine.dispatch(request)["status"], "observed")
                stack.enter_context(patch.object(server, "ha_data", engine))
                stack.enter_context(patch.object(server, "run_task", side_effect=failure))
                failed = stack.enter_context(patch.object(server, "fail_task_launch"))
                for name in ("running_processes", "approval_sessions"):
                    stack.enter_context(patch.object(server.state, name, {}))
                for name in ("finish_activity", "remove_run_artifacts", "start_next_queued", "cleanup_backups"):
                    stack.enter_context(patch.object(server, name))
                stack.enter_context(patch.object(server, "get_run_dir", return_value=Path("unused")))
                server._run_background_task("chat", "Check the porch light", None, None)
                self.assertEqual(failed.call_count, int(failure is not None))
                with self.assertRaises(ValueError):
                    engine.dispatch(request)
                self.assertEqual((engine.capabilities, engine.exchange_notes), ({}, {}))

    def test_the_exchange_bridge_is_required_and_gets_no_supervisor_credential(self):
        args = server.build_app_server_args()
        self.assertIn('mcp_servers.home_assistant_data.required=true', args)
        self.assertNotIn("SUPERVISOR_TOKEN", " ".join(args))


if __name__ == "__main__":
    unittest.main()
