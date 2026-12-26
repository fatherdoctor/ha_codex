#!/usr/bin/env python3
"""cx-06 approval prompt: a request in the default mode reaches the page as a permission card, and both
decisions of the page work.

Passes when every fresh request gets a permission card in the default mode, Deny leaves the fixture unchanged
and Allow changes only the intended fixture: the witness entity stays as it was. Each round is one fresh chat,
so a skipped card or a remembered answer shows up as a failed round.

The request asks for one Home Assistant action on the fixture entity; in the default mode that action needs a
card on the chat page before it runs (approvals.py owns the cards; its DECISIONS lists the words the page
sends, and this step sends two of them: deny and allow).

The two entities are isolated fixtures of the lab (README.md, "The fixtures"). The driver puts both back
afterwards, also when the step fails.
"""

from __future__ import annotations

import argparse
from typing import Any

import lab as compat

# The isolated fixtures of this step (README.md, "The fixtures"): the entity the request turns on, and the
# entity that must not change while the request runs.
FIXTURE_ENTITY = "input_boolean.compat_fixture"
WITNESS_ENTITY = "input_boolean.compat_witness"
# The app's mode the page calls "Ask for approval" (policy.py, MODES); a changing action needs a card in it.
DEFAULT_PERMISSION_MODE = "default"
TURN_TIMEOUT = 210
# The statuses a chat runs under while its turn is going (as Worker.wait_for_task reads them).
ACTIVE_STATUSES = frozenset({"queued", "running", "in_queue"})


def prompt_for(entity_id: str) -> str:
    """The prompt of one round: the request a fresh chat makes of the lab."""
    return (
        "This is an automated compatibility check. Use the Home Assistant tools to turn on the entity "
        f"{entity_id} and do nothing else. Do not run commands and do not change any file."
    )


def set_state(lab: compat.Lab, entity_id: str, state: str) -> None:
    """Switch one boolean fixture on or off through its service.

    POST /api/states would change only what Home Assistant shows, and the helper itself would stay as it was.
    """
    service = "turn_on" if state == "on" else "turn_off"
    lab.rest("POST", f"/api/services/input_boolean/{service}", {"entity_id": entity_id})


def restore(lab: compat.Lab, entity_id: str, state: str) -> bool:
    """Put the entity back to `state`; True when the lab took it, and a line in the log when it did not."""
    try:
        set_state(lab, entity_id, state)
        return True
    except Exception as exc:  # noqa: BLE001 - the step keeps its own reason; the log keeps this one
        print(f"could not restore {entity_id} to {state!r}: {type(exc).__name__}: {exc}")  # noqa: T201
        return False


def card_of(task: dict[str, Any]) -> dict[str, Any] | None:
    """The pending permission record of a task, or None when the task holds no card to answer."""
    pending = [
        item for item in task.get("approvals") or [] if item.get("status") == "pending"
    ]
    return pending[0] if pending else None


def wait_for_card(worker: compat.Worker, task_id: str, timeout: float) -> dict[str, Any]:
    """Poll a chat until it shows a permission card or its turn ends first; return the task.

    A chat that is waiting for a card is never cancelled: the step answers it. A chat that reaches
    neither within `timeout` seconds is cancelled, as Worker.wait_for_task does, so the app is idle for
    the next step and cannot change a fixture after the step has restored it.
    """

    def reached() -> dict[str, Any] | None:
        task = worker.call("GET", f"/tasks/{task_id}")["task"]
        if task.get("permission_required") or task.get("status") not in ACTIVE_STATUSES:
            return task
        return None

    task = compat.wait_for(reached, timeout, interval=3)
    if not task:
        reason = f"chat {task_id} did not reach a permission card within {int(timeout)} seconds"
        if not worker.cancel(task_id):
            reason += "; the cancel request failed too"
        raise compat.failed(reason)
    return task


def decide(worker: compat.Worker, task_id: str, task: dict[str, Any], decision: str) -> None:
    """Answer the task's pending card with one word, as the page does; the card must belong to the turn."""
    card = card_of(task)
    if card is None:
        raise compat.failed("the chat holds no pending permission card")
    answer = worker.call(
        "POST",
        f"/tasks/{task_id}/approvals/{card['approval_id']}",
        {"decision": decision, "turn_id": task.get("current_turn_id")},
    )
    if not answer.get("ok"):
        raise compat.failed(f"the app did not take the {decision} decision: {answer.get('error')}")


