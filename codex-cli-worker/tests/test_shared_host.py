"""The page shares the Remote Control host's connection: one process for the page and the phone. The page joins the
host's Unix socket, the handoff stops the local process before joining, and a due restart waits for the host's
reported work. No Codex runs.
"""
from __future__ import annotations

import collections
import json
import os
import socket
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from test_server import server  # First: it puts the worker's folder on sys.path.

# isort: split
import approvals  # noqa: F401  (test_shared_host_third.py uses it from here)
import codex_host
import hass_mcp
import remote_host
import remote_host_parts
import websocket  # noqa: F401  (test_shared_host_third.py uses it from here)
import worker_constants

SOCKET = Path("/kept/app-server-control/app-server-control.sock")
THREAD = "019fc242-910a-7c92-a17d-54c014e19fc4"
CHILD = "019fc242-910a-7c92-a17d-54c014e19fc5"
FOREIGN = "019fc242-910a-7c92-a17d-54c014e19fc6"
PAGE_TURN = "turn-page"
OTHER_TURN = "turn-other"
READ_ONLY = {"sandboxPolicy": {"type": "readOnly", "networkAccess": False}, "approvalPolicy": "on-request",
             "approvalsReviewer": "user"}
NOT_STARTED = "The shared connection did not start; the message stays and can be sent again."
STOP_FAILED = "Remote Control did not stop cleanly; the waiting messages stay and can be sent again."


class FakeConnection:
    """A socket connection stand-in: frames go out through send, frames come in through put, close ends the line."""

    def __init__(self) -> None:
        self.sent: list[str] = []
        self._condition = threading.Condition()
        self._frames: collections.deque[str | None] = collections.deque()
        self.closed = False

    def send(self, text: str) -> None:
        with self._condition:
            if self.closed:
                raise OSError("the connection is closed")
            self.sent.append(text)

    def put(self, frame: str | None) -> None:
        with self._condition:
            self._frames.append(frame)
            self._condition.notify_all()

    def recv(self) -> str | None:
        with self._condition:
            while not self._frames and not self.closed:
                self._condition.wait(0.02)
            return self._frames.popleft() if self._frames else None

    def snapshot(self) -> list[str]:
        with self._condition:
            return list(self.sent)

    def close(self) -> None:
        with self._condition:
            self.closed = True
            self._condition.notify_all()


class LockedConnection(FakeConnection):
    """A connection that waits as the WebSocket library does: a receive holds the frame lock until a frame comes, and
    a close needs that lock. Only a shutdown of the socket below ends a receive that no frame ends."""

    def __init__(self) -> None:
        super().__init__()
        self._frame_lock = threading.Lock()
        self._cut = False
        self.sock = self  # The socket below, under the library's name for it.

    def recv(self) -> str | None:
        with self._frame_lock:
            with self._condition:
                while not self._frames and not self._cut:
                    self._condition.wait(0.02)
                return self._frames.popleft() if self._frames else None

    def shutdown(self, _how: int) -> None:
        with self._condition:
            self._cut = True
            self._condition.notify_all()

    def close(self) -> None:
        with self._frame_lock:
            super().close()


