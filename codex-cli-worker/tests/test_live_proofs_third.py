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
- RemoteControlFolder, RemoteControlFolderSearch and RemoteControlCommands: the empty Codex home of the
  remote-control proofs and the end that runs before its folder goes, the search of that end proved without the
  pinned Codex, and Codex's own `remote-control` commands in that home without an account. The process search and signal timeout come from
  test_live_proofs_more.py.

No account and no network. P13 puts a local HTTP server in the model's place and starts no tool program; it skips
when the pinned CLI is not present, and fails instead when HA_TEST_REQUIRE_CODEX=1 (the Verification checks
container job sets it). The git identity, spreadsheet and picture checks run only under HA_TEST_REQUIRE_CODEX=1. The close check needs no
Codex: it puts a stand-in binary in its place. HA_TEST_CODEX=<path to the codex binary of the pinned package>
(SANDBOX_TESTING.md) names the binary for the checks that run it.
"""

from __future__ import annotations

import contextlib
import errno
import json
import os
import re
import shutil
import signal
import socket
import stat
import subprocess
import sys
import tempfile
import textwrap
import threading
import time
import tomllib
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from approvals import AppServerSession  # The worker's own sender, proved here on the pinned CLI.
import test_live_proofs  # Where the patched names below (CODEX, end_processes) are read.
from test_live_proofs import (
    CODEX, PINNED_VERSION, THREAD, WAIT,
    AppServer, ScriptedModel, allow_local_sockets, end_processes, needs_cli,
    pid_alive, process_table, process_tree, worker_app_server_args,
)
from test_live_proofs_more import END_WAIT, processes_in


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


# A stdio tool server with two tools, for a chat that gets it from config.toml alone.
TWO_TOOLS = """
import json, sys
for line in sys.stdin:
    message = json.loads(line)
    if "id" not in message:
        continue
    params, result = message.get("params") or {}, {}
    if message["method"] == "initialize":
        result = {"protocolVersion": params["protocolVersion"], "capabilities": {"tools": {}},
                  "serverInfo": {"name": "rivet", "version": "1"}}
    elif message["method"] == "tools/list":
        result = {"tools": [{"name": name, "description": name, "inputSchema": {"type": "object", "properties": {}}}
                            for name in ("look", "change")]}
    print(json.dumps({"jsonrpc": "2.0", "id": message["id"], "result": result}), flush=True)
