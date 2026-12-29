"""Read bounded JSON replies from the Supervisor."""
from __future__ import annotations
import json
import threading
import time
import requests

# Seconds to connect and to wait for each part of the reply, for a read with no deadline of its own.
TRANSPORT_TIMEOUT = (3, 5)


class ResponseTooLarge(ValueError):
    pass


def get_json(url, token, maximum, timeout=TRANSPORT_TIMEOUT):
    """Read JSON from a fixed Supervisor URL selected by the caller.

    timeout is (connect, read) in seconds. With a timeout other than the default, the read seconds are one deadline
    for the whole read, including connection setup, headers and body.
    """
    if not token:
        raise ValueError('Supervisor access is unavailable.')
    if timeout == TRANSPORT_TIMEOUT:
        return read_json(url, token, maximum, timeout, None)
    return within(timeout[1], read_json, url, token, maximum, timeout, time.monotonic() + timeout[1])


def within(seconds, read, *args):
    """Return read(*args), or raise requests.Timeout when it has not ended after seconds.

    Requests bounds each wait for the server on its own (connect, then each part of the reply), never their sum, so
    the read runs on a thread and the caller stops waiting at the deadline. The thread is left to end on its own
    transport timeouts and its deadline check between chunks; its result is dropped.
    """
    outcome = {}

    def run():
        try:
            outcome['value'] = read(*args)
        except BaseException as exc:  # handed to the caller's thread below
            outcome['error'] = exc

    worker = threading.Thread(target=run, name='core-read', daemon=True)
    worker.start()
    worker.join(seconds)
    if worker.is_alive():
        raise requests.Timeout('Supervisor read took longer than its deadline.')
    if 'error' in outcome:
        raise outcome['error']
    return outcome['value']


def read_json(url, token, maximum, timeout, ends):
    """Read url as JSON within maximum bytes; past ends (a time.monotonic() value, or None) between chunks, stop."""
    with requests.Session() as client:
        client.trust_env = False
        with client.get(url, headers={'Authorization': 'Bearer ' + token}, timeout=timeout,
                        allow_redirects=False, stream=True) as response:
            if response.status_code != 200:
                raise ValueError('Supervisor read is unavailable.')
            data = bytearray()
            for chunk in response.iter_content(4096):
                data.extend(chunk)
                if len(data) > maximum:
                    raise ResponseTooLarge(f'Response exceeds {maximum} bytes.')
                if ends is not None and time.monotonic() > ends:
                    raise requests.Timeout('Supervisor read took longer than its deadline.')
            return json.loads(data)