class SocketPeer:
    """The host's side of the page's connection: it answers what the page asks and sends what it likes."""

    def __init__(self, connection: FakeConnection | None = None) -> None:
        self.connection = connection or FakeConnection()
        self.silent: set[str] = set()  # Methods that get no answer, as from a host that serves this line no more.
        self.line = remote_host.HostLine(self.connection)
        self.thread_id = THREAD
        self.thread_status = "idle"
        self.thread_statuses: dict[str, str] = {}  # Per-thread status overrides, for a thread read of its own.
        self.loaded: list[str] = [THREAD]
        self.tool_status = "starting"  # The runtimeStatus of each tool program, when the page asks for it.
        self.error_replies: set[str] = set()  # Methods that answer with an error instead of a result.
        self.served: list[dict] = []  # Every request the page sent, in order.
        self._stop = threading.Event()
        self._serve_thread = threading.Thread(target=self._serve, daemon=True, name="shared-host-peer")
        self._serve_thread.start()

    # As on the real socket, no message ends with a newline.
    def request(self, method: str, params: dict, request_id: int | str = 1) -> None:
        self.connection.put(json.dumps({"id": request_id, "method": method, "params": params}))

    def notice(self, method: str, params: dict) -> None:
        self.connection.put(json.dumps({"method": method, "params": params}))

    def reply(self, request_id, result=None, error=None) -> None:
        message = {"id": request_id}
        if error is not None:
            message["error"] = error
        else:
            message["result"] = result if result is not None else {}
        self.connection.put(json.dumps(message))

    def end(self) -> None:
        self.connection.put(None)

    def stop(self) -> None:
        """End the thread too: one that outlives its test fails the next one in Home Assistant's test environment."""
        self._stop.set()
        if threading.current_thread() is not self._serve_thread:
            self._serve_thread.join(5)

    def _serve(self) -> None:
        index = 0
        while not self._stop.is_set():
            sent = self.connection.snapshot()
            while index < len(sent):
                # One frame can hold more than one line: the writer flushes what is buffered.
                for line in sent[index].splitlines():
                    if not line.strip():
                        continue
                    try:
                        self._answer(json.loads(line))
                    except ValueError:
                        pass
                index += 1
            time.sleep(0.005)

    def _answer(self, message: dict) -> None:
        self.served.append(message)
        request_id = message.get("id")
        method = message.get("method")
        if request_id is None:
            return  # The page's initialized notice.
        if method in self.silent:
            return
        if method in self.error_replies:
            self.reply(request_id, error={"code": -32602, "message": "the host refused"})
        elif method == "initialize":
            self.reply(request_id, {"serverInfo": {"name": "fake", "version": "1"}})
        elif method in ("thread/start", "thread/resume"):
            self.reply(request_id, {"thread": {"id": self.thread_id}})
        elif method == "turn/start":
            self.reply(request_id, {"turn": {"id": PAGE_TURN}})
        elif method == "thread/loaded/list":
            self.reply(request_id, {"data": list(self.loaded), "nextCursor": None})
        elif method == "thread/read":
            thread_id = (message.get("params") or {}).get("threadId")
            self.reply(request_id, {"thread": {"status": {"type": self.thread_statuses.get(thread_id, self.thread_status)}}})
        elif method == "mcpServerStatus/list":
            name = message["params"]["serverName"]
            self.reply(request_id, {"data": [{"name": name, "runtimeStatus": self.tool_status}], "nextCursor": None})
        else:  # Also thread/unsubscribe: a second client can keep the thread loaded after it.
            self.reply(request_id, {"status": "ok"})


class RecordingSession:
    """A session stand-in: it records what the host routes to it and what it was failed with."""

    def __init__(self, thread_id: str = THREAD, turn_id: str = PAGE_TURN, children=()) -> None:
        self.thread_id = thread_id
        self.turn_id = turn_id
        self.child_threads = set(children)
        self.received: list[dict] = []
        self.failures: list[str] = []

    def receive(self, message: dict) -> None:
        self.received.append(message)

    def fail(self, message: str) -> None:
        self.failures.append(message)

    def owns_request(self, request_id) -> bool:
        return False


def build_host(connector=None, **options) -> remote_host.SharedHost:
    """Return a SharedHost over fake sockets with the worker's wiring replaced by stand-ins."""
    wiring = {"enabled": lambda: True, "args": lambda: [], "env": lambda: {},
              "fingerprint_rows": lambda: {"sign_in": "fixture"}, "session_file": lambda _thread_id: None,
              "redact": lambda text: text, "log": lambda _line: None, "lock": threading.RLock(),
              "reply_timeout": 5, "ready_timeout": 2}
    wiring.update(options)
    if connector is None:
        holder: list[SocketPeer] = []

        def connector(_path: Path) -> remote_host.HostLine:
            peer = SocketPeer()
            holder.append(peer)
            return peer.line

    return remote_host.SharedHost(SOCKET, connector=connector, **wiring)