"""


class HostClient:
    """A client on the host's Unix socket. It speaks WebSocket, as the ChatGPT app's side of the host does."""

    def __init__(self, path: Path) -> None:
        import websocket

        raw = socket.socket(socket.AF_UNIX)
        raw.settimeout(WAIT)
        raw.connect(str(path))
        self.connection = websocket.create_connection("ws://localhost/", socket=raw, timeout=WAIT)
        self.next_id = 0
        self.request("initialize", {"clientInfo": {"name": "live-proofs", "version": "1"},
                                    "capabilities": {"experimentalApi": True}})
        self.connection.send(json.dumps({"method": "initialized"}))

    def request(self, method: str, params: dict[str, Any]) -> dict[str, Any]:
        """Send one request and return its result; fail on an error answer."""
        answer = self.call(method, params)
        assert "error" not in answer, (method, answer)
        return answer["result"]

    def call(self, method: str, params: dict[str, Any]) -> dict[str, Any]:
        """Send one request and return its whole answer, which holds a `result` or an `error`."""
        self.next_id += 1
        self.connection.send(json.dumps({"id": self.next_id, "method": method, "params": params}))
        deadline = time.monotonic() + WAIT
        while time.monotonic() < deadline:
            answer = json.loads(self.connection.recv())
            if answer.get("id") == self.next_id and "method" not in answer:
                return answer
        raise AssertionError(f"no answer to {method}")


def remove_folder(folder: tempfile.TemporaryDirectory[str], wait: float = 5) -> None:
    """Remove a throwaway folder, also when a late write puts a file in it during the removal.

    Only "Directory not empty" is tried again, for `wait` seconds; then the rest of the folder stays, with a line in
    the output. Every other error is raised.
    """
    deadline = time.monotonic() + wait
    while True:
        try:
            return folder.cleanup()
        except OSError as error:
            if error.errno != errno.ENOTEMPTY:
                raise
            if time.monotonic() >= deadline:
                print(f"\nA late writer kept a throwaway test folder from going: {error}")
                return
        time.sleep(0.05)


class RemoteControlFolder(unittest.TestCase):
    """The empty Codex home of the remote-control proofs, and the end that runs before its folder goes.

    The end stops what is still in the folder: the processes that name it on their command line, the processes that
    work in it, and the children of each. Codex fetches its plugins in the background, and a helper of that fetch
    can have its working folder inside the test folder while its command line does not name it; ending only what
    names the folder left such a helper to write into the folder while it was removed, which fails with
    "Directory not empty" under codex-home/.tmp. The search needs no Codex; RemoteControlFolderSearch proves it.

    One search is not enough. The fetch is a row of short git commands (`init`, `fetch`, `reset --hard`, ...), and the
    host still runs while the end waits for it, so it can start the next command after the search. That command
    outlives the host and writes the clone's files. So the end searches again until it finds nothing, and
    remove_folder tolerates a write that comes even later.
    """

    def setUp(self) -> None:
        allow_local_sockets()
        cache = Path.home() / ".cache"
        with contextlib.suppress(OSError):
            cache.mkdir(exist_ok=True)
        folder = tempfile.TemporaryDirectory(dir=cache if os.access(cache, os.W_OK | os.X_OK) else None)
        self.addCleanup(remove_folder, folder)
        self.root = Path(folder.name).resolve()
        self.home = self.root / "codex-home"
        state = self.home / "app-server-daemon"
        state.mkdir(parents=True, mode=0o700)
        # Codex's updater is a second process that stays after `stop`. Off, as the app wants it: a new Codex comes
        # with a new image.
        (state / "settings.json").write_text(json.dumps({"updater": {"autoUpdateEnabled": False}}), encoding="utf-8")
        self.socket = self.home / "app-server-control" / "app-server-control.sock"
        # Runs before the folder goes, also after a failed test.
        self.addCleanup(self.end)

    def processes(self, word: str = "") -> set[tuple[int, str]]:
        """Return (pid, start time) of every live process that names this test's folder, and the word when given.

        The proofs use this for their own checks of which processes run; it reads command lines only. The end of the
        test ends what `search` finds, which also reads the working folder.
        """
        table, found = process_table(), set()
        for pid, (_parent, _group, started) in table.items():
            with contextlib.suppress(OSError):
                line = Path(f"/proc/{pid}/cmdline").read_bytes()
                if str(self.root).encode() in line and word.encode() in line:
                    found.add((pid, started))
        return found

    def search(self) -> set[tuple[int, str]]:
        """Return what the end of the test stops: every process that names this test's folder, every process that
        works in it, and the children of each."""
        return processes_in(self.root)

    def end(self) -> None:
        """End what the search finds, and search again until it finds nothing: a process can start another one after
        the search and before its own end."""
        deadline = time.monotonic() + WAIT
        while found := self.search():
            if time.monotonic() >= deadline:
                raise AssertionError(f"new processes keep starting in the test folder: {sorted(found)}")
            end_processes(found, timeout=END_WAIT)


# A stand-in for a helper of the plugin fetch: it stays and now and then writes a file where it is, as the clone
# does under codex-home/.tmp, and its command line names no folder of the test.
WRITER = """\
import itertools, time
for number in itertools.count():
    open(f"{number}.work", "w").close()
    time.sleep(0.05)
