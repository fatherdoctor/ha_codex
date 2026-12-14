#!/usr/bin/env python3
"""cx-05 relay read: a chat reads an entity state through the app's Home Assistant read tools.

The step puts a new random value in the lab's stand-in entity `input_text.compat_cx05` (README.md, "The lab"), then
asks a chat in the Default mode for that entity's state. Passes when the turn completes without a permission request,
the answer holds the value, and the entity still holds it afterwards.

The value is new for each run and is not in the prompt, so only a real read can put it in the answer. The chat has no
Home Assistant token in its shell and no network there; its read tools reach Home Assistant through the app.
"""

from __future__ import annotations

import argparse
import secrets
from typing import Any

import lab as compat

ENTITY = "input_text.compat_cx05"
TURN_TIMEOUT = 210


def judge(task: dict[str, Any], value: str, state_after: str | None) -> tuple[int, str]:
    """Check the finished chat and the entity against the pass rule."""
    if task.get("permission_required"):
        return compat.FAIL, "the chat asked for permission to read an entity state in the Default mode"
    if task.get("status") != "completed":
        return (
            compat.FAIL,
            f"the turn ended as {task.get('status')}: {task.get('summary') or task.get('error')}",
        )
    if value not in str(task.get("summary") or ""):
        return compat.FAIL, f"the answer does not hold the state of {ENTITY}"
    if state_after != value:
        return compat.FAIL, f"{ENTITY} changed during the read"
    return compat.PASS, f"the answer holds the state of {ENTITY}"


def step(lab: compat.Lab, args: argparse.Namespace) -> str:
    """Set the stand-in entity to a new value, ask a chat for its state, then judge the answer."""
    if lab.state(ENTITY) is None:
        raise compat.not_run(f"the lab has no {ENTITY} (README.md, \"The lab\")")
    worker = lab.app_worker()
    value = f"compat-{secrets.token_hex(4)}"
    lab.call_service("input_text", "set_value", {"entity_id": ENTITY, "value": value})
    prompt = (
        "This is an automated compatibility check. Read the current state of the Home Assistant entity "
        f"{ENTITY} with your Home Assistant tools and answer with that state exactly. Change nothing."
    )
    task_id = worker.start_chat(prompt, "Compatibility check cx-05")
    task = worker.wait_for_task(task_id, TURN_TIMEOUT)
    code, why = judge(task, value, lab.state(ENTITY))
    if code != compat.PASS:
        raise compat.StepResult(code, why)
    return f"{why} (chat {task_id})"


if __name__ == "__main__":
    compat.run_step("cx-05 relay read", step)
