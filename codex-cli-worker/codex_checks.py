"""Codex executable checks and sandbox readiness probes.

This module never imports server: CodexChecks receives small reader functions that read the worker's names at the
moment of the call, so a test that replaces a name on server reaches this code too. The checks call each other on the
instance, so a test replaces a check there.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path
from typing import Any, Callable

import policy as protected_policy
from worker_constants import (
    CODEX_SANDBOX_PROBE_TIMEOUT_SECONDS, DIAGNOSTIC_ERROR_MAX_CHARS, RUNTIME_PROBE_TIMEOUT_SECONDS,
)


class CodexChecks:
    """Codex binary checks and sandbox readiness probes."""

    def __init__(
        self,
        *,
        codex_binary: Callable[[], str],
        redact: Callable[[str], str],
        codex_workdir: Callable[[], str],
        codex_env: Callable[[], dict[str, str]],
        read_options: Callable[[], dict[str, Any]],
        utc_now: Callable[[], str],
    ) -> None:
        """Keep the readers; each reads the name in server.py at the moment of the call."""
        self._codex_binary = codex_binary
        self._redact = redact
        self._codex_workdir = codex_workdir
        self._codex_env = codex_env
        self._read_options = read_options
        self._utc_now = utc_now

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
        return self._redact(text)[:DIAGNOSTIC_ERROR_MAX_CHARS]

    def codex_version_status(self) -> dict[str, str]:
        """Return the pinned Codex version without using authentication or quota."""
        codex = self.codex_binary_path()
        if not codex:
            return {"version": "", "error": "Codex CLI executable is unavailable."}
        try:
            result = subprocess.run(
                [codex, "--version"],
                capture_output=True,
                text=True,
                timeout=RUNTIME_PROBE_TIMEOUT_SECONDS,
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
        codex = self.codex_binary_path()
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
                timeout=CODEX_SANDBOX_PROBE_TIMEOUT_SECONDS,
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
                timeout=RUNTIME_PROBE_TIMEOUT_SECONDS,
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
            namespace_probe = self._bubblewrap_probe(binary, mount_proc=False, codex_mode=mode)
            if namespace_probe.get("namespace_ok", namespace_probe["ok"]):
                proc_probe = self._bubblewrap_probe(binary, mount_proc=True)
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