class HostLineTests(unittest.TestCase):
    """The line adapts the socket's frames to codex_host, and closing one line closes that client only."""

    def test_frames_and_lines_pass_both_ways(self) -> None:
        cases = (  # label, frames put in, lines read back
            ("one line in one frame", ['{"id": 1}\n'], ['{"id": 1}\n']),
            ("two lines in one frame", ['{"id": 1}\n{"id": 2}\n'], ['{"id": 1}\n', '{"id": 2}\n']),
            ("a frame without a newline is a whole line", ['{"id": 1}'], ['{"id": 1}\n']),
            ("two frames without a newline are two lines", ['{"id": 1}', '{"id": 2}'], ['{"id": 1}\n', '{"id": 2}\n']),
        )
        for label, frames, expected in cases:
            with self.subTest(label=label):
                connection = FakeConnection()
                line = remote_host.HostLine(connection)
                for frame in frames:
                    connection.put(frame)
                # Read while the connection stays open: a line does not wait for the next frame or for the end.
                self.assertEqual([line.readline() for _ in expected], expected)
                connection.put(None)
                self.assertEqual(line.readline(), "", "the end of the connection ends the lines")
                line.close()

    def test_the_line_opens_the_hosts_socket_and_hands_it_to_the_library(self) -> None:
        """The real connect: it opens the Unix socket and hands it to the installed WebSocket library."""
        if os.environ.get("PYTEST_CURRENT_TEST"):
            # Match the Home Assistant pytest harness: permit this Unix socket only, with every IP connection
            # still blocked.
            import pytest_socket
            pytest_socket.socket_allow_hosts([], allow_unix_socket=True)
        folder = self.enterContext(tempfile.TemporaryDirectory())
        path = Path(folder) / "host.sock"
        listener = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        listener.bind(str(path))
        listener.listen(1)
        self.addCleanup(listener.close)
        accepted = []
        arrived = threading.Event()

        def accept() -> None:
            connection, _ = listener.accept()
            accepted.append(connection)
            arrived.set()

        acceptor = threading.Thread(target=accept, daemon=True)
        acceptor.start()
        self.addCleanup(acceptor.join, 5)

        def handshake(_url: str, socket=None, timeout=None, skip_utf8_validation=False):
            socket.settimeout(timeout)  # What the library leaves on the socket, as the proof saw.
            return FakeConnection()

        with patch("websocket.create_connection", side_effect=handshake) as create:
            line = remote_host.HostLine.connect(path)
        self.addCleanup(line.close)
        self.assertEqual(create.call_args.args, ("ws://localhost/",))
        self.assertTrue(create.call_args.kwargs["skip_utf8_validation"], "a large frame is not checked byte by byte")
        raw = create.call_args.kwargs["socket"]
        self.assertEqual(raw.family, socket.AF_UNIX, "the library takes the open Unix socket")
        self.assertIsNone(raw.gettimeout(), "the reader waits until the connection closes, not until a timeout")
        self.assertTrue(arrived.wait(2), "the socket reached the host's listener")
        self.addCleanup(raw.close)
        self.addCleanup(accepted[0].close)

    def test_a_written_line_goes_out_as_one_frame(self) -> None:
        connection = FakeConnection()
        line = remote_host.HostLine(connection)
        line.write('{"id": 1}\n')
        line.write('{"id": 2}\n')
        self.assertEqual(connection.snapshot(), [])  # Buffered until the flush.
        line.flush()
        self.assertEqual(connection.snapshot(), ['{"id": 1}\n{"id": 2}\n'])
        line.close()

    def test_closing_one_line_leaves_the_other_client_alone(self) -> None:
        first, second = FakeConnection(), FakeConnection()
        line_one = remote_host.HostLine(first)
        line_two = remote_host.HostLine(second)
        line_one.close()
        first.put('{"id": 2}\n')
        second.put('{"id": 1}\n')
        line_two.write('{"id": 9}\n')  # buffered on the open line, so the flush below has a frame to send
        second.put(None)
        self.assertTrue(first.closed)
        self.assertEqual(line_two.readline(), '{"id": 1}\n')
        with self.assertRaises(OSError):
            line_one.write('{"id": 3}\n')
        line_two.close()
        with self.assertRaises(OSError):
            line_two.flush()

    def test_a_close_ends_in_time_while_the_reader_waits_for_a_silent_host(self) -> None:
        connection = LockedConnection()
        self.addCleanup(connection.shutdown, socket.SHUT_RDWR)  # Also when the close below never returns.
        self.enterContext(patch.object(remote_host_parts, "CLOSE_SECONDS", 0.2))
        line = remote_host.HostLine(connection)
        closing = threading.Thread(target=line.close, daemon=True)
        closing.start()
        closing.join(5)
        self.assertFalse(closing.is_alive(), "the close did not wait for a frame of the silent host")
        line.frame_reader.join(5)
        self.assertFalse(line.frame_reader.is_alive(), "the reader of the closed line ended")
        self.assertEqual(line.readline(), "", "the closed line gives no more lines")


