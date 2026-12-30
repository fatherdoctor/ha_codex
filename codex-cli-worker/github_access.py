"""The add-on's GitHub sign-in: the connection decisions, the page's routes and the state, and the socket Codex asks.

The device sign-in, the HTTP wrapper and the private store are in github_signin.py, the reading of what a sign-in
reaches in github_inspect.py, and the checked git operations in github_runner.py; this module imports all three by
name. The stored credential stays in /data/github (0700, files 0600). Codex never reads it: the folder is masked in
every sandbox (codex-bwrap), and Codex reaches GitHub only through the tools of github_mcp.py, which ask the worker over
a local socket. The worker runs git itself with an askpass helper, so the token is never in an argument list, an
environment, a remote URL or a log. Every push runs the bundled push guard first.

Nothing here runs a model. Only state names and HTTP status codes are logged, never a response body.
"""
from __future__ import annotations

import copy
import importlib.util
import json
import os
import re
import socketserver
import subprocess  # noqa: F401  (read through this module by the tests; git itself runs in github_runner.py)
import threading
import time
from dataclasses import dataclass
from datetime import datetime, timedelta
from functools import wraps
from pathlib import Path
from typing import Any, Callable

import github_local
import github_options
from github_access_parts import (  # noqa: F401
    BAD_STATES, KEPT_STATES, NEAR_EXPIRY_DAYS, OPERATIONS, READ_ONLY_OPERATIONS, READS, STATE_WORDS,
    USABLE_STATES, WRITES, WorkerPage, can_accept, judge, lost_names, next_step, picked_repositories, register,
    stored_repositories, usable_repositories, watched_repositories, working_repositories, writable_names,
)
# What the sign-in reaches now. The service calls inspect_access by its name in this module, where the tests replace
# it. github_api.py and the tests read API here, and the tests configure_url; the access words are kept beside them.
from github_inspect import (API, NO_REPO_SCOPE, NOT_TESTED, READ_AND_WRITE, READ_ONLY,  # noqa: F401
                            access_word, add_repositories_url, configure_url, inspect_access, same_account,
                            token_type, with_pushes)
# The checked git operations. server.py reads GITHUB_TOKEN_RE through this module, github_api.py reads REPLY_LIMIT and
# valid_branch, and the tests read the paths, valid_folder, redact_token and _plain_env.
from github_runner import (ASKPASS_PATH, CA_BUNDLE, CA_DIR, GIT_TIMEOUT_SECONDS, GITHUB_TOKEN_RE,  # noqa: F401
                           REPLY_LIMIT, GitRunner, _plain_env, redact_token, reply, valid_branch, valid_folder)
# The device sign-in and the private store, read by name here. github_api.py and the tests keep one copy of each
# name through this module; the grant and the two limits are used only inside github_signin.py, so they stay there.
from github_signin import (ACCESS_TOKEN_URL, DEVICE_CODE_URL, DeviceFlow, GitHubError, Http,  # noqa: F401
                           NeedsInstall, Revoked, Store, TryAgain, Unreachable, _json, iso, parse_time, utc_now,
                           valid_repository)

# The Client ID of the public GitHub App "Codex for Home Assistant". It is public by design (GitHub's device
# sign-in needs nothing else); the add-on option `github_client_id` overrides it for an owner's own App.
# "Codex for Home Assistant", registered under fatherdoctor; no client secret or private key exists.
GITHUB_CLIENT_ID = "Iv23liyct2Akj5MXK0eF"
GITHUB_CHECK_SECONDS = 3600
FAILURES_BEFORE_FAILED = 3
APP_REVOKE_URL = "https://github.com/settings/apps/authorizations"
TOKEN_REVOKE_URL = "https://github.com/settings/tokens"
TOKEN_RE = re.compile(r"^(?:github_pat_[A-Za-z0-9_]{20,255}|ghp_[A-Za-z0-9]{36,255})$")


def load_guard(path: str):
    """The push guard as a module, from its own path: in the image it is not in the folder of the worker's modules."""
    try:
        spec = importlib.util.spec_from_file_location("bundled_push_guard", path)
        guard = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(guard)
    except Exception as exc:
        raise GitHubError("The text could not be checked; nothing was sent.") from exc
    return guard


