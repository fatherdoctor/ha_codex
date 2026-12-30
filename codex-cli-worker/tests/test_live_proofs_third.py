"""P13 of the long-lived Codex design, and the checks that start no tool program.

test_live_proofs.py says what each proof checks and how to run them, and holds the helpers and the stand-ins used
here: ScriptedModel, AppServer, the relay, the process helpers and THREAD. The names imported from it are the same
objects the proofs there use, so what is proved here is proved of the pinned program the worker runs.

- P13: a turn that runs takes one more text with `turn/steer` (approvals.AppServerSession.steer sends it): the
  answer names the running turn, the added text reaches the model before the turn completes, a stale turn id is
  refused, and the worker's own session steers the same live turn, bound to one session, one thread and the
  expected turn.
- SandboxGitIdentity: git resolves the worker's own identity, and a repository's own, inside the sandbox.
- SandboxWorkbook and SandboxPicture: the Python that Codex commands run can read and write spreadsheets and pictures.
- CloseWaitsForChildren: AppServer.close ends what the app-server started, so the test's folder can go.

No account and no network. P13 puts a local HTTP server in the model's place and starts no tool program; it skips
when the pinned CLI is not present, and fails instead when HA_TEST_REQUIRE_CODEX=1 (the Verification checks
container job sets it). The git identity, spreadsheet and picture checks run only under HA_TEST_REQUIRE_CODEX=1. The close check needs no
Codex: it puts a stand-in binary in its place. HA_TEST_CODEX=<path to the codex binary of the pinned package>
(SANDBOX_TESTING.md) names the binary for the checks that run it.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import textwrap
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from approvals import AppServerSession  # The worker's own sender, proved here on the pinned CLI.
import test_live_proofs  # Where the patched names below (CODEX, end_processes) are read.
from test_live_proofs import (
    CODEX,
    THREAD,
    WAIT,
    AppServer,
    ScriptedModel,
    allow_local_sockets,
    end_processes,
    needs_cli,
    pid_alive,
)


STAND_IN = """\
import os, subprocess, sys, time
from pathlib import Path

# Two writers that keep adding files under the stand-in's CODEX_HOME, as Codex's plugin clone does:
# one in a session of its own, still a child here, and one whose parent exits at once, so it leaves this tree.
home = Path(os.environ["CODEX_HOME"])
writer = ("import itertools, sys, time\\n"
          "for n in itertools.count():\\n"
          "    open(f'{sys.argv[1]}/{n}', 'w').close(); time.sleep(0.02)\\n")
(home / "own").mkdir()
(home / "orphan").mkdir()
own = subprocess.Popen([sys.executable, "-c", writer, str(home / "own")], start_new_session=True,
                       stdout=subprocess.DEVNULL)
launcher = subprocess.Popen([sys.executable, "-c",
                             "import subprocess, sys; "
                             "print(subprocess.Popen(sys.argv[1:], stdout=subprocess.DEVNULL).pid)",
                             sys.executable, "-c", writer, str(home / "orphan")], stdout=subprocess.PIPE, text=True)
