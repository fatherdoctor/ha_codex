"""The permission modes: the Codex settings that each mode of a chat stands for.

The app option codex_sandbox can only narrow a mode to read-only (mode_settings). Home Assistant holds the list
of values that the option takes (config.yaml); the worker does not check it a second time.

Owner instructions live in the app's own folder, /addon_config/AGENTS.md; no house
rules ship with the app. The starter text a new install gets there (server.py: write_starter_agents_file)
is an owner file from then on, and the built-in instructions (builtin_instructions.md) are text
for Codex; neither is part of these settings.
"""

from __future__ import annotations

NEEDS_SUPPORT = "needs_support"

# The four permission modes of the ChatGPT app, with the same names. Each one is
# only the Codex settings below, passed when the worker starts Codex for a chat
# turn. The worker adds no check of its own to any of them (the
# owner's decision: "just pass the flags"). The app option codex_sandbox can narrow the sandbox of
# Default and Auto-review to read-only (mode_settings).
MODES: dict[str, dict[str, str]] = {
    "default": {"sandbox": "workspace-write", "approval_policy": "on-request", "approvals_reviewer": "user"},
    "auto-review": {"sandbox": "workspace-write", "approval_policy": "on-request",
                    "approvals_reviewer": "auto_review"},
    "read-only": {"sandbox": "read-only", "approval_policy": "on-request", "approvals_reviewer": "user"},
    "full-access": {"sandbox": "danger-full-access", "approval_policy": "never", "approvals_reviewer": "user"},
}
DEFAULT_MODE = "default"
FULL_ACCESS_MODE = "full-access"


def mode_settings(mode: str, app_sandbox: str = "workspace-write") -> dict[str, str]:
    """Return the Codex settings of one permission mode; an unknown mode gets Default's.

    The app option codex_sandbox (app_sandbox) stays the limit for every chat:
    when it is read-only, a Default or Auto-review chat runs in the read-only
    sandbox too. Full access is the owner's choice for one chat (server.py
    allows it only while the Full access switch is on) and keeps its own
    settings.
    """
    settings = dict(MODES.get(mode, MODES[DEFAULT_MODE]))
    if app_sandbox == "read-only" and settings["sandbox"] == "workspace-write":
        settings["sandbox"] = "read-only"
    return settings
