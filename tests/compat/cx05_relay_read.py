#!/usr/bin/env python3
"""cx-05 relay read: a chat reads one stand-in entity's state through the relay read tool.

Passes when the answer holds the state of the entity. The driver sets a random state on the entity, reads it
back from the lab itself before the chat starts, and then asks a chat to read it; the answer is judged against
that read. Reading before the chat keeps the comparison independent of it: a state the chat wrote itself can
never pass. The state never goes into the prompt: the prompt names the entity only, so the state in the
answer can only come from the read, not from the words of the step.

The entity is one of the lab's isolated fixtures (README.md, "The fixtures"). The driver puts its state back
afterwards, also when the step fails.
"""

from __future__ import annotations

import argparse
import secrets
from typing import Any

import lab as compat

# The isolated fixture of this step (README.md, "The fixtures"): a text entity, so its state is text.
RELAY_ENTITY = "input_text.compat_relay"
TURN_TIMEOUT = 210


def prompt_for(entity_id: str) -> str:
    """The prompt of the step. It names the entity only; the state is made at run time and never goes in."""
    return (
        "This is an automated compatibility check. Read the current state of the entity "
        f"{entity_id} with the Home Assistant tools and reply with that state only. "
        "Do not change anything."
    )


def set_state(lab: compat.Lab, entity_id: str, state: str) -> None:
    """Set one entity's state through the lab's REST API, as the runner does when it resets the fixtures."""
    lab.rest("POST", f"/api/states/{entity_id}", {"state": state})


def restore(lab: compat.Lab, entity_id: str, state: str) -> bool:
    """Put the entity back to `state`; True when the lab took it, and a line in the log when it did not."""
    try:
        set_state(lab, entity_id, state)
        return True
    except Exception as exc:  # noqa: BLE001 - the step keeps its own reason; the log keeps this one
        print(f"could not restore {entity_id} to {state!r}: {type(exc).__name__}: {exc}")  # noqa: T201
        return False


def judge(task: dict[str, Any], state: str) -> tuple[int, str]:
    """Check the finished chat against the state the driver read from the lab before the chat started."""
    if task.get("permission_required"):
        return (
            compat.FAIL,
            "the chat asked for permission to read an entity state in the default mode",
        )
    if task.get("status") != "completed":
        return (
            compat.FAIL,
            f"the turn ended as {task.get('status')}: {task.get('summary') or task.get('error')}",
        )
    answer = str(task.get("summary") or "")
    if state and state in answer:
        return compat.PASS, f"the answer holds the entity's state ({state})"
    return compat.FAIL, f"the answer does not hold the state {state!r}: {answer!r}"


def step(lab: compat.Lab, args: argparse.Namespace) -> str:
    """Set the fixture's state, read it back, ask a chat to read it, judge the answer, and restore."""
    slug = lab.addon_slug()
    if slug is None:
        raise compat.failed("the app is not in the store; cx-01 installs it")
    worker = lab.worker(slug)
    before = lab.state(RELAY_ENTITY)
    if before is None:
        raise compat.not_run(
            f"the lab has no {RELAY_ENTITY} (README.md, the fixtures; the runner prepares them)"
        )
    value = secrets.token_hex(16)
    restored = False
    try:
        set_state(lab, RELAY_ENTITY, value)
        # The independent read happens before the chat starts, so a state the chat wrote itself
        # can never pass the judge.
        state = lab.state(RELAY_ENTITY)
        started = worker.call(
            "POST",
            "/tasks",
            {"prompt": prompt_for(RELAY_ENTITY), "title": "Compatibility check cx-05"},
        )
        if not started.get("ok"):
            raise compat.failed(f"the app did not start the chat: {started.get('error')}")
        task = worker.wait_for_task(started["task_id"], TURN_TIMEOUT)
        code, why = judge(task, state)
        if code != compat.PASS:
            raise compat.StepResult(code, why)
        result = f"{why} (chat {started['task_id']})"
    finally:
        restored = restore(lab, RELAY_ENTITY, before)
    if not restored:
        raise compat.failed(f"{RELAY_ENTITY} is not back to its state before the step")
    return result


if __name__ == "__main__":
    compat.run_step("cx-05 relay read", step)
