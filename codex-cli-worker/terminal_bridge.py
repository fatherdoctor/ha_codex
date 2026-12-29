"""The bridge between the app's own server and ttyd, which serves a terminal on a UNIX socket.

`page` passes on ttyd's page and its token answer; `tunnel` passes on the page's WebSocket. Both are called from a
Flask view, and both take the socket's path. This module decides nothing about who may pass: the caller did that
before the call. Neither a cookie nor any other sign-in data of the browser reaches ttyd.

`tunnel` needs a route with `websocket=True` on werkzeug's threaded server, which hands out the browser's connection
as `werkzeug.socket`. The view's thread copies the bytes, so each open tunnel holds one thread of the server.
"""

from __future__ import annotations

import http.client
import math
import re
import select
import socket
import threading
import time
from typing import Callable

from flask import Response, jsonify, request

PAGE_NAMES = ("", "token")
PAGE_LIMIT = 4 * 1024 * 1024
ANSWER_SECONDS = 5  # For a whole page, and for ttyd's answer to an upgrade.
HEAD_LIMIT = 16 * 1024
CHUNK = 64 * 1024  # The most that a tunnel holds for each direction.
SEND_SECONDS = 30
MAX_TUNNELS = 8
UPGRADE_HEADERS = ("Upgrade", "Connection", "Sec-WebSocket-Key", "Sec-WebSocket-Version", "Sec-WebSocket-Protocol",
                   "Sec-WebSocket-Extensions")
CONTROL_CHARACTER = re.compile(r"[\x00-\x1f\x7f-\x9f]")
SWITCHED = re.compile(rb"HTTP/1\.1 101[ \r]")

_places = threading.BoundedSemaphore(MAX_TUNNELS)


class _BadAnswer(Exception):
    """ttyd answered, but not with something that can be passed on."""


class _TtydSocket(socket.socket):
    """A connection to ttyd with one deadline for the whole answer, not one for each read."""

    def __init__(self, path: str):
        super().__init__(socket.AF_UNIX, socket.SOCK_STREAM)
        self.deadline = time.monotonic() + ANSWER_SECONDS
        try:
            self.use_time_left()
            self.connect(path)
        except BaseException:
            self.close()
            raise

    def use_time_left(self) -> None:
        left = self.deadline - time.monotonic()
        if left <= 0:
            raise TimeoutError("ttyd did not answer in time")
        self.settimeout(left)

    def recv_into(self, *args) -> int:
        """Read for http.client, whose every read comes through here."""
        self.use_time_left()
        return super().recv_into(*args)


class _AlreadyAnswered(Response):
    """What the view returns after a tunnel: the browser has its answer, so werkzeug must not write one.

    werkzeug takes a ConnectionError from the application as a browser that went away, and writes nothing.
    """

    def __call__(self, environ, start_response):
        raise ConnectionError("the tunnel has ended")


class _Flow:
    """One direction of a tunnel. It reads again only when the other side took all of the last piece."""

    def __init__(self, source: socket.socket, target: socket.socket, data: bytes):
        self.source = source
        self.target = target
        self.data = data
        self.waiting_since = time.monotonic()
        self.ended = False  # The source sends no more.
        self.broken = False  # The target takes no more.

    def step(self) -> None:
        """Send what is waiting, or read the next piece; do nothing when the socket is not ready."""
        try:
            if self.data:
                self.data = self.data[self.target.send(self.data):]
            else:
                self.data = self.source.recv(CHUNK)
                self.ended = not self.data
            self.waiting_since = time.monotonic()
        except BlockingIOError:
            pass
        except OSError:
            if self.data:
                self.broken = True
                self.data = b""
            else:
                self.ended = True

    def stuck(self) -> bool:
        return bool(self.data) and time.monotonic() - self.waiting_since >= SEND_SECONDS


def _error(message: str, status: int) -> Response:
    answer = jsonify({"ok": False, "error": message})
    answer.status_code = status
    answer.headers["Cache-Control"] = "no-store"
    return answer


def page(socket_path, name: str) -> Response:
    """Return ttyd's page (name "") or its token answer (name "token"); any other name is a 404."""
    if name not in PAGE_NAMES:
        return _error("not found", 404)
    encodings = request.headers.get("Accept-Encoding")
    if encodings and CONTROL_CHARACTER.search(encodings):
        return _error("bad request header", 400)
    try:
        with _TtydSocket(str(socket_path)) as ttyd:
            return _fetch(ttyd, name, encodings)
    except (OSError, http.client.HTTPException, _BadAnswer):
        return _error("the terminal does not answer", 502)


def _fetch(ttyd: _TtydSocket, name: str, encodings: str | None) -> Response:
    connection = http.client.HTTPConnection("localhost")
    connection.sock = ttyd  # Already connected, so http.client opens nothing itself.
    connection.putrequest("GET", f"/{name}", skip_accept_encoding=True)
    if encodings:
        connection.putheader("Accept-Encoding", encodings)
    connection.putheader("Connection", "close")
    connection.endheaders()
    with connection.getresponse() as reply:
        body = reply.read(PAGE_LIMIT + 1)
        if len(body) > PAGE_LIMIT or reply.length:  # length: what is still missing of the announced size.
            raise _BadAnswer
        answer = Response(body, status=reply.status)
        for header in ("Content-Type", "Content-Encoding"):
            value = reply.getheader(header)
            if value:
                answer.headers[header] = value
    answer.headers["Cache-Control"] = "no-store"
    return answer


