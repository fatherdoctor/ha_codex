"""Bounded Core state reads for the worker's own tools; credentials stay in the worker.

ha_call.py, ha_data.py, ha_setup.py, name_match.py and verification.py read entity states with fetch_states, which
answers only /states or one /states/<entity> and caps the answer at 16 MiB. PRIVATE and password_state name the
entities a read must not return, a credential-like name and a password-mode text entity. The read tool and the read
socket of the old Remote Control are gone (0.6), so nothing serves these helpers over a socket any more.
"""
from __future__ import annotations
import re
from typing import Any

from core_address import TRANSPORT_TIMEOUT, get_json, ResponseTooLarge

ENTITY = re.compile(r'^[a-z_][a-z0-9_]*\.[a-z0-9_]+$')
PRIVATE = re.compile(
    r'(?:^|_)(?:pass|passwords?|passcodes?|passphrases?|codes?|usercodes?|pins?|'
    r'pincodes?|keys?|apikeys?|api_keys?|otps?|totps?|secrets?|tokens?|credentials?|pw)'
    r'\d*(?:_|$)')
ATTRIBUTES = frozenset(('friendly_name', 'unit_of_measurement', 'device_class', 'supported_features',
                       'brightness', 'color_temp', 'current_temperature', 'temperature', 'hvac_modes',
                       'supported_color_modes', 'assumed_state', 'icon'))


class ReadError(ValueError):
    """A fixed worker-authored message safe to return to the caller."""


class StateResponseTooLarge(ReadError):
    """Core's state list passed the 16 MiB cap; ask for one entity instead."""


def fetch_states(path: str, token: str, timeout: tuple[float, float] = TRANSPORT_TIMEOUT) -> Any:
    """Read /states or one /states/<entity> from Core with a 16 MiB cap; any other path is refused.

    timeout is (connect, whole read) in seconds, as core_address.get_json takes it."""
    if path != '/states' and not (path.startswith('/states/') and ENTITY.fullmatch(path[8:])):
        raise ReadError('Unsupported Core read path.')
    try:
        return get_json('http://supervisor/core/api' + path, token, 16 * 1024 * 1024, timeout)
    except ResponseTooLarge:
        raise StateResponseTooLarge('Core state response exceeds 16 MiB. Request a single entity instead.') from None


def password_state(row: dict[str, Any]) -> bool:
    """True for a text entity that is, or may be, password mode; its state is never returned."""
    attrs = row.get('attributes')
    return str(row.get('entity_id', '')).startswith(('input_text.', 'text.')) and (
        not isinstance(attrs, dict) or str(attrs.get('mode', '')).lower() == 'password')
