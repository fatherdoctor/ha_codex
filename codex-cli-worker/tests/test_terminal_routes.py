"""The terminal in the app: the real routes of server.py on a real werkzeug server.

A small program stands for ttyd. It writes down how it was started, serves a page, and echoes on /ws, where it also
leaves a mark, because there the real ttyd starts the shell. All data is invented.
"""
from __future__ import annotations

import http.client
import json
import os
import secrets
import signal
import subprocess
import sys
import tempfile
import threading
import time
from contextlib import ExitStack, closing
from pathlib import Path
from unittest.mock import MagicMock, call, patch

import pytest
from werkzeug.serving import make_server

from app_folders import isolated_app_folders
from test_server import server

FAKE_TTYD = r'''
import getopt, json, os, socket, sys, threading

options = dict(getopt.getopt(sys.argv[1:], "i:WT:")[0])
folder = os.path.dirname(options["-i"])
with open(os.path.join(folder, f"start-{os.getpid()}.json"), "w") as record:
    json.dump({"pid": os.getpid(), "args": sys.argv[1:], "env": dict(os.environ)}, record)


def serve(connection):
    with connection:
        head = b""
        while b"\r\n\r\n" not in head:
            piece = connection.recv(4096)
            if not piece:
                return
            head += piece
        path = head.split(b" ")[1]
        if path != b"/ws":
            body = b"ttyd " + path
            connection.sendall(b"HTTP/1.1 200 OK\r\nContent-Length: %d\r\n\r\n%s" % (len(body), body))
            return
        open(os.path.join(folder, "shell"), "w").close()
        connection.sendall(b"HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n\r\n")
        while data := connection.recv(4096):
            connection.sendall(data)


listener = socket.socket(socket.AF_UNIX)
listener.bind(options["-i"])
listener.listen()
while True:
    threading.Thread(target=serve, args=(listener.accept()[0],), daemon=True).start()
'''

USERS = [{"id": "rivet-id", "name": "Rivet", "is_active": True, "group_ids": ["system-admin"]},
         {"id": "moss-id", "name": "Moss", "is_active": True, "group_ids": ["system-users"]}]
SAME = {"Sec-Fetch-Site": "same-origin"}
INGRESS = {"X-Ingress-Path": "/api/hassio_ingress/app"}
ADMIN = {**INGRESS, "X-Remote-User-Id": "rivet-id"}
NOT_ADMIN = {**INGRESS, "X-Remote-User-Id": "moss-id"}
UPGRADE = {"Connection": "Upgrade", "Upgrade": "websocket"}
SUPERVISOR_NAMES = ("SUPERVISOR_TOKEN", "HASSIO_TOKEN")

# The parts of main() that are not about the terminal. codex_version_status, the first Codex process, is set apart.
OTHER_STEPS = (
    "make_worker_undumpable", "migrate_agents_file", "write_starter_agents_file", "migrate_task_folders",
    "retire_public_sign_in_images", "ensure_runtime_files", "link_agents_file", "write_full_access_requirements_at_start",
    "apply_interaction_limit", "load_task_index", "load_message_queue",
    "schedule_service", "old_path_scan", "ha_data", "backup_cleanup_loop", "chat_retention_loop",
    "migrate_attachments", "attachment_cleanup_loop", "github_service",
    "auto_start_login_if_needed", "account_access_loop",
    "resume_remote_control", "stdin_reader", "start_next_queued",
)
# The two steps of main() that belong to the worker's documentation object, ha_docs, and not to a name of server.py.
DOCS_STEPS = ("prepare", "refresh_loop")


class RunningApp:
    """The app of server.py on a free port, with its folders in a temporary place."""

    def __init__(self, port: int, folder: Path) -> None:
        self.port = port
        self.folder = folder

    def turn(self, on: bool) -> None:
        server.paths.options_path.write_text(json.dumps({"terminal": on}), encoding="utf-8")

    def connect(self):
        return closing(http.client.HTTPConnection("127.0.0.1", self.port, timeout=15))

    def request(self, path, headers, method="GET"):
        """Return the status and the body of one answer."""
        with self.connect() as connection:
            connection.request(method, path, headers=headers)
            answer = connection.getresponse()
            return answer.status, answer.read()

    def starts(self) -> list[dict]:
        """Return what each started ttyd wrote down."""
        return [json.loads(path.read_text(encoding="utf-8")) for path in self.folder.glob("start-*.json")]

    def shell_started(self) -> bool:
        return (self.folder / "shell").exists()


