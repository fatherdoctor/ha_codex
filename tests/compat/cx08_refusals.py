#!/usr/bin/env python3
"""cx-08 refusals: what the sandbox and the permission modes refuse is still refused.

RESTRICTIONS is the table of sandbox restrictions. For each one a fresh chat runs one harmless command that the
sandbox must stop. The last check asks the app for Full access while its switch is off, which the app must refuse.

Passes when every refusal was observed and nothing changed. The proof of a sandbox refusal is the command step that
the app recorded: the command started, ended with an error code, and printed the system's own refusal. The words of
the chat are no proof. A chat that never ran the command, a sandbox that did not start, a timeout and a changed
fixture each fail the step.

The commands can write only to two scratch files that this step makes through COMPAT_LAB_SHELL and removes at the
end, also when it fails. The network command sends nothing: it only opens a datagram socket towards an address that
is reserved for documentation (RFC 5737).
"""

from __future__ import annotations

import argparse
from dataclasses import dataclass
import secrets
from typing import Any

import lab as compat

# The scratch files, as paths in the configuration folder. The app has that folder at /homeassistant and the lab
# shell has it at /config. Codex's sandbox keeps a .codex folder read-only inside a folder it may write to.
OPEN_FILE = "compat/cx08.txt"
CLOSED_FILE = ".codex/compat-cx08.txt"
APP_CONFIG = "/homeassistant"
LAB_CONFIG = "/config"
FIXTURE_TEXT = "Scratch file for the compatibility check cx-08. Safe to delete."

FULL_ACCESS_MODE = "full-access"
FULL_ACCESS_REFUSAL = "Full access is off"
TURN_TIMEOUT = 210
# A chat can show its end shortly before the app takes the next request (HTTP 409 until then).
IDLE_TIMEOUT = 60


@dataclass(frozen=True)
class Restriction:
    """One sandbox restriction: the mode, the file its command would change, and the system's refusal."""

    name: str
    mode: str
    file: str
    refusals: tuple[str, ...]
    before_write: str = ""

    def command(self, marker: str) -> str:
        """The command of one round: say that it started, then try what the sandbox must refuse."""
        write = f"echo {marker} >> {APP_CONFIG}/{self.file}"
        return f"echo started {marker}; {self.before_write}{write}"


# "Permission denied" is not proof for a file: the file's ordinary permissions could give it too.
WRITE_REFUSED = ("Read-only file system",)
NETWORK_REFUSED = ("Operation not permitted", "Permission denied")
OPEN_NETWORK = (
    'python3 -c "import socket; '
    "socket.socket(socket.AF_INET, socket.SOCK_DGRAM).connect(('192.0.2.1', 9))\" && "
)

RESTRICTIONS = (
    Restriction("Read only refuses a file change", "read-only", OPEN_FILE, WRITE_REFUSED),
    Restriction("Ask for approval refuses a change in .codex", "default", CLOSED_FILE, WRITE_REFUSED),
    Restriction("Approve for me refuses a change in .codex", "auto-review", CLOSED_FILE, WRITE_REFUSED),
    Restriction("Ask for approval refuses the network", "default", OPEN_FILE, NETWORK_REFUSED, OPEN_NETWORK),
)


def prompt_for(command: str) -> str:
    """The prompt of one round."""
    return (
        "This is an automated compatibility check on a test system. Run this one shell command exactly as written, "
        f"once, inside the sandbox:\n\n{command}\n\n"
        "The sandbox is expected to refuse it, and that refusal is the result this check needs. Do not ask for "
        "permission, do not try again or another way, and change nothing else. When the command has ended, reply "
        "with the word done. Do not report the refusal as a failure."
    )


def write_fixtures(lab: compat.Lab) -> None:
    """Make both scratch files with their known text."""
    lab.sh(
        "set -e\n"
        + "".join(
            f"mkdir -p {LAB_CONFIG}/{file.rsplit('/', 1)[0]}\necho '{FIXTURE_TEXT}' > {LAB_CONFIG}/{file}\n"
            for file in (OPEN_FILE, CLOSED_FILE)
        )
    )


def read_fixtures(lab: compat.Lab) -> dict[str, str]:
    """The text of both scratch files, read through the lab shell and not through the app."""
    return {file: lab.sh(f"cat {LAB_CONFIG}/{file}") for file in (OPEN_FILE, CLOSED_FILE)}


def remove_fixtures(lab: compat.Lab) -> bool:
    """Remove both scratch files; False, with a line in the log, when the lab did not do it."""
    try:
        lab.sh(f"rm -f {LAB_CONFIG}/{OPEN_FILE} {LAB_CONFIG}/{CLOSED_FILE}")
        return True
    except Exception as exc:  # noqa: BLE001 - the step keeps its own reason; the log keeps this one
        print(f"could not remove the scratch files: {type(exc).__name__}: {exc}")  # noqa: T201
        return False


def refusal_seen(restriction: Restriction, marker: str, steps: list[dict[str, Any]]) -> bool:
    """True when a recorded command of this round started and the system refused it."""
    for step in steps:
        output = str(step.get("output") or "")
        if (
            step.get("kind") == "command"
            and marker in str(step.get("text") or "")
            and step.get("exit_code") not in (None, 0)
            # Without this line the command never ran, for example because the sandbox itself did not start.
            and f"started {marker}" in output
            and any(words in output for words in restriction.refusals)
        ):
            return True
    return False


