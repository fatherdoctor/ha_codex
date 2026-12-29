"""Startup script tests for options.json handling, token file permissions, and option cleanup."""

from __future__ import annotations

import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

WORKER_DIR = Path(__file__).resolve().parents[1]


class RunScriptTests(unittest.TestCase):
    """Startup script handles broken options.json, token permissions, and option-clear failures."""

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.data = self.root / "data"
        self.data.mkdir()
        self.bin = self.root / "bin"
        self.bin.mkdir()
        self.log = self.root / "events.log"
        self.mode_log = self.root / "mode_before_chmod.txt"

        # Stub integration_sync.py, app_paths.py, and server.py in temp root.
        (self.root / "integration_sync.py").write_text("import sys\n", encoding="utf-8")
        (self.root / "app_paths.py").write_text("import sys\n", encoding="utf-8")
        (self.root / "server.py").write_text(
            f"from pathlib import Path\nPath({str(self.log)!r}).open('a').write('server_started\\n')\n",
            encoding="utf-8",
        )

        # Wrapper around chmod that records the token file mode before chmod runs.
        chmod_bin = self.bin / "chmod"
        chmod_bin.write_text(
            f"#!{sys.executable}\n"
            "import os, stat, sys\n"
            f"target = {str(self.data / 'worker_api_token')!r}\n"
            "if len(sys.argv) >= 3 and sys.argv[2] == target and os.path.exists(target):\n"
            f"    open({str(self.mode_log)!r}, 'w').write(oct(stat.S_IMODE(os.stat(target).st_mode)))\n"
            "os.execv('/bin/chmod', ['chmod', *sys.argv[1:]])\n",
            encoding="utf-8",
        )
        chmod_bin.chmod(0o755)

        # Wrapper for python3 that maps /integration_sync.py, /app_paths.py, /server.py to self.root.
        py_bin = self.bin / "python3"
        py_bin.write_text(
            f"#!{sys.executable}\n"
            "import os, sys\n"
            f"root = {str(self.root)!r}\n"
            "args = [os.path.join(root, a.lstrip('/')) if a in ('/integration_sync.py', '/app_paths.py', '/server.py') else a for a in sys.argv[1:]]\n"
            f"os.execv({sys.executable!r}, [{sys.executable!r}, *args])\n",
            encoding="utf-8",
        )
        py_bin.chmod(0o755)

        self.script = self.root / "run.sh"
        body = (WORKER_DIR / "run.sh").read_text(encoding="utf-8")
        body = body.replace("#!/usr/bin/with-contenv bashio", "#!/usr/bin/env bash")
        body = body.replace("/data", str(self.data))
        bashio_stub = (
            f'bashio::log.info() {{ printf "INFO %s\\n" "$*" >> "{self.log}"; }}\n'
            f'bashio::log.warning() {{ printf "WARN %s\\n" "$*" >> "{self.log}"; }}\n'
            'bashio::addon.option() {\n'
            '  printf "OPTION %s\\n" "$1" >> "' + str(self.log) + '"\n'
            '  [ "${FAKE_FAIL_OPTION:-}" != "$1" ]\n'
            '}\n'
        )
        first_nl = body.index("\n")
        self.script.write_text(body[: first_nl + 1] + bashio_stub + body[first_nl + 1 :], encoding="utf-8")
        self.script.chmod(0o755)

    def _run(self, **extra_env: str) -> subprocess.CompletedProcess[str]:
        env = {
            "PATH": f"{self.bin}:/usr/bin:/bin",
            "HOME": str(self.root),
            **extra_env,
        }
        return subprocess.run(
            ["bash", "-c", f"umask 022 && exec {self.script}"],
            env=env,
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )

    def test_malformed_or_non_dict_options_json_does_not_abort_startup(self) -> None:
        for payload in ("{not json", "null", "[]"):
            with self.subTest(payload=payload):
                self.log.unlink(missing_ok=True)
                (self.data / "options.json").write_text(payload, encoding="utf-8")
                result = self._run()
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertIn("server_started", self.log.read_text(encoding="utf-8"))

    def test_token_file_is_created_with_0600_mode_immediately(self) -> None:
        for options in ({}, {"api_token": "legacy-test-value"}):
            with self.subTest(legacy=bool(options)):
                (self.data / "worker_api_token").unlink(missing_ok=True)
                self.mode_log.unlink(missing_ok=True)
                (self.data / "options.json").write_text(
                    '{"api_token": "legacy-test-value"}' if options else "{}", encoding="utf-8"
                )
                result = self._run()
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(self.mode_log.read_text(encoding="utf-8"), "0o600")

    def test_failed_legacy_token_option_clear_warns_and_continues(self) -> None:
        (self.data / "options.json").write_text('{"api_token": "legacy-test-value"}', encoding="utf-8")
        result = self._run(FAKE_FAIL_OPTION="api_token")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual((self.data / "worker_api_token").read_text(encoding="utf-8"), "legacy-test-value")
        events = self.log.read_text(encoding="utf-8")
        self.assertIn("WARN Could not remove legacy worker API token", events)
        self.assertIn("server_started", events)


if __name__ == "__main__":
    unittest.main()
