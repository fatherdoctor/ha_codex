"""The masks the worker puts on text before it leaves the worker: the log of a chat and the Share file.

The class holds the rules and takes what it uses from the worker as arguments: the app options, the worker API
token, and the data tool whose capabilities stay hidden. Each argument is a small function that reads the name in
server.py at the moment of the call, so a test that replaces a name on server reaches the masks too. The state
(the options, the token, the capabilities) stays in server.py; this module never imports it.
"""
from __future__ import annotations

import os
import re
from collections.abc import Iterator
from heapq import merge
from typing import Any, Callable

import github_access
import secret_shapes

SENSITIVE_REPLACEMENTS = [
    (re.compile(r"(?i)(authorization:\s*bearer\s+)[A-Za-z0-9._~+/=-]+"), r"\1[redacted]"),
    (re.compile(r"(?i)(api[_-]?key['\"\s:=]+)[A-Za-z0-9._~+/=-]{16,}"), r"\1[redacted]"),
    (re.compile(r"(?i)(token['\"\s:=]+)[A-Za-z0-9._~+/=-]{16,}"), r"\1[redacted]"),
]
# The marks the chat page shows in front of each kind of step, so a shared
# transcript reads like the page.
SHARE_STEP_MARKS = {
    "reasoning": "✦", "message": "❝", "command": "›", "file_change": "✎", "web_search": "⌕",
    "tool_call": "⚙", "plan": "☰", "error": "!", "outcome": "■", "notice": "…", "phase": "◦",
}
SHARE_MAX_LINES = 100_000
# The Share file is made to be sent to another person, so it gets these rules on top of redact(). They mask
# secrets that carry no "token" or "api_key" label. The cases they must hold are SHARE_MASK_CORPUS in
# tests/test_share_chat.py; add a new shape there first.
# A key is at most eight words of at most 32 letters or digits around the secret word, and a URL scheme at most
# 32 characters, so each start in a long run of words joined by "-" scans a fixed length, not the rest of the run.
# The words after the secret word are taken whole (possessive "+"): a key ends only where its run of letters,
# digits, "_" and "-" ends, so a shorter choice of words could never be followed by ":" or "=". Without it a long
# run of the secret word itself ("password-password-...") tried every split of the run into words at each start.
SHARE_SECRET_KEY = (
    r"\b(?:[A-Za-z0-9]{1,32}[_-]){0,8}(?:password|passwd|secret|pin)(?:[_-][A-Za-z0-9]{1,32}){0,8}+\b"
)
# Between a key and its value: an optional closing quote (escaped, as in JSON inside a command line), ":" or "=",
# and at most one line break, so a YAML value on the next line is masked but the next paragraph is not.
SHARE_SECRET_SEPARATOR = r"\\?[\"']?[ \t]*[:=][ \t]*(?:\r?\n[ \t]*)?"
# The inside of a quoted value ({q} is its quote): any character but the quote or a backslash, or a backslash and the
# next character, with at most one line break. With no closing quote by the end of the next line, the rule for an
# unquoted value masks the first line.
SHARE_QUOTED_BODY = r"(?:[^{q}\\\r\n]|\\.)*(?:\r?\n(?:[^{q}\\\r\n]|\\.)*)?"
SHARE_DOUBLE_QUOTED = SHARE_QUOTED_BODY.format(q='"')
SHARE_SINGLE_QUOTED = SHARE_QUOTED_BODY.format(q="'")
SHARE_SECRET_REPLACEMENTS = [
    # A JSON Web Token, such as a Home Assistant long-lived access token: three base64url parts, the first
    # starting with eyJ (the encoding of '{"').
    (re.compile(r"\beyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}"), "[redacted]"),
    # An API key of the sk- form (OpenAI, Anthropic and others).
    (re.compile(r"\bsk-[A-Za-z0-9_-]{20,}"), "[redacted]"),
    # A quoted value after a password, passwd, secret or pin key, spaces and escaped quotes (\") and all. It may hold
    # one line break, as the separator may, so a value folded over two lines is masked whole.
    (re.compile(rf"(?i)({SHARE_SECRET_KEY}{SHARE_SECRET_SEPARATOR})\"{SHARE_DOUBLE_QUOTED}\""),
     r'\1"[redacted]"'),
    (re.compile(rf"(?i)({SHARE_SECRET_KEY}{SHARE_SECRET_SEPARATOR})'{SHARE_SINGLE_QUOTED}'"),
     r"\1'[redacted]'"),
    # An unquoted value after the same keys runs to the end of its line: a password may hold spaces, ";" or "&",
    # and masking the rest of a line costs only its readability. A YAML !secret reference names a secret without
    # holding it, so it stays readable. A quoted value the rules above masked is not masked again, but an unquoted
    # value whose first word another rule masked (an sk- key, a token) is masked to the end of its line all the same.
    (re.compile(rf"(?i)({SHARE_SECRET_KEY}{SHARE_SECRET_SEPARATOR})(?!!secret\b|([\"'])\[redacted\]\2)\S[^\r\n]*"),
     r"\1[redacted]"),
    # The password inside a URL, between the user name and the at sign. The user name may be empty.
    (re.compile(r"(?i)(\b[a-z][a-z0-9+.-]{0,31}://[^\s/:@]*:)[^\s/@]+(@)"), r"\1[redacted]\2"),
]


