"""The terminal bridge, between a real werkzeug server and a small server on a UNIX socket that stands for ttyd."""
import gzip
import http.client
import os
import shutil
import socket
import sys
import tempfile
import threading
import time
from contextlib import closing
from pathlib import Path

import pytest
from flask import Flask
from werkzeug.serving import make_server

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import terminal_bridge  # noqa: E402

PAGE = gzip.compress(b"<html>terminal</html>")
SWITCH = b"HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n\r\n"
PRIVATE = ("Cookie: session=invented", "Authorization: Bearer invented", "X-Ingress-Path: /invented",
           "X-Remote-User-Name: invented", "Origin: http://invented.example")


def wait_until(condition, seconds=5):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if condition():
            return True
        time.sleep(0.01)
    return bool(condition())


def read_head(connection):
    """Read one byte at a time, so nothing after the head is taken."""
    head = b""
    while not head.endswith(b"\r\n\r\n"):
        piece = connection.recv(1)
        if not piece:
            break
        head += piece
    return head


class FakeTtyd:
    """Serve the page and the token; echo on /ws. "bye" makes it close; `flood` makes it send without end."""

    def __init__(self, path):
        self.heads = []
        self.connections = 0
        self.ended = 0  # WebSocket connections that are over.
        self.refuse = False
        self.flood = False
        self.pieces = None  # When set, the answer to a page request, sent with `pause` after each piece.
        self.pause = 0
        self.listener = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.listener.bind(path)
        self.listener.listen(16)
        threading.Thread(target=self.accept, daemon=True).start()

    def accept(self):
        while True:
            try:
                connection, _ = self.listener.accept()
            except OSError:
                return
            self.connections += 1
            threading.Thread(target=self.serve, args=(connection,), daemon=True).start()

    def serve(self, connection):
        with connection:
            head = read_head(connection)
            self.heads.append(head.decode("latin-1"))
            path = head.split(b" ")[1]
            if path != b"/ws" and self.pieces:
                try:
                    for piece in self.pieces:
                        connection.sendall(piece)
                        time.sleep(self.pause)
                except OSError:
                    pass  # The bridge hung up first.
                return
            if path != b"/ws":
                kind, extra, body = ((b"text/html", b"Content-Encoding: gzip\r\n", PAGE) if path == b"/" else
                                     (b"application/json", b"", b'{"token": ""}'))
                connection.sendall(b"HTTP/1.1 200 OK\r\nContent-Type: %s\r\n%sContent-Length: %d\r\n\r\n%s"
                                   % (kind, extra, len(body), body))
                return
            try:
                if self.refuse:
                    connection.sendall(b"HTTP/1.1 403 Forbidden\r\nContent-Length: 0\r\n\r\n")
                else:
                    connection.sendall(SWITCH)
                while self.flood:
                    connection.sendall(b"x" * 65536)
                while data := connection.recv(65536):
                    if data == b"bye":
                        connection.sendall(b"last words")
                        break
                    connection.sendall(data)
            except OSError:
                pass
            finally:
                self.ended += 1

    def close(self):
        try:
            self.listener.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass
        self.listener.close()


class Bridge:
    """The app with the bridge's two routes, and the fake ttyd behind it."""

    def __init__(self, folder):
        self.path = os.path.join(folder, "t.sock")
        self.open = True
        self.every = 60
        self.ttyd = None
        app = Flask(__name__)
        app.add_url_rule("/ws", "ws", lambda: terminal_bridge.tunnel(self.path, lambda: self.open, self.every),
                         websocket=True)
        app.add_url_rule("/page/", "page", lambda: terminal_bridge.page(self.path, ""))
        app.add_url_rule("/page/<path:name>", "name", lambda name: terminal_bridge.page(self.path, name))
        self.server = make_server("127.0.0.1", 0, app, threaded=True)
        threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True).start()

    def start_ttyd(self):
        self.ttyd = FakeTtyd(self.path)
        return self.ttyd

    def get(self, name):
        with closing(http.client.HTTPConnection("127.0.0.1", self.server.server_port, timeout=10)) as connection:
            connection.request("GET", f"/page/{name}", headers={"Accept-Encoding": "gzip", "Cookie": "a=invented"})
            answer = connection.getresponse()
            return answer.status, answer.headers, answer.read()

    def upgrade(self, *more, protocol="tty"):
        """Return the browser's connection and the head of the answer."""
        browser = socket.create_connection(("127.0.0.1", self.server.server_port), timeout=10)
        lines = ["GET /ws HTTP/1.1", "Host: app.example", "Upgrade: websocket", "Connection: Upgrade",
                 "Sec-WebSocket-Key: aW52ZW50ZWQ=", "Sec-WebSocket-Version: 13",
                 f"Sec-WebSocket-Protocol: {protocol}", "Sec-WebSocket-Extensions: permessage-deflate", *more]
        browser.sendall(("\r\n".join(lines) + "\r\n\r\n").encode("latin-1"))
        return browser, read_head(browser)

    def close(self):
        self.open = False
        self.server.shutdown()
        self.server.server_close()
        if self.ttyd:
            self.ttyd.close()


