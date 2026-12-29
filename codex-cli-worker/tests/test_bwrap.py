"""Exercise the real wrapper using a fake Bubblewrap, without namespaces.

A fake cannot show what the kernel does with the mounts. Codex 0.180.0 changed how it mounts folders, links and closed
paths, so try this on a real Home Assistant OS box, with AppArmor on, before a release. Use new test files only:

1. Install the app as an update with a higher version. The log and /health say that the sandbox is ready.
2. In Ask for approval, a command writes a new file in /homeassistant, /share, /media, /media/.agents/codex and
   /addon_config with no card, and a write in /data or in /homeassistant/.git fails or asks.
3. In Read only, each of these writes fails or asks.
4. In both modes, /data/options.json reads as empty; /data/github, /run/s6, /run/codex-terminal, /tmp/codex-daemon-0
   and /data/codex-home/app-server-control are empty, with the terminal and Remote Control on.
5. A link in /share to a folder outside the writable folders gives no way to write there.
6. Two chats run commands at the same time. When one ends, the other still writes, and step 4 still holds.
7. Repeat steps 2 and 4 from Remote Control and from Codex in the terminal.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import tempfile
import unittest

WORKER = Path(__file__).resolve().parents[1]
PROC_ERROR = b"bwrap: Can't mount proc on /proc: Operation not permitted\n"
RECOGNIZED_ERROR = PROC_ERROR.replace(b"on /proc:", b"on /newroot/proc:")
PROBE = [
    "--as-pid-1", "--new-session", "--die-with-parent",
    "--tmpfs", "/", "--ro-bind", "/usr", "/usr", "--dev", "/dev",
    "--unshare-user", "--unshare-pid", "--unshare-ipc", "--unshare-net",
    "--proc", "/proc", "--cap-drop", "ALL", "--", "/usr/bin/true",
]


class BubblewrapCompatibilityTests(unittest.TestCase):
    """The Bubblewrap wrapper rewrites only the failed /proc probe diagnostic and passes everything else through."""

    def setUp(self) -> None:
        """Create a fake Bubblewrap that records its call, plus copies of the wrapper and helper that point at it."""
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        root = Path(self.directory.name)
        self.record = root / "record.json"
        self.real = root / "bwrap.real"
        self.real.write_text(
            f"#!{sys.executable}\n"
            "import json, os, signal, sys\n"
            "record = {'args': sys.argv[1:], 'pid': os.getpid()}\n"
            "if os.environ.get('TEST_FD'):\n"
            "    record['fd'] = os.read(int(os.environ['TEST_FD']), 100).decode()\n"
            "with open(os.environ['TEST_RECORD'], 'w') as f:\n"
            "    json.dump(record, f)\n"
            "os.write(1, bytes.fromhex(os.environ.get('TEST_STDOUT', '')))\n"
            "os.write(2, bytes.fromhex(os.environ.get('TEST_STDERR', '')))\n"
            "if os.environ.get('TEST_SIGNAL'):\n"
            "    os.kill(os.getpid(), int(os.environ['TEST_SIGNAL']))\n"
            "sys.exit(int(os.environ.get('TEST_EXIT', '0')))\n",
            encoding="utf-8",
        )
        self.real.chmod(0o755)
        helper = root / "codex-bwrap-probe.py"
        helper.write_text(
            (WORKER / "codex-bwrap-probe.py").read_text(encoding="utf-8")
            .replace('REAL_BWRAP = "/opt/codex-sandbox/bwrap.real"',
                     f"REAL_BWRAP = {str(self.real)!r}"),
            encoding="utf-8",
        )
        self.wrapper = root / "bwrap"
        # Change trusted paths only in a private test copy, never via a runtime
        # environment override that could redirect production sandbox setup.
        self.wrapper.write_text(
            (WORKER / "codex-bwrap").read_text(encoding="utf-8")
            .replace("REAL_BWRAP=/opt/codex-sandbox/bwrap.real", f"REAL_BWRAP={self.real}")
            .replace('HIDDEN_DIRS="/run/s6 /tmp/codex-daemon-0 /data/codex-home/app-server-control /data/github '
                     '/run/codex-terminal"',
                     f'HIDDEN_DIRS="{root}/run/s6 {root}/tmp/codex-daemon-0 {root}/data/codex-home/app-server-control '
                     f'{root}/data/github {root}/run/codex-terminal"')
            .replace(' /data/', f' {root}/data/').replace('HIDDEN_FILES="/data/', f'HIDDEN_FILES="{root}/data/')
            .replace("/usr/bin/python3 /opt/codex-sandbox/codex-bwrap-probe.py",
                     f"{sys.executable} {helper}"),
            encoding="utf-8",
        )
        self.wrapper.chmod(0o755)

    def run_wrapper(
        self, args: list[str], *, stderr: bytes = PROC_ERROR,
        stdout: bytes = b"", exit_code: int = 1, **extra: str,
    ) -> tuple[subprocess.CompletedProcess[bytes], dict]:
        """Run the wrapper against the fake Bubblewrap and return the result with what the fake recorded."""
        result = subprocess.run(
            [str(self.wrapper), *args],
            env={**os.environ, "TEST_RECORD": str(self.record),
                 "TEST_STDERR": stderr.hex(), "TEST_STDOUT": stdout.hex(),
                 "TEST_EXIT": str(exit_code), **extra},
            capture_output=True, timeout=5, check=False,
        )
        return result, json.loads(self.record.read_text(encoding="utf-8"))

    def test_normalizes_only_recognized_failed_probe_lines(self) -> None:
        """A failed probe's known /proc error is rewritten to /newroot/proc, with stdout and the exit code unchanged."""
        for true in ("/bin/true", "/usr/bin/true"):
            for error in (b"Operation not permitted", b"Permission denied", b"Invalid argument"):
                for newline in (b"\n", b"\r\n", b""):
                    with self.subTest(true=true, error=error, newline=newline):
                        diagnostic = b"bwrap: Can't mount proc on /proc: " + error + newline
                        result, record = self.run_wrapper(
                            [*PROBE[:-1], true], stderr=diagnostic, exit_code=17,
                            stdout=b"unchanged stdout\x00\xff",
                        )
                        self.assertEqual(result.returncode, 17)
                        self.assertEqual(result.stderr, diagnostic.replace(b"on /proc:", b"on /newroot/proc:"))
                        self.assertEqual(result.stdout, b"unchanged stdout\x00\xff")
                        self.assertEqual(record["args"], ["--cap-drop", "ALL", *PROBE[:-1], true])

    def test_success_and_unrelated_errors_are_unchanged(self) -> None:
        """A successful probe and any error line other than the known ones keep their stderr and exit code."""
        cases = [
            (PROC_ERROR, 0), (RECOGNIZED_ERROR, 1),
            (b"bwrap: Creating new namespace failed: Operation not permitted\n", 1),
            (b"bwrap: Can't mount proc on /proc: No such file or directory\n", 1),
            (b"prefix: " + PROC_ERROR, 1), (b"\xff unrelated\x00", 1),
            (PROC_ERROR.rstrip() + b" (extra detail)\n", 1),
        ]
        for diagnostic, code in cases:
            with self.subTest(diagnostic=diagnostic, code=code):
                result, _ = self.run_wrapper(PROBE, stderr=diagnostic, exit_code=code)
                self.assertEqual(result.stderr, diagnostic)
                self.assertEqual(result.returncode, code)

    def test_preserves_other_lines_around_recognized_failure(self) -> None:
        """Only the recognized line is rewritten; the stderr lines before and after it are kept as they are."""
        result, _ = self.run_wrapper(PROBE, stderr=b"before\n" + PROC_ERROR + b"after")
        self.assertEqual(result.stderr, b"before\n" + RECOGNIZED_ERROR + b"after")

    def test_real_commands_and_lookalikes_bypass_helper(self) -> None:
        """Real commands and near-matches of the probe go straight to Bubblewrap with their stderr unchanged."""
        separator = PROBE.index("--")
        cases = [
            [*PROBE[:separator + 1], "/usr/local/bin/codex", "--apply-seccomp-then-exec", "--", "/bin/true"],
            [*PROBE, "extra"], [*PROBE[:-1], "true"],
            ["--unshare-user", "--unshare-pid", "--unshare-net", "--ro-bind", "/", "/", "/bin/true"],
            [*PROBE[:separator + 1], "/bin/sh", "-c", " ".join(PROBE)],
        ]
        for flag in ("--as-pid-1", "--new-session", "--die-with-parent", "--unshare-user", "--unshare-pid", "--unshare-ipc"):
            cases.append([arg for arg in PROBE if arg != flag])
        proc_index = PROBE.index("--proc")
        cases.append([*PROBE[:proc_index], *PROBE[proc_index + 2:]])
        cases.append([*PROBE[:proc_index + 1], "/elsewhere", *PROBE[proc_index + 2:]])
        for args in cases:
            with self.subTest(args=args):
                result, record = self.run_wrapper(args, exit_code=19)
                self.assertEqual(result.stderr, PROC_ERROR)
                self.assertEqual(result.returncode, 19)
                self.assertEqual(record["args"], ["--cap-drop", "ALL", *args])

    def test_the_app_private_files_are_hidden_and_config_files_are_not(self) -> None:
        """The app's tokens and the s6 folder are masked just before the first separator; nothing in /homeassistant is."""
        root = Path(self.directory.name)
        (root / "run" / "s6" / "container_environment").mkdir(parents=True)
        (root / "config" / ".storage").mkdir(parents=True)
        (root / "data").mkdir()
        config_files = [root / "config" / "secrets.yaml", root / "config" / ".storage" / "auth",
                        root / "config" / ".storage" / "auth_provider.homeassistant"]
        private_files = [root / "data" / name for name in ("options.json", "worker_api_token", "schedules.sqlite3")]
        for path in config_files + private_files:
            path.write_text("synthetic\n", encoding="utf-8")
        args = ["--ro-bind", "/", "/", "--bind", str(root / "config"), str(root / "config"), "--",
                "/usr/local/bin/codex", "--apply-seccomp-then-exec", "--", "/bin/sh", "-c", "cat secrets.yaml"]
        _, record = self.run_wrapper(args, stderr=b"", exit_code=0)
        masks = ["--tmpfs", str(root / "run" / "s6")]
        for path in private_files:
            masks += ["--ro-bind", "/dev/null", str(path)]
        self.assertEqual(record["args"], ["--cap-drop", "ALL", *args[:6], *masks, *args[6:]])
        # The owner's secrets.yaml and Home Assistant's sign-in files stay readable, as in the Claude add-on.
        for path in config_files:
            with self.subTest(path=path.name):
                self.assertNotIn(str(path), record["args"])

    def test_the_github_folder_is_hidden_in_every_sandbox(self) -> None:
        """A task's sandbox cannot read the GitHub sign-in: /data/github gets an empty tmpfs before the first --."""
        root = Path(self.directory.name)
        (root / "data" / "github").mkdir(parents=True)
        (root / "data" / "github" / "credential.json").write_text('{"token": "synthetic"}', encoding="utf-8")
        args = ["--ro-bind", "/", "/", "--ro-bind", str(root / "data"), str(root / "data"), "--",
                "/usr/local/bin/codex", "--apply-seccomp-then-exec", "--", "/bin/sh", "-c",
                "cat /data/github/credential.json"]
        _, record = self.run_wrapper(args, stderr=b"", exit_code=0)
        separator = record["args"].index("--")
        self.assertEqual(record["args"][separator - 2:separator], ["--tmpfs", str(root / "data" / "github")])
        self.assertEqual(record["args"], ["--cap-drop", "ALL", *args[:6], "--tmpfs", str(root / "data" / "github"),
                                          *args[6:]])
        # The production wrapper names the real folder.
        self.assertIn("/data/github", (WORKER / "codex-bwrap").read_text(encoding="utf-8").split("HIDDEN_DIRS=", 1)[1]
                      .split("\n", 1)[0])

    def test_the_terminal_folder_is_hidden_in_every_sandbox(self) -> None:
        """A task's sandbox cannot see the terminal's sockets: /run/codex-terminal gets an empty tmpfs before the first --."""
        root = Path(self.directory.name)
        folder = root / "run" / "codex-terminal"
        folder.mkdir(parents=True)
        (folder / "ttyd.sock").write_text("synthetic\n", encoding="utf-8")
        args = ["--ro-bind", "/", "/", "--ro-bind", str(root / "run"), str(root / "run"), "--",
                "/usr/local/bin/codex", "--apply-seccomp-then-exec", "--", "/bin/sh", "-c",
                "ls /run/codex-terminal"]
        _, record = self.run_wrapper(args, stderr=b"", exit_code=0)
        self.assertEqual(record["args"], ["--cap-drop", "ALL", *args[:6], "--tmpfs", str(folder), *args[6:]])
        # The production wrapper names the real folder.
        self.assertIn("/run/codex-terminal", (WORKER / "codex-bwrap").read_text(encoding="utf-8")
                      .split("HIDDEN_DIRS=", 1)[1].split("\n", 1)[0])

    def test_the_remote_control_socket_is_hidden_in_every_sandbox(self) -> None:
        """A task's sandbox sees neither the host's socket in /tmp nor the folder with the link to it."""
        root = Path(self.directory.name)
        folders = [root / "tmp" / "codex-daemon-0", root / "data" / "codex-home" / "app-server-control"]
        for folder in folders:
            folder.mkdir(parents=True)
        args = ["--ro-bind", "/", "/", "--bind", str(root / "tmp"), str(root / "tmp"), "--", "/bin/sh", "-c", "true"]
        _, record = self.run_wrapper(args, stderr=b"", exit_code=0)
        masks = [word for folder in folders for word in ("--tmpfs", str(folder))]
        self.assertEqual(record["args"], ["--cap-drop", "ALL", *args[:6], *masks, *args[6:]])

    def test_the_masks_come_after_every_mount_in_any_order(self) -> None:
        """Codex may change the order of its mounts with a version; no mount may come after the app's masks."""
        root = Path(self.directory.name)
        (root / "data" / "github").mkdir(parents=True)
        (root / "data" / "options.json").write_text("{}", encoding="utf-8")
        masks = ["--tmpfs", str(root / "data" / "github"), "--ro-bind", "/dev/null", str(root / "data" / "options.json")]
        read, write = ["--ro-bind", "/", "/"], ["--bind", str(root / "data"), str(root / "data")]
        closed = ["--perms", "555", "--tmpfs", "/closed", "--remount-ro", "/closed"]
        proc = ["--proc", "/proc"]
        command = ["--", "/usr/local/bin/codex", "--apply-seccomp-then-exec", "--", "/bin/true"]
        for name, mounts in (("read first", [*read, *write, *closed, *proc]),
                             ("write first", [*write, *read, *proc, *closed]),
                             ("closed folder first", [*read, *closed, *proc, *write])):
            with self.subTest(name):
                _, record = self.run_wrapper([*mounts, *command], stderr=b"", exit_code=0)
                self.assertEqual(record["args"], ["--cap-drop", "ALL", *mounts, *masks, *command])

    def test_version_and_help_remain_usable(self) -> None:
        """The --version and --help options still reach Bubblewrap and return its output."""
        for option in ("--version", "--help"):
            result, record = self.run_wrapper([option], stderr=b"", stdout=b"supported options\n", exit_code=0)
            self.assertEqual(result.returncode, 0)
            self.assertEqual(result.stdout, b"supported options\n")
            expected = [option] if option == "--version" else ["--cap-drop", "ALL", option]
            self.assertEqual(record["args"], expected)

    def test_normal_path_exec_preserves_pid(self) -> None:
        """A normal command replaces the wrapper process, so Bubblewrap runs under the same process id."""
        with subprocess.Popen(
            [str(self.wrapper), "--", "/bin/true"],
            env={**os.environ, "TEST_RECORD": str(self.record)},
            stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        ) as child:
            child.communicate(timeout=5)
            self.assertEqual(child.returncode, 0)
            self.assertEqual(json.loads(self.record.read_text())["pid"], child.pid)

    def test_probe_preserves_inherited_mount_descriptors(self) -> None:
        """The probe path keeps inherited file descriptors open, so Bubblewrap can read descriptor-backed mounts."""
        with tempfile.TemporaryFile() as file:
            file.write(b"mount descriptor")
            file.seek(0)
            result = subprocess.run(
                [str(self.wrapper), *PROBE],
                env={**os.environ, "TEST_RECORD": str(self.record), "TEST_FD": str(file.fileno())},
                pass_fds=(file.fileno(),), capture_output=True, timeout=5,
            )
        self.assertEqual(result.returncode, 0)
        self.assertEqual(json.loads(self.record.read_text())["fd"], "mount descriptor")

    def test_probe_preserves_signal_termination(self) -> None:
        """When Bubblewrap is killed by a signal during the probe, the wrapper ends by the same signal."""
        result, _ = self.run_wrapper(PROBE, TEST_SIGNAL=str(signal.SIGTERM))
        self.assertEqual(result.returncode, -signal.SIGTERM)
        self.assertEqual(result.stderr, PROC_ERROR)


if __name__ == "__main__":
    unittest.main()
