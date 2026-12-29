"""The page shares the Remote Control host's connection: one process for the page and the phone. The page joins the
host's Unix socket, the handoff stops the local process before joining, a broken line fails only the page's exchanges,
the host answers only the page's own requests, and a due restart waits for the host's reported work. No Codex runs.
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
import approvals
import codex_host
import hass_mcp
import remote_host
import tool_threads
import websocket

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


class SocketPeer:
    """The host's side of the page's connection: it answers what the page asks and sends what it likes."""

    def __init__(self) -> None:
        self.connection = FakeConnection()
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
        self._stop.set()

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

        def handshake(_url: str, socket=None, timeout=None):
            socket.settimeout(timeout)  # What the library leaves on the socket, as the proof saw.
            return FakeConnection()

        with patch("websocket.create_connection", side_effect=handshake) as create:
            line = remote_host.HostLine.connect(path)
        self.addCleanup(line.close)
        self.assertEqual(create.call_args.args, ("ws://localhost/",))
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


class SharedHostBase(unittest.TestCase):
    """Helpers for a SharedHost over fake sockets: every join gets a new SocketPeer that answers as the host does."""

    def setUp(self) -> None:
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


class SharedHostJoinTests(SharedHostBase):
    """The join path and the live line: joins once, retries once, and acknowledges the mode update while up."""

    def test_joining_initializes_on_the_line(self) -> None:
        peer = self.connect()
        methods = [message.get("method") for message in peer.served]
        self.assertIn("initialize", methods)
        self.assertTrue(self.host.running())
        # A second call does not initialize again: the line is already up.
        self.assertTrue(self.host.ready_for_message())
        self.assertEqual([message.get("method") for message in peer.served].count("initialize"), 1)

    def test_a_failed_join_is_retried_once_before_the_turn_takes_another_path(self) -> None:
        for failure in (OSError("the socket is not there yet"),
                        websocket.WebSocketException("the handshake failed on a stale socket link")):
            with self.subTest(failure=type(failure).__name__):
                attempts: list[Path] = []

                def connector(path: Path) -> remote_host.HostLine:
                    attempts.append(path)
                    if len(attempts) == 1:
                        raise failure
                    peer = SocketPeer()
                    self.peers.append(peer)
                    return peer.line

                host = build_host(connector)
                self.hosts.append(host)
                self.assertTrue(host.ready_for_message(), "the join is retried once, like a dead socket")
                self.assertEqual(len(attempts), 2)

    def test_a_join_that_fails_twice_leaves_the_host_down(self) -> None:
        def connector(_path: Path) -> remote_host.HostLine:
            raise OSError("no socket")

        host = build_host(connector)
        self.hosts.append(host)
        self.assertFalse(host.ready_for_message())
        self.assertFalse(host.running())

    def test_a_wake_uses_the_line_and_keeps_the_chat_live(self) -> None:
        peer = self.connect()
        thread_id = self.host.wake("task", {"cwd": "/share"}, [])
        self.assertEqual(thread_id, THREAD)
        chat = self.host.chat("task")
        self.assertTrue(chat.live)
        self.assertEqual(chat.thread_id, THREAD)
        self.assertIn("thread/start", [message.get("method") for message in peer.served])

    def test_the_mode_update_is_acknowledged_only_when_the_host_agrees(self) -> None:
        peer = self.connect()
        self.assertTrue(self.host.apply_settings(THREAD, READ_ONLY, {}))
        update = [message for message in peer.served if message.get("method") == "thread/settings/update"]
        self.assertEqual(update[-1]["params"], {"threadId": THREAD, **READ_ONLY})
        # The host answers an error: the update is not acknowledged.
        peer.error_replies.add("thread/settings/update")
        self.assertFalse(self.host.apply_settings(THREAD, READ_ONLY, {}))
        # A closed line cannot acknowledge either.
        self.host.close_line()
        self.assertFalse(self.host.apply_settings(THREAD, READ_ONLY, {}))


class SharedHostToolReadinessTests(SharedHostBase):
    """Tool readiness on the shared line: a wake waits for the named tool programs, and a failed one unloads."""

    def wake_with_tools(self, peer, names, status):
        result: dict[str, object] = {}

        def wake():
            try:
                result["thread_id"] = self.host.wake("task", {"cwd": "/share"}, names)
            except codex_host.HostError as exc:
                result["error"] = str(exc)

        thread = threading.Thread(target=wake, daemon=True)
        thread.start()
        deadline = time.monotonic() + 2
        while not peer.served and time.monotonic() < deadline:
            time.sleep(0.01)
        peer.notice("mcpServer/startupStatus/updated", {"name": names[0], "status": status, "threadId": THREAD})
        thread.join(5)
        return result

    def test_a_ready_tool_program_lets_the_wake_finish(self) -> None:
        peer = self.connect()
        result = self.wake_with_tools(peer, ["codex_scheduling"], "ready")
        self.assertEqual(result.get("thread_id"), THREAD)
        self.assertTrue(self.host.chat("task").live)

    def test_a_failed_tool_program_ends_the_wake_and_unloads(self) -> None:
        peer = self.connect()
        result = self.wake_with_tools(peer, ["codex_scheduling"], "failed")
        self.assertIn("tool programs failed", result.get("error", ""))
        self.assertFalse(self.host.chat("task").live)
        self.assertIn("thread/unsubscribe", [message.get("method") for message in peer.served])


class SharedHostWiringTests(unittest.TestCase):
    """The shared host loads the page's tool programs with today's setting: the same arguments and environment."""

    def test_the_shared_host_launches_with_the_pages_today_arguments_and_key(self) -> None:
        value = "x" * 40
        with patch.dict(server.os.environ, {"SUPERVISOR_TOKEN": value}), \
                patch.object(server, "read_options",
                             return_value={**server.DEFAULT_OPTIONS, "home_assistant_mcp": True}):
            wiring = server.live_host_wiring()
            args, env = wiring["args"](), wiring["env"]()
        # Today's option on: the page's Home Assistant tool program is among the host's arguments.
        self.assertIn(hass_mcp.SERVER_NAME, " ".join(args))
        # Today's key: the Supervisor's, at the Supervisor proxy; the HA_TOKEN and ha_url options do not decide.
        self.assertEqual(env["HA_TOKEN"], value)
        self.assertEqual(env["HA_URL"], "http://supervisor/core")
        # Today's option off: the shared host loads no Home Assistant server either.
        with patch.object(server, "read_options", return_value={**server.DEFAULT_OPTIONS, "home_assistant_mcp": False}):
            self.assertNotIn(hass_mcp.SERVER_NAME, " ".join(server.live_host_wiring()["args"]()))


class SharedHostRoutingTests(SharedHostBase):
    """Ownership and the join: the page's own requests and the other side's message joined into its turn are answered."""

    def test_only_the_pages_own_requests_are_answered(self) -> None:
        cases = (  # label, params, the request's id, session, answered
            ("the page's own turn", {"threadId": THREAD, "turnId": PAGE_TURN}, 7, RecordingSession(), True),
            ("the page's own turn, a text id", {"threadId": THREAD, "turnId": PAGE_TURN}, "r-7", RecordingSession(), True),
            ("another side's turn", {"threadId": THREAD, "turnId": OTHER_TURN}, 7, RecordingSession(), False),
            ("another side's turn, a text id", {"threadId": THREAD, "turnId": OTHER_TURN}, "r-7", RecordingSession(), False),
            ("no turn, a text id", {"threadId": THREAD}, "r-7", RecordingSession(), False),
            ("a helper's thread", {"threadId": CHILD}, 7, RecordingSession(children=[CHILD]), True),
            ("a thread no chat holds", {"threadId": FOREIGN, "turnId": PAGE_TURN}, 7, RecordingSession(), False),
            ("no session on the chat", {"threadId": THREAD, "turnId": PAGE_TURN}, 7, None, False),
        )
        for label, params, request_id, session, answered in cases:
            with self.subTest(label=label):
                self.setUp()
                peer = self.connect()
                if session is not None:
                    self.attach(session)
                peer.request("item/commandExecution/requestApproval", params, request_id=request_id)
                time.sleep(0.2)  # The peer's serve thread polls every few milliseconds.
                if answered:
                    self.assertEqual([message["params"] for message in session.received], [params])
                elif session is not None:
                    self.assertEqual(session.received, [])

    def test_a_resolved_notice_reaches_the_session_that_waits(self) -> None:
        peer = self.connect()
        session = RecordingSession()
        self.attach(session)
        peer.notice("serverRequest/resolved", {"threadId": THREAD, "requestId": 7})
        deadline = time.monotonic() + 2
        while not session.received and time.monotonic() < deadline:
            time.sleep(0.01)
        self.assertEqual(session.received, [{"method": "serverRequest/resolved",
                                             "params": {"threadId": THREAD, "requestId": 7}}])

    def test_notices_before_the_start_reply_wait_for_it(self) -> None:
        peer = self.connect()
        writer = Mock()
        session = approvals.AppServerSession(
            writer, lock=threading.RLock(), thread_params={"threadId": THREAD},
            turn_params={"input": [{"type": "text", "text": "hi"}]}, on_event=Mock(),
            on_approvals=lambda records: None, on_final=lambda text: None, is_active=lambda: True,
            redact=lambda text: text, owns_connection=False)
        session.start()  # Sends turn/start and remembers its request id; the turn is not identified yet.
        self.assertEqual(session.turn_id, "")
        request_id = json.loads(writer.write.call_args.args[0])["id"]
        self.attach(session)
        peer.notice("item/started", {"threadId": THREAD, "turnId": PAGE_TURN,
                                     "item": {"type": "agentMessage", "id": "i1"}})
        time.sleep(0.2)
        self.assertEqual(session.turn_id, "", "the notice waited for the reply that identifies the turn")
        peer.reply(request_id, {"turn": {"id": PAGE_TURN}})
        deadline = time.monotonic() + 5
        while not session.turn_id and time.monotonic() < deadline:
            time.sleep(0.01)
        self.assertEqual(session.turn_id, PAGE_TURN)
        # The kept notice reached the session once the reply named its turn, translated to its item.
        events = [call.args[0] for call in session.on_event.call_args_list]
        self.assertIn({"type": "item.started", "item": {"type": "agent_message", "id": "i1"}}, events)

    def test_the_saved_card_closes_and_a_late_click_gives_a_conflict(self) -> None:
        peer = self.connect()
        saved: list[list[dict]] = []
        session = approvals.AppServerSession(
            Mock(), lock=threading.RLock(), thread_params={"threadId": THREAD},
            turn_params={"input": [{"type": "text", "text": "hi"}]}, on_event=lambda event: None,
            on_approvals=saved.append, on_final=lambda text: None, is_active=lambda: True,
            redact=lambda text: text, owns_connection=False)
        session.thread_id, session.turn_id = THREAD, PAGE_TURN
        session.receive({"id": 7, "method": approvals.COMMAND_APPROVAL, "params": {
            "threadId": THREAD, "turnId": PAGE_TURN, "itemId": "item", "command": "ls", "cwd": "/homeassistant"}})
        self.assertEqual(saved[-1][-1]["status"], "pending")
        approval_id = saved[-1][-1]["approval_id"]
        # The phone settles the page's request: the notice goes through the host to the session.
        self.attach(session)
        peer.notice("serverRequest/resolved", {"threadId": THREAD, "requestId": 7})
        deadline = time.monotonic() + 5
        while saved[-1][-1]["status"] == "pending" and time.monotonic() < deadline:
            time.sleep(0.01)
        self.assertEqual(saved[-1][-1]["status"], "expired", "the card closed once the request settled")
        # A late click on the settled card is a conflict; it does not answer again.
        with self.assertRaises(LookupError) as caught:
            session.decide(approval_id, "allow")
        self.assertEqual(str(caught.exception), approvals.APPROVAL_GONE)

    def test_a_message_that_joins_the_pages_turn_appears_inside_it(self) -> None:
        cases = (  # label, params, the step reaches the page's session
            ("joins the page's turn", {"threadId": THREAD, "turnId": PAGE_TURN,
                                       "item": {"type": "agentMessage", "id": "a1"}}, True),
            ("the other side's own turn", {"threadId": THREAD, "turnId": OTHER_TURN,
                                           "item": {"type": "agentMessage", "id": "b1"}}, False),
        )
        for label, params, appears in cases:
            with self.subTest(label=label):
                self.setUp()
                peer = self.connect()
                session = approvals.AppServerSession(
                    Mock(), lock=threading.RLock(), thread_params={"threadId": THREAD},
                    turn_params={"input": [{"type": "text", "text": "hi"}]}, on_event=Mock(),
                    on_approvals=lambda records: None, on_final=lambda text: None, is_active=lambda: True,
                    redact=lambda text: text, owns_connection=False)
                # The page's turn runs; the other side's message can join it.
                session.thread_id, session.turn_id = THREAD, PAGE_TURN
                self.attach(session)
                peer.notice("item/started", params)
                time.sleep(0.2)
                step = {"type": "item.started", "item": {"type": "agent_message", "id": params["item"]["id"]}}
                events = [call.args[0] for call in session.on_event.call_args_list]
                self.assertEqual(step in events, appears)


class SharedHostDisconnectTests(SharedHostBase):
    """The disconnect and stop paths: a broken line fails the page's exchanges and joins again; a closed line stays closed."""

    def test_a_broken_line_fails_the_exchange_and_joins_again(self) -> None:
        self.connect()
        session = RecordingSession()
        self.attach(session)
        self.peers[-1].end()
        deadline = time.monotonic() + 5
        while len(self.peers) < 2 and time.monotonic() < deadline:
            time.sleep(0.01)
        self.assertEqual(len(self.peers), 2, "the page joined the socket again")
        self.assertEqual(session.failures, ["The shared connection ended before the exchange finished; the "
                                            "message may have run, so check the chat's history before sending it again."])
        self.assertEqual(self.host._crashes, [], "a broken shared line does not charge the crash budget")
        self.assertTrue(self.host.running())

    def test_a_closed_line_stays_closed_and_leaves_no_process(self) -> None:
        peer = self.connect()
        self.attach(RecordingSession())
        self.host.close_line()
        peer.end()
        time.sleep(0.2)
        self.assertEqual(len(self.peers), 1, "a line the page closed on purpose does not join again")
        self.host.leave()
        self.assertFalse(self.host.running())
        self.assertTrue(all(not chat.live for chat in self.host.chats.values()), "every chat was paused")

    def test_late_traffic_on_a_closed_line_uses_shared_rules(self) -> None:
        """Late traffic on a closed line uses shared rules: the chat is gone, so nothing reaches a session."""
        peer = self.connect()
        session = RecordingSession()
        self.attach(session)
        self.host.close_line()
        peer.end()
        self.host.leave()
        generation = self.host._generation
        # A late request of the page's own turn: the chat's session is gone, so it reaches no session.
        self.host._route({"id": 7, "method": "item/commandExecution/requestApproval",
                          "params": {"threadId": THREAD, "turnId": PAGE_TURN}}, generation)
        # A late request of the other side's turn: the shared rules leave it alone.
        self.host._route({"id": 8, "method": "item/commandExecution/requestApproval",
                          "params": {"threadId": FOREIGN, "turnId": OTHER_TURN}}, generation)
        # A late notice of the page's thread: it reaches no session either.
        self.host._route({"method": "item/started",
                          "params": {"threadId": THREAD, "turnId": PAGE_TURN}}, generation)
        self.assertEqual(session.received, [])


