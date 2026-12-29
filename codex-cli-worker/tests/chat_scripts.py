"""The chat page's own scripts in load order, for the tests that read the page as text.

The page script is cut into several files (CX-RF-JS); a test that looks for a line, or for its absence,
reads all of them joined, so a line that moves between them does not change what the test proves. A test
that proves which file holds a name reads one file with chat_script instead.
"""
from pathlib import Path

ASSETS = Path(__file__).resolve().parents[1] / "web" / "assets"
CHAT_SCRIPTS = ("chat-core.js", "chat-connection.js", "chat-thread.js", "chat-activity.js",
                "chat-settings.js", "chat-settings_parts.js", "chat-connections.js", "chat-connections_parts.js",
                "chat-compose.js", "chat-commands.js", "chat-select.js", "chat-unread.js", "chat-shell.js")


def chat_script(name: str) -> str:
    """Return the text of one chat script, by its name in CHAT_SCRIPTS."""
    return (ASSETS / name).read_text(encoding="utf-8")


def chat_source() -> str:
    """Return the text of every chat script, joined in load order."""
    return "\n".join(chat_script(name) for name in CHAT_SCRIPTS)
