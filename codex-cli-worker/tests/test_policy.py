"""The sandbox option never turns the sandbox off, and Codex's own configuration always asks."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from test_server import server


class SandboxOptionTests(unittest.TestCase):
    """What the worker does with the sandbox option and with Codex's configuration file."""

    def test_an_unknown_sandbox_option_gives_workspace_write(self) -> None:
        """A value outside the option's list runs, and is probed, in workspace-write; it never means no sandbox."""
        for value in ("danger-full-access", "invented-mode"):
            with (
                self.subTest(value=value),
                patch.object(server, "read_options", return_value={"codex_sandbox": value}),
                patch.object(server.shutil, "which", return_value="/usr/bin/bwrap"),
                patch.object(server.codex_checks_engine, "_bubblewrap_probe",
                             return_value={"ok": True, "error": ""}) as probe,
            ):
                self.assertEqual(server.task_mode_settings("invented-task")["sandbox"], "workspace-write")
                self.assertEqual(server.sandbox_readiness()["mode"], "workspace-write")
                self.assertEqual(probe.call_args_list[0].kwargs["codex_mode"], "workspace-write")

    def test_runtime_config_never_says_never(self) -> None:
        """The Codex configuration the worker writes asks on request and has no approval-free profile."""
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        home = root / "codex-home"
        with (
            patch.object(server.paths, "codex_home", home),
            patch.object(server.paths, "codex_config_path", home / "config.toml"),
            patch.object(server.paths, "data_root", root),
            patch.object(server.paths, "old_auth_qr_dir", root / "qr"),
            patch.object(server.start_files_engine, "task_root", return_value=root / "tasks"),
            patch.object(server, "api_token", return_value="x" * 40),
        ):
            server.ensure_runtime_files()
        config = (home / "config.toml").read_text(encoding="utf-8")
        self.assertIn('approval_policy = "on-request"', config)
        self.assertNotIn('"never"', config)
        self.assertNotIn("[profiles.", config)
        self.assertFalse((home / "AGENTS.md").exists())


if __name__ == "__main__":
    unittest.main()
