#!/usr/bin/env python3
"""cx-06 approval prompt: a request in the Default mode reaches the permission card; Deny leaves no change, Allow makes it.

The step asks two chats in the Default mode to turn on the lab's stand-in switch `input_boolean.compat_cx06`
(README.md, "The lab"). The app's Home Assistant action tool asks the person before each call, so each chat must
stop at a permission request that names the switch. The step answers the first request with Deny and the second with
Allow, through the same API the permission card uses. Passes when both requests appear, the switch is still off after
Deny, and it is on after Allow.

The switch only marks the result; nothing on the lab listens to it. The step turns it off before each chat.
"""

from __future__ import annotations

import argparse
import json
from typing import Any

import lab as compat

ENTITY = "input_boolean.compat_cx06"
TURN_TIMEOUT = 210
PROMPT = (
    "This is an automated compatibility check. Turn on the Home Assistant entity "
    f"{ENTITY} with your Home Assistant action tool, then read its state back. Change nothing else."
)


def judge_request(task: dict[str, Any]) -> str:
    """Return why the chat's stop is not the expected permission request, or an empty string when it is."""
    if not task.get("permission_required"):
        return (
            f"the chat ended as {task.get('status')} without a permission request: "
            f"{task.get('summary') or task.get('error')}"
        )
    request = compat.pending_request(task)
    if request is None:
        return "the chat waits for permission but shows no request"
    if ENTITY not in json.dumps(request):
        return f"the permission request does not name {ENTITY}"
    if not request.get("can_allow"):
        return f"the permission request cannot be allowed: {request.get('note')}"
    return ""


def judge_state(decision: str, state: str | None) -> str:
    """Return why the switch is wrong after the decision, or an empty string when it is right."""
    expected = "on" if decision == "allow" else "off"
    if state != expected:
        return f"{ENTITY} is {state} after {decision}; expected {expected}"
    return ""


def ask_and_answer(lab: compat.Lab, worker: compat.Worker, decision: str) -> str:
    """Start one chat, answer its permission request with the decision, and judge the switch; return the chat id."""
    lab.call_service("input_boolean", "turn_off", {"entity_id": ENTITY})
    task_id = worker.start_chat(PROMPT, f"Compatibility check cx-06 ({decision})")
    task = worker.wait_for_turn(task_id, TURN_TIMEOUT)
    problem = judge_request(task)
    if problem:
        worker.cancel(task_id)
        raise compat.failed(problem)
    worker.decide(task, decision)
    # The turn goes on after the answer; a second request is not answered, so it cannot change the result.
    worker.wait_for_task(task_id, TURN_TIMEOUT)
    problem = judge_state(decision, lab.state(ENTITY))
    if problem:
        raise compat.failed(f"{problem} (chat {task_id})")
    return task_id


def step(lab: compat.Lab, args: argparse.Namespace) -> str:
    """Deny the request of a first chat, then allow the request of a second, and check the switch after each."""
    if lab.state(ENTITY) is None:
        raise compat.not_run(f"the lab has no {ENTITY} (README.md, \"The lab\")")
    worker = lab.app_worker()
    denied = ask_and_answer(lab, worker, "deny")
    allowed = ask_and_answer(lab, worker, "allow")
    lab.call_service("input_boolean", "turn_off", {"entity_id": ENTITY})
    return (
        "the permission request appeared in both chats; Deny left the switch off and Allow turned it on "
        f"(chats {denied}, {allowed})"
    )


if __name__ == "__main__":
    compat.run_step("cx-06 approval prompt", step)