class SharedHostBase(unittest.TestCase):
    """Helpers for a SharedHost over fake sockets: every join gets a new SocketPeer that answers as the host does."""

    def setUp(self) -> None:
        if not hasattr(self, "hosts"):
            self.addCleanup(self._join_threads)
        self.hosts: list[remote_host.SharedHost] = []
        self.peers: list[SocketPeer] = []
        # Bound to these lists: a test that calls setUp again for each case closes the hosts of every case.
        self.addCleanup(self._close, self.hosts, self.peers)

    @staticmethod
    def _close(hosts: list[remote_host.SharedHost], peers: list[SocketPeer]) -> None:
        for host in hosts:
            host.close()
        for peer in peers:
            peer.stop()

    @staticmethod
    def _join_threads() -> None:
        for thread in threading.enumerate():  # The test harness refuses a thread that outlives its test.
            if thread.name.startswith("shared-host-"):
                thread.join(5)

    def connect(self, **options) -> SocketPeer:
        """Return a SharedHost whose socket joins and initializes; the peer that answered is the result."""
        def connector(_path: Path) -> remote_host.HostLine:
            peer = SocketPeer()
            self.peers.append(peer)
            return peer.line

        host = build_host(connector, **options)
        self.hosts.append(host)
        self.assertTrue(host.ready_for_message())
        return self.peers[-1]

    @property
    def host(self) -> remote_host.SharedHost:
        return self.hosts[-1]

    def attach(self, session: RecordingSession, chat_id: str = "task", thread_id: str = THREAD) -> None:
        self.host.chats[chat_id] = codex_host.Chat(chat_id, thread_id=thread_id, session=session)
        self.host._threads[thread_id] = chat_id


class SharedHostWiringTests(unittest.TestCase):
    """The shared host loads the page's tool programs with today's setting: the same arguments and environment."""

    def test_the_shared_host_launches_with_the_pages_today_arguments_and_key(self) -> None:
        value = "x" * 40
        with patch.dict(server.os.environ, {"SUPERVISOR_TOKEN": value}), \
                patch.object(server, "read_options",
                             return_value={**server.state.default_options, "home_assistant_mcp": True}):
            wiring = server.live_host_wiring()
            args, env = wiring["args"](), wiring["env"]()
        # Today's option on: the page's Home Assistant tool program is among the host's arguments.
        self.assertIn(hass_mcp.SERVER_NAME, " ".join(args))
        # Today's key: the Supervisor's, at the Supervisor proxy; the HA_TOKEN and ha_url options do not decide.
        self.assertEqual(env["HA_TOKEN"], value)
        self.assertEqual(env["HA_URL"], "http://supervisor/core")
        # Today's option off: the shared host loads no Home Assistant server either.
        with patch.object(server, "read_options", return_value={**server.state.default_options, "home_assistant_mcp": False}):
            self.assertNotIn(hass_mcp.SERVER_NAME, " ".join(server.live_host_wiring()["args"]()))


class RestartHostTests(unittest.TestCase):
    """A due restart waits for the work the host reports; an idle host stops and starts again, queue held."""

    def test_the_restart_waits_for_work_and_requires_a_confirmed_stop(self) -> None:
        cases = (
            ("the host reports work", True, True, "off", False, False),
            ("the host is idle", True, False, "off", True, True),
            ("the stop fails", True, False, "error", True, False),
            ("no host runs", False, False, "off", True, True),
        )
        for label, connected, reports_work, stop_state, stops, resumes in cases:
            with self.subTest(label=label):
                host = Mock(spec=remote_host.SharedHost)
                host.running.return_value = connected
                host.host_reports_work.return_value = reports_work
                with patch.object(server.state, "shared_handoff_error", ""), \
                        patch.object(server.state, "shared_handoff", ""), \
                        patch.object(server.state, "live_codex", host), \
                        patch.multiple(server.state, active_task_runners=set(), running_processes={}), \
                        patch.object(server, "remote_control_supervisor") as supervisor, \
                        patch.object(server, "remote_control_refusal", return_value=""), \
                        patch.object(server, "host_listens", return_value=connected), \
                        patch.object(server, "write_host_inputs"), \
                        patch.object(server, "await_host_restart") as waits, \
                        patch.object(server, "begin_shared_handoff") as handoff:
                    supervisor.enabled.return_value = True
                    supervisor.stop_keeping_choice.return_value = {"state": stop_state}
                    server.restart_remote_control()
                    if stop_state == "error":
                        self.assertTrue(server.state.shared_handoff_error)
                self.assertEqual(supervisor.stop_keeping_choice.called, stops)
                self.assertEqual(host.close_line.called, stops)
                self.assertEqual(supervisor.resume.called, resumes)
                self.assertEqual(handoff.called, resumes)
                self.assertEqual(waits.called, reports_work, "a restart that has to wait is kept, not dropped")