@pytest.fixture
def running(monkeypatch):
    try:
        import pytest_socket
    except ImportError:
        pass
    else:  # The Home Assistant plugin blocks sockets before each test.
        pytest_socket.enable_socket()
        pytest_socket.socket_allow_hosts(["127.0.0.1"], allow_unix_socket=True)
    before = set(threading.enumerate())
    with ExitStack() as stack:
        base = Path(stack.enter_context(tempfile.TemporaryDirectory(prefix="tr-", dir="/tmp")))  # A socket's path is short.
        stack.enter_context(isolated_app_folders(server, base))
        programs = base / "bin"
        programs.mkdir()
        (programs / "ttyd").write_text(f"#!{sys.executable}\n{FAKE_TTYD}", encoding="utf-8")
        (programs / "ttyd").chmod(0o755)
        monkeypatch.setenv("PATH", f"{programs}:{os.environ.get('PATH', os.defpath)}")
        server.terminal_door.prepare_folder(server.paths.terminal_folder)
        terminal = server.terminal_door.Terminal(server.paths.terminal_folder, server.terminal_launch)
        stack.enter_context(patch.object(server, "INGRESS_PROXY_IP", "127.0.0.1"))
        stack.enter_context(patch.multiple(server, terminal=terminal,
                                           lookup_ha_users=lambda: USERS))
        stack.enter_context(patch.object(server.state, "admin_cache", {}))
        stack.callback(terminal.close)
        web = make_server("127.0.0.1", 0, server.app, threaded=True)
        threading.Thread(target=web.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True).start()
        stack.callback(web.server_close)
        stack.callback(web.shutdown)
        app = RunningApp(web.server_port, server.paths.terminal_folder)
        app.turn(True)
        yield app
    for thread in set(threading.enumerate()) - before:
        thread.join(timeout=10)


@pytest.mark.parametrize("on, who, expected", [
    (False, "administrator", 404),
    (True, "the integration", 403),  # It has only the worker's API token.
    (True, "not an administrator", 403),
])
def test_every_rule_refuses_and_starts_no_process(running, monkeypatch, on, who, expected):
    value = secrets.token_hex(16)
    monkeypatch.setattr(server, "api_token", lambda: value)
    headers = {"administrator": ADMIN, "not an administrator": NOT_ADMIN,
               "the integration": {"Authorization": f"Bearer {value}"}}[who]
    running.turn(on)
    rules = [rule for rule in server.app.url_map.iter_rules() if rule.rule.startswith("/terminal")]
    assert {"/terminal/", "/terminal/token", "/terminal/ws", "/terminal/status"} <= {rule.rule for rule in rules}
    with patch.object(subprocess, "Popen") as popen:
        for rule in rules:
            path = rule.rule.replace("<path:rest>", "no/such/path")
            for method in ["GET"] if rule.websocket else sorted(rule.methods):
                extra = UPGRADE if rule.websocket else {}
                status, _ = running.request(path, {**SAME, **headers, **extra}, method)
                assert status == expected, (method, path, rule.websocket)
        popen.assert_not_called()


def test_an_administrator_gets_the_page_then_the_tunnel_and_again_after_a_kill(running):
    headers = {**ADMIN, **SAME}
    for number in (1, 2):
        assert running.request("/terminal/", headers) == (200, b"ttyd /")
        assert running.request("/terminal/token", headers) == (200, b"ttyd /token")
        with running.connect() as browser:
            browser.request("GET", "/terminal/ws", headers={**headers, **UPGRADE})
            assert browser.getresponse().status == 101
            browser.sock.sendall(b"invented bytes")
            received = b""
            while len(received) < len(b"invented bytes"):
                piece = browser.sock.recv(4096)
                assert piece, "the tunnel ended too early"
                received += piece
            assert received == b"invented bytes"
        starts = running.starts()
        assert len(starts) == number
        status, body = running.request("/terminal/status", headers)
        assert (status, json.loads(body)) == (200, {"running": True, "windows": 0})

        for start in starts:
            try:
                os.kill(start["pid"], signal.SIGKILL)
            except ProcessLookupError:
                pass  # The one of the round before.
        deadline = time.monotonic() + 10
        while json.loads(running.request("/terminal/status", headers)[1])["running"]:
            assert time.monotonic() < deadline, "the killed program still counts as running"
            time.sleep(0.05)


def test_a_plain_get_starts_no_shell(running):
    """A plain load with neither Origin nor Sec-Fetch-Site passes the check, so it must have no effect."""
    for path in ("/terminal/token", "/terminal/status", "/terminal/ws", "/terminal", "/terminal/no/such/path"):
        running.request(path, ADMIN)
        assert running.starts() == [], path
    assert running.request("/terminal/", ADMIN)[0] == 200
    assert running.request("/terminal/ws", {**ADMIN, **UPGRADE})[0] == 403
    assert len(running.starts()) == 1
    assert not running.shell_started()


def test_without_ttyd_the_terminal_is_503_and_the_chat_page_answers(running, monkeypatch):
    monkeypatch.setenv("PATH", str(running.folder))
    for path, extra in (("/terminal/", {}), ("/terminal/ws", UPGRADE)):
        assert running.request(path, {**ADMIN, **SAME, **extra})[0] == 503
    assert running.request("/", ADMIN)[0] == 200