class SharedHostRestartTests(SharedHostBase):
    """A due restart waits for the work the host reports, in every kind of chat, before it stops gracefully."""

    def test_a_due_restart_waits_for_the_work_the_host_reports(self) -> None:
        cases = (  # label, page work, foreign work in a chat the page never opened, status, query error, restarts
            ("no work anywhere", False, False, False, "idle", False, True),
            ("the page works", True, False, False, "idle", False, False),
            ("foreign work in a subscribed chat", False, True, False, "active", False, False),
            ("foreign work in an unsubscribed chat", False, True, True, "idle", False, False),
            ("an unknown status keeps it pending", False, True, False, "something-else", False, False),
            ("a failed query keeps it pending", False, False, False, "idle", True, False),
        )
        for label, page_work, foreign_work, never_opened, status, query_error, restarts in cases:
            with self.subTest(label=label):
                self.setUp()
                peer = self.connect()
                peer.thread_status = status
                if never_opened:
                    # The page's own thread is idle; only the report of the chat the page never opened holds it.
                    peer.thread_statuses = {FOREIGN: "active"}
                peer.loaded = [FOREIGN, THREAD] if foreign_work else [FOREIGN]
                if query_error:
                    peer.error_replies.add("thread/loaded/list")
                if page_work:
                    self.attach(RecordingSession())
                elif foreign_work:
                    # The page's chat is subscribed but its session is not working.
                    self.host.chats["task"] = codex_host.Chat("task", thread_id=THREAD)
                    self.host._threads[THREAD] = "task"
                self.host.request_restart("fixture")
                self.assertFalse(self.host.ready_for_message(), "a new message waits for the restart")
                runners = {"task"} if page_work else set()
                with patch.multiple(server, live_codex=self.host, shared_handoff="restarting", shared_handoff_error="",
                                    active_task_runners=runners, running_processes={}), \
                        patch.object(server, "remote_control_supervisor") as supervisor, \
                        patch.object(server, "write_host_inputs") as written, \
                        patch.object(server, "begin_shared_handoff") as handoff:
                    supervisor.stop_keeping_choice.return_value = {"state": "off"}
                    done = server.restart_host_when_idle()
                    self.assertTrue(server.shared_handoff, "the page's messages stay in the queue")
                steps = [supervisor.stop_keeping_choice, written, supervisor.resume, handoff]
                self.assertEqual([done, *(step.called for step in steps)], [restarts] * 5, "the host itself restarts")
                self.assertEqual(self.host.running(), not restarts, "the page's line goes with the old host")

    def test_the_restart_check_reads_every_loaded_thread(self) -> None:
        peer = self.connect()
        peer.loaded = [THREAD, FOREIGN]
        peer.thread_status = "idle"
        self.assertFalse(self.host.host_reports_work())
        peer.thread_status = "active"
        self.assertTrue(self.host.host_reports_work())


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
                with patch.multiple(server, live_codex=host, shared_handoff="", shared_handoff_error="",
                                    active_task_runners=set(), running_processes={}), \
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
                        self.assertTrue(server.shared_handoff_error)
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
                        patch.object(server, "shared_handoff", ""), \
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
        self.enterContext(patch.object(server, "active_task_runners", set()))
        self.enterContext(patch.object(server, "running_processes", {}))
        self.enterContext(patch.object(server, "message_queue", []))
        self.enterContext(patch.object(server, "tasks", {}))
        self.enterContext(patch.object(server, "start_next_queued"))
        self.enterContext(patch.object(server, "schedule_shared_retry"))
        self.enterContext(patch.object(server, "shared_handoff", ""))
        self.enterContext(patch.object(server, "shared_handoff_error", ""))

    def assert_held_for_a_retry(self) -> None:
        """The messages wait for the next try; none of them starts a process beside the host."""
        self.assertEqual(server.shared_handoff, "retry")
        server.schedule_shared_retry.assert_called_once_with()
        server.start_next_queued.assert_not_called()

    def test_the_queue_waits_while_a_handoff_is_under_way(self) -> None:
        with server.lock:
            server.message_queue.append({"queue_id": "q1", "task_id": "task", "turn_id": "t", "message": "hi"})
            for handoff in ("", "holding", "connecting", "retry", "restarting", "stopping", "stop failed"):
                with self.subTest(handoff=handoff or "no handoff"):
                    server.shared_handoff = handoff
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
                server.shared_handoff = ""
                with patch.object(server, "remote_control_allowed", return_value=True), \
                        patch.object(server, "live_codex",
                                     Mock(spec=remote_host.SharedHost) if shared else Mock()), \
                        patch.object(server, "_shared_handoff"):
                    server.begin_shared_handoff(restart=restart)
                    self.assertEqual(server.shared_handoff == "holding", starts)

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
                patch.object(server, "live_codex", old):
            server.shared_handoff = "holding"
            server._shared_handoff()
            self.assertEqual(server.shared_handoff, "")
            self.assertEqual(server.shared_handoff_error, "")
            self.assertIs(server.live_codex, shared)
        server.start_next_queued.assert_called_once_with()

    def test_a_failed_join_leaves_the_message_to_retry(self) -> None:
        old = Mock()
        with patch.object(server, "remote_control_allowed", return_value=True), \
                patch.object(server, "host_state", return_value="ready"), \
                patch.object(server, "_joined_host", return_value=None), \
                patch.object(server, "live_codex", old):
            server.shared_handoff = "holding"
            server._shared_handoff()
            self.assert_held_for_a_retry()
            self.assertEqual(server.shared_handoff_error, NOT_STARTED)
        old.stop.assert_called_once()

    def test_a_host_that_is_not_ready_keeps_the_handoff_pending_then_fails_clearly(self) -> None:
        with patch.object(server, "remote_control_allowed", return_value=True), \
                patch.object(server, "host_state", return_value="starting"), \
                patch.object(remote_host, "CONNECT_SECONDS", 0.1):
            server.shared_handoff = "holding"
            server._shared_handoff()
            self.assert_held_for_a_retry()
            self.assertIn("not ready", server.shared_handoff_error)

    def test_a_busy_page_keeps_its_messages_and_retries(self) -> None:
        server.active_task_runners.add("task")
        with patch.object(server, "SHARED_HANDOFF_SECONDS", 0.1):
            server.shared_handoff = "holding"
            server._shared_handoff()
            self.assert_held_for_a_retry()
            self.assertIn("still working", server.shared_handoff_error)

    def test_begin_shared_handoff_skips_when_already_shared_or_not_allowed(self) -> None:
        with patch.object(server, "remote_control_allowed", return_value=True), \
                patch.object(server, "live_codex", Mock(spec=remote_host.SharedHost)):
            server.begin_shared_handoff()
            self.assertEqual(server.shared_handoff, "", "a chat already on the shared host does not hand off again")
        with patch.object(server, "remote_control_allowed", return_value=False), \
                patch.object(server, "live_codex", Mock()):
            server.begin_shared_handoff()
            self.assertEqual(server.shared_handoff, "", "with Remote Control off the page keeps its own process")

    def test_turn_off_closes_the_attached_line_before_the_stop(self) -> None:
        host = Mock(spec=remote_host.SharedHost)
        with patch.object(server, "live_codex", host):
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
                with patch.object(server, "live_codex", shared), patch.object(server, "make_live_codex",
                                                                              return_value=local), \
                        patch.object(server, "start_next_queued") as queued:
                    server.finish_shared_host(confirmed)
                self.assertEqual(bool(server.shared_handoff), not confirmed)
                self.assertEqual(server.shared_handoff_error, error)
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
                with patch.object(server, "CODEX_HOME", home), \
                        patch.object(server, "remote_control_allowed", return_value=allowed):
                    host = server.make_live_codex(local_only=local_only)
                try:
                    self.assertEqual(isinstance(host, remote_host.SharedHost), shared)
                finally:
                    host.close()