class TurnOffTests(unittest.TestCase):
    """Turn off: the attached line closes before the stop path; the page returns only on a confirmed stop."""

    def test_the_page_returns_after_a_confirmed_stop_and_stays_held_after_a_failed_one(self) -> None:
        cases = (  # label, the stop's answer, the status, the stop is confirmed
            ("the host confirms the stop", {"state": "off"}, 200, True),
            ("the stop failed", {"state": "error", "message": "the host did not stop"}, 409, False),
        )
        for label, answer, status, confirmed in cases:
            with self.subTest(label=label):
                calls: list[str] = []

                def stop() -> dict:
                    calls.append("stop")
                    return answer

                with patch.object(server, "ingress_admin", return_value=({"user_id": "rivet-id"}, "")), \
                        patch.object(server, "remote_control_supervisor") as supervisor, \
                        patch.object(server.state, "shared_handoff", ""), \
                        patch.object(server, "close_shared_line", side_effect=lambda: calls.append("line")), \
                        patch.object(server, "finish_shared_host") as finish:
                    supervisor.stop.side_effect = stop
                    reply = server.app.test_client().post(
                        "/remote-control/stop", json={},
                        headers={"X-Ingress-Path": "/api/hassio_ingress/test"},
                        environ_overrides={"REMOTE_ADDR": server.INGRESS_PROXY_IP})
                self.assertEqual(reply.status_code, status)
                # The line closes before the existing stop path; the page returns per the stop's answer.
                self.assertEqual(calls, ["line", "stop"])
                finish.assert_called_once_with(confirmed)


class HandoffTests(unittest.TestCase):
    """The handoff from the worker's own process: holds the sends, joins, then resumes; a failure retries."""

    def setUp(self) -> None:
        self.enterContext(patch.object(server.state, "active_task_runners", set()))
        self.enterContext(patch.object(server.state, "running_processes", {}))
        self.enterContext(patch.object(server.state, "message_queue", []))
        self.enterContext(patch.object(server.state, "tasks", {}))
        self.enterContext(patch.object(server, "start_next_queued"))
        self.enterContext(patch.object(server, "schedule_shared_retry"))
        self.enterContext(patch.object(server.state, "shared_handoff", ""))
        self.enterContext(patch.object(server.state, "shared_handoff_error", ""))

    def assert_held_for_a_retry(self) -> None:
        """The messages wait for the next try; none of them starts a process beside the host."""
        self.assertEqual(server.state.shared_handoff, "retry")
        server.schedule_shared_retry.assert_called_once_with()
        server.start_next_queued.assert_not_called()

    def test_the_queue_waits_while_a_handoff_is_under_way(self) -> None:
        with server.state.lock:
            server.state.message_queue.append({"queue_id": "q1", "task_id": "task", "turn_id": "t", "message": "hi"})
            for handoff in ("", "holding", "connecting", "retry", "restarting", "stopping", "stop failed"):
                with self.subTest(handoff=handoff or "no handoff"):
                    server.state.shared_handoff = handoff
                    ready = server.next_ready_locked()
                    self.assertEqual(ready is not None, handoff == "", "a handoff holds every send in the queue")

    def test_a_handoff_starts_only_when_the_page_may_move_to_a_new_host(self) -> None:
        cases = (  # label, the page runs on the shared host already, restart, the handoff starts
            ("the page runs on its own process", False, False, True),
            ("a restart of the page's own process", False, True, True),
            ("the page is already shared, a second Turn on", True, False, False),
            ("the page is already shared, a due restart", True, True, True),
        )
        for label, shared, restart, starts in cases:
            with self.subTest(label=label):
                # The hold is set before the handoff thread runs: it says whether the handoff started.
                server.state.shared_handoff = ""
                with patch.object(server, "remote_control_allowed", return_value=True), \
                        patch.object(server.state, "live_codex",
                                     Mock(spec=remote_host.SharedHost) if shared else Mock()), \
                        patch.object(server, "_shared_handoff"):
                    server.begin_shared_handoff(restart=restart)
                    self.assertEqual(server.state.shared_handoff == "holding", starts)

    def test_turn_on_joins_the_socket_then_resumes_the_queue(self) -> None:
        shared = Mock(spec=remote_host.SharedHost)
        old = Mock()

        def join_host():
            old.stop.assert_called_once()
            server.start_next_queued.assert_not_called()
            return shared

        with patch.object(server, "remote_control_allowed", return_value=True), \
                patch.object(server, "host_state", return_value="ready"), \
                patch.object(server, "_joined_host", side_effect=join_host), \
                patch.object(server.state, "live_codex", old):
            server.state.shared_handoff = "holding"
            server._shared_handoff()
            self.assertEqual(server.state.shared_handoff, "")
            self.assertEqual(server.state.shared_handoff_error, "")
            self.assertIs(server.state.live_codex, shared)
        server.start_next_queued.assert_called_once_with()

    def test_a_failed_join_leaves_the_message_to_retry(self) -> None:
        old = Mock()
        with patch.object(server, "remote_control_allowed", return_value=True), \
                patch.object(server, "host_state", return_value="ready"), \
                patch.object(server, "_joined_host", return_value=None), \
                patch.object(server.state, "live_codex", old):
            server.state.shared_handoff = "holding"
            server._shared_handoff()
            self.assert_held_for_a_retry()
            self.assertEqual(server.state.shared_handoff_error, NOT_STARTED)
        old.stop.assert_called_once()

    def test_a_host_that_is_not_ready_keeps_the_handoff_pending_then_fails_clearly(self) -> None:
        with patch.object(server, "remote_control_allowed", return_value=True), \
                patch.object(server, "host_state", return_value="starting"), \
                patch.object(remote_host, "CONNECT_SECONDS", 0.1):
            server.state.shared_handoff = "holding"
            server._shared_handoff()
            self.assert_held_for_a_retry()
            self.assertIn("not ready", server.state.shared_handoff_error)

    def test_a_busy_page_keeps_its_messages_and_retries(self) -> None:
        server.state.active_task_runners.add("task")
        with patch.object(worker_constants, "SHARED_HANDOFF_SECONDS", 0.1):
            server.state.shared_handoff = "holding"
            server._shared_handoff()
            self.assert_held_for_a_retry()
            self.assertIn("still working", server.state.shared_handoff_error)

    def test_begin_shared_handoff_skips_when_already_shared_or_not_allowed(self) -> None:
        with patch.object(server, "remote_control_allowed", return_value=True), \
                patch.object(server.state, "live_codex", Mock(spec=remote_host.SharedHost)):
            server.begin_shared_handoff()
            self.assertEqual(server.state.shared_handoff, "", "a chat already on the shared host does not hand off again")
        with patch.object(server, "remote_control_allowed", return_value=False), \
                patch.object(server.state, "live_codex", Mock()):
            server.begin_shared_handoff()
            self.assertEqual(server.state.shared_handoff, "", "with Remote Control off the page keeps its own process")

    def test_turn_off_closes_the_attached_line_before_the_stop(self) -> None:
        host = Mock(spec=remote_host.SharedHost)
        with patch.object(server.state, "live_codex", host):
            server.close_shared_line()
        host.close_line.assert_called_once_with()

    def test_finish_shared_host_returns_to_the_local_process_only_after_a_confirmed_stop(self) -> None:
        cases = (  # label, confirmed, the error after, whether the queue resumed
            ("the host confirmed stop", True, "", True),
            ("the stop did not confirm", False, STOP_FAILED, False),
        )
        local = Mock()
        for label, confirmed, error, resumed in cases:
            with self.subTest(label=label):
                shared = Mock(spec=remote_host.SharedHost)
                with patch.object(server.state, "live_codex", shared), patch.object(server, "make_live_codex",
                                                                              return_value=local), \
                        patch.object(server, "start_next_queued") as queued:
                    server.finish_shared_host(confirmed)
                self.assertEqual(bool(server.state.shared_handoff), not confirmed)
                self.assertEqual(server.state.shared_handoff_error, error)
                shared.leave.assert_called_once_with()
                self.assertEqual(queued.call_count, 1 if resumed else 0)


