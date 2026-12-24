"""The wait for one app-server exchange and the cleanup of the child process that serves it.

wait_for_exchange returns "finished", "timeout" or "stalled" for one exchange; stall_summary gives the plain
words of a task the stall watchdog stopped. terminate_and_reap_process and reap_approval_process end a child
and confirm its exit. server.py imports the four names for both start paths: the live process and a process
of its own.
"""
from __future__ import annotations

import subprocess
import time
from collections.abc import Callable
from typing import Any


def wait_for_exchange(
    session: Any, timeout: float, stall_seconds: float, *, poll: float = 5.0,
    clock: Callable[[], float] = time.monotonic,
) -> str:
    """Wait for an app-server exchange; return "finished", "timeout", or "stalled".

    "stalled" means Codex sent nothing for `stall_seconds` while no permission request was
    waiting for the user. A turn can hang this way after the network drops: the app-server
    never reports an error, so without this the task would sit until the full timeout.
    A stall limit of 0 turns the check off.
    """
    started = clock()
    while True:
        remaining = timeout - (clock() - started)
        if remaining <= 0:
            return "timeout"
        if session.finished.wait(timeout=min(poll, remaining)):
            return "finished"
        if stall_seconds > 0 and not session.waiting_for_user() and clock() - session.last_activity >= stall_seconds:
            return "stalled"


def stall_summary(stall_seconds: int) -> str:
    """Return the plain words for a task the stall watchdog stopped."""
    minutes = max(1, round(stall_seconds / 60))
    unit = "minute" if minutes == 1 else "minutes"
    return (f"Codex stopped responding for {minutes} {unit}, so the task was stopped. "
            "The network may have dropped. Send the request again, or continue the conversation.")


def terminate_and_reap_process(
    proc: subprocess.Popen[Any],
    *,
    terminate_timeout: float = 20,
    kill_timeout: float = 5,
) -> bool:
    """Terminate and reap a child, returning whether exit was confirmed."""
    try:
        exited = proc.poll() is not None
    except OSError:
        exited = False
    if exited:
        try:
            proc.wait(timeout=0)
        except (OSError, subprocess.TimeoutExpired):
            pass
        return True
    try:
        proc.terminate()
    except OSError:
        pass
    try:
        proc.wait(timeout=terminate_timeout)
        return True
    except (OSError, subprocess.TimeoutExpired):
        pass
    try:
        proc.kill()
    except OSError:
        pass
    try:
        proc.wait(timeout=kill_timeout)
        return True
    except (OSError, subprocess.TimeoutExpired):
        pass
    try:
        return proc.poll() is not None
    except OSError:
        return False


def reap_approval_process(proc: subprocess.Popen[Any]) -> bool:
    """Let app-server process EOF and an interrupt before falling back to termination."""
    try:
        proc.wait(timeout=5)
        return True
    except (OSError, subprocess.TimeoutExpired):
        return terminate_and_reap_process(proc)
