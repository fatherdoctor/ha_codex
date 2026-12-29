"""Codex executable checks, sandbox readiness probes, and MCP server argument builders.

This module never imports server: CodexChecks receives small reader functions that read the worker's names at the
moment of the call, so a test that replaces a name on server reaches this code too.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any, Callable

import github_mcp
import hass_mcp
import policy as protected_policy
import scheduling

# Each tool is bounded by its own rules (see docs/app-reference.md): a proposal stays disabled until the
# owner approves it on the page, and the list leaves out each schedule's chat and model.
# Without an approval mode, Codex asks for each call, and the chat page cannot show that request.
SCHEDULING_TOOLS = ('propose_schedule', 'list_schedules')


class CodexChecks:
    """Codex binary checks, sandbox readiness probes, and MCP server launch arguments."""

    def __init__(
        self,
        *,
        codex_binary: Callable[[], str],
        diagnostic_error_max_chars: Callable[[], int],
        runtime_probe_timeout_seconds: Callable[[], int],
        codex_sandbox_probe_timeout_seconds: Callable[[], int],
        redact: Callable[[str], str],
        codex_workdir: Callable[[], str],
        codex_env: Callable[[], dict[str, str]],
        read_options: Callable[[], dict[str, Any]],
        utc_now: Callable[[], str],
        codex_binary_path_fn: Callable[[], str | None],
        bubblewrap_probe_fn: Callable[..., dict[str, Any]],
    ) -> None:
        """Keep the readers; each reads the name in server.py at the moment of the call."""
        self._codex_binary = codex_binary
        self._diagnostic_error_max_chars = diagnostic_error_max_chars
        self._runtime_probe_timeout_seconds = runtime_probe_timeout_seconds
        self._codex_sandbox_probe_timeout_seconds = codex_sandbox_probe_timeout_seconds
        self._redact = redact
        self._codex_workdir = codex_workdir
        self._codex_env = codex_env
        self._read_options = read_options
        self._utc_now = utc_now
        self._codex_binary_path_fn = codex_binary_path_fn
        self._bubblewrap_probe_fn = bubblewrap_probe_fn

    def codex_binary_path(self) -> str | None:
        """Return the fixed Codex executable path when it is usable."""
        path = Path(self._codex_binary())
        try:
            if path.is_file() and os.access(path, os.X_OK):
                return self._codex_binary()
        except OSError:
            pass
        return None

    def _diagnostic_error(self, value: Any) -> str:
        """Return a short, redacted single-line diagnostic message."""
        text = " ".join(str(value or "").strip().split())
        return self._redact(text)[:self._diagnostic_error_max_chars()]

    def codex_version_status(self) -> dict[str, str]:
        """Return the pinned Codex version without using authentication or quota."""
        codex = self._codex_binary_path_fn()
        if not codex:
            return {"version": "", "error": "Codex CLI executable is unavailable."}
        try:
            result = subprocess.run(
                [codex, "--version"],
                capture_output=True,
                text=True,
                timeout=self._runtime_probe_timeout_seconds(),
                check=False,
            )
        except subprocess.TimeoutExpired:
            return {"version": "", "error": "Codex version probe timed out."}
        except OSError as exc:
            return {"version": "", "error": self._diagnostic_error(exc)}

        output = (result.stdout or result.stderr or "").strip()
        if result.returncode == 0 and output:
            return {"version": output.splitlines()[0].strip(), "error": ""}
        detail = output or f"Codex version probe exited with {result.returncode}."
        return {"version": "", "error": self._diagnostic_error(detail)}

    def _codex_sandbox_probe(self, mode: str) -> dict[str, Any]:
        """Execute a harmless command through the configured Codex sandbox."""
        if mode not in {"read-only", "workspace-write"}:
            return {"ok": False, "error": "Unsupported sandbox mode for the execution probe."}
        codex = self._codex_binary_path_fn()
        if not codex:
            return {"ok": False, "error": "Codex CLI executable is unavailable."}
        try:
            # The pinned CLI (0.165.0) takes the command directly: `codex sandbox
            # [options] -- <command>`. It has no platform subcommand, so any word
            # before `--` that is not an option is executed as the program.
            result = subprocess.run(
                [
                    codex,
                    "sandbox",
                    "--config",
                    f"sandbox_mode={json.dumps(mode)}",
                    "--config",
                    "check_for_update_on_startup=false",
                    "--",
                    "/bin/true",
                ],
                cwd=self._codex_workdir(),
                env=self._codex_env(),
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                # Undecodable CLI output must not raise out of a readiness check.
                errors="replace",
                timeout=self._codex_sandbox_probe_timeout_seconds(),
                check=False,
            )
        except subprocess.TimeoutExpired:
            return {"ok": False, "error": "Codex sandbox execution probe timed out."}
        except OSError as exc:
            return {"ok": False, "error": self._diagnostic_error(exc)}
        if result.returncode == 0:
            return {"ok": True, "error": ""}
        detail = result.stderr or result.stdout or f"Codex sandbox exited with {result.returncode}."
        return {"ok": False, "error": self._diagnostic_error(detail)}

    def _bubblewrap_probe(
        self, binary: str, *, mount_proc: bool, codex_mode: str | None = None,
    ) -> dict[str, Any]:
        """Probe namespaces and optionally verify the actual Codex execution path."""
        args = [
            binary,
            "--unshare-user",
            "--unshare-pid",
            "--unshare-net",
            "--ro-bind",
            "/",
            "/",
        ]
        if mount_proc:
            args.extend(["--proc", "/proc"])
        args.append("/bin/true")
        try:
            result = subprocess.run(
                args,
                capture_output=True,
                text=True,
                timeout=self._runtime_probe_timeout_seconds(),
                check=False,
            )
        except subprocess.TimeoutExpired:
            return {"ok": False, "error": "Bubblewrap probe timed out."}
        except OSError as exc:
            return {"ok": False, "error": self._diagnostic_error(exc)}

        if result.returncode == 0:
            if codex_mode is not None:
                codex_probe = self._codex_sandbox_probe(codex_mode)
                return {
                    "ok": codex_probe["ok"],
                    "error": codex_probe["error"],
                    "namespace_ok": True,
                    "codex_probe": codex_probe,
                }
            return {"ok": True, "error": ""}
        detail = result.stderr or result.stdout or f"Bubblewrap exited with {result.returncode}."
        return {"ok": False, "error": self._diagnostic_error(detail)}

    def sandbox_readiness(self) -> dict[str, Any]:
        """Report whether the configured Codex sandbox can run on this host."""
        # The sandbox that a chat in Default gets with this option: read-only, or workspace-write for any other value.
        mode = protected_policy.mode_settings(
            protected_policy.DEFAULT_MODE, str(self._read_options().get("codex_sandbox") or ""))["sandbox"]
        # The sandbox is always required: no value of the option turns it off.
        required = True
        binary = shutil.which("bwrap") or ""
        if not binary:
            namespace_probe = {"ok": False, "error": "Bubblewrap is not installed."}
            proc_probe = {"ok": False, "skipped": True, "error": "Namespace probe was not run."}
        else:
            namespace_probe = self._bubblewrap_probe_fn(binary, mount_proc=False, codex_mode=mode)
            if namespace_probe.get("namespace_ok", namespace_probe["ok"]):
                proc_probe = self._bubblewrap_probe_fn(binary, mount_proc=True)
            else:
                proc_probe = {"ok": False, "skipped": True, "error": "Namespace probe failed."}

        # A raw namespace success is not sufficient: the optional Codex probe above
        # must also pass. Keep the fresh /proc check as independent diagnostics.
        bubblewrap_ready = bool(namespace_probe["ok"])
        ready = bubblewrap_ready
        if ready and proc_probe["ok"]:
            message = "Codex sandbox execution probe passed."
        elif ready:
            message = (
                "Codex sandbox execution probe passed; the standalone fresh /proc "
                "probe failed. This host may require Codex's no-proc fallback."
            )
        else:
            message = f"Codex sandbox preflight failed: {namespace_probe.get('error')}"
        return {
            "mode": mode,
            "required": required,
            "ready": ready,
            # The page and the integration show this state instead of offering to approve escalations.
            "state": "ready" if ready else protected_policy.NEEDS_SUPPORT,
            "bubblewrap_ready": bubblewrap_ready,
            "proc_mount_supported": bool(proc_probe["ok"]),
            "bubblewrap_binary": binary,
            "namespace_probe": namespace_probe,
            "proc_probe": proc_probe,
            "message": message,
            "checked_at": self._utc_now(),
        }

    def data_mcp_args(self) -> list[str]:
        """Register the page exchange tools used by chats, schedules and GitHub."""
        settings = {
            "command": sys.executable,
            "args": [str(Path(__file__).with_name("ha_data_mcp.py"))],
            "enabled": True,
            "required": True,
            "startup_timeout_sec": hass_mcp.TOOL_START_SECONDS,
            "tool_timeout_sec": 90,
            "enabled_tools": ["exchange_info", "ask_owner", "report_failure"],
            "tools.exchange_info.approval_mode": "approve",
            "tools.ask_owner.approval_mode": "approve",
            "tools.report_failure.approval_mode": "approve",
        }
        return [argument for name, value in settings.items()
                for argument in ("--config", f"mcp_servers.home_assistant_data.{name}={json.dumps(value)}")]

    def scheduling_mcp_args(self) -> list[str]:
        """Expose owner-reviewed proposals and the schedule list, with no approval tool.

        While scheduled runs are switched off (scheduling.SCHEDULED_RUNS), Codex is offered no scheduling tool.
        """
        if not scheduling.SCHEDULED_RUNS:
            return []
        settings = {
            'command': sys.executable,
            'args': [str(Path(__file__).with_name('scheduling_mcp.py'))],
            'enabled': True, 'required': True,
            'startup_timeout_sec': hass_mcp.TOOL_START_SECONDS, 'tool_timeout_sec': 15,
        }
        for tool in SCHEDULING_TOOLS:
            settings[f'tools.{tool}.approval_mode'] = 'approve'
        return [argument for name, value in settings.items()
                for argument in ('--config', f'mcp_servers.codex_scheduling.{name}={json.dumps(value)}')]

    def github_mcp_args(self) -> list[str]:
        """The GitHub tools: the worker does the git work with the add-on's sign-in, so Codex never holds it.

        github_git is approved ahead. github_push and github_write are "auto" and marked as tools that change something,
        so Codex asks before them according to the chat's mode: the person in Ask for approval, its
        own reviewer in Approve for me, nobody in Full access. Unlike "prompt", "auto" also keeps the answer "Allow for
        this chat" while the thread stays loaded (codex-rs/core/src/mcp_tool_call.rs, requires_mcp_tool_approval_for_mode
        and session_mcp_tool_approval_key, at rust-v0.179.0).

        Not required: a GitHub socket that fails to start must never stop a chat from starting.
        """
        settings = {
            'command': sys.executable,
            'args': [str(Path(__file__).with_name('github_mcp.py'))],
            'enabled': True, 'required': False,
            'startup_timeout_sec': hass_mcp.TOOL_START_SECONDS, 'tool_timeout_sec': 700,
            f'tools.{github_mcp.GIT_TOOL}.approval_mode': 'approve',
            **{f'tools.{name}.approval_mode': 'auto' for name in github_mcp.ASKING_TOOLS},
        }
        return [argument for name, value in settings.items()
                for argument in ('--config', f'mcp_servers.{github_mcp.SERVER_NAME}.{name}={json.dumps(value)}')]