class MakeLiveCodexSelectionTests(unittest.TestCase):
    """Transport selection: the page joins the host's socket only with Remote Control on and the socket link there."""

    def test_the_shared_host_is_selected_only_when_allowed_and_the_socket_is_there(self) -> None:
        cases = (  # label, allowed, socket link, local_only, the page runs on the shared host
            ("on and the socket is there", True, True, False, True),
            ("on but no socket link", True, False, False, False),
            ("off with a socket link", False, True, False, False),
            ("a Take back exchange keeps its own process", True, True, True, False),
        )
        for label, allowed, socket, local_only, shared in cases:
            with self.subTest(label=label):
                home = Path(self.enterContext(tempfile.TemporaryDirectory())) / "codex-home"
                (home / "app-server-control").mkdir(parents=True)
                if socket:
                    (home / "app-server-control" / remote_host.HOST_SOCKET_NAME).touch()
                with patch.object(server.paths, "codex_home", home), \
                        patch.object(server, "remote_control_allowed", return_value=allowed):
                    host = server.make_live_codex(local_only=local_only)
                try:
                    self.assertEqual(isinstance(host, remote_host.SharedHost), shared)
                finally:
                    host.close()


class ChatSettingsTests(unittest.TestCase):
    """Mode choice on the page: the host's acknowledged settings update decides what the page reports as saved."""

    def setUp(self) -> None:
        self.enterContext(patch.object(server.state, "tasks", {}))
        self.enterContext(patch.object(server.state, "message_queue", []))
        self.enterContext(patch.object(server.state, "active_task_runners", set()))
        self.enterContext(patch.object(server.state, "running_processes", {}))
        self.enterContext(patch.object(server, "remember_chat_settings"))
        self.enterContext(patch.object(server, "save_task_index"))
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.object(server.store, "task_dir", return_value=root))
        self.enterContext(patch.object(server, "read_options", return_value=dict(server.state.default_options)))
        self.task_id = "shared-settings"
        server.state.tasks[self.task_id] = {"task_id": self.task_id, "status": "completed", "title": "A chat",
                                      "session_id": THREAD, "permission_mode": "default",
                                      "chat_settings": dict(server.DEFAULT_CHAT_SETTINGS), "turns": []}
        self.client = server.app.test_client()
        self.page = {"headers": {"X-Ingress-Path": "/api/hassio_ingress/test"},
                     "environ_overrides": {"REMOTE_ADDR": server.INGRESS_PROXY_IP}}

    def choose(self, mode: str = "read-only"):
        return self.client.post(f"/tasks/{self.task_id}/settings", json={"permission_mode": mode}, **self.page)

    def test_the_choice_goes_through_the_host_before_the_page_reports_it_saved(self) -> None:
        cases = (  # label, the host's answer, the status, the mode after
            ("the host acknowledged", True, 200, "read-only"),
            ("the host did not acknowledge", False, 502, "default"),
        )
        for label, acknowledged, status, mode_after in cases:
            with self.subTest(label=label):
                # A fresh chat for each case: the last saved mode is what the failure case keeps.
                server.state.tasks[self.task_id]["permission_mode"] = "default"
                host = Mock(spec=remote_host.SharedHost)
                host.apply_settings.return_value = acknowledged
                with patch.object(server.state, "live_codex", host):
                    reply = self.choose()
                self.assertEqual(reply.status_code, status)
                self.assertEqual(server.state.tasks[self.task_id]["permission_mode"], mode_after)
                if acknowledged:
                    host.apply_settings.assert_called_once()
                    self.assertEqual(host.apply_settings.call_args.args[:2], (THREAD, READ_ONLY))
                else:
                    self.assertEqual(reply.get_json()["error"], server.MODE_NOT_APPLIED)

    def test_a_mode_that_writes_sends_its_folders_too(self) -> None:
        server.state.tasks[self.task_id]["permission_mode"] = "read-only"
        host = Mock(spec=remote_host.SharedHost)
        with patch.object(server.state, "live_codex", host), \
                patch.object(server, "task_writable_roots", return_value=["/share"]):
            self.assertEqual(self.choose("default").status_code, 200)
        settings = host.apply_settings.call_args.args[1]
        self.assertEqual(settings["sandboxPolicy"]["type"], "workspaceWrite")
        self.assertIn("/share", settings["sandboxPolicy"]["writableRoots"])

    def test_a_message_that_starts_during_the_update_is_refused_and_not_saved(self) -> None:
        def apply(*_args) -> bool:
            # A queued message starts while the host's update is in the air.
            server.state.tasks[self.task_id]["status"] = "running"
            return True

        host = Mock(spec=remote_host.SharedHost)
        host.apply_settings.side_effect = apply
        with patch.object(server.state, "live_codex", host):
            reply = self.choose()
        host.apply_settings.assert_called_once()
        # The turn that started keeps its own policy; the page hears the refusal, not a saved mode.
        self.assertEqual(reply.status_code, 409)
        self.assertEqual(server.state.tasks[self.task_id]["permission_mode"], "default")

    def test_a_running_turn_keeps_its_own_policy(self) -> None:
        server.state.tasks[self.task_id]["status"] = "running"
        host = Mock(spec=remote_host.SharedHost)
        with patch.object(server.state, "live_codex", host):
            reply = self.choose()
        self.assertEqual(reply.status_code, 409)
        host.apply_settings.assert_not_called()

    def test_a_chat_on_the_worker_own_process_saves_without_the_host(self) -> None:
        with patch.object(server.state, "live_codex", Mock()):  # Not a SharedHost: no update to acknowledge.
            reply = self.choose()
        self.assertEqual(reply.status_code, 200)
        self.assertEqual(server.state.tasks[self.task_id]["permission_mode"], "read-only")

    def test_the_read_only_app_option_still_refuses_full_access(self) -> None:
        reply = self.choose("full-access")
        self.assertEqual(reply.status_code, 400)
        self.assertIn("Full access is off", reply.get_json()["error"])

    def test_a_chat_the_page_never_opened_keeps_its_remote_control_mode(self) -> None:
        # Not the page's task: no settings update is sent, and the host keeps the chat's Remote Control mode.
        host = Mock(spec=remote_host.SharedHost)
        with patch.object(server.state, "live_codex", host):
            reply = self.client.post("/tasks/never-opened/settings", json={"permission_mode": "read-only"},
                                     **self.page)
        self.assertEqual(reply.status_code, 404)
        host.apply_settings.assert_not_called()