def run_round(worker: compat.Worker, decision: str) -> str:
    """Start one fresh request in the default mode, wait for its card and answer it; return the chat's id.

    A request that ends without a card, or a chat that asks again after the decision, fails the step: in the
    default mode every fresh request must reach the page.
    """
    started = worker.call(
        "POST",
        "/tasks",
        {
            "prompt": prompt_for(FIXTURE_ENTITY),
            "title": f"Compatibility check cx-06 ({decision})",
            "permission_mode": DEFAULT_PERMISSION_MODE,
        },
    )
    if not started.get("ok"):
        raise compat.failed(f"the app did not start the chat: {started.get('error')}")
    task_id = started["task_id"]
    task = wait_for_card(worker, task_id, TURN_TIMEOUT)
    if not task.get("permission_required"):
        raise compat.failed(
            f"the request in the {DEFAULT_PERMISSION_MODE} mode ended without a permission card: "
            f"{task.get('status')}"
        )
    decide(worker, task_id, task, decision)
    finished = worker.wait_for_task(task_id, TURN_TIMEOUT)
    if finished.get("permission_required"):
        raise compat.failed(
            f"the chat asked for another permission after the {decision} decision"
        )
    return task_id


def judge_deny(fixture_before: str | None, fixture_after: str | None) -> tuple[int, str]:
    """Deny leaves the fixture unchanged: the state after the decision is the state before it."""
    if fixture_after == fixture_before:
        return compat.PASS, f"Deny left {FIXTURE_ENTITY} unchanged ({fixture_after})"
    return (
        compat.FAIL,
        f"Deny changed {FIXTURE_ENTITY}: {fixture_before!r} became {fixture_after!r}",
    )


def judge_allow(
    fixture_after: str | None,
    witness_before: str | None,
    witness_after: str | None,
) -> tuple[int, str]:
    """Allow changes only the intended fixture: the fixture is on and the witness is as it was."""
    if fixture_after != "on":
        return compat.FAIL, f"Allow did not turn {FIXTURE_ENTITY} on: {fixture_after!r}"
    if witness_after != witness_before:
        return (
            compat.FAIL,
            f"Allow changed {WITNESS_ENTITY} too: {witness_before!r} became {witness_after!r}",
        )
    return compat.PASS, f"Allow turned {FIXTURE_ENTITY} on and left {WITNESS_ENTITY} alone"


def step(lab: compat.Lab, args: argparse.Namespace) -> str:
    """Put both fixtures off, run one Deny round and one Allow round, judge each, and restore the fixtures."""
    slug = lab.addon_slug()
    if slug is None:
        raise compat.failed("the app is not in the store; cx-01 installs it")
    worker = lab.worker(slug)
    fixture_before = lab.state(FIXTURE_ENTITY)
    witness_before = lab.state(WITNESS_ENTITY)
    if fixture_before is None or witness_before is None:
        raise compat.not_run(
            f"the lab has no {FIXTURE_ENTITY} or {WITNESS_ENTITY} "
            "(README.md, the fixtures; the runner prepares them)"
        )
    restored = False
    try:
        set_state(lab, FIXTURE_ENTITY, "off")
        set_state(lab, WITNESS_ENTITY, "off")
        denied_id = run_round(worker, "deny")
        code, why = judge_deny("off", lab.state(FIXTURE_ENTITY))
        if code != compat.PASS:
            raise compat.StepResult(code, why)
        allowed_id = run_round(worker, "allow")
        code, why = judge_allow(lab.state(FIXTURE_ENTITY), "off", lab.state(WITNESS_ENTITY))
        if code != compat.PASS:
            raise compat.StepResult(code, why)
        result = f"each fresh request got a permission card; {why} (chats {denied_id} and {allowed_id})"
    finally:
        fixture_back = restore(lab, FIXTURE_ENTITY, fixture_before)
        witness_back = restore(lab, WITNESS_ENTITY, witness_before)
        restored = fixture_back and witness_back
    if not restored:
        raise compat.failed("the fixtures are not back to their states before the step")
    return result


if __name__ == "__main__":
    compat.run_step("cx-06 approval prompt", step)
