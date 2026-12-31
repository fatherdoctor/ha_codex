"""The split of the Codex checks and model/permission settings: neither codex_checks nor model_settings
imports server, replaced server names take effect at call time, and the efforts list and modes order stay intact.
"""
from __future__ import annotations

import subprocess
import sys
import tempfile
import unittest
import uuid
from contextlib import ExitStack
from pathlib import Path
from unittest.mock import patch

from test_server import server  # First: it puts the worker's folder on sys.path.

import policy as protected_policy  # noqa: E402

WORKER = Path(__file__).resolve().parents[1]

CHECKS_MOVED_NAMES = (
    "SCHEDULING_TOOLS",
    "codex_binary_path",
    "_diagnostic_error",
    "codex_version_status",
    "_codex_sandbox_probe",
    "_bubblewrap_probe",
    "sandbox_readiness",
    "data_mcp_args",
    "scheduling_mcp_args",
    "github_mcp_args",
)

SETTINGS_MOVED_NAMES = (
    "LAST_CHAT_SETTINGS_NAME",
    "model_reasoning_effort",
    "configured_effort",
    "reasoning_summary",
    "backup_retention_days",
    "simultaneous_chats",
    "current_model",
    "configured_model",
    "log_legacy_model_choice",
    "log_retired_models",
    "default_model",
    "codex_default_model",
    "newest_sol_model",
    "model_pin",
    "model_pin_message",
    "model_pin_error",
    "current_chat_settings",
    "resolve_chat_settings",
    "turn_fast",
    "run_fast",
    "default_effort",
    "parse_chat_settings",
    "last_chat_choice",
    "remember_chat_settings",
    "new_chat_permission_mode",
    "new_chat_settings",
    "parse_permission_mode",
    "exchange_mode",
    "task_options",
    "task_mode_settings",
    "latest_execution",
)


class ImportTests(unittest.TestCase):
    """Moved modules stand on their own without importing server."""

    def test_importing_modules_does_not_load_server(self):
        for module in ("codex_checks", "model_settings"):
            with self.subTest(module=module):
                code = (
                    "import sys; sys.path.insert(0, %r); "
                    "import %s; "
                    "raise SystemExit(1 if 'server' in sys.modules else 0)"
                ) % (str(WORKER), module)
                result = subprocess.run([sys.executable, "-B", "-c", code], capture_output=True, text=True)
                self.assertEqual((result.returncode, result.stdout + result.stderr), (0, ""))


class MovedNameTests(unittest.TestCase):
    """Every moved name stays reachable on server."""

    def test_moved_names_are_still_server_names(self):
        for name in CHECKS_MOVED_NAMES + SETTINGS_MOVED_NAMES:
            with self.subTest(name=name):
                self.assertTrue(hasattr(server, name), f"server.{name} is gone")


class OrderAndEffortsTests(unittest.TestCase):
    """The efforts list and the permission modes order remain unchanged."""

    def test_efforts_and_modes_order_stay_unchanged(self):
        self.assertEqual(
            server.REASONING_EFFORTS,
            {"minimal", "low", "medium", "high", "xhigh", "max", "ultra"},
        )
        self.assertEqual(
            tuple(protected_policy.MODES),
            ("default", "auto-review", "read-only", "full-access"),
        )


class ReplacedNameTests(unittest.TestCase):
    """Replaced server names take effect in codex_checks and model_settings at call time."""

    def test_replaced_server_names_reach_codex_checks(self):
        value = uuid.uuid4().hex
        with ExitStack() as stack:
            stack.enter_context(patch.object(server, "CODEX_BINARY", f"/missing-{value}/codex"))
            self.assertIsNone(server.codex_binary_path())

        with ExitStack() as stack:
            stack.enter_context(patch.object(server.codex_checks_engine, "codex_binary_path", lambda: None))
            self.assertEqual(server.codex_version_status(), {"version": "", "error": "Codex CLI executable is unavailable."})

        with ExitStack() as stack:
            stack.enter_context(patch.object(server, "redact", lambda text: f"redacted-{value}-{text}"))
            self.assertEqual(server._diagnostic_error("line one\nline two"), f"redacted-{value}-line one line two")

        with ExitStack() as stack:
            stack.enter_context(patch.object(server, "read_options", lambda: {"codex_sandbox": "read-only"}))
            stack.enter_context(patch.object(server, "utc_now", lambda: f"now-{value}"))
            stack.enter_context(patch.object(server.shutil, "which", return_value="/usr/bin/bwrap"))
            stack.enter_context(
                patch.object(
                    server.codex_checks_engine,
                    "_bubblewrap_probe",
                    lambda binary, mount_proc=False, codex_mode=None: {
                        "ok": True,
                        "error": "",
                        "namespace_ok": True,
                    },
                )
            )
            readiness = server.sandbox_readiness()
        self.assertEqual(readiness["mode"], "read-only")
        self.assertEqual(readiness["checked_at"], f"now-{value}")
        self.assertTrue(readiness["ready"])

    def test_replaced_server_names_reach_model_settings(self):
        value = uuid.uuid4().hex
        with ExitStack() as stack:
            stack.enter_context(patch.object(server.model_settings_engine, "codex_default_model", lambda: f"gpt-9-{value}"))
            self.assertEqual(server.default_model({"model_choice": "Account default", "codex_model": "default"}), f"gpt-9-{value}")

        with ExitStack() as stack:
            stack.enter_context(patch.object(server, "read_options", lambda: {"simultaneous_chats": 3}))
            self.assertEqual(server.simultaneous_chats(), 3)

        with ExitStack() as stack:
            stack.enter_context(patch.object(server.model_settings_engine, "task_options",
                                             lambda _tid: {"codex_sandbox": "read-only"}))
            stack.enter_context(patch.object(server.state, "tasks", {f"t-{value}": {"permission_mode": "auto-review"}}))
            settings = server.task_mode_settings(f"t-{value}")
        self.assertEqual(settings["sandbox"], "read-only")
        self.assertEqual(settings["approvals_reviewer"], "auto_review")

        with tempfile.TemporaryDirectory() as temporary:
            data_dir = Path(temporary)
            with ExitStack() as stack:
                stack.enter_context(patch.object(server.paths, "data_root", data_dir))
                server.remember_chat_settings({"model": None, "reasoning_effort": "high", "fast": True}, "auto-review")
            self.assertEqual(
                (data_dir / server.LAST_CHAT_SETTINGS_NAME).is_file(),
                True,
            )


if __name__ == "__main__":
    unittest.main()