# Adapted from parlor-room, parlor_room/masking.py, release/v0.5 (MIT).
# The copyright and permission notice is in secret_shapes.py.
def _provider_spans(text: str) -> Iterator[tuple[int, int]]:
    """Find complete values while preserving any escape or color code before them."""
    position = header_end = 0
    suffix = None
    while candidate := secret_shapes.TOKEN_RE.search(text, position):
        position = candidate.end()
        if candidate.group("jwt"):
            # Prefixes in the same base64url run share its end and suffix.
            # Cache both so repeated near misses only scan that run once.
            if position > header_end:
                header_end = position
                while part := secret_shapes.JWT_PART.match(text, header_end):
                    length = part.end() - header_end
                    header_end = part.end()
                    if length < secret_shapes.MAX_PART:
                        break
                suffix = secret_shapes.JWT_SUFFIX.match(text, header_end)
            if suffix is None or not 4 <= header_end - position <= secret_shapes.MAX_PART:
                continue
            position = suffix.end()
        # Without an edge, end(1) is -1 and the token begins at the match itself.
        yield max(candidate.start(), candidate.end(1)), position


def _mask_providers(text: str) -> str:
    """Combine overlapping matches so a shorter match cannot expose a longer one's tail."""
    github = (match.span() for match in github_access.GITHUB_TOKEN_RE.finditer(text))
    parts = []
    copied = 0
    for start, end in merge(_provider_spans(text), github):
        if start >= copied:
            parts.extend((text[copied:start], "[redacted]"))
        copied = max(copied, end)
    return "".join(parts) + text[copied:] if parts else text


class Masking:
    """The worker's masks: redact() for every text the worker writes, and the Share rules on top of it."""

    def __init__(self, read_options: Callable[[], dict[str, Any]], api_token: Callable[[], str],
                 ha_data: Callable[[], Any], known_secret_values: Callable[[dict[str, Any]], list[str]],
                 redact: Callable[[str], str]) -> None:
        """Keep the readers; each reads the name in server.py at the moment of the call.

        The two that name a moved mask (known_secret_values, redact) are kept under attribute names of their own,
        because the class holds the masks themselves as methods of those names.
        """
        self.read_options = read_options
        self.api_token = api_token
        self.ha_data = ha_data
        self.secret_values = known_secret_values
        self.base_redact = redact

    def known_secret_values(self, options: dict[str, Any]) -> list[str]:
        """Return the credentials the app itself holds, the longest first, so one that contains another is hidden whole."""
        values = {str(options.get("HA_TOKEN") or "").strip(), self.api_token().strip(),
                  *(str(os.environ.get(name) or "").strip() for name in ("HA_TOKEN", "SUPERVISOR_TOKEN", "HASSIO_TOKEN"))}
        return sorted(values - {""}, key=len, reverse=True)

    def redact(self, text: str, options: dict[str, Any] | None = None) -> str:
        """Replace the app's own credentials, tool capabilities, and values that look like keys or tokens with [redacted].

        options are the app options that a chat started with; without them the saved options are read.
        """
        # No code makes a remote control key (harc_) since 0.4.0, but chat history and logs saved by an earlier version
        # can hold one. Such a key no longer works; it is still hidden, because a shared file should not show key shapes.
        redacted = re.sub(r"harc_[A-Za-z0-9_-]{43}", "[redacted]", text)
        # 0.4.0 removed the outside agent's channel, but its token hash stays in the settings table so that a rollback to
        # 0.3 works, and a rollback makes an old token valid again. Keep hiding it until a later version deletes the hash.
        redacted = re.sub(r"cxlead_[A-Za-z0-9_-]{64}", "[redacted]", redacted)
        for value in self.secret_values(self.read_options() if options is None else options):
            redacted = redacted.replace(value, "[redacted]")
        engine = self.ha_data()
        with engine.lock:
            for value in engine.capabilities.values():
                redacted = redacted.replace(value, "[redacted]")
        for pattern, replacement in SENSITIVE_REPLACEMENTS:
            redacted = pattern.sub(replacement, redacted)
        return _mask_providers(redacted)

    def share_redact(self, text: str) -> str:
        """Mask a Share file: everything redact() masks, then the secrets of SHARE_SECRET_REPLACEMENTS."""
        redacted = self.base_redact(text)
        for pattern, replacement in SHARE_SECRET_REPLACEMENTS:
            redacted = pattern.sub(replacement, redacted)
        return redacted

    def share_step_line(self, step: dict[str, Any]) -> str:
        """Write one step as the page lists it: its mark and text, and a failed command's exit code."""
        text = str(step.get("text") or "").strip()
        if step.get("kind") == "command" and step.get("exit_code"):
            text += f" (exit {step['exit_code']})"
        # Later lines of a long step are indented so they stay under their mark.
        return f"{SHARE_STEP_MARKS.get(step.get('kind'), '•')} " + text.replace("\n", "\n  ")

    def share_transcript(self, title: str, turns: list[dict[str, Any]], steps_by_turn: dict[str, list[dict[str, Any]]]) -> str:
        """Write a chat as Markdown: each message, the steps Codex printed for it, and its answer."""
        parts = [f"# {title or 'Untitled chat'}"]
        for turn in turns:
            parts.append(f"## You · {turn.get('created_at') or ''}".rstrip(" ·"))
            if turn.get("message"):
                parts.append(str(turn["message"]).strip())
            steps = steps_by_turn.get(str(turn.get("turn_id") or ""), [])
            if steps:
                parts.append("### Steps")
                parts.append("\n".join(self.share_step_line(step) for step in steps))
            answer = [str(turn.get(key) or "").strip() for key in ("summary", "details", "question")]
            answer = [text for index, text in enumerate(answer) if text and text not in answer[:index]]
            if answer:
                parts.append("## Codex")
                parts.extend(answer)
        return "\n\n".join(parts) + "\n"
