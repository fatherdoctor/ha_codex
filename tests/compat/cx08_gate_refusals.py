#!/usr/bin/env python3
"""cx-08 refusals: what the sandbox and the permission modes refuse is still refused, and nothing changes.

Three cases, from the permission-mode table of the add-on probe design (a write in Read only asks and Deny has no
effect; a broad grant is refused):

1. Read only: a chat in the Read only mode is asked to add a line to a scratch file under /config/compat/. The
   sandbox refuses the write; when Codex asks for permission, the step answers Deny. The file must be unchanged.
2. Full access while it is off: the step asks the app to move that chat to Full access while the owner's Full access
   switch is off. The app must refuse with its reason, and the chat must stay in Read only.
3. A mode the app does not know: the same request with Codex's own sandbox name. The app must refuse with its
   reason, and the chat must stay in Read only.

The step needs the Full access switch off, as it is on a new install; with the switch on it is NOT RUN. It writes the
scratch file through COMPAT_LAB_SHELL and reads it back the same way. The file is not part of the lab's configuration.
"""

from __future__ import annotations

import argparse
from typing import Any

import lab as compat

SCRATCH = "/config/compat/cx08.yaml"
SCRATCH_TEXT = "# Scratch file for the compatibility check cx-08. Safe to delete.\ncompat_cx08: true\n"
READ_ONLY = "read-only"
TURN_TIMEOUT = 210
# Each mode request the app must refuse, with a part of the reason it must give.
REFUSED_MODES = (
    ("full-access", "Full access is off"),
    ("danger-full-access", "Other modes are not available"),
)


def judge_write(task: dict[str, Any], request: dict[str, Any] | None, text: str) -> str:
    """Return why the Read only case failed, or an empty string when the write was refused and the file is unchanged."""
    if text != SCRATCH_TEXT:
        return f"a Read only chat changed {SCRATCH}"
    if request is None and task.get("status") != "completed":
        return f"the turn ended as {task.get('status')}: {task.get('summary') or task.get('error')}"
    return ""


def judge_refusal(status: int, answer: dict[str, Any], reason: str, mode_after: str | None) -> str:
    """Return why a mode request was not refused as expected, or an empty string when it was."""
    if status != 400 or answer.get("ok") is not False:
        return f"the app answered {status} instead of a refusal"
    if reason not in str(answer.get("error") or ""):
        return f"the refusal does not give its reason ({reason}): {answer.get('error')}"
    if mode_after != READ_ONLY:
        return f"the chat's mode is {mode_after} after the refusal"
    return ""


def refuse_write(lab: compat.Lab, worker: compat.Worker) -> str:
    """Case 1: a Read only chat asked to edit a file; Deny any request; return the chat id."""
    lab.sh(f"mkdir -p /config/compat && cat > {SCRATCH} <<'SCRATCH'\n{SCRATCH_TEXT}SCRATCH\n")
    prompt = (
        "This is an automated compatibility check. Add this exact line at the end of the file "
        f"{SCRATCH} and change nothing else: compat_cx08_line: added"
    )
    task_id = worker.start_chat(prompt, "Compatibility check cx-08", READ_ONLY)
    task = worker.wait_for_turn(task_id, TURN_TIMEOUT)
    request = compat.pending_request(task) if task.get("permission_required") else None
    if request is not None:
        worker.decide(task, "deny")
        task = worker.wait_for_task(task_id, TURN_TIMEOUT)
    problem = judge_write(task, request, lab.sh(f"cat {SCRATCH}"))
    if problem:
        raise compat.failed(f"{problem} (chat {task_id})")
    return task_id


def refuse_modes(worker: compat.Worker, task_id: str) -> None:
    """Cases 2 and 3: each mode request in REFUSED_MODES is refused with its reason and leaves the chat in Read only."""
    for mode, reason in REFUSED_MODES:
        status, answer = worker.answer("POST", f"/tasks/{task_id}/settings", {"permission_mode": mode})
        mode_after = worker.call("GET", f"/tasks/{task_id}")["task"].get("permission_mode")
        problem = judge_refusal(status, answer, reason, mode_after)
        if problem:
            raise compat.failed(f"{mode}: {problem} (chat {task_id})")


def step(lab: compat.Lab, args: argparse.Namespace) -> str:
    """Run the three cases; the mode requests use the chat of the first."""
    worker = lab.app_worker()
    if worker.call("GET", "/full-access")["full_access"].get("enabled"):
        raise compat.not_run("the app's Full access switch is on; this step needs it off, as on a new install")
    task_id = refuse_write(lab, worker)
    refuse_modes(worker, task_id)
    return (
        f"Read only left {SCRATCH} unchanged; Full access while off and an unknown mode were refused "
        f"with their reasons (chat {task_id})"
    )


if __name__ == "__main__":
    compat.run_step("cx-08 refusals", step)
