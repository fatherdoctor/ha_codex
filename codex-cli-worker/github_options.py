"""The extra GitHub powers the owner can turn on: pull requests, issues, and reading Actions.

Each one is off until an administrator turns it on. The switches are kept in the sign-in's state under `options`. This
module only reads that state and says what it means: github_access.py stores the switches and raises the refusals.
"""
from __future__ import annotations

from typing import Any, Iterable, NamedTuple

PERMISSION_LEVELS = {"read": 1, "write": 2, "admin": 3}


class Option(NamedTuple):
    label: str  # GitHub's own name for the permission
    permission: str  # its key in an App installation's `permissions`
    level: str  # the least level the option needs


OPTIONS = {
    "pull_requests": Option("Pull requests", "pull_requests", "write"),
    "issues": Option("Issues", "issues", "write"),
    "actions_read": Option("Actions", "actions", "read"),
}


def switches(state: dict[str, Any]) -> dict[str, bool]:
    """Every option with its switch; a missing or unreadable value is off."""
    stored = state.get("options")
    stored = stored if isinstance(stored, dict) else {}
    return {name: stored.get(name) is True for name in OPTIONS}


def _permission_maps(state: dict[str, Any], repositories: Iterable[str]) -> list[dict[str, Any] | None]:
    """The permissions of the installations that hold these repositories; None for one that is not known.

    All installations count when there is no repository to go by, or when the state does not say which one holds it
    (a state from before this module, until the next check).
    """
    installations = [item for item in state.get("installations") or [] if isinstance(item, dict)]
    if len(installations) < 2:
        return [(state["permissions"] or {}) if "permissions" in state else None]
    wanted = {name.lower() for name in repositories}
    holders = {repo.get("installation") for repo in state.get("repositories") or []
               if isinstance(repo, dict) and str(repo.get("full_name")).lower() in wanted}
    if holders and holders <= {item.get("id") for item in installations}:
        installations = [item for item in installations if item.get("id") in holders]
    return [item.get("permissions") for item in installations]


def granted(name: str, state: dict[str, Any], kind: str | None, repositories: Iterable[str]) -> bool | None:
    """Whether GitHub gave the App what the option needs, for these repositories; None when that is not known.

    GitHub does not list a token's permissions, so a token is always None: its first use shows it.
    """
    if kind != "app":
        return None
    option = OPTIONS[name]
    maps = _permission_maps(state, repositories)
    known = [PERMISSION_LEVELS.get(item.get(option.permission), 0) >= PERMISSION_LEVELS[option.level]
             for item in maps if isinstance(item, dict)]
    if not all(known):
        return False
    return True if len(known) == len(maps) else None


def describe(state: dict[str, Any], kind: str | None, repositories: Iterable[str]) -> dict[str, dict[str, Any]]:
    """What the page shows for each option."""
    names = list(repositories)
    return {name: {"on": on, "granted": granted(name, state, kind, names)} for name, on in switches(state).items()}


def refusal(name: str, state: dict[str, Any], kind: str | None, repositories: Iterable[str]) -> str:
    """Why the option cannot be used now, in words for the person; "" when it can."""
    option = OPTIONS[name]
    if not switches(state)[name]:
        return f"{option.label} are off in this app, and its page has no control that turns them on."
    if granted(name, state, kind, repositories) is False:
        return (f"GitHub has not granted {option.label} ({option.level}) to the App. The owner can allow it in the "
                "App's settings on GitHub; the add-on sees it at its next check.")
    return ""