@pytest.fixture
def bridge():
    try:
        import pytest_socket
    except ImportError:
        pass
    else:  # The Home Assistant plugin blocks sockets before each test.
        pytest_socket.enable_socket()
        pytest_socket.socket_allow_hosts(["127.0.0.1"], allow_unix_socket=True)
    folder = tempfile.mkdtemp(dir="/tmp")  # A socket's path must be short.
    before = set(threading.enumerate())
    item = None
    try:
        item = Bridge(folder)
        yield item
    finally:
        if item is not None:
            item.close()
        # The servers' threads end a moment later. The Home Assistant plugin fails a test that leaves one behind.
        for thread in set(threading.enumerate()) - before:
            thread.join(timeout=10)
        shutil.rmtree(folder)


def read_to_end(browser):
    """Return all that still comes; a reset counts as the end, a timeout does not."""
    data = b""
    try:
        while piece := browser.recv(65536):
            data += piece
    except ConnectionError:
        pass
    return data


def test_bytes_go_both_ways_unchanged_after_one_101(bridge):
    bridge.start_ttyd()
    sent = os.urandom(1024 * 1024)
    browser, head = bridge.upgrade()
    with browser:
        def send():
            for start in range(0, len(sent), 10_007):
                browser.sendall(sent[start:start + 10_007])

        sender = threading.Thread(target=send)
        sender.start()
        received = b""
        while len(received) < len(sent):
            piece = browser.recv(65536)
            assert piece, "the tunnel ended too early"
            received += piece
        sender.join(5)
        browser.shutdown(socket.SHUT_WR)
        rest = read_to_end(browser)
    assert head == SWITCH
    assert received == sent
    assert rest == b""


@pytest.mark.parametrize("closer", ["browser", "ttyd"])
def test_the_end_of_one_side_ends_the_other_and_the_thread(bridge, closer):
    ttyd = bridge.start_ttyd()
    before = threading.active_count()
    browser, _ = bridge.upgrade()
    with browser:
        if closer == "browser":
            browser.close()
        else:
            browser.sendall(b"bye")
            assert read_to_end(browser) == b"last words"
    assert wait_until(lambda: ttyd.ended == 1)
    assert wait_until(lambda: threading.active_count() <= before)


@pytest.mark.parametrize("traffic", [False, True])
def test_the_tunnel_ends_when_it_may_no_longer_be_open(bridge, traffic):
    ttyd = bridge.start_ttyd()
    bridge.every = 0.1
    ttyd.flood = traffic
    browser, _ = bridge.upgrade()
    with browser:
        def read_and_forget():
            try:
                while browser.recv(65536):
                    pass
            except ConnectionError:
                pass

        reader = threading.Thread(target=read_and_forget)
        reader.start()
        time.sleep(0.4)
        assert ttyd.ended == 0 and reader.is_alive()
        bridge.open = False
        reader.join(5)
        assert not reader.is_alive()
    assert wait_until(lambda: ttyd.ended == 1)


def test_ttyd_sees_only_the_headers_of_the_upgrade(bridge):
    ttyd = bridge.start_ttyd()
    browser, _ = bridge.upgrade(*PRIVATE)
    browser.close()
    bridge.get("")
    upgrade, page = ttyd.heads
    names = {line.split(":")[0].lower() for line in upgrade.splitlines()[1:] if line}
    assert names == {"host", "upgrade", "connection", "sec-websocket-key", "sec-websocket-version",
                     "sec-websocket-protocol", "sec-websocket-extensions"}
    assert "invented" not in upgrade + page