"""

# A helper's child: it works outside the test folder (KEEP_WORKING says where) and stays, so the search of the end
# has to reach it through its parent.
PARENT_OF_A_CHILD = """\
import os, subprocess, sys, time
subprocess.Popen([sys.executable, "-c", "import time\\nwhile True:\\n    time.sleep(0.05)\\n"],
                 cwd=os.environ["KEEP_WORKING"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
time.sleep(120)
"""

# A helper that lets SIGTERM pass, as a busy clone can: the end has to stop it with SIGKILL and not raise on the
# way, which it does not when each signal gets END_WAIT seconds.
STUBBORN = """\
import itertools, signal, time
signal.signal(signal.SIGTERM, lambda _number, _frame: None)
for number in itertools.count():
    open(f"{number}.work", "w").close()
    time.sleep(0.05)
"""

# A host that starts the next step of the fetch after the search has run: here at its SIGTERM, so always too late for
# a single search. The new writer (its code is the first argument) outlives the host.
LATE_STARTER = """\
import signal, subprocess, sys, time
def start_the_next(_number, _frame):
    subprocess.Popen([sys.executable, "-c", sys.argv[1]], start_new_session=True)
    open("started", "w").close()
    sys.exit()
signal.signal(signal.SIGTERM, start_the_next)
open("ready", "w").close()
while True:
    time.sleep(0.05)
"""


class RemoteControlFolderSearch(RemoteControlFolder):
    """The search of the end, proved without the pinned Codex.

    The remote-control proofs run only in the built worker image, so this one runs everywhere: it starts a process
    for each row of one table and asks both searches what they find. The rows that work in the folder are what the
    end has to catch and what the command lines alone miss: a helper of the plugin fetch works in the folder while
    its command line does not name it, whether it works in the folder itself or in a folder under it, and the
    process such a helper starts belongs to the end too.
    """

    def test_the_end_ends_what_works_in_the_folder_and_its_children(self) -> None:
        helper = self.root / "codex-home" / ".tmp" / "plugins-clone-1"
        helper.mkdir(parents=True)
        with tempfile.TemporaryDirectory(prefix="ha-remote-control-outside-") as elsewhere:
            outside = Path(elsewhere).resolve()
            # Each row: what the process is, where it works, its command line, how many the command-line check finds,
            # how many the search of the end finds. The process itself counts as one, a child it starts as another.
            for label, working, arguments, by_lines, by_search in (
                ("a helper of the plugin fetch, working in a folder under the test folder", helper,
                 [sys.executable, "-c", WRITER], 0, 1),
                ("a helper whose working folder is the test folder itself", self.root,
                 [sys.executable, "-c", WRITER], 0, 1),
                ("a helper that starts a child working outside the folder", helper,
                 [sys.executable, "-c", PARENT_OF_A_CHILD], 0, 2),
                ("a process that works outside the folder", outside,
                 [sys.executable, "-c", WRITER], 0, 0),
                ("a process whose command line names the folder", outside,
                 [sys.executable, "-c", WRITER, str(self.root)], 1, 1),
            ):
                with self.subTest(case=label):
                    started = self.keep(arguments, cwd=working, environment={"KEEP_WORKING": str(outside)})
                    try:
                        # A child that the helper starts needs a moment; wait until the search has found all it
                        # will find.
                        deadline = time.monotonic() + WAIT
                        while len(self.search()) < by_search and time.monotonic() < deadline:
                            time.sleep(0.05)
                        lines = {pid for pid, _started in self.processes()}
                        self.assertEqual(len(lines), by_lines, label)
                        search = {pid for pid, _started in self.search()}
                        self.assertEqual(len(search), by_search, f"{label}: {sorted(search)}")
                        self.assertEqual(started[0] in lines, bool(by_lines), label)
                        self.assertEqual(started[0] in search, bool(by_search), label)
                        if by_search == 2:
                            [child] = search - {started[0]}
                            self.assertEqual(process_table()[child][0], started[0],
                                             "the search did not follow the child")
                    finally:
                        # End the row while its helper still runs, so the search finds the helper's child too.
                        end_processes(self.search() | {started}, timeout=END_WAIT)
        # The end of the test itself: it ends what the search finds, so no writer is left in the folder. This helper
        # lets SIGTERM pass, so the end has to stop it with SIGKILL and still not raise.
        with self.subTest(case="the end of the test"):
            clone = self.root / "codex-home" / ".tmp" / "plugins-clone-2"
            clone.mkdir(parents=True)
            started = self.keep([sys.executable, "-c", STUBBORN], cwd=clone)
            deadline = time.monotonic() + WAIT
            while not self.search() and time.monotonic() < deadline:
                time.sleep(0.05)
            self.end()
            self.assertFalse(pid_alive(started[0]), "the end of the test left a process that works in the folder")
            self.assertFalse(self.search(), "the search of the end still finds a process that works in the folder")

    def test_the_end_ends_a_writer_that_starts_after_the_first_search(self) -> None:
        clone = self.root / "codex-home" / ".tmp" / "plugins-clone-3"
        clone.mkdir(parents=True)
        self.keep([sys.executable, "-c", LATE_STARTER, WRITER], cwd=clone)
        deadline = time.monotonic() + WAIT
        while not (clone / "ready").exists() and time.monotonic() < deadline:
            time.sleep(0.05)
        self.end()
        self.assertTrue((clone / "started").exists(), "no late writer was started, so this proves nothing")
        self.assertFalse(self.search(), "the end left the writer that started after its first search")

    def test_a_late_write_does_not_fail_the_removal_of_the_folder(self) -> None:
        real_rmdir = os.rmdir
        # Each row: what happens when `plugins` is about to go, how often, the error it raises itself, and whether
        # the folder is gone at the end. No process search can find this writer.
        for label, times, failure, gone in (
            ("a writer that stops", 2, None, True),
            ("a writer that never stops", float("inf"), None, False),
            ("another error", 1, errno.EIO, False),
        ):
            with self.subTest(case=label):
                folder = tempfile.TemporaryDirectory(dir=self.root)
                plugins = Path(folder.name) / "plugins-clone-4" / "plugins"
                plugins.mkdir(parents=True)
                hits = 0

                def rmdir(path: Any, *, dir_fd: int | None = None) -> None:
                    nonlocal hits
                    if Path(os.fsdecode(path)).name == "plugins" and hits < times:
                        hits += 1
                        if failure is not None:
                            raise OSError(failure, os.strerror(failure))
                        (plugins / "late").write_text("late", encoding="utf-8")
                    real_rmdir(path, dir_fd=dir_fd)

                with patch.object(os, "rmdir", rmdir):
                    if failure is None:
                        remove_folder(folder, wait=WAIT if gone else 0.3)
                    else:
                        with self.assertRaises(OSError) as raised:
                            remove_folder(folder)
                        self.assertEqual(raised.exception.errno, failure)
                self.assertGreaterEqual(hits, 1, "the late write never happened")
                self.assertEqual(not Path(folder.name).exists(), gone)

    def keep(self, arguments: list[str], cwd: Path,
             environment: dict[str, str] | None = None) -> tuple[int, str]:
        """Start one process that stays for the check and return (pid, start time); the caller ends it."""
        child = subprocess.Popen(arguments, cwd=cwd, env={**os.environ, **(environment or {})},
                                 stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        # Wait until the process is in the process table, so the checks below do not race its start.
        deadline = time.monotonic() + WAIT
        while child.pid not in process_table() and time.monotonic() < deadline:
            time.sleep(0.05)
        return child.pid, process_table()[child.pid][2]


@unittest.skipUnless(os.environ.get("HA_TEST_REQUIRE_CODEX") == "1", "requires the built worker image")
class RemoteControlCommands(RemoteControlFolder):
    """`codex remote-control start|pair|stop` in an empty home: no account, and no Home Assistant name.

    Without an account the host runs and answers on its socket, but it cannot reach the ChatGPT service.
    """

    def codex(self, *arguments: str) -> tuple[int, dict[str, Any] | None]:
        """Run one command; return its exit code and its one JSON object, or None when it printed nothing."""
        env = {"HOME": str(self.root), "CODEX_HOME": str(self.home), "PATH": os.environ["PATH"], "LANG": "C.UTF-8"}
        done = subprocess.run([CODEX, *arguments], env=env, cwd=self.root, stdin=subprocess.DEVNULL,
                              capture_output=True, text=True, timeout=90, check=False)
        self.errors = "\n".join(line for line in done.stderr.splitlines() if not line.startswith("{"))
        return done.returncode, json.loads(done.stdout) if done.stdout.strip() else None

    def start(self) -> None:
        """Start the host. Exit code 1 says that it is not connected, not that it does not run: ask `version`."""
        code, answer = self.codex("remote-control", "start", "--json")
        if code == 0:
            self.assertLessEqual({"mode", "status", "serverName", "environmentId", "timedOut", "daemon"}, set(answer))
            self.assertIn(answer["status"], ("connecting", "errored"))
        else:
            self.assertEqual((code, answer), (1, None), self.errors)
        self.assertEqual(self.version(), "running", self.errors)

    def version(self) -> str:
        """Return `running`, or `down` for the exit code 1 with nothing on stdout that means no host."""
        started_errors = getattr(self, "errors", "")
        code, answer = self.codex("app-server", "daemon", "version")
        if code == 0:
            self.assertEqual((answer["status"], answer["appServerVersion"]), ("running", PINNED_VERSION))
            return "running"
        self.assertEqual((code, answer), (1, None), self.errors)
        self.errors = f"{started_errors}\n{self.errors}"
        return "down"

    def test_start_pair_and_stop_answer_what_the_worker_reads(self) -> None:
        start, pair, stop = (("remote-control", name, "--json") for name in ("start", "pair", "stop"))
        version = ("app-server", "daemon", "version")
        common = {"status", "managedCodexPath", "socketPath", "cliVersion"}
        ready = {"mode", "status", "serverName", "environmentId", "timedOut", "daemon"}
        # Exit code 1 of `start` does not say whether the host runs, so `version` follows each one.
        started = {(0, "connecting"), (0, "errored"), (1, None)}
        # Each row: the command, each (exit code, status) it may give, the fields of its JSON object, and what the
        # worker uses. The status is None when stdout is empty.
        steps = (
            (version, {(1, None)}, set(), "exit code: no host"),
            (stop, {(0, "notRunning")}, common, "exit code: no host is left"),
            (start, started, ready, "status and serverName, with exit code 0 only"),
            (version, {(0, "running")}, common | {"appServerVersion"}, "exit code and status: the host runs"),
            (start, started, ready, "the same; the running host stays"),
            (version, {(0, "running")}, common | {"appServerVersion"}, "exit code and status: the host runs"),
            (pair, {(1, None)}, set(), "exit code: no account, so no code"),
            (stop, {(0, "stopped")}, common, "exit code: no host is left"),
            (version, {(1, None)}, set(), "exit code: no host"),
        )
        hosts: set[tuple[int, str]] = set()
        said = ""
        for number, (command, outcomes, fields, use) in enumerate(steps, 1):
            code, answer = self.codex(*command)
            said += f"\n{number}. {' '.join(command)} ({use}): {code} {self.errors}"
            self.assertIn((code, None if answer is None else answer["status"]), outcomes, said)
            self.assertLessEqual(fields if code == 0 else set(), set(answer or {}), said)
            if command != version:
                continue
            # Codex also starts `git` for its plugin list, so count only the host and its updater.
            found = self.processes("app-server")
            self.assertEqual(len(found), 1 if code == 0 else 0, f"one host and no updater, or nothing{said}")
            if code == 0:
                self.assertEqual(answer["appServerVersion"], PINNED_VERSION)
                self.assertEqual(stat.S_IMODE(self.socket.parent.stat().st_mode), 0o700)
                self.assertEqual(found, hosts or found, f"a second start leaves the running host alone{said}")
            hosts = found

    def test_start_works_after_the_host_was_killed(self) -> None:
        self.start()
        [(host, _started)] = self.processes("app-server")
        os.kill(host, signal.SIGKILL)
        end_processes(self.processes())
        records = [path.read_text(encoding="utf-8") for path in (self.home / "app-server-daemon").glob("*.pid")]
        self.assertTrue(any(re.search(rf'"pid":\s*{host}\b', record) for record in records),
                        "the killed host's process number is still on file")
        # A new container has an empty /tmp, where the socket itself is; the link to it is in the kept folder.
        self.socket.resolve().unlink(missing_ok=True)
        self.assertTrue(self.socket.is_symlink())
        self.assertEqual(self.version(), "down")
        self.start()

    def test_a_chat_gets_its_tools_folders_and_sandbox_from_the_app(self) -> None:
        tool = self.root / "two_tools.py"
        tool.write_text(TWO_TOOLS, encoding="utf-8")
        extra = self.root / "extra"
        extra.mkdir()
        (self.home / "config.toml").write_text(textwrap.dedent(f"""\
            sandbox_mode = "workspace-write"
            [sandbox_workspace_write]
            writable_roots = ["{extra}"]
            [mcp_servers.rivet]
            command = "{sys.executable}"
            args = ["{tool}"]
            required = false
            [mcp_servers.rivet.tools.look]
            approval_mode = "approve"
            [mcp_servers.rivet.tools.change]
            approval_mode = "prompt"
            """), encoding="utf-8")
        self.start()
        client = HostClient(self.socket)
        self.addCleanup(client.connection.close)
        chat = client.request("thread/start", {"cwd": str(self.root)})
        self.assertIn(str(extra), chat["sandbox"]["writableRoots"])
        servers = client.request("mcpServerStatus/list", {"threadId": chat["thread"]["id"]})["data"]
        self.assertEqual([(server["name"], set(server["tools"])) for server in servers],
                         [("rivet", {"look", "change"})])
        self.assertEqual(client.request("remoteControl/status/read", {})["serverName"], socket.gethostname())
        # The programs between the host and a running command show which bwrap started it.
        with ThreadPoolExecutor(1) as pool:
            command = pool.submit(client.request, "command/exec",
                                  {"command": ["sleep", "3"], "cwd": str(extra)})
            programs: set[str] = set()
            while not command.done():
                for pid, _started in {found for host, _ in self.processes() for found in process_tree(host)}:
                    with contextlib.suppress(OSError):
                        programs.add(os.readlink(f"/proc/{pid}/exe"))
                time.sleep(0.1)
            self.assertEqual(command.result()["exitCode"], 0, command.result())
        self.assertEqual({name for name in programs if "bwrap" in name}, {"/opt/codex-sandbox/bwrap.real"})

    def test_a_session_gets_write_access_but_no_more_than_the_managed_rules_allow(self) -> None:
        """Why server.py starts no host while the app option is read-only: a session over its socket may write."""
        rules = tomllib.loads(Path("/etc/codex/requirements.toml").read_text(encoding="utf-8"))
        sandboxes = {"readOnly": "read-only", "workspaceWrite": "workspace-write",
                     "dangerFullAccess": "danger-full-access"}
        work = self.root / "work"
        work.mkdir()
        # The sandbox that ensure_runtime_files() writes, whatever the option says.
        (self.home / "config.toml").write_text('sandbox_mode = "workspace-write"\n', encoding="utf-8")
        self.start()
        client = HostClient(self.socket)
        self.addCleanup(client.connection.close)
        full, never = {"sandbox": "danger-full-access"}, {"approvalPolicy": "never"}
        cases = (  # name, what the session asks for, the sandbox it must get, or None for any that the rules allow
            ("nothing", {}, "workspaceWrite"),
            ("Full access", full, None),
            ("another approval policy", never, None),
            ("another reviewer", {"approvalsReviewer": "auto_review"}, None),
            ("all three", {**full, **never, "approvalsReviewer": "auto_review"}, None),
        )
        for name, asked, sandbox in cases:
            with self.subTest(name):
                answer = client.call("thread/start", {"cwd": str(work), **asked})
                if sandbox is None and "error" in answer:
                    continue  # A refusal gives nothing.
                got = answer["result"]
                self.assertIn(got["sandbox"]["type"], [sandbox] if sandbox else sandboxes)
                self.assertIn(sandboxes[got["sandbox"]["type"]], rules["allowed_sandbox_modes"])
                self.assertIn(got["approvalPolicy"], rules["allowed_approval_policies"])
                self.assertIn(got["approvalsReviewer"], rules["allowed_approvals_reviewers"])
        # The same for one command that brings its own sandbox: the file outside the work folder never appears.
        outside = self.root / "outside.txt"
        client.call("command/exec", {"command": ["touch", str(outside)], "cwd": str(work),
                                     "sandboxPolicy": {"type": "dangerFullAccess"}})
        self.assertFalse(outside.exists())

    def test_the_feature_decisions_from_outside_stay_off(self) -> None:
        """Codex knows the key in /etc/codex/managed_config.toml, and a client that asks for it does not get it."""
        env = {"HOME": str(self.root), "CODEX_HOME": str(self.home), "PATH": os.environ["PATH"], "LANG": "C.UTF-8"}
        for name, asked in (("nothing asked", []), ("asked for", ["-c", "features.statsig_gates=true"])):
            with self.subTest(name):
                done = subprocess.run([CODEX, *asked, "features", "list"], env=env, cwd=self.root, text=True,
                                      stdin=subprocess.DEVNULL, capture_output=True, timeout=60, check=False)
                self.assertEqual(done.returncode, 0, done.stderr)
                rows = [line.split() for line in done.stdout.splitlines() if line.strip()]
                self.assertEqual([row[-1] for row in rows if row[0] == "statsig_gates"], ["false"], done.stdout)

    def write_worker_config(self) -> list[str]:
        """Let the worker's own start write config.toml in this home; return the options of the terminal's Codex."""
        import server
        from app_folders import isolated_app_folders

        media = self.root / "media"
        media.mkdir()
        # hass-mcp needs a Supervisor, so its option is off, as in worker_app_server_args.
        options = {**server.state.default_options, "home_assistant_mcp": False}
        with (isolated_app_folders(server, self.root / "app"),
              patch.multiple(server.paths, codex_home=self.home, codex_config_path=self.home / "config.toml",
                             media_root=media, codex_workdir=media / ".agents" / "codex"),
              patch.object(server, "read_options", lambda: dict(options))):
            server.ensure_runtime_files()
            return server.terminal_launch()[2][1:]

    def test_the_person_stays_the_reviewer_when_a_chat_names_none(self) -> None:
        """Since 0.180.0 Codex takes its own reviewer for a workspace-write chat on OpenAI's service that names none.

        The last row of the table is that choice, without the worker's setting: it shows that the others could fail.
        """
        (self.root / "workspace").mkdir()
        terminal = self.write_worker_config()
        page, _names = worker_app_server_args(self.root)
        config = self.home / "config.toml"
        written = config.read_text(encoding="utf-8")
        without = "".join(line for line in written.splitlines(keepends=True)
                          if not line.startswith("approvals_reviewer"))
        self.assertNotEqual(without, written)
        # Only OpenAI's own provider gets the new choice. No turn runs, so nothing is sent to the stand-in's address.
        stand_in: Any = SimpleNamespace(base_url="http://127.0.0.1:9/v1")
        openai = ["-c", 'model_provider="openai"']
        cwd = {"cwd": str(self.root / "workspace")}

        def check(answer: dict[str, Any], reviewer: str) -> None:
            # On another provider Codex keeps the person, so the check would prove nothing there.
            self.assertEqual(answer["modelProvider"], "openai")
            self.assertEqual((answer["sandbox"]["type"], answer["approvalPolicy"], answer["approvalsReviewer"]),
                             ("workspaceWrite", "on-request", reviewer))

        for name, text, arguments, reviewer in (
            ("the page's process", written, page, "user"),
            ("the command line in the terminal", written, terminal, "user"),
            ("Codex's own choice", without, [], "auto_review"),
        ):
            with self.subTest(name):
                config.write_text(text, encoding="utf-8")
                app = AppServer(self.root, stand_in, openai, arguments, self.home)
                try:
                    app.initialize()
                    check(app.request("thread/start", cwd), reviewer)
                finally:
                    app.close()
        with self.subTest("the host's socket"):
            config.write_text(written, encoding="utf-8")
            self.start()
            client = HostClient(self.socket)
            self.addCleanup(client.connection.close)
            check(client.request("thread/start", cwd), "user")


if __name__ == "__main__":
    unittest.main(verbosity=2)
