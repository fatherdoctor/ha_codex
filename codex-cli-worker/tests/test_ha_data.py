"""Recorder API contracts, bounded analysis, and the historical-data credential boundary.

The recorder reads stand in test_ha_data_more.py. The engine helper and these constants stay here: the moved part
and ha_data_socket_test.py both import them.
"""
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
from ha_data_mcp import TOOLS, respond

START = "2026-01-01T00:00:00+00:00"
END = "2026-01-02T00:00:00+00:00"
START_MS = 1767225600000


def data_engine(export_root, store=None, ha_token=None, diagnostics=None):
    """Return the data tool with one active turn and private credentials, without an HA installation.

    A restarted tool takes the store and the token of the one it replaces.
    """
    return HomeAssistantData(
        store or chat_store({"chat": {"status": "running", "current_turn_id": "turn"}}), export_root,
        ha_token=ha_token or Mock(return_value="supervisor-secret"), api_token=lambda: "worker-secret",
        read_options=lambda: {"HA_TOKEN": "configured-secret"}, redact=lambda value: value, diagnostics=diagnostics,
    )


THREAD = "11111111-2222-4333-8444-555555555555"


class DataMcpTests(unittest.TestCase):
    """The trusted bridge exposes only read tools and requires no model-visible credentials."""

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
                         {"history", "statistics", "house_reference", "exchange_info", "ask_owner", "report_failure"})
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
            for name, arguments in (("call_service", {}), ("history", {"capability": "chosen"}), ("history", {"thread_id": THREAD}),
                                    ("statistics", {"operation": "sql"}), ("house_reference", {"domain": "light"}), ("history", {"url": "http://example.test"})):
                with self.subTest(name=name, arguments=arguments):
                    result = respond({"method": "tools/call", "params": {"name": name, "arguments": arguments}})
                    self.assertTrue(result["isError"])
        connect.assert_not_called()

    def test_missing_bridge_is_an_mcp_tool_error_without_transport_details(self):
        """Return an actionable tool failure rather than leaking socket paths or network diagnostics."""
        with patch("ha_data_mcp.fetch", side_effect=OSError("private-socket-path")):
            result = respond({"method": "tools/call", "params": {"name": "history", "arguments": {}}})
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
        """Exercise the background runner's cleanup and refuse its old credential after either outcome."""
        for failure in (None, RuntimeError("Fixture startup failure")):
            with self.subTest(failure=failure), ExitStack() as stack:
                temporary = stack.enter_context(tempfile.TemporaryDirectory())
                stack.enter_context(isolated_app_folders(server, Path(temporary) / "app"))
                engine = data_engine(Path(temporary) / "exports")
                tool_threads.CHATS.bind("chat", THREAD)
                stack.callback(tool_threads.CHATS.release, "chat")
                capability = engine.begin("chat")
                with patch.object(engine, "history", return_value={"status": "observed"}):
                    receipt = engine.dispatch({"operation": "history", "thread_id": THREAD, "entity_ids": ["sensor.kitchen"],
                                               "start_time": START, "end_time": END})
                export = Path(receipt["file"]["path"])
                self.assertTrue(export.exists())
                stack.enter_context(patch.object(server, "ha_data", engine))
                stack.enter_context(patch.object(server, "run_task", side_effect=failure))
                failed = stack.enter_context(patch.object(server, "fail_task_launch"))
                stack.enter_context(patch.object(server.verification, "end"))
                for name in ("running_processes", "approval_sessions"):
                    stack.enter_context(patch.object(server, name, {}))
                for name in ("finish_activity", "remove_run_artifacts", "start_next_queued", "cleanup_backups"):
                    stack.enter_context(patch.object(server, name))
                stack.enter_context(patch.object(server, "get_run_dir", return_value=Path("unused")))
                server._run_background_task("chat", "Read history", None, None)
                self.assertEqual(failed.call_count, int(failure is not None))
                with self.assertRaises(ValueError):
                    engine.dispatch({"operation": "history", "thread_id": THREAD, "entity_ids": ["sensor.kitchen"],
                                     "start_time": START, "end_time": END})
                self.assertEqual(engine.capabilities, {})
                self.assertFalse(export.exists())

    def test_the_exchange_bridge_is_required_and_gets_no_supervisor_credential(self):
        args = server.build_app_server_args()
        self.assertIn('mcp_servers.home_assistant_data.required=true', args)
        self.assertNotIn("SUPERVISOR_TOKEN", " ".join(args))


if __name__ == "__main__":
    unittest.main()
