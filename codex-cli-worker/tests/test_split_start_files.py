"""The split of the start files: start_files.py never imports server, and every name a test replaces on
server reaches the moved code at the moment of the call.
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

WORKER = Path(__file__).resolve().parents[1]

MOVED_NAMES = (
    "OLD_CONTROL_FOLDER_NAME",
    "TASK_FOLDER_NAME",
    "TASK_MOVE_STAGING_NAME",
    "task_root",
    "old_task_roots",
    "_move_tree",
    "_is_task_entry",
    "migrate_task_folders",
    "retire_public_sign_in_images",
    "retire_old_control_folder",
    "open_plain_file",
    "read_agents_file",
    "write_agents_file",
    "write_starter_agents_file",
    "legacy_agents_file_is_ours",
    "migrate_agents_file",
    "legacy_agents_notice",
    "link_agents_file",
    "ensure_codex_workdir",
    "make_chosen_folder",
    "_ensure_default_workdir",
    "ensure_codex_memory",
    "ensure_terminal_folder",
    "workdir_fallback_line",
    "_first_link_below_media",
    "_make_workdir_below_media",
    "_folders_below",
    "is_plain_folder",
    "working_folder",
    "codex_workdir",
    "task_writable_roots",
    "write_git_identity_defaults",
    "ensure_runtime_files",
    "runtime_config_text",
    "mcp_config_lines",
    "remote_host_config_lines",
)


class ImportTests(unittest.TestCase):
    """The module stands on its own: importing it loads no part of the worker server."""

    def test_importing_the_module_does_not_load_server(self):
        """In a fresh process, importing start_files leaves server out of sys.modules."""
        code = (
            "import sys; sys.path.insert(0, %r); "
            "import start_files; "
            "raise SystemExit(1 if 'server' in sys.modules else 0)"
        ) % str(WORKER)
        result = subprocess.run([sys.executable, "-B", "-c", code], capture_output=True, text=True)
        self.assertEqual((result.returncode, result.stdout + result.stderr), (0, ""))


class MovedNameTests(unittest.TestCase):
    """Every moved name stays reachable on server, as the tests and the worker read it."""

    def test_the_moved_names_are_still_server_names(self):
        for name in MOVED_NAMES:
            with self.subTest(name=name):
                self.assertTrue(hasattr(server, name), f"server.{name} is gone")


class ReplacedNameTests(unittest.TestCase):
    """A replaced server name takes effect in the moved code at the moment of the call."""

    def test_replaced_server_names_take_effect(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            data_dir = root / "data"
            config_dir = root / "config"
            media_dir = root / "media"
            share_dir = root / "share"
            addon_dir = root / "addon_config"
            for folder in (data_dir, config_dir, media_dir, share_dir, addon_dir):
                folder.mkdir(parents=True, exist_ok=True)
            agents_file = addon_dir / "AGENTS.md"
            codex_home = data_dir / "codex-home"
            codex_link = codex_home / "AGENTS.md"
            codex_config = codex_home / "config.toml"
            custom_workdir = media_dir / "custom-workdir"
            custom_workdir.mkdir(parents=True, exist_ok=True)
            value = uuid.uuid4().hex
            recorded_tokens: list[str] = []

            def nothing() -> str:
                return ""

            runtime_replacements: dict[str, object] = {
                "DATA_ROOT": data_dir,
                "CODEX_HOME": codex_home,
                "CODEX_WORKDIR": custom_workdir,
                "CODEX_CONFIG_PATH": codex_config,
                "OPTIONS_PATH": data_dir / "options.json",
                "CONFIG_ROOT": config_dir,
                "MEDIA_ROOT": media_dir,
                "SHARE_ROOT": share_dir,
                "ADDON_CONFIG_ROOT": addon_dir,
                "read_options": lambda: {"home_assistant_mcp": False},
                "builtin_instructions": lambda: "rules",
                "data_mcp_args": lambda: [],
                "scheduling_mcp_args": lambda: [],
                "github_mcp_args": lambda: [],
                "relay_writable_roots": lambda: [str(config_dir)],
            }
            for name, replacement_fn in (
                ("api_token", nothing),
                ("set_api_token", lambda tok: recorded_tokens.append(tok)),
            ):
                runtime_replacements[name] = replacement_fn

            cases = (
                (
                    "DATA_ROOT",
                    {"DATA_ROOT": data_dir},
                    lambda: server.task_root(),
                    data_dir / server.TASK_FOLDER_NAME,
                ),
                (
                    "AGENTS_PATH write and read",
                    {"AGENTS_PATH": agents_file},
                    lambda: (server.write_agents_file(f"rule-{value}"), server.read_agents_file())[1],
                    f"rule-{value}\n",
                ),
                (
                    "CODEX_HOME and CODEX_AGENTS_LINK",
                    {"CODEX_HOME": codex_home, "CODEX_AGENTS_LINK": codex_link, "AGENTS_PATH": agents_file},
                    lambda: (server.link_agents_file(), codex_link.is_symlink() and str(codex_link.readlink())),
                    (True, str(agents_file)),
                ),
                (
                    "task_root in old_task_roots",
                    {"CONFIG_ROOT": config_dir, "task_root": lambda: config_dir / server.TASK_FOLDER_NAME},
                    lambda: server.old_task_roots({}),
                    [],
                ),
                (
                    "CODEX_WORKDIR and working_folder_choice",
                    {
                        "CODEX_WORKDIR": custom_workdir,
                        "CONFIG_ROOT": config_dir,
                        "working_folder_choice": {"folder": None},
                    },
                    lambda: server.codex_workdir(),
                    str(custom_workdir),
                ),
                (
                    "codex_workdir in workdir_fallback_line",
                    {
                        "MEDIA_ROOT": root / "missing-media",
                        "CODEX_WORKDIR": root / "missing-media" / ".agents" / "codex",
                        "codex_workdir": lambda: f"/fallback-{value}",
                    },
                    lambda: server.workdir_fallback_line(),
                    f"{root / 'missing-media' / '.agents' / 'codex'} is missing or is not a plain folder; "
                    f"Codex works from /fallback-{value}.",
                ),
                (
                    "runtime_config_text getters",
                    {
                        "CODEX_HOME": codex_home,
                        "builtin_instructions": lambda: f"instr-{value}",
                        "read_options": lambda: {"home_assistant_mcp": False},
                        "data_mcp_args": lambda: [],
                        "scheduling_mcp_args": lambda: [],
                        "github_mcp_args": lambda: [],
                        "relay_writable_roots": lambda: [f"/root-{value}"],
                    },
                    lambda: (
                        f"instr-{value}" in server.runtime_config_text()
                        and f"/root-{value}" in server.runtime_config_text()
                    ),
                    True,
                ),
                (
                    "ensure_runtime_files api_token check",
                    runtime_replacements,
                    lambda: (server.ensure_runtime_files(), bool(recorded_tokens), codex_config.is_file()),
                    (None, True, True),
                ),
            )

            for label, replacements, call, expected in cases:
                with self.subTest(label=label):
                    with ExitStack() as stack:
                        for name, replacement in replacements.items():
                            if name.isupper() and hasattr(server.paths, name.lower()):
                                stack.enter_context(patch.object(server.paths, name.lower(), replacement))
                            elif name == "working_folder_choice":
                                stack.enter_context(patch.object(server.state, name, replacement))
                            elif name in ("data_mcp_args", "scheduling_mcp_args", "github_mcp_args"):
                                stack.enter_context(patch.object(server.start_files, name, replacement))
                            elif name in ("task_root", "codex_workdir", "builtin_instructions", "relay_writable_roots"):
                                stack.enter_context(patch.object(server.start_files_engine, name, replacement))
                            else:
                                stack.enter_context(patch.object(server, name, replacement))
                        self.assertEqual(call(), expected)


if __name__ == "__main__":
    unittest.main()