class DecisionToolBindingTests(SharedHostBase):
    """The decision: the page's tools belong to the thread only while the page's own turn runs, at both ends."""

    def test_the_thread_is_bound_only_while_the_pages_turn_runs(self) -> None:
        task_id = "page-turn"
        tasks = {task_id: {"task_id": task_id, "status": "running", "cancellation_requested": False}}
        self.enterContext(patch.object(server, "tasks", tasks))
        self.enterContext(patch.object(tool_threads, "CHATS", tool_threads.ChatThreads()))
        self.enterContext(patch.dict(server.verification.capabilities, {task_id: object()}))

        peer = self.connect()
        self.attach(RecordingSession(), chat_id=task_id)

        def complete(turn_id: str) -> None:
            peer.notice("turn/completed", {"threadId": THREAD, "turn": {"id": turn_id, "status": "completed"}})
            self.host.host_reports_work()  # Its reply follows the completion notice on the socket.

        cases = (
            ("before the page starts", lambda: None, None),
            ("during the page turn", lambda: server.bind_chat_thread(task_id, THREAD), task_id),
            ("after a foreign completion", lambda: complete(OTHER_TURN), task_id),
            ("after the page turn", lambda: complete(PAGE_TURN), None),
        )
        for label, transition, expected in cases:
            with self.subTest(label=label):
                transition()
                self.assertEqual(tool_threads.CHATS.task_for(THREAD), expected)
                if expected is None:
                    with self.assertRaises(ValueError):
                        server.verification.dispatch({"thread_id": THREAD})


