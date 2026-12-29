"""The split of the Codex checks and MCP argument builders (and, next, model and permission settings):
codex_checks.py never imports server, and replaced server names take effect at the moment of the call.
"""
from __future__ import annotations

import subprocess
import sys
import unittest
import uuid
from contextlib import ExitStack
from pathlib import Path
from unittest.mock import patch

from test_server import server  # First: it puts the worker's folder on sys.path.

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


class ImportTests(unittest.TestCase):
    """Moved modules stand on their own without importing server."""

    def test_importing_codex_checks_does_not_load_server(self):
        code = (
            "import sys; sys.path.insert(0, %r); "
            "import codex_checks; "
            "raise SystemExit(1 if 'server' in sys.modules else 0)"
        ) % str(WORKER)
        result = subprocess.run([sys.executable, "-B", "-c", code], capture_output=True, text=True)
        self.assertEqual((result.returncode, result.stdout + result.stderr), (0, ""))


class MovedChecksNameTests(unittest.TestCase):
    """Every moved check and MCP-arg name stays reachable on server."""

    def test_moved_checks_names_are_still_server_names(self):
        for name in CHECKS_MOVED_NAMES:
            with self.subTest(name=name):
                self.assertTrue(hasattr(server, name), f"server.{name} is gone")


class ReplacedChecksNameTests(unittest.TestCase):
    """Replaced server names take effect in codex_checks at call time."""

    def test_replaced_server_names_reach_codex_checks(self):
        value = uuid.uuid4().hex
        with ExitStack() as stack:
            stack.enter_context(patch.object(server, "CODEX_BINARY", f"/missing-{value}/codex"))
            self.assertIsNone(server.codex_binary_path())

        with ExitStack() as stack:
            stack.enter_context(patch.object(server, "codex_binary_path", lambda: None))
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
                    server,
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


if __name__ == "__main__":
    unittest.main()