def make_a_link(folder: Path) -> None:
    folder.rename(folder.with_name("elsewhere"))
    folder.symlink_to(folder.with_name("elsewhere"), target_is_directory=True)


@pytest.mark.parametrize("spoil", [
    pytest.param(lambda folder: folder.rmdir(), id="missing"),
    pytest.param(lambda folder: folder.chmod(0o755), id="open to others"),
    pytest.param(make_a_link, id="a link"),
    pytest.param(None, id="another owner"),
])
def test_a_folder_that_is_not_private_starts_nothing_and_the_log_says_why(running, monkeypatch, capsys, spoil):
    if spoil:
        spoil(running.folder)
    else:
        other = os.geteuid() + 1
        monkeypatch.setattr(server.terminal_door.os, "geteuid", lambda: other)
    for path, extra in (("/terminal/", {}), ("/terminal/ws", UPGRADE)):
        assert running.request(path, {**ADMIN, **SAME, **extra})[0] == 503
        assert str(running.folder) in capsys.readouterr().out
    assert running.starts() == []


def test_ttyd_gets_codex_and_the_key_in_its_environment_only(running, monkeypatch):
    value = secrets.token_hex(16)
    for name in SUPERVISOR_NAMES:
        monkeypatch.setenv(name, value)
    assert running.request("/terminal/", {**ADMIN, **SAME})[0] == 200
    (start,) = running.starts()
    assert {name for name, item in start["env"].items() if item == value} == {"SUPERVISOR_TOKEN", "HA_TOKEN"}
    assert start["env"]["HA_URL"] == "http://supervisor/core"
    assert value not in json.dumps(start["args"])
    assert start["env"]["CODEX_HOME"] == str(server.paths.codex_home)
    assert start["args"][start["args"].index("-c") + 1] == server.codex_workdir()
    assert server.CODEX_BINARY in start["args"][-1]
    assert f"mcp_servers.{server.hass_mcp.SERVER_NAME}." in start["args"][-1]


def test_the_start_removes_the_retired_sockets_and_serves_the_others(running):
    old = [server.paths.data_root / name for name in ("ha-call.sock", "ha-call-relay.sock", "relay-read.sock",
                                              "verification.sock")]
    for path in old:
        path.write_text("invented", encoding="utf-8")
    steps = {name: MagicMock() for name in OTHER_STEPS}
    docs = {name: MagicMock() for name in DOCS_STEPS}
    with patch.multiple(server, codex_version_status=lambda: {"version": "invented", "error": ""},
                        sandbox_readiness=lambda: {"message": "invented"}, **steps), \
            patch.object(server.state, "interaction_logs", MagicMock()), \
            patch.object(server.state, "live_codex", MagicMock()), \
            patch.multiple(server.ha_docs, **docs), \
            patch.object(server.app, "run"), patch.object(server.atexit, "register"):
        server.main()
    assert not [path.name for path in old if path.exists()]
    served = {"ha_data": "ha-data.sock",
              "schedule_service": "schedules.sock", "github_service": "github.sock"}
    for name, socket_name in served.items():
        assert steps[name].serve.call_args_list == [call(server.paths.data_root / socket_name)], name


@pytest.mark.parametrize("usable", [True, False])
def test_the_start_makes_the_folder_before_codex_and_goes_on_without_it(running, usable):
    """main() makes the folder before the first Codex process; without the folder the app still serves the chat page."""
    running.folder.rmdir()
    if not usable:
        running.folder.write_text("invented", encoding="utf-8")
    at_first_codex = []
    answers = []

    def first_codex():
        at_first_codex.append(running.folder.is_dir() and running.folder.stat().st_mode & 0o777)
        return {"version": "invented", "error": ""}

    def serve(**_):
        assert running.folder.is_file() or running.starts() == [], "ttyd starts with the page, not with the app"
        answers.extend(running.request(path, {**ADMIN, **SAME})[0] for path in ("/terminal/", "/"))

    with patch.multiple(server, codex_version_status=first_codex, sandbox_readiness=lambda: {"message": "invented"},
                        **{name: MagicMock() for name in OTHER_STEPS}), \
            patch.object(server.state, "interaction_logs", MagicMock()), \
            patch.object(server.state, "live_codex", MagicMock()), \
            patch.multiple(server.ha_docs, **{name: MagicMock() for name in DOCS_STEPS}), \
            patch.object(server.app, "run", side_effect=serve), \
            patch.object(server.atexit, "register") as at_exit:
        server.main()
    assert at_first_codex == [0o700 if usable else False]
    assert answers == [200 if usable else 503, 200]
    assert call(server.terminal.close) in at_exit.call_args_list
