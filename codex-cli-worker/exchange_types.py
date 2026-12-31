"""Exchange exception and value types shared by task_records, message_run, and server."""
from __future__ import annotations

from pathlib import Path
from typing import Any, NamedTuple


class Cancelled(Exception):
    """The owner stopped the exchange. run_task ends at once and publishes nothing: the cancel route has done that."""


class LaunchRefused(Exception):
    """A step before Codex runs could not prepare the exchange; run_task records it once, with fail_task_launch."""

    def __init__(self, cause: Exception, summary: str = "Could not start the Codex CLI executable.",
                 detail_prefix: str | None = None) -> None:
        super().__init__(str(cause))
        self.cause = cause
        self.summary = summary
        self.detail_prefix = detail_prefix


class PhoneHolds(Exception):
    """The chat's thread has an active writer: the phone holds the chat. run_task records the sentence, not the error."""

    def __init__(self, cause: Exception) -> None:
        super().__init__(str(cause))
        self.cause = cause


class PreparedExchange(NamedTuple):
    """What the preflight hands to the launch and to the steps after it."""

    task_dir: Path
    final_file: Path
    prompt_file: Path
    options: dict[str, Any]
    permissions: str
    rules: str
    exchange_info_revision: str = ""
