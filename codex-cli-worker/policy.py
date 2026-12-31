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
# the Codex settings below, passed when the worker starts Codex for a chat turn.
# Full access uses "on-request" so a tool server's own question reaches the chat's
# question card; the worker (approvals.py) allows every other approval request in
# Full access without a card. Codex's "granular" policy object cannot do this here:
# at rust-v0.180.0 its app-server refuses it on a connection that did not ask for the
# experimental API, which this worker does not ask for. The app option codex_sandbox can narrow the sandbox
# of "default" and "auto-review" to read-only (mode_settings). The page calls the
# four, in this order: Ask for approval, Approve for me, Read only and Full access.
MODES: dict[str, dict[str, str]] = {
    "default": {"sandbox": "workspace-write", "approval_policy": "on-request", "approvals_reviewer": "user"},
    "auto-review": {"sandbox": "workspace-write", "approval_policy": "on-request",
                    "approvals_reviewer": "auto_review"},
    "read-only": {"sandbox": "read-only", "approval_policy": "on-request", "approvals_reviewer": "user"},
    "full-access": {"sandbox": "danger-full-access", "approval_policy": "on-request", "approvals_reviewer": "user"},
}
DEFAULT_MODE = "default"
FULL_ACCESS_MODE = "full-access"


def mode_settings(mode: str, app_sandbox: str = "workspace-write") -> dict[str, str]:
    """Return the Codex settings of one permission mode; an unknown mode gets those of Ask for approval.

    The app option codex_sandbox (app_sandbox) stays the limit for every chat:
    when it is read-only, a chat in Ask for approval or Approve for me runs in the
    read-only sandbox too. Full access is the owner's choice for one chat (server.py
    allows it only while the Full access switch is on) and keeps its own
    settings.
    """
    settings = dict(MODES.get(mode, MODES[DEFAULT_MODE]))
    if app_sandbox == "read-only" and settings["sandbox"] == "workspace-write":
        settings["sandbox"] = "read-only"
    return settings


def app_tool_declined(read_only_option: bool) -> str:
    """Say why a tool of a ChatGPT app was declined in the read-only sandbox, and what the person can change.

    read_only_option says that the app option codex_sandbox, "Sandbox mode" on the Configuration tab, is read-only.
    A change of the chat's mode alone does not help then.
    """
    asked = "A ChatGPT app asked to run one of its tools. "
    if read_only_option:
        return (asked + 'The app option "Sandbox mode" is read-only, so it was declined. To approve app tools one call at '
                "a time, set it to workspace-write on the app's Configuration tab and restart the app. A chat that is "
                "Read only itself must also be switched to Ask for approval.")
    return (asked + "A Read only chat changes nothing, so it was declined. Switch the chat to Ask for approval to "
            "approve app tools one call at a time.")
