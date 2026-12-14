"""The Home Assistant actions that an unattended exchange (a scheduled run) may send without a card.

Nobody is at the page during a scheduled run, so a card before a read stalled the run until someone opened the chat
(ha_codex#345). Each listed action only answers with data: Home Assistant registers both as response-only services,
so they change no state, start no automation and reach no person. calendar.get_events returns the events of a
calendar in a time window; weather.get_forecasts returns a weather entity's forecast. An action that writes, reloads,
notifies or speaks never joins this list; every other action still waits for the owner's answer on its card
(approvals.AppServerSession._unattended_read).
"""

from __future__ import annotations

from typing import Any

UNATTENDED_READS = frozenset({"calendar.get_events", "weather.get_forecasts"})

# The fields the call tool forwards to Home Assistant (ha_call.parse_request). name makes the worker look up an
# entity first, and any other field is refused later, so neither gets past listed().
_FIELDS = frozenset({"service", "target", "data"})


def listed(arguments: Any) -> bool:
    """True when the call tool's arguments send one listed action, named exactly, with no other field."""
    return (isinstance(arguments, dict) and set(arguments) <= _FIELDS
            and isinstance(arguments.get("service"), str) and arguments["service"] in UNATTENDED_READS)
