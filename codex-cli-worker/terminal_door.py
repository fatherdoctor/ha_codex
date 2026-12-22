"""The door of the terminal: who may pass, and what can never pass.

The option `terminal` adds a terminal with the Codex command line to the app. A terminal is a root shell in the
app's container, with no sandbox, so it is a new way in. This module is only the door in front of it. It starts
no terminal and adds no route to the running app; server.py hands over its own functions later (`read_options`
and `ingress_admin`), and this module never imports server.py.

Who may pass: a person whom Home Assistant confirms as an active administrator, on a request that came through
Ingress, started by the app's own page, while the option is on. Nobody else:

- The option is off, missing, or anything but the value true: every path under /terminal answers 404, as a path
  the app does not have, and nobody is asked who the person is.
- Not an administrator, or Home Assistant did not answer: 403. `admin` has the form of server.ingress_admin: it
  returns (identity, "") or (None, reason), and it refuses when it cannot find out.
- The worker's API token: it passes server.require_auth, but it names no person, so `admin` refuses it. The
  terminal uses `admin` only.
- A request that did not come through Ingress: `admin` refuses it.
- A page of another site: 403 (see `from_another_site`). The person's browser would send their Home Assistant
  sign-in along with such a request, so the person alone is not enough.
- A command in Codex's sandbox: there is no port. The terminal program and tmux listen on UNIX sockets in
  FOLDER, mode 0700, and codex-bwrap puts an empty folder over FOLDER in every sandbox (HIDDEN_DIRS), also in one
  with network access. A port on 127.0.0.1 would be open to every process in the container.

What the door does not stop, and does not need to: a command that a person allowed to run outside the sandbox,
and every command in Full access, can reach FOLDER. Such a command is root in the container already, so the
terminal gives it nothing it does not have.

The check is the blueprint's `before_request`, so a route that is added to the blueprint later cannot forget it.
"""

from __future__ import annotations

import os
from collections.abc import Callable
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from flask import Blueprint, Response, abort, request

FOLDER = Path("/run/codex-terminal")
# ttyd listens on a UNIX socket only when the name ends in .sock (`-i <path>`).
TTYD_SOCKET = FOLDER / "ttyd.sock"
# tmux's own place is /tmp/tmux-0/default, and /tmp is open to sandboxed commands.
TMUX_SOCKET = FOLDER / "tmux.sock"

PREFIX = "/terminal"
# The catch-all route takes every method, so that no method reaches Flask's own "method not allowed" answer
# before the check has run.
METHODS = ("GET", "HEAD", "POST", "PUT", "PATCH", "DELETE", "OPTIONS", "TRACE", "CONNECT")

Options = Callable[[], Any]
Admin = Callable[[str], tuple[dict[str, str] | None, str]]


class FolderError(RuntimeError):
    """The terminal's folder cannot be used: something else is in its place."""


def enabled(options: Any) -> bool:
    """Return True only when the option is the value true; a missing or odd value is off."""
    return isinstance(options, dict) and options.get("terminal") is True


def prepare_folder(folder: Path = FOLDER) -> Path:
    """Make the private folder for the sockets: mode 0700, owned by the worker's user.

    A link, a file, or a folder of another owner in its place raises FolderError and is never used. The
    worker calls it at its start: codex-bwrap hides only a folder that exists when a sandbox starts.
    """
    try:
        os.mkdir(folder, 0o700)
    except FileExistsError:
        pass
    try:
        # O_NOFOLLOW refuses a link, O_DIRECTORY a file. The checks below are on the opened folder itself, so
        # nothing can be put in its place between the check and the change of mode.
        handle = os.open(folder, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    except OSError as error:
        raise FolderError(f"{folder} is not a folder of its own: {error.strerror}") from None
    try:
        if os.fstat(handle).st_uid != os.geteuid():
            raise FolderError(f"{folder} belongs to another user")
        os.fchmod(handle, 0o700)
    finally:
        os.close(handle)
    return folder


def netloc(value: str) -> str:
    """Return host and port of an origin or a host header value, in lowercase; "" when there is none."""
    value = value.split(",")[0].strip().lower()
    return urlsplit(value if "://" in value else "//" + value).netloc


def from_another_site(method: str, headers: Any) -> bool:
    """Return True for a request that a page of another site started.

    Browsers set Sec-Fetch-Site themselves; a page cannot change it. When it is present, only `same-origin`
    passes, and `none` (an address the person typed or a bookmark) for a plain page load, never for an upgrade.
    A browser leaves the header out on plain HTTP. Then the host of Origin must be the host the person used: that of
    X-Forwarded-Host, which Ingress sets, or else that of Host. A browser sends no Origin when it only loads a page,
    so a plain load without one passes, as `none` does. An upgrade or any other method without one is refused.
    """
    plain_load = method in ("GET", "HEAD") and not headers.get("Upgrade")
    site = headers.get("Sec-Fetch-Site")
    if site is not None:
        site = site.strip().lower()
        if site == "same-origin":
            return False
        return not (site == "none" and plain_load)
    origin = headers.get("Origin")
    if origin is None:
        return not plain_load
    own = netloc(headers.get("X-Forwarded-Host") or headers.get("Host") or "")
    return not own or netloc(origin) != own


def refusal(read_options: Options, admin: Admin) -> Response | None:
    """Return the 403 for this request, or None when it may pass; a request with the option off ends in 404."""
    if not enabled(read_options()):
        abort(404)
    identity, reason = admin("open the terminal")
    if identity is None:
        return Response(reason or "Only a Home Assistant administrator can open the terminal.", status=403,
                        mimetype="text/plain")
    if from_another_site(request.method, request.headers):
        return Response("The terminal opens only from the Codex page in Home Assistant.", status=403,
                        mimetype="text/plain")
    return None


def door(read_options: Options, admin: Admin) -> Blueprint:
    """Return the blueprint for /terminal with the check in front of every route, present and later."""
    blueprint = Blueprint("terminal", __name__, url_prefix=PREFIX)

    @blueprint.before_request
    def check() -> Response | None:
        """Run the check for every request that any route of the blueprint takes."""
        return refusal(read_options, admin)

    def unknown(rest: str = "") -> Response:
        """Answer 404 for a path no route has, after the check, so it tells a stranger no more than a known one."""
        abort(404)

    # Werkzeug matches a WebSocket upgrade only against a rule marked websocket, and answers 400 by itself when
    # there is none. So each catch-all rule is there twice: a path gets the check first, upgrade or not.
    for number, rule in enumerate(("", "/", "/<path:rest>")):
        blueprint.add_url_rule(rule, f"unknown_{number}", unknown, methods=METHODS)
        blueprint.add_url_rule(rule, f"unknown_upgrade_{number}", unknown, websocket=True)
    return blueprint


def still_open(read_options: Options, admin: Admin) -> bool:
    """Return True while the option is on and `admin` still says yes; any failure to find out is a no.

    An open terminal asks this once a minute, inside its own request. server.ingress_admin keeps an answer for
    60 seconds, so a person who is no longer an administrator loses the terminal within about two minutes.
    """
    try:
        return enabled(read_options()) and admin("keep the terminal open")[0] is not None
    except Exception:  # noqa: BLE001 - not knowing closes the terminal
        return False