def test_a_control_character_in_a_header_is_refused(bridge):
    ttyd = bridge.start_ttyd()
    browser, head = bridge.upgrade(protocol="tty\x01x")
    browser.close()
    assert head.split(b" ")[1] == b"400"
    assert ttyd.connections == 0


@pytest.mark.parametrize("name, status, kind, encoding, body", [
    ("", 200, "text/html", "gzip", PAGE),
    ("token", 200, "application/json", None, b'{"token": ""}'),
    ("x", 404, "application/json", None, None),
    ("../ws", 404, "application/json", None, None),
])
def test_only_the_page_and_the_token_are_passed_on(bridge, name, status, kind, encoding, body):
    ttyd = bridge.start_ttyd()
    answer_status, headers, answer = bridge.get(name)
    assert (answer_status, headers.get_content_type(), headers["Content-Encoding"]) == (status, kind, encoding)
    assert headers["Cache-Control"] == "no-store"
    if body is None:
        assert ttyd.connections == 0
    else:
        assert answer == body
        assert "Accept-Encoding: gzip" in ttyd.heads[0]


@pytest.mark.parametrize("extra, status", [(0, 200), (1, 502)])
def test_a_page_of_more_than_4_mb_is_not_passed_on(bridge, extra, status):
    ttyd = bridge.start_ttyd()
    size = 4 * 1024 * 1024 + extra
    ttyd.pieces = [b"HTTP/1.1 200 OK\r\nContent-Length: %d\r\n\r\n" % size, bytes(size)]
    answer_status, _, body = bridge.get("")
    assert answer_status == status
    if status == 200:
        assert len(body) == size


def test_the_time_limit_is_for_the_whole_page(bridge, monkeypatch):
    monkeypatch.setattr(terminal_bridge, "ANSWER_SECONDS", 0.5)
    ttyd = bridge.start_ttyd()
    ttyd.pieces = [b"HTTP/1.1 200 OK\r\nContent-Length: 20\r\n\r\n", *[b"x"] * 20]
    ttyd.pause = 0.1  # Each read is in time; the whole page is not.
    assert bridge.get("")[0] == 502


def test_without_ttyd_both_answer_502_and_the_server_goes_on(bridge):
    assert bridge.get("")[0] == 502
    browser, head = bridge.upgrade()
    browser.close()
    assert head.split(b" ")[1] == b"502"
    bridge.start_ttyd()
    assert bridge.get("")[0] == 200


def test_an_upgrade_that_ttyd_refuses_opens_no_tunnel(bridge):
    ttyd = bridge.start_ttyd()
    ttyd.refuse = True
    browser, head = bridge.upgrade()
    browser.close()
    assert head.split(b" ")[1] == b"502"
    assert wait_until(lambda: ttyd.ended == 1)


def test_the_ninth_tunnel_is_refused_until_one_ends(bridge):
    ttyd = bridge.start_ttyd()
    browsers = []
    try:
        for _ in range(8):
            browser, head = bridge.upgrade()
            browsers.append(browser)
            assert head == SWITCH
        browser, head = bridge.upgrade()
        browsers.append(browser)
        assert head.split(b" ")[1] == b"503"
        assert ttyd.connections == 8
        browsers[0].close()

        def one_more():
            browser, head = bridge.upgrade()
            browsers.append(browser)
            return head == SWITCH

        assert wait_until(one_more)
    finally:
        for browser in browsers:
            browser.close()
    assert wait_until(lambda: ttyd.ended == 9)


def test_a_browser_that_takes_nothing_loses_its_tunnel(bridge, monkeypatch):
    monkeypatch.setattr(terminal_bridge, "SEND_SECONDS", 0.5)
    ttyd = bridge.start_ttyd()
    ttyd.flood = True
    browser, _ = bridge.upgrade()
    with browser:
        assert bridge.get("token")[0] == 200
        assert wait_until(lambda: ttyd.ended == 1, 10)