class ChatSettingsTests(unittest.TestCase):
    """Mode choice on the page: the host's acknowledged settings update decides what the page reports as saved."""

    def setUp(self) -> None:
        self.enterContext(patch.object(server, "tasks", {}))
        self.enterContext(patch.object(server, "message_queue", []))
        self.enterContext(patch.object(server, "active_task_runners", set()))
        self.enterContext(patch.object(server, "running_processes", {}))
        self.enterContext(patch.object(server, "remember_chat_settings"))
        self.enterContext(patch.object(server, "save_task_index"))
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.object(server.store, "task_dir", return_value=root))
        self.enterContext(patch.object(server, "read_options", return_value=dict(server.DEFAULT_OPTIONS)))
        self.task_id = "shared-settings"
        server.tasks[self.task_id] = {"task_id": self.task_id, "status": "completed", "title": "A chat",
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
                server.tasks[self.task_id]["permission_mode"] = "default"
                host = Mock(spec=remote_host.SharedHost)
                host.apply_settings.return_value = acknowledged
                with patch.object(server, "live_codex", host):
                    reply = self.choose()
                self.assertEqual(reply.status_code, status)
                self.assertEqual(server.tasks[self.task_id]["permission_mode"], mode_after)
                if acknowledged:
                    host.apply_settings.assert_called_once()
                    self.assertEqual(host.apply_settings.call_args.args[:2], (THREAD, READ_ONLY))
                else:
                    self.assertEqual(reply.get_json()["error"], server.MODE_NOT_APPLIED)

    def test_a_mode_that_writes_sends_its_folders_too(self) -> None:
        server.tasks[self.task_id]["permission_mode"] = "read-only"
        host = Mock(spec=remote_host.SharedHost)
        with patch.object(server, "live_codex", host), \
                patch.object(server, "task_writable_roots", return_value=["/share"]):
            self.assertEqual(self.choose("default").status_code, 200)
        settings = host.apply_settings.call_args.args[1]
        self.assertEqual(settings["sandboxPolicy"]["type"], "workspaceWrite")
        self.assertIn("/share", settings["sandboxPolicy"]["writableRoots"])

    def test_a_message_that_starts_during_the_update_is_refused_and_not_saved(self) -> None:
        def apply(*_args) -> bool:
            # A queued message starts while the host's update is in the air.
            server.tasks[self.task_id]["status"] = "running"
            return True

        host = Mock(spec=remote_host.SharedHost)
        host.apply_settings.side_effect = apply
        with patch.object(server, "live_codex", host):
            reply = self.choose()
        host.apply_settings.assert_called_once()
        # The turn that started keeps its own policy; the page hears the refusal, not a saved mode.
        self.assertEqual(reply.status_code, 409)
        self.assertEqual(server.tasks[self.task_id]["permission_mode"], "default")

    def test_a_running_turn_keeps_its_own_policy(self) -> None:
        server.tasks[self.task_id]["status"] = "running"
        host = Mock(spec=remote_host.SharedHost)
        with patch.object(server, "live_codex", host):
            reply = self.choose()
        self.assertEqual(reply.status_code, 409)
        host.apply_settings.assert_not_called()

    def test_a_chat_on_the_worker_own_process_saves_without_the_host(self) -> None:
        with patch.object(server, "live_codex", Mock()):  # Not a SharedHost: no update to acknowledge.
            reply = self.choose()
        self.assertEqual(reply.status_code, 200)
        self.assertEqual(server.tasks[self.task_id]["permission_mode"], "read-only")

    def test_the_read_only_app_option_still_refuses_full_access(self) -> None:
        reply = self.choose("full-access")
        self.assertEqual(reply.status_code, 400)
        self.assertIn("Full access is off", reply.get_json()["error"])

    def test_a_chat_the_page_never_opened_keeps_its_remote_control_mode(self) -> None:
        # Not the page's task: no settings update is sent, and the host keeps the chat's Remote Control mode.
        host = Mock(spec=remote_host.SharedHost)
        with patch.object(server, "live_codex", host):
            reply = self.client.post("/tasks/never-opened/settings", json={"permission_mode": "read-only"},
                                     **self.page)
        self.assertEqual(reply.status_code, 404)
        host.apply_settings.assert_not_called()


if __name__ == "__main__":
    unittest.main()