def tunnel(socket_path, still_open: Callable[[], bool], every: float = 60) -> Response:
    """Connect the browser's WebSocket to ttyd, and return when the tunnel has ended.

    `still_open` is called every `every` seconds in the view's thread; false ends the tunnel. The view returns the
    response of this function as it is: a normal one when no tunnel was made (400, 502, 503), else an empty one.
    """
    if request.headers.get("Upgrade", "").lower() != "websocket":
        return _error("a WebSocket upgrade is needed", 400)
    if request.headers.get("Transfer-Encoding") or request.content_length:
        return _error("an upgrade has no body", 400)
    lines = ["GET /ws HTTP/1.1", "Host: localhost"]
    for header in UPGRADE_HEADERS:
        value = request.headers.get(header)
        if value is None:
            continue
        if CONTROL_CHARACTER.search(value):
            return _error("bad request header", 400)
        lines.append(f"{header}: {value}")
    head = ("\r\n".join(lines) + "\r\n\r\n").encode("latin-1")

    if not _places.acquire(blocking=False):
        return _error("too many open terminals", 503)
    try:
        try:
            ttyd = _TtydSocket(str(socket_path))
        except OSError:
            return _error("the terminal does not answer", 502)
        with ttyd:
            try:
                first = _upgrade(ttyd, head)
            except (OSError, _BadAnswer):
                return _error("the terminal does not answer", 502)
            _connect(ttyd, first, still_open, every)
        return _AlreadyAnswered()
    finally:
        _places.release()


def _upgrade(ttyd: _TtydSocket, head: bytes) -> bytes:
    """Send the upgrade request; return ttyd's 101 answer with any bytes that came right after it.

    Any other answer is refused here: ttyd would go on to read plain requests on that connection, and through an open
    tunnel the browser could write them itself, with any header.
    """
    ttyd.sendall(head)
    answer = b""
    while b"\r\n\r\n" not in answer:
        ttyd.use_time_left()
        piece = ttyd.recv(HEAD_LIMIT)
        if not piece or len(answer) > HEAD_LIMIT:
            raise _BadAnswer
        answer += piece
    if not SWITCHED.match(answer):
        raise _BadAnswer
    return answer


def _connect(ttyd: socket.socket, first: bytes, still_open: Callable[[], bool], every: float) -> None:
    """Take the browser's connection from werkzeug, copy until the tunnel ends, and hang up."""
    browser = request.environ["werkzeug.socket"]
    timeout = browser.gettimeout()
    try:
        browser.setblocking(False)
        ttyd.setblocking(False)
        # werkzeug's reader may hold bytes that came together with the request; it is not used after this.
        early = request.environ["wsgi.input"].read1(CHUNK) or b""
        _copy((_Flow(browser, ttyd, early), _Flow(ttyd, browser, first)), still_open, every)
    except ConnectionError:
        pass  # The browser went away before the first byte.
    finally:
        _hang_up(browser)
        browser.settimeout(timeout)


def _copy(flows: tuple[_Flow, _Flow], still_open: Callable[[], bool], every: float) -> None:
    """Copy both ways until one side ends and the other has its last bytes, a send is stuck, or `still_open` is false."""
    next_check = time.monotonic() + every
    while True:
        if time.monotonic() >= next_check:
            if not still_open():
                return
            next_check = time.monotonic() + every
        # Once a side has ended, only its last bytes matter.
        active = [flow for flow in flows if flow.ended] or [flow for flow in flows if not flow.broken]
        if not active or any(flow.ended and not flow.data for flow in active):
            return
        _wait(active, next_check)
        for flow in active:
            flow.step()
        if any(flow.stuck() for flow in active):
            return


def _wait(flows: list[_Flow], until: float) -> None:
    """Wait until a flow can go on, a send is stuck, or the time `until` has come."""
    events: dict[int, int] = {}
    for flow in flows:
        if flow.data:
            number, event = flow.target.fileno(), select.POLLOUT
            until = min(until, flow.waiting_since + SEND_SECONDS)
        else:
            number, event = flow.source.fileno(), select.POLLIN
        events[number] = events.get(number, 0) | event
    poller = select.poll()
    for number, event in events.items():
        poller.register(number, event)
    poller.poll(max(0, math.ceil((until - time.monotonic()) * 1000)))


def _hang_up(browser: socket.socket) -> None:
    """End the browser's connection, and throw away what it still sent.

    werkzeug keeps the connection and looks for a next request on it, so bytes of the terminal must not stay there.
    """
    try:
        browser.shutdown(socket.SHUT_RDWR)
        while browser.recv(CHUNK):
            pass
    except OSError:
        pass  # It is closed already.