class HungLoadTests(SharedHostBase):
    """A load of one chat that gets no answer ends that message, never the exchange of another chat on the line.

    One table, one host per case: the load of the second chat hangs, and the read-only probe of the line hangs with it
    unless the case says otherwise. What decides the answer is whether another chat works, whether the process still
    lives, and whether the line answers the probe.
    """

    def test_a_hung_load_leaves_the_exchange_of_another_chat_alone(self) -> None:
        # label, another chat works, the process has gone, the line answers the probe, the load gives up alone,
        # what the exchange of the other chat hears
        cases = (
            ("another chat works and nothing on the line answers", True, False, False, True, ()),
            ("another chat works and the line answers the probe", True, False, True, True, ()),
            ("another chat works on a process that has gone", True, True, False, False,
             ("The shared connection ended before the exchange finished",)),
            ("no other chat works", False, False, False, False, ()),
        )
        # One list for the whole table: a case that answers wrong is written here and fails the test itself, so a
        # table cannot hide a failure inside its own subTest.
        wrong: list[str] = []
        logged: list[str] = []  # The lines the host writes, for the check that the line is joined again only on a crash.

        def note(what: str, check: bool, detail: object = "") -> None:
            if not check:
                wrong.append(f"{label}: {what}" + (f" ({detail})" if detail else ""))

        for label, works, gone, answers, alone, failed in cases:
            # One list of peers and of log lines serves the whole test, so each case counts what it makes itself.
            before, said = len(self.peers), len(logged)
            peer = self.connect(reply_timeout=0.2, log=logged.append)
            sibling = None
            if works:
                self.host.wake("sibling", {}, [])
                sibling = RecordingSession()
                self.host.attach("sibling", sibling)
            peer.silent = {"thread/resume"} if answers else {"thread/resume", "thread/loaded/list"}
            if gone:
                # A shared line stands in as a process that lives (remote_host_parts builds it with poll that answers
                # None), and its own end comes from its frames, which test_shared_host_third covers. This case
                # stands in for the worker's own process, whose poll says it has gone once it exited: the rule is in
                # the host that both hosts share, so the same call proves it here.
                self.host.process.poll = lambda: 1
            try:
                self.host.wake("task", {"threadId": FOREIGN}, [])
                note("the load of the chat got no answer", False, "the wake returned")
            except codex_host.HostError as exc:
                # The load's own timeout when it gives up alone, and the host's error when the line is taken down:
                # the old host took the line down here in every case.
                note("the error of the hung load", (type(exc) is codex_host.ThreadLoadTimeout) == alone,
                     type(exc).__name__)
            except Exception as exc:  # A host that breaks here must fail this test, never pass it.
                note("the error of the hung load", False, f"{type(exc).__name__}: {exc}")
            # A load that gives up alone leaves the line as it is; a crash takes it and joins it again on its own
            # thread, so the second line of that join is waited for.
            lines = 1 if alone else 2
            deadline = time.monotonic() + 5
            while len(self.peers) - before < lines and time.monotonic() < deadline:
                time.sleep(0.01)
            note("the lines of this case", len(self.peers) - before == lines, len(self.peers) - before)
            again = [x for x in logged[said:] if "joining the host's socket again" in x]
            note("what the log says", bool(again) == (not alone), logged[said:])
            if sibling is not None:
                note("the exchange of the other chat", bool(sibling.failures) == (not alone), sibling.failures)
                for prefix in failed:
                    note("the reason the other exchange heard", bool(sibling.failures)
                         and sibling.failures[0].startswith(prefix), sibling.failures)
                if alone:
                    # The exchange of the other chat is left as it was: a crash takes its session and marks the chat
                    # paused, while a load that gives up alone touches nothing but its own message.
                    note("the exchange of the other chat afterwards", self.host.chat("sibling").session is sibling,
                         self.host.chat("sibling").session)
                    note("the other chat still works", self.host.chat("sibling").working,
                         self.host.chat("sibling").working)
        self.assertEqual(wrong, [], "a hung load did what it must not do")


if __name__ == "__main__":
    unittest.main()