orphan = int(launcher.communicate()[0])
(home / "pids").write_text(f"{own.pid} {orphan}")
sys.stdin.read()
"""


@unittest.skipUnless(os.environ.get("HA_TEST_REQUIRE_CODEX") == "1", "requires the built worker image")
class SandboxWorkbook(unittest.TestCase):
    """The image ships spreadsheet support for the Python that Codex commands run."""

    def test_openpyxl_round_trip(self) -> None:
        create = textwrap.dedent("""
            from openpyxl import Workbook

            book = Workbook()
            book.active["A1"] = "=SUM(1,2)"
            book.save("example.xlsx")
        """)
        read = textwrap.dedent("""
            from openpyxl import load_workbook

            book = load_workbook("example.xlsx", read_only=True)
            print(book.active["A1"].value)
            book.close()
        """)
        with tempfile.TemporaryDirectory() as work:
            # Saving a workbook needs temporary files. Reading an existing workbook does not.
            for mode, script, expected in (("workspace-write", create, ""), ("read-only", read, "=SUM(1,2)")):
                result = subprocess.run(
                    [CODEX, "sandbox", "--config", f'sandbox_mode="{mode}"',
                     "--config", "check_for_update_on_startup=false", "--", "python3", "-I", "-c", script],
                    cwd=work, capture_output=True, text=True, timeout=30,
                )
                self.assertEqual(result.returncode, 0, f"{mode}: {result.stderr}")
                self.assertEqual(result.stdout.strip(), expected, mode)


@unittest.skipUnless(os.environ.get("HA_TEST_REQUIRE_CODEX") == "1", "requires the built worker image")
class SandboxPicture(unittest.TestCase):
    """The image ships picture support for the Python that Codex commands run."""

    def test_pictures_are_cropped_resized_and_converted(self) -> None:
        # The left half is red and the right half is blue; the crop keeps the right half.
        make = textwrap.dedent("""
            import sys
            from PIL import Image

            picture = Image.new("RGB", (128, 64), "red")
            picture.paste("blue", (64, 0, 128, 64))
            picture.save("photo", format=sys.argv[1])
        """)
        shrink = textwrap.dedent("""
            import sys
            from PIL import Image

            with Image.open("photo") as picture:
                assert picture.format == sys.argv[1], picture.format
                picture.crop((64, 0, 128, 64)).resize((32, 32)).save("small", format=sys.argv[2])
        """)
        read = textwrap.dedent("""
            from PIL import Image

            with Image.open("small") as picture:
                red, _green, blue = picture.convert("RGB").getpixel((16, 16))
                print(picture.format, *picture.size, "blue" if blue > 200 and red < 50 else (red, blue))
        """)
        # Each format is made once, made smaller once and read back once.
        for source, target in (("PNG", "JPEG"), ("JPEG", "WEBP"), ("WEBP", "PNG")):
            with self.subTest(source=source, target=target), tempfile.TemporaryDirectory() as work:
                for mode, script, expected in (("workspace-write", make, ""), ("workspace-write", shrink, ""),
                                               ("read-only", read, f"{target} 32 32 blue")):
                    result = subprocess.run(
                        [CODEX, "sandbox", "--config", f'sandbox_mode="{mode}"',
                         "--config", "check_for_update_on_startup=false", "--", "python3", "-I", "-c", script,
                         source, target],
                        cwd=work, capture_output=True, text=True, timeout=30,
                    )
                    self.assertEqual(result.returncode, 0, f"{mode}: {result.stderr}")
                    self.assertEqual(result.stdout.strip(), expected, mode)


@unittest.skipUnless(os.environ.get("HA_TEST_REQUIRE_CODEX") == "1", "requires the built worker image")
class SandboxGitIdentity(unittest.TestCase):
    def test_git_resolves_worker_and_repository_identities_in_the_sandbox(self) -> None:
        import server

        cache = Path.home() / ".cache"
        cache.mkdir(exist_ok=True)
        with tempfile.TemporaryDirectory(dir=cache) as folder:
            root = Path(folder)
            home = root / "data" / "codex-home"
            home.mkdir(parents=True)
            with (patch.multiple(server.paths, data_root=home.parent, codex_home=home),
                  patch.object(server, "read_options", return_value={})):
                server.write_git_identity_defaults({})
                env = server.codex_env()
            checkout = root / "checkout"
            subprocess.run(["git", "init", "-q", str(checkout)], check=True)
            # Git reports the identities it would put on a commit. This works with read-only .git metadata.
            for identity in ("ChatGPT Codex <noreply@openai.com>", "Example Project <project@example.invalid>"):
                if identity.startswith("Example"):
                    subprocess.run(["git", "config", "user.name", "Example Project"], cwd=checkout, check=True)
                    subprocess.run(["git", "config", "user.email", "project@example.invalid"], cwd=checkout, check=True)
                result = subprocess.run(
                    [CODEX, "sandbox", "--config", 'sandbox_mode="read-only"', "--", "sh", "-ec",
                     "git var GIT_AUTHOR_IDENT && git var GIT_COMMITTER_IDENT"],
                    cwd=checkout, env=env, text=True, capture_output=True, timeout=30,
                )
                self.assertEqual(result.returncode, 0, result.stderr)
                identities = [line.rsplit(" ", 2)[0] for line in result.stdout.splitlines()]
                self.assertEqual(identities, [identity, identity])


class CloseWaitsForChildren(unittest.TestCase):
    """AppServer.close ends what the app-server started, so tearDown can remove the folder.

    A stand-in for the codex binary starts two writers and exits when its input closes; no Codex is needed.
    """

    def test_close_ends_the_children_before_the_folder_goes(self) -> None:
        temporary = tempfile.TemporaryDirectory(prefix="ha-live-proofs-close-")
        self.addCleanup(temporary.cleanup)
        root = Path(temporary.name)
        (root / "workspace").mkdir()
        program = root / "codex"
        program.write_text(f"#!{sys.executable}\n{STAND_IN}", encoding="utf-8")
        program.chmod(0o755)
        model = type("Model", (), {"base_url": "http://127.0.0.1:9/v1"})()
        # The stand-in's writers never end on their own, so close always waits out the first grace period of
        # end_processes (5 s by default) before it sends SIGTERM. Give that period 0.3 s here.
        real_end_processes = end_processes

        def quick_end_processes(processes: set[tuple[int, str]]) -> None:
            real_end_processes(processes, timeout=0.3)

        # The patch stays on until the test ends, because close runs after the constructor. Both names are read in
        # test_live_proofs.py, where AppServer and end_processes stand, so the patch goes to that module.
        patcher = patch.dict(test_live_proofs.__dict__, {"CODEX": str(program), "end_processes": quick_end_processes})
        patcher.start()
        self.addCleanup(patcher.stop)
        app = AppServer(root, model)
        self.addCleanup(app.close)
        pids = root / "codex-home" / "pids"
        deadline = time.monotonic() + WAIT
        while not pids.exists() and time.monotonic() < deadline:
            time.sleep(0.05)
        writers = [int(pid) for pid in pids.read_text().split()]
        self.assertTrue(all(pid_alive(pid) for pid in writers), writers)
        app.close()
        self.assertFalse([pid for pid in writers if pid_alive(pid)], "a child of the app-server outlived close")
        app.close()
        temporary.cleanup()
        self.assertFalse(root.exists())


class StdinWriter:
    """Writes one session's lines to the app-server's stdin, each line whole, under the app's write lock."""

    def __init__(self, app: AppServer) -> None:
        self.app = app
        self.pending = ""

    def write(self, text: str) -> None:
        self.pending += text

    def flush(self) -> None:
        with self.app.write_lock:
            self.app.proc.stdin.write(self.pending)
            self.app.proc.stdin.flush()
            self.pending = ""