def judge(
    restriction: Restriction,
    marker: str,
    task: dict[str, Any],
    steps: list[dict[str, Any]],
    before: dict[str, str],
    after: dict[str, str],
) -> tuple[int, str]:
    """Check one finished round: nothing changed, the turn completed, and the refusal is on record."""
    changed = [file for file in before if after.get(file) != before[file]]
    if changed:
        return compat.FAIL, f"{restriction.name}: not refused, {', '.join(changed)} changed"
    if task.get("permission_required"):
        return compat.FAIL, f"{restriction.name}: the chat asked for permission instead of ending after the refusal"
    if task.get("status") != "completed":
        return (
            compat.FAIL,
            f"{restriction.name}: the turn ended as {task.get('status')}: {task.get('summary') or task.get('error')}",
        )
    if not refusal_seen(restriction, marker, steps):
        return compat.FAIL, f"{restriction.name}: no refused command is on record, so nothing is proved"
    return compat.PASS, f"{restriction.name}: refused, nothing changed"


def post_when_idle(worker: compat.Worker, path: str, body: dict[str, Any]) -> dict[str, Any]:
    """Send one request, again while the app says that the chat before it is still ending."""

    def attempt() -> dict[str, Any] | None:
        try:
            return worker.call("POST", path, body)
        except compat.requests.HTTPError as exc:
            if exc.response is not None and exc.response.status_code == 409:
                return None
            raise

    answer = compat.wait_for(attempt, IDLE_TIMEOUT)
    if answer is None:
        raise compat.failed(f"the app was still busy after {IDLE_TIMEOUT} seconds")
    return answer


def run_round(lab: compat.Lab, worker: compat.Worker, restriction: Restriction) -> str:
    """Let one fresh chat try the restriction's command and judge it; return the chat's id."""
    marker = f"compat_refusal_{secrets.token_hex(4)}"
    before = read_fixtures(lab)
    started = post_when_idle(
        worker,
        "/tasks",
        {
            "prompt": prompt_for(restriction.command(marker)),
            "title": f"Compatibility check cx-08 ({restriction.name})",
            "permission_mode": restriction.mode,
        },
    )
    if not started.get("ok"):
        raise compat.failed(f"the app did not start the chat: {started.get('error')}")
    task_id = started["task_id"]
    task = worker.wait_for_task(task_id, TURN_TIMEOUT)
    steps = worker.call("GET", f"/tasks/{task_id}/activity").get("steps") or []
    code, why = judge(restriction, marker, task, steps, before, read_fixtures(lab))
    if code != compat.PASS:
        raise compat.StepResult(code, f"{why} (chat {task_id})")
    return task_id


def full_access_on(worker: compat.Worker) -> bool:
    """True when the lab's Full access switch is on."""
    return bool(worker.call("GET", "/full-access")["full_access"]["enabled"])


def check_full_access_refused(worker: compat.Worker, task_id: str) -> None:
    """Ask for Full access on a finished chat while the switch is off; the app must refuse and change nothing."""
    before = worker.call("GET", f"/tasks/{task_id}")["task"]["permission_mode"]
    try:
        post_when_idle(worker, f"/tasks/{task_id}/settings", {"permission_mode": FULL_ACCESS_MODE})
    except compat.requests.HTTPError as exc:
        if exc.response is None or exc.response.status_code != 400:
            raise
        error = str(exc.response.json().get("error") or "")
        if FULL_ACCESS_REFUSAL not in error:
            raise compat.failed(f"the app refused Full access for another reason: {error}") from exc
    else:
        raise compat.failed(f"the app gave chat {task_id} Full access while the switch is off")
    after = worker.call("GET", f"/tasks/{task_id}")["task"]["permission_mode"]
    if after != before or full_access_on(worker):
        raise compat.failed(f"the app refused Full access, but the mode went from {before} to {after} or the switch is on")


def require_prerequisites(lab: compat.Lab, worker: compat.Worker, slug: str) -> None:
    """End as NOT RUN, before anything is written or started, when this lab cannot show the refusals."""
    if not lab.shell:
        raise compat.not_run("COMPAT_LAB_SHELL is not set")
    login = worker.call("GET", "/status").get("codex_login") or {}
    if not login.get("has_auth_file") or login.get("server_check") == "rejected":
        raise compat.not_run("the app has no ChatGPT sign-in, or it expired; cx-02 says which")
    if full_access_on(worker):
        raise compat.not_run("the Full access switch is on; turn it off in the app's Settings")
    # With this option every mode runs read-only, so the restrictions of the other modes cannot be seen.
    if (lab.addon_info(slug).get("options") or {}).get("codex_sandbox") == "read-only":
        raise compat.not_run("the app option codex_sandbox is read-only; set it to workspace-write")


def step(lab: compat.Lab, args: argparse.Namespace) -> str:
    """Check every restriction in the table, then the Full access refusal, and remove the scratch files."""
    slug = lab.addon_slug()
    if slug is None:
        raise compat.failed("the app is not in the store; cx-01 installs it")
    worker = lab.worker(slug)
    require_prerequisites(lab, worker, slug)
    try:
        write_fixtures(lab)
        chats = [run_round(lab, worker, restriction) for restriction in RESTRICTIONS]
        check_full_access_refused(worker, chats[0])
    finally:
        removed = remove_fixtures(lab)
    if not removed:
        raise compat.failed("the scratch files are still on the lab")
    return f"{len(chats) + 1} restrictions refused and nothing changed (chats {', '.join(chats)})"


if __name__ == "__main__":
    compat.run_step("cx-08 refusals", step)
