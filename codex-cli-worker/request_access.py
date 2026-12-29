"""The checks at the door of the worker: the API token on a route, the Ingress boundary, and the Home Assistant
administrator behind a page request.

The class holds the checks and takes what it uses from the worker as arguments: the proxy address, the two tokens,
the administrator cache with its lock and how long an answer stays in it, the user look-up, the Ingress check, the
integration state and the clock. Each argument is a small function that reads the name in
server.py at the moment of the call, so a test that replaces a name on server reaches the checks too. The state
(the cache, the lock, the integration state) stays in server.py; this module never imports it.
"""
from __future__ import annotations

import hmac
from functools import wraps
from typing import Any, Callable

from flask import jsonify, request

import ha_client

UNVERIFIED_ACCOUNT = "Home Assistant could not verify your account. Reopen Codex through Home Assistant, then try again."


class RequestAccess:
    """The door checks of the worker: require_auth and require_ingress wrap a route, ingress_admin names the person."""

    def __init__(self, ingress_proxy_ip: Callable[[], str], api_token: Callable[[], str],
                 ha_token: Callable[[], str],
                 admin_cache: Callable[[], dict[str, tuple[float, dict[str, str]]]],
                 admin_cache_lock: Callable[[], Any],
                 lookup_ha_users: Callable[[], list[dict[str, Any]]],
                 is_ingress_request: Callable[[], bool],
                 integration_state: Callable[[], dict[str, Any]],
                 admin_cache_seconds: Callable[[], int],
                 monotonic: Callable[[], float]) -> None:
        """Keep the readers; each reads the name in server.py at the moment of the call.

        The two callables that name a moved check (lookup_ha_users, is_ingress_request) are kept under their own
        attribute names, because the class holds the checks themselves as methods of those names.
        """
        self.ingress_proxy_ip = ingress_proxy_ip
        self.api_token = api_token
        self.ha_token = ha_token
        self.admin_cache = admin_cache
        self.admin_cache_lock = admin_cache_lock
        self.ha_users = lookup_ha_users
        self.ingress = is_ingress_request
        self.integration_state = integration_state
        self.admin_cache_seconds = admin_cache_seconds
        self.monotonic = monotonic

    def require_auth(self, func):
        """Make a route require the worker API token, except for requests that come through Home Assistant Ingress."""
        @wraps(func)
        def wrapper(*args, **kwargs):
            """Run the route only for an Ingress request or one that carries the worker API token."""
            if self.ingress():
                return func(*args, **kwargs)
            expected = self.api_token()
            if not expected:
                return jsonify({"ok": False, "error": "worker API token is not available"}), 503
            supplied = request.headers.get("X-Codex-Worker-Token", "")
            auth = request.headers.get("Authorization", "")
            if auth.lower().startswith("bearer "):
                supplied = auth[7:].strip()
            if not hmac.compare_digest(supplied, expected):
                return jsonify({"ok": False, "error": "unauthorized"}), 401
            # Only the Codex integration holds the token; the web UI comes through Ingress.
            self.integration_state()["seen"] = self.monotonic()
            return func(*args, **kwargs)

        return wrapper

    def is_ingress_request(self) -> bool:
        """Return true for requests proxied through Home Assistant Ingress."""
        if not request.headers.get("X-Ingress-Path"):
            return False
        remote_addr = request.remote_addr or ""
        return remote_addr == self.ingress_proxy_ip()

    def lookup_ha_users(self) -> list[dict[str, Any]]:
        """Return Home Assistant's user list over its WebSocket API (config/auth/list); raise RuntimeError when it fails."""
        token = self.ha_token()
        if not token:
            raise RuntimeError("no Home Assistant credential")
        try:
            users = ha_client.ws(token, [{"type": "config/auth/list"}], ha_client.WsLimits(timeout=10))[0]
        except ha_client.WsError as exc:
            if exc.kind == "auth":
                raise RuntimeError("Home Assistant refused the credential") from None
            raise RuntimeError("Home Assistant did not return its user list") from None
        except Exception as exc:
            raise RuntimeError(str(exc)) from None
        if not isinstance(users, list):
            raise RuntimeError("Home Assistant did not return its user list")
        return users

    def ingress_admin(self, action: str = "answer permission requests") -> tuple[dict[str, str] | None, str]:
        """Return the Home Assistant administrator behind this Ingress request, or None and the reason it is refused.

        action names what the person tried to do, for the refusal text only; it never changes who passes.

        Ingress names the signed-in user in X-Remote-User-Id; the worker then asks
        Home Assistant whether that user is an active administrator. The worker API
        token names nobody, so it can never answer a permission request. Any lookup
        failure refuses: nothing is allowed on an identity the worker could not check.
        """
        if not self.ingress():
            return None, f"Open Codex through Home Assistant and sign in as an administrator to {action}."
        user_id = request.headers.get("X-Remote-User-Id", "").strip()
        if not user_id:
            return None, UNVERIFIED_ACCOUNT
        now = self.monotonic()
        with self.admin_cache_lock():
            cache = self.admin_cache()
            cached = cache.get(user_id)
            if cached and now - cached[0] < self.admin_cache_seconds():
                return dict(cached[1]), ""
        try:
            users = self.ha_users()
        except RuntimeError as exc:
            print(f"Could not check the Home Assistant user for a permission answer: {exc}", flush=True)
            return None, UNVERIFIED_ACCOUNT
        user = next((item for item in users if isinstance(item, dict) and item.get("id") == user_id), None)
        if (not user or not user.get("is_active") or user.get("system_generated")
                or "system-admin" not in (user.get("group_ids") or [])):
            return None, f"Only a Home Assistant administrator can {action}."
        identity = {"user_id": user_id, "name": str(user.get("name") or request.headers.get("X-Remote-User-Display-Name") or "")}
        with self.admin_cache_lock():
            self.admin_cache()[user_id] = (now, identity)
        return dict(identity), ""

    def require_ingress(self, func):
        """Let only the human Ingress UI use a route; the worker API token is refused.

        Stack it under require_auth, which answers requests with no credentials.
        """
        @wraps(func)
        def wrapper(*args, **kwargs):
            """Run the route only for an Ingress request."""
            if not self.ingress():
                return jsonify({"ok": False, "error": "Open Codex through Home Assistant to make this change."}), 403
            return func(*args, **kwargs)

        return wrapper