class GitHubService:
    """The sign-in's state, the routes' actions, the hourly check and the socket the GitHub tools use."""

    def __init__(self, root: Path | Callable[[], Path], *, client_id: Callable[[], str] = lambda: "", http=None,
                 fire_event: Callable[[str, dict], Any] = lambda *_: None,
                 notify: Callable[[str, str], Any] = lambda *_: None,
                 find_task: Callable[[Any], str | None] = lambda _cap: None,
                 may_write: Callable[[str], bool] = lambda _task_id: True,
                 runner: GitRunner | None = None, log: Callable[[str], Any] | None = None):
        self.store = Store(root)
        self.client_id = client_id
        self.http = http or Http()
        self.fire_event = fire_event
        self.notify = notify
        self.find_task = find_task
        self.may_write = may_write  # False while the chat's running turn has the read-only sandbox
        self.log = log or (lambda text: print(text, flush=True))
        self.lock = threading.RLock()
        self.git_lock = threading.Lock()
        self.flow: DeviceFlow | None = None
        self.flow_thread: threading.Thread | None = None
        self.last_test: dict[str, Any] | None = None
        self.failures = 0
        self.next_check = 0.0
        self.runner = runner or GitRunner(self.store.read_token, self.connected_repositories, used=self.remember_working,
                                          pushed=self.record_push,
                                          scratch=lambda: self.store.root)  # no sandbox sees this folder

    # -- state ---------------------------------------------------------------------------------------------
    def connected_repositories(self) -> list[str]:
        """The repositories git may use now, each judged on its own: the owner picked it and it takes a push.
        One added on GitHub since is usable only after Accept."""
        with self.store.lock:
            state = self.store.read_state()
            if not self.store.read_credential() or state.get("last_check", {}).get("state") not in USABLE_STATES:
                return []
            return usable_repositories(state)

    def can_work(self) -> bool:
        """Whether git may run at all; with access_changed, only while a repository is still usable."""
        state = self.current_state()
        return state in ("ok", "near_expiry") or (state == "access_changed" and bool(self.connected_repositories()))

    def cannot_work_text(self) -> str:
        """Why git may not run now. In the state failed a sign-in is stored, and only its check did not succeed."""
        if self.current_state() == "failed":
            return ("The add-on could not check the GitHub sign-in, so GitHub work waits. The sign-in is still stored. The "
                    "add-on checks it again every hour, and the owner can test it again on the add-on page.")
        return "GitHub is not connected on this box; the owner connects it on the add-on page."

    def pick(self, repository: Any) -> None:
        """The owner chose this repository with Clone or Link on the page, so Codex may use it from now on. A
        repository added on GitHub since the sign-in is not picked here: it needs Accept."""
        name = valid_repository(repository).lower()
        with self.store.lock:
            state = self.store.read_state()
            picked = picked_repositories(state)
            known = {item.lower() for item in (state.get("expected") or {}).get("repositories") or []
                     if isinstance(item, str)}
            if (not self.store.read_credential() or name in {item.lower() for item in picked}
                    or name not in known & writable_names(stored_repositories(state))):
                return
            state["picked"] = [*picked, next(repo["full_name"] for repo in stored_repositories(state)
                                             if repo["full_name"].lower() == name)]
            self.store.write_state(state)

    def _judge_stored(self, state: dict[str, Any]) -> None:
        """Judge the stored repositories again, with no request, after a pick or a push changed what they say."""
        result = judge({**state, "permission_problem": None}, state.get("expected") or {}, working_repositories(state),
                       watched=watched_repositories(state))
        state.update(permission_problem=result["problem"], missing=result["missing"], extra=result["extra"],
                     last_check={"at": iso(utc_now()), "state": result["state"], "reason": result["reason"]})

    def record_push(self, name: str, accepted: bool) -> None:
        """GitHub took or refused a push: for a fine-grained token this is what says whether it may write."""
        verdict = "write" if accepted else "read"
        with self.store.lock:
            state = self.store.read_state()
            previous = (state.get("last_check") or {}).get("state")
            pushes = state.get("pushes") or {}
            if (token_type(self.store.read_credential()) != "fine_grained" or previous not in USABLE_STATES
                    or pushes.get(name.lower()) == verdict):
                return
            state["pushes"] = {**pushes, name.lower(): verdict}
            state["repositories"] = with_pushes(stored_repositories(state), state["pushes"])
            self._judge_stored(state)
            self.store.write_state(state)
        self._announce(previous, state)

    def remember_working(self, name: str) -> None:
        """Add a repository git used through the add-on to the ones the check watches and the page shows."""
        with self.store.lock:
            state = self.store.read_state()
            if not self.store.read_credential() or name.lower() in {w.lower() for w in working_repositories(state)}:
                return
            state["working"] = [*(state.get("working") or []), name]
            self.store.write_state(state)

    def client_id_value(self) -> tuple[str, str]:
        option = (self.client_id() or "").strip()
        return (option, "option") if option else (GITHUB_CLIENT_ID, "built_in")

    def current_state(self) -> str:
        flow_obj = self.flow
        with self.store.lock:
            if not self.store.read_credential():
                flow = flow_obj.public if flow_obj else {}
                return "connecting" if flow.get("status") == "waiting_for_user" else "disconnected"
            return str(self.store.read_state().get("last_check", {}).get("state") or "ok")

    def status(self) -> dict[str, Any]:
        """The page contract: never a token, never a device code, never an email."""
        flow_obj = self.flow
        last_test_obj = self.last_test
        with self.store.lock:
            credential = self.store.read_credential()
            state = self.store.read_state() if credential else {}
        credential = credential or {}
        last = state.get("last_check") if isinstance(state.get("last_check"), dict) else None
        flow = dict(flow_obj.public) if flow_obj else {
            "status": "idle", "user_code": "", "verification_uri": "", "expires_at": None, "error": "",
        }
        if flow_obj and flow.get("status") == "waiting_for_user":
            # Seconds the code still works, by the worker's clock, so the page's countdown does not depend
            # on the phone's clock.
            flow["expires_in"] = max(0, int(flow_obj.deadline - time.monotonic()))
        if not credential:
            current = "connecting" if flow.get("status") == "waiting_for_user" else "disconnected"
            usable: list[str] = []
        else:
            current = str(state.get("last_check", {}).get("state") or "ok")
            usable = usable_repositories(state) if current in USABLE_STATES else []
        working = {name.lower() for name in working_repositories(state)}
        repositories = stored_repositories(state)
        return {
            "state": current,
            "kind": credential.get("kind"),
            "account": {"login": state["account"]["login"]} if isinstance(state.get("account"), dict)
            and state["account"].get("login") else None,
            "client_id_source": self.client_id_value()[1],
            "token_type": token_type(credential),
            # push: a push may be tried. access: the word to show, which also says when that is not tested.
            "repositories": [{"full_name": r["full_name"], "private": bool(r.get("private")), "push": bool(r.get("push")),
                              "access": access_word(r, credential.get("kind"))} for r in repositories],
            "repository_count": len(repositories),
            "repositories_capped": bool(state.get("repositories_capped")),
            "expected_repositories": list((state.get("expected") or {}).get("repositories") or []),
            "usable_repositories": usable,
            # The repositories in use on this box, which the page lists first.
            "working": [r["full_name"] for r in repositories if r["full_name"].lower() in working],
            "can_accept": can_accept(state),
            "next_step": next_step(state, credential),
            "missing": list(state.get("missing") or []),
            "extra": list(state.get("extra") or []),
            "permissions": state.get("permissions"),
            "permission_problem": state.get("permission_problem"),
            "options": github_options.describe(state, credential.get("kind"), picked_repositories(state)),
            "expires_at": state.get("expires_at"),
            "connected_at": state.get("connected_at"),
            "last_check": {"at": last.get("at"), "state": last.get("state"), "reason": last.get("reason")} if last else None,
            "last_test": dict(last_test_obj) if last_test_obj else None,
            "revoke_url": TOKEN_REVOKE_URL if credential.get("kind") == "token" else APP_REVOKE_URL,
            "add_repositories_url": add_repositories_url(state) if credential.get("kind") == "app" else "",
            "flow": flow,
        }

    def prompt_note(self) -> str:
        if not self.can_work():
            return ""
        return ("To clone, link, fetch or pull a GitHub repository use the github_git tool, and to push use the github_push "
                "tool; git has no network and no credential in your shell.\n\n")

    # -- the owner's options -------------------------------------------------------------------------------
    def set_option(self, option: Any, on: Any) -> dict[str, Any]:
        """Turn one extra power on or off. Only the page's route calls this; the tool's socket has no such operation."""
        if not isinstance(option, str) or option not in github_options.OPTIONS or not isinstance(on, bool):
            raise GitHubError("Give one option (" + ", ".join(github_options.OPTIONS) + ") and on as true or false.")
        with self.store.lock:
            if not self.store.read_credential():
                raise GitHubError("GitHub is not connected.")
            state = self.store.read_state()
            state["options"] = {**github_options.switches(state), option: on}
            self.store.write_state(state)
        self.log(f"GitHub option {option}: {'on' if on else 'off'}.")
        return self.status()

    def require(self, option: str, repository: str | None = None) -> None:
        """Refuse an option that is off or not granted, before any request goes to GitHub.

        repository: the one the work is for, whose installation then decides; the picked ones when it is not named.
        """
        with self.store.lock:
            credential = self.store.read_credential()
            state = self.store.read_state() if credential else {}
        if not github_options.switches(state)[option]:  # no page sets the switches, so this names no setting
            raise GitHubError(f"{github_options.OPTIONS[option].label} are off in this app, and its page has no control "
                              "that turns them on.")
        names = [repository] if repository else picked_repositories(state)
        refusal = github_options.refusal(option, state, (credential or {}).get("kind"), names)
        if refusal:
            raise GitHubError(refusal)

    # -- connecting ----------------------------------------------------------------------------------------
    def _stored_works(self) -> bool:
        """Whether the stored sign-in can write to a repository, by its last check."""
        return self.current_state() in KEPT_STATES and bool(writable_names(stored_repositories(self.store.read_state())))

    def _save_connection(self, kind: str, token: str, live: dict[str, Any], token_repository: str | None,
                         cancelled: threading.Event | None = None) -> None:
        """Store the sign-in, also one that can write nowhere (its state and next_step then say so), except when
        it would replace one that works, or when `cancelled` is set.

        Codex may use the repository named with the token, the ones it could use before, or the only writable
        one. With several, the owner picks: Clone and Link on the page do it (pick).
        """
        names = [repo["full_name"] for repo in live.get("repositories") or []]
        writable = writable_names(live.get("repositories") or [])
        if not writable and self._stored_works():
            self.check()  # the stored one may have died since the last check; no lock is held while GitHub answers
        if token_repository:
            token_repository = next((name for name in names if name.lower() == token_repository.lower()),
                                    token_repository)
        with self.store.lock:
            # A new sign-in keeps the repositories git already works with here, when it can write to them. The list
            # still shows the others with their own word; they do not make a sign-in that works look broken.
            before = self.store.read_state() if self.store.read_credential() else {}
            kept = [name for name in before.get("working") or [] if isinstance(name, str) and name.lower() in writable]
        if token_repository:
            picked = [token_repository]
        else:
            picked = [name for name in picked_repositories(before) if name.lower() in writable]
            if not picked and len(writable) == 1:
                picked = [name for name in names if name.lower() in writable]
        working = working_repositories({"token_repository": token_repository, "working": kept})
        result = judge(live, {"repositories": names}, working)
        now = iso(utc_now())
        state = {
            "account": live.get("account"), "client_id": self.client_id_value()[0] if kind == "app" else "",
            "installations": live.get("installations") or [], "repositories": live.get("repositories") or [],
            "permissions": live.get("permissions"), "permission_problem": result["problem"],
            "repositories_capped": bool(live.get("repositories_capped")),
            "token_repository": token_repository, "working": kept, "picked": picked, "pushes": {},
            "connected_at": now, "expires_at": live.get("expires_at"),
            "missing": result["missing"], "extra": result["extra"],
            "last_check": {"at": now, "state": result["state"], "reason": result["reason"]},
            "expected": {"repositories": names, "permissions": live.get("permissions")},
        }
        # Cancel, Connect and Disconnect hold self.lock, so none of them can come between this test and the write.
        with self.lock, self.store.lock:
            if cancelled is not None and cancelled.is_set():
                raise GitHubError("The sign-in was canceled.")
            # Read again: a check can end while the new sign-in is judged. A working sign-in stays, also one that a
            # previous version marked access_changed and one whose last check could not reach GitHub.
            credential = self.store.read_credential()
            stored = self.store.read_state() if credential else {}
            if not writable and self._stored_works():
                raise GitHubError("The new sign-in has no repository that it can read and write, so the add-on keeps "
                                  "the one it has. " + next_step(state, {"kind": kind, "token": token})
                                  + " To use the new one anyway, disconnect first with Sign out (Disconnect).")
            if same_account(stored, state):  # another account starts with every option off
                state["options"] = github_options.switches(stored)
            previous = stored.get("last_check", {}).get("state") if credential else "disconnected"
            self.store.write_credential(kind, token, live.get("expires_at"))
            try:
                self.store.write_state(state)
            except Exception:
                self.store.restore_credential(credential)  # a stored sign-in stays when a new one fails
                raise
            self.failures = 0
            if kind == "token" and self.flow and (self.flow.public.get("status") != "waiting_for_user" or self.flow.token):
                # The result of an earlier App sign-in no longer describes the connection, so the page stops showing
                # it; one that GitHub approved already must not replace this token later.
                self.flow.cancel()
                self.flow = None
        self.next_check = time.monotonic() + GITHUB_CHECK_SECONDS
        self._announce(previous or "disconnected", state)

    def _complete_app(self, token: str, cancelled: threading.Event | None = None) -> None:
        """Check and store an approved App sign-in. NeedsInstall and TryAgain may work later; any other error is final."""
        try:
            live = inspect_access(self.http, token, "app")
        except Revoked:
            raise GitHubError("GitHub refused the new sign-in.") from None
        except GitHubError as exc:
            raise TryAgain("The new sign-in could not be checked: " + str(exc)) from None
        if not live.get("repositories"):
            raise NeedsInstall("The GitHub App is not installed on any repository you can reach. Install it on "
                               "the repositories of your choice.")
        self._save_connection("app", token, live, None, cancelled)
        self.log("GitHub sign-in connected (app).")

    def connect(self) -> dict[str, Any]:
        with self.lock:
            if self.flow and self.flow.public.get("status") == "waiting_for_user":
                return self.status()
            client_id = self.client_id_value()[0]
            flow = DeviceFlow(self.http, client_id, self._complete_app)
            flow.start()
            if self.flow:  # one that waits for the App's installation; it stays when GitHub gave no new code
                self.flow.cancel()
            self.flow = flow
            self.flow_thread = threading.Thread(target=flow.run, daemon=True, name="github-device-flow")
            self.flow_thread.start()
        return self.status()

    def cancel(self) -> dict[str, Any]:
        with self.lock:
            if self.flow and self.flow.public.get("status") in ("waiting_for_user", "needs_install"):
                self.flow.cancel()
                self.flow.finish("canceled")
        return self.status()

    def paste_token(self, token: Any, repository: Any = None) -> dict[str, Any]:
        """List the repositories a classic or fine-grained token opens and optionally choose one by name."""
        repository = None if repository is None or repository == "" else valid_repository(repository)
        if not isinstance(token, str) or not TOKEN_RE.fullmatch(token.strip()):
            raise GitHubError("Paste a personal access token (it starts with github_pat_ or ghp_).")
        token = token.strip()
        try:
            live = inspect_access(self.http, token, "token", repository)
        except Revoked:
            raise GitHubError("GitHub refused this token.") from None
        except GitHubError as exc:
            raise GitHubError(str(exc)) from None
        for name, code in live["unread"].items():
            raise GitHubError(f"GitHub could not answer for {name} (HTTP {code}). Try again later.")
        self._save_connection("token", token, live, repository)
        self.log("GitHub sign-in connected (token).")
        return self.status()

    def disconnect(self) -> dict[str, Any]:
        with self.lock:
            if self.flow:
                self.flow.cancel()
                self.flow = None
            previous = self.current_state()
            self.store.clear()
            self.last_test = None
            self.failures = 0
        if previous not in ("disconnected", "connecting"):
            self._fire(previous, {"last_check": {"state": "disconnected", "reason": "disconnected on the page"}})
        self.log("GitHub sign-in disconnected.")
        return self.status()

    def accept(self) -> dict[str, Any]:
        """F10: take the live repository set as the new baseline, only when the minimum access is there.

        Added repositories become usable; a removed or read-only repository is no longer watched.
        """
        with self.store.lock:
            state = self.store.read_state()
            repositories = stored_repositories(state)
            if self.store.read_credential() and not can_accept(state) and (
                    (state.get("last_check") or {}).get("state") == "access_changed" or state.get("extra")):
                raise GitHubError("The access is less than Contents read and write; change it on GitHub instead.")
            if not self.store.read_credential() or not can_accept(state):
                raise GitHubError("There is no access change to accept.")
            writable = writable_names(repositories)
            state["working"] = [name for name in state.get("working") or [] if name.lower() in writable]
            state["picked"] = [name for name in dict.fromkeys([*picked_repositories(state), *(state.get("extra") or [])])
                               if name.lower() in writable]
            if str(state.get("token_repository") or "").lower() not in writable:
                state["token_repository"] = None
            # A refused repository that is let go is "Not tested" again, so the owner can choose it again later.
            state["pushes"] = {name: verdict for name, verdict in (state.get("pushes") or {}).items() if name in writable}
            state["expected"] = {"repositories": [repo["full_name"] for repo in repositories],
                                 "permissions": state.get("permissions")}
            self.store.write_state(state)
        return self.check()

    # -- checking ------------------------------------------------------------------------------------------
    def check(self) -> dict[str, Any]:
        """The monitoring check: at start, hourly and on a POST to /github/check. One event and one notice per change."""
        credential = self.store.read_credential()
        self.next_check = time.monotonic() + GITHUB_CHECK_SECONDS
        if not credential:
            return self.status()
        state = self.store.read_state()
        now = utc_now()
        live: dict[str, Any] = {}
        result = None
        unreachable = False
        try:
            live = inspect_access(self.http, credential["token"], credential["kind"], state.get("token_repository"),
                                  watched_repositories(state))
        except Revoked:
            # GitHub answers 401 for both; the stored date tells an expired sign-in from a revoked one.
            expires = parse_time(state.get("expires_at") or credential.get("expires_at"))
            ended, reason = (("expired", "the sign-in has expired") if expires and expires <= now
                             else ("revoked", "GitHub refused the stored sign-in"))
            result = {"state": ended, "reason": reason, "missing": [], "extra": []}
        except Unreachable:
            unreachable = True
        except GitHubError as exc:
            result = {"state": "failed", "reason": str(exc)[:200], "missing": [], "extra": []}
        with self.lock, self.store.lock:
            if self.store.read_credential() != credential:  # a Disconnect or a new sign-in during the check wins
                return self.status()
            self.failures = self.failures + 1 if unreachable else 0
            if self.failures >= FAILURES_BEFORE_FAILED:
                result = {"state": "failed", "reason": "GitHub could not be reached or could not answer three times in a row",
                          "missing": [], "extra": []}
            # Read again: a repository git used, the owner picked or a push tested while GitHub answered stays.
            state = self.store.read_state()
            previous = str(state.get("last_check", {}).get("state") or "ok")
            if live:
                if credential.get("expires_at") and not live.get("expires_at"):
                    live["expires_at"] = credential["expires_at"]
                if live.get("unread"):  # GitHub gave no verdict on these, so what was known about them stays
                    unread = {name.lower() for name in live["unread"]}
                    live["repositories"] = sorted(
                        [*live["repositories"], *(repo for repo in stored_repositories(state)
                                                  if repo["full_name"].lower() in unread)],
                        key=lambda repo: repo["full_name"].lower())
                if token_type(credential) == "fine_grained":
                    live["repositories"] = with_pushes(live["repositories"], state.get("pushes") or {})
                if state.get("token_repository") and not isinstance(state.get("picked"), list):
                    # Older named connections hid the rest of the inventory. Keep their selection as the list expands.
                    state["picked"] = picked_repositories(state)
                    state["expected"] = {**(state.get("expected") or {}), "repositories": [
                        repo["full_name"] for repo in live["repositories"]
                    ]}
                result = judge(live, state.get("expected") or {}, working_repositories(state), now,
                               watched_repositories(state))
                for key in ("account", "installations", "repositories", "repositories_capped", "permissions", "expires_at"):
                    state[key] = live.get(key)
                state["permission_problem"] = result["problem"]
            if result is None:  # not reached, and not yet often enough to count
                state["last_check"] = {**(state.get("last_check") or {}), "at": iso(now), "reason": "unreachable"}
                self.store.write_state(state)
                return self.status()
            state.update(missing=result["missing"], extra=result["extra"],
                         last_check={"at": iso(now), "state": result["state"], "reason": result["reason"]})
            self.store.write_state(state)
        self.log(f"GitHub access check: {result['state']}.")
        self._announce(previous, state)
        return self.status()

    def _announce(self, previous: str, state: dict[str, Any]) -> None:
        current = state.get("last_check", {}).get("state")
        if current == previous:
            return
        self._fire(previous, state)
        if current in BAD_STATES:
            when = state.get("last_check", {}).get("at") or ""
            self.notify("GitHub sign-in", f"GitHub sign-in on the Codex add-on: {STATE_WORDS.get(current, current)} "
                        f"since {when}. Open the Codex page > Settings > Accounts and connections > GitHub.")

    def _fire(self, previous: str, state: dict[str, Any]) -> None:
        last = state.get("last_check") or {}
        account = state.get("account") if isinstance(state.get("account"), dict) else {}
        try:
            self.fire_event("codex_cli_github_access", {
                "state": last.get("state"), "previous_state": previous, "reason": last.get("reason") or "",
                "account": account.get("login") or "", "missing": list(state.get("missing") or []),
                "extra": list(state.get("extra") or []), "permission_problem": state.get("permission_problem"),
                "expires_at": state.get("expires_at"), "addon": "codex_cli_worker", "source": "worker"})
        except Exception:
            self.log("Could not fire the GitHub access event.")

    def read_test(self) -> dict[str, Any]:
        """GET /repos/{owner}/{repo} for each repository the owner picked, 10 seconds in all."""
        credential = self.store.read_credential()
        if not credential:
            raise GitHubError("GitHub is not connected.")
        state = self.store.read_state()
        picked = {name.lower() for name in picked_repositories(state)}
        names = [repo["full_name"] for repo in stored_repositories(state) if repo["full_name"].lower() in picked]
        started, good, failure = time.monotonic(), 0, ""
        for name in names:
            if time.monotonic() - started > 10:
                failure = failure or "the test ran out of time"
                break
            try:
                response = self.http.get(f"{API}/repos/{name}", credential["token"])
            except Exception:
                failure = failure or f"GitHub could not be reached for {name}"
                continue
            if response.status_code == 200:
                good += 1
            else:
                failure = failure or f"GitHub did not return {name} (HTTP {response.status_code})"
        ok = bool(names) and not failure
        text = (f"Read OK: {good} repositor{'y' if good == 1 else 'ies'}." if ok
                else "Read failed: " + (failure or "no repository is chosen") + ". Look at the repositories listed on the card to see "
                "which ones the sign-in reaches, or try again later.")
        self.last_test = {"at": iso(utc_now()), "ok": ok, "text": text}
        return self.status()

    def tick(self) -> None:
        if time.monotonic() >= self.next_check and self.store.read_credential():
            self.check()

    def loop(self, stop: threading.Event | None = None) -> None:
        stop = stop or threading.Event()
        self.next_check = 0.0
        while not stop.is_set():
            try:
                self.tick()
            except Exception:
                self.log("GitHub access check failed to run.")
            stop.wait(60)

    # -- the GitHub tools ----------------------------------------------------------------------------------
    def offered_operations(self) -> list[str]:
        """The operations the tools list: the ones that need no switch, and the ones whose switch is on."""
        with self.store.lock:
            on = github_options.switches(self.store.read_state() if self.store.read_credential() else {})
        needs = {name: option for name, (option, _) in {**READS, **WRITES}.items()}
        return [name for name in OPERATIONS if name not in needs or on[needs[name]]]

    def read_only_text(self) -> str:
        """Why a turn may not write: the app option "Sandbox mode" (codex_sandbox), or else the chat's own mode. The
        app's options file is beside the sign-in's folder; one that cannot be read names the chat's mode."""
        options = self.store._read(self.store.root.parent / "options.json") or {}
        if options.get("codex_sandbox") == "read-only":
            return ('The app option "Sandbox mode" is read-only, so a chat in Ask for approval or Approve for me cannot do '
                    "this. The owner can set it to workspace-write on the app's Configuration tab and restart the app. A "
                    "chat that is Read only itself must also be switched to Ask for approval.")
        return "This chat is Read only. Switch it to Ask for approval to do this."

    def dispatch(self, payload: Any) -> dict[str, Any]:
        if payload == {"list": "operations"}:  # the tool's program asks this before a chat's exchange, so no thread id
            return {"ok": True, "operations": self.offered_operations()}
        if not isinstance(payload, dict) or set(payload) != {"operation", "arguments", "thread_id"}:
            raise GitHubError("A GitHub request needs exactly operation, arguments and thread_id.")
        task_id = self.find_task(payload["thread_id"])
        if not task_id:
            raise GitHubError("This exchange has ended.")
        operation, args = payload["operation"], payload["arguments"]
        if operation not in OPERATIONS:
            raise GitHubError("The operations are " + ", ".join(self.offered_operations()) + ".")
        if operation not in READ_ONLY_OPERATIONS and not self.may_write(task_id):
            return reply(False, self.read_only_text())
        api = {name: takes for name, (_, takes) in {**READS, **WRITES}.items()}
        allowed = {"repos": set(), "fetch": {"path"}, "pull": {"path", "branch"},
                   "push": {"path", "branch", "repository"}, "clone": {"repository", "folder"}, "link": {"repository", "path"}, **api,
                   "pr_open": {*api["pr_open"], "draft"}}[operation]
        required = {"repos": set(), "clone": {"repository"}, "link": {"repository", "path"},
                    **api}.get(operation, {"path"})
        if not isinstance(args, dict) or set(args) - allowed or required - set(args):
            raise GitHubError(f"{operation} takes " + (", ".join(sorted(allowed)) or "no arguments") + ".")
        if not self.can_work():
            return reply(False, self.cannot_work_text())
        if operation == "repos":
            status, usable = self.status(), {name.lower() for name in self.connected_repositories()}
            return reply(True, json.dumps({"account": (status["account"] or {}).get("login"), "repositories": [
                repo for repo in status["repositories"] if repo["full_name"].lower() in usable]}))
        if operation in api:
            return self.ask_api(operation, args)
        if operation in ("clone", "link"):
            return self.local(operation, args)
        if not self.git_lock.acquire(blocking=False):
            return reply(False, "Another GitHub operation is running; try again when it ends.")
        try:
            if operation == "fetch":
                return self.runner.fetch(args["path"])
            if operation == "pull":
                return self.runner.pull(args["path"], args.get("branch"))
            return self.push_runner(args).push(args["path"], args.get("branch"))
        finally:
            self.git_lock.release()

    def push_runner(self, args: dict[str, Any]) -> GitRunner:
        """The runner for one push. With a repository, which github_push always names, it can push to that one only,
        so the push goes where the permission card said, also when the origin changes in between."""
        if "repository" not in args:
            return self.runner
        name = self.runner.connected_name(args["repository"])
        origin = self.runner.prepare(args["path"])[1]
        if origin != name:
            raise GitHubError(f"The origin of that work tree is {origin}, not {name}; nothing was pushed.")
        runner = copy.copy(self.runner)
        runner.connected = lambda: [name]
        return runner

    def ask_api(self, operation: str, args: dict[str, Any]) -> dict[str, Any]:
        """One operation of GitHub's API. It takes no git_lock, so it never waits for a push, and it changes no state
        here."""
        import github_api  # here, because github_api imports this module

        name = self.runner.connected_name(args["repository"])  # sends nothing; the switch depends on the repository
        self.require({**READS, **WRITES}[operation][0], name)
        token = self.store.read_token()
        if not token:
            raise GitHubError("GitHub is not connected on this box; the owner connects it on the add-on page.")
        values = {key: value for key, value in args.items() if key != "repository"}
        if operation in WRITES:
            guard = load_guard(self.runner.guard)
            return reply(True, github_api.WRITERS[operation](self.http, token, name, guard, **values))
        return reply(True, github_api.READERS[operation](self.http, token, name, **values))

    def local(self, operation: str, args: dict[str, Any], owner: bool = False) -> dict[str, Any]:
        """clone or link, for the tool and for the page. owner: an administrator asks on the page, which also
        picks the repository; the tool can use only a repository that is already picked."""
        if owner:
            self.pick(args.get("repository"))
        if not self.can_work():
            raise GitHubError(self.cannot_work_text())
        if not self.git_lock.acquire(blocking=False):
            return reply(False, "Another GitHub operation is running; try again when it ends.")
        try:
            if operation == "clone":
                return self.runner.clone(args.get("repository"), args.get("folder"))
            return self.runner.link(args.get("repository"), args.get("path"))
        finally:
            self.git_lock.release()

    def answer(self, raw: bytes) -> dict[str, Any]:
        if len(raw) > 65536:
            return {"ok": False, "text": "The request is larger than 64 KiB."}
        try:
            payload = json.loads(raw)
        except ValueError:
            return {"ok": False, "text": "The request is not valid JSON."}
        try:
            return self.dispatch(payload)
        except GitHubError as exc:
            return reply(False, str(exc))
        except Exception:
            return {"ok": False, "text": "The GitHub request failed."}

    def serve(self, path: Path):
        service = self

        class Handler(socketserver.StreamRequestHandler):
            def handle(self):
                self.request.settimeout(GIT_TIMEOUT_SECONDS * 2 + 30)
                result = service.answer(self.rfile.readline(65537))
                try:
                    self.wfile.write(json.dumps(result).encode() + b"\n")
                except OSError:
                    pass

        Path(path).unlink(missing_ok=True)
        server = socketserver.ThreadingUnixStreamServer(str(path), Handler)
        server.daemon_threads = True
        os.chmod(path, 0o600)
        threading.Thread(target=server.serve_forever, daemon=True, name="github-socket").start()
        return server


def find_task_by_thread(ha_data, thread_id: Any) -> str | None:
    """The chat whose running exchange the thread id names, the same check the scheduling tools use."""
    return ha_data.exchange_for(thread_id)[0]