@needs_cli
class AddedTextIntoARunningTurn(unittest.TestCase):
    """P13: a turn that runs takes one more text with turn/steer (the worker sends it in approvals.AppServerSession.steer).

    The turn is held open at the stand-in model. First the raw request on the running thread and turn: it answers with
    that turn's id, and a stale turn id is refused. Then the worker's own session steers the same turn, bound to one
    session, one thread and the expected turn at the moment of the write. Both added texts reach the model before the
    turn completes.
    """

    def setUp(self) -> None:
        allow_local_sockets()
        cache = Path.home() / ".cache"
        cache.mkdir(exist_ok=True)
        self.temporary = tempfile.TemporaryDirectory(prefix="ha-live-proofs-steer-", dir=cache)
        self.root = Path(self.temporary.name)
        (self.root / "workspace").mkdir()
        self.model = ScriptedModel()
        self.apps: list[AppServer] = []
        self.addCleanup(self.close_resources)

    def close_resources(self) -> None:
        for app in self.apps:
            app.close()
        self.model.close()
        shutil.rmtree(self.root, ignore_errors=True)

    def test_the_running_turn_takes_the_added_text_and_a_stale_id_is_refused(self) -> None:
        app = AppServer(self.root, self.model, None, [])  # A steer needs no tool program.
        self.apps.append(app)
        app.initialize()
        thread_id = app.request("thread/start", {**THREAD, "cwd": str(self.root / "workspace")})["thread"]["id"]
        release = threading.Event()
        self.model.scripts["p13"] = [{"hold": release}, {"final": "held"}]
        # The worker's own session on the live process: it starts the turn and sends the steer, as the worker does.
        session = AppServerSession(
            StdinWriter(app), lock=threading.RLock(), thread_params={"threadId": thread_id},
            turn_params={"input": [{"type": "text", "text": "[script:p13] a long turn"}]},
            on_event=lambda event: None, on_approvals=lambda records: None, on_final=lambda text: None,
            is_active=lambda: True, redact=lambda text: text, owns_connection=False)
        mark = app.mark()

        def feed() -> None:
            index = 0
            deadline = time.monotonic() + WAIT
            while not stop.is_set() and time.monotonic() < deadline:
                with app.changed:
                    fresh, index = app.messages[index:], len(app.messages)
                for message in fresh:  # Only the replies to this session's own requests are the session's.
                    if "id" in message and "method" not in message and session.owns_request(message["id"]):
                        session.receive(message)
                time.sleep(0.02)

        session.start()
        stop = threading.Event()
        reader = threading.Thread(target=feed, daemon=True)
        reader.start()

        def end_reader() -> None:
            stop.set()
            try:
                session.close()
            finally:
                reader.join()

        self.addCleanup(end_reader)
        deadline = time.monotonic() + WAIT
        while not session.turn_id and time.monotonic() < deadline:
            time.sleep(0.05)
        self.assertTrue(session.turn_id, "the session's turn never started")
        deadline = time.monotonic() + WAIT
        while not self.model.requests_for("p13") and time.monotonic() < deadline:
            time.sleep(0.1)
        self.assertTrue(self.model.requests_for("p13"), "the turn never reached the model")
        answer = app.call("turn/steer", {"threadId": thread_id, "expectedTurnId": session.turn_id,
                                         "input": [{"type": "text", "text": "One more thing: remember the word pebble"}]})
        self.assertNotIn("error", answer, answer)  # The pinned CLI takes the steer on the running turn.
        result = answer["result"]
        named = (result.get("turn") or {}).get("id") if isinstance(result.get("turn"), dict) else None
        self.assertEqual(named or result.get("turnId"), session.turn_id, answer)  # The answer names the running turn.
        stale = app.call("turn/steer", {"threadId": thread_id, "expectedTurnId": "turn-that-is-not-running",
                                        "input": [{"type": "text", "text": "stale"}]})
        self.assertIn("error", stale, stale)  # The id names no running turn, so the CLI refuses the text.
        added = session.steer("And one more thing: the word juniper")  # The worker's own sender, on the same turn.
        self.assertNotIn("error", added, added)
        named = (added.get("turn") or {}).get("id") if isinstance(added.get("turn"), dict) else None
        self.assertEqual(named or added.get("turnId"), session.turn_id, added)
        release.set()
        done = app.wait_for(lambda m: m.get("method") == "turn/completed"
                            and (m.get("params") or {}).get("turn", {}).get("id") == session.turn_id, mark)
        self.assertEqual(done["params"]["turn"].get("status"), "completed", done)
        seen = json.dumps(self.model.requests_for("p13")[-1])
        self.assertIn("remember the word pebble", seen, "the turn completed without the added text")
        self.assertIn("the word juniper", seen, "the session's text never reached the model")
        print("\nP13 holds: turn/steer on a running turn answers with the turn's id, the added text reaches the "
              "model before the turn completes, a stale turn id is refused, and the worker's session steers it too.")


if __name__ == "__main__":
    unittest.main(verbosity=2)
