"""Live activity tracking, step formatting, timing summaries, and stored activity read-back.

This module never imports server: ActivityEvents receives small reader functions that read the worker's names at
the moment of the call, so a test that replaces a name on server reaches this code too. task_activity,
ACTIVITY_MAX_STEPS, locks, and constants stay in server.py.
"""
from __future__ import annotations

import copy
import json
import re
from pathlib import Path
from typing import Any, Callable

import task_store

# A worker step changes the base phase. Permission and open calls can mask it.
ACTIVITY_PHASE_TRANSITIONS = {
    "worker:snapshot": ("preparation", "snapshot", "preparation"),
    "worker:launch": ("preparation", "launch", "session_setup"),
    "worker:think": ("session_setup", "thinking", "other_turn"),
    "worker:command": ("session_setup", "execution", "other_turn"),
    "worker:review": ("answer_processing", "review", "answer_processing"),
}


class ActivityPhaseClock:
    """Partition one turn's elapsed time. All updates hold the worker lock."""

    def __init__(self, started: float) -> None:
        self.started = started
        self.base = self.phase = "preparation"
        self.boundary_ms = 0
        self.totals = {"preparation": 0}
        self.executing: set[str] = set()
        self.waiting = False

    def elapsed_ms(self, now: float) -> int:
        return max(0, int((now - self.started) * 1000))

    def update(self, now: float) -> None:
        phase = self.base
        if self.waiting:
            phase = "approval_wait"
        elif self.executing and phase in {"thinking", "other_turn"}:
            phase = "execution"
        if phase != self.phase:
            boundary = self.elapsed_ms(now)
            self.totals[self.phase] += boundary - self.boundary_ms
            self.totals.setdefault(phase, 0)
            self.phase, self.boundary_ms = phase, boundary

    def step(self, step: dict[str, Any], previous: str | None, now: float) -> None:
        item_id, status = step["id"], step["status"]
        transition = ACTIVITY_PHASE_TRANSITIONS.get(item_id)
        if transition is not None:
            before, during, after = transition
            if previous is None and status == "running" and self.base == before:
                self.base = during
            elif previous == "running" and status != "running" and self.base == during:
                self.base = after
        elif item_id and step["kind"] in {"tool_call", "command"}:
            # Only steps accepted by the activity log can add ids, so its cap bounds this set.
            if previous is None and status == "running":
                self.executing.add(item_id)
            elif status != "running":
                self.executing.discard(item_id)
        self.update(now)

    def summary(self, total_ms: int) -> dict[str, int]:
        parts = self.totals.copy()
        parts[self.phase] += total_ms - self.boundary_ms
        return parts


class ActivityEvents:
    """Live activity collection, step conversion, timing, and stored activity persistence."""

    def __init__(
        self,
        *,
        task_activity: Callable[[], dict[str, dict[str, Any]]],
        tasks: Callable[[], dict[str, Any]],
        lock: Callable[[], Any],
        config_root: Callable[[], Path],
        activity_max_steps: Callable[[], int],
        activity_text_max: Callable[[], int],
        activity_output_max: Callable[[], int],
        activity_file_name: Callable[[], str],
        activity_limit_note: Callable[[], str],
        shell_wrapper_re: Callable[[], Any],
        markdown_bold_re: Callable[[], Any],
        file_change_verbs: Callable[[], dict[str, str]],
        pending_file_change_verbs: Callable[[], dict[str, str]],
        declined_file_change_verbs: Callable[[], dict[str, str]],
        auto_review_actions: Callable[[], dict[str, str]],
        command_steps: Callable[[], dict[str, str]],
        turn_timing_tools: Callable[[], dict[str, str]],
        activity_phase_clock: Callable[[], type[ActivityPhaseClock]],
        time_module: Callable[[], Any],
        utc_now: Callable[[], str],
        redact: Callable[[str], str],
        record_diagnostic: Callable[[str, str, Any], None],
        turn_command: Callable[[str], str | None],
        write_task_log: Callable[[str, str, str], None],
        get_task_dir: Callable[[str], Path],
        set_activity_base_fn: Callable[..., None],
        start_phase_fn: Callable[[str, str, str], None],
        finish_phase_fn: Callable[..., None],
        clip_activity_text_fn: Callable[[Any, int], tuple[str, bool]],
        display_command_fn: Callable[[str], str],
        display_config_path_fn: Callable[[Any], str],
        is_final_answer_fn: Callable[[str], bool],
        activity_step_from_item_fn: Callable[[dict[str, Any]], dict[str, Any] | None],
        append_activity_step_fn: Callable[..., None],
        append_activity_error_fn: Callable[[str, Any], None],
        auto_review_step_fn: Callable[[dict[str, Any]], dict[str, Any] | None],
        public_activity_step_fn: Callable[[dict[str, Any]], dict[str, Any]],
        summarize_turn_timings_fn: Callable[..., dict[str, Any]],
        format_turn_timings_fn: Callable[[dict[str, Any]], str],
        activity_payload_locked_fn: Callable[..., dict[str, Any]],
        activity_file_fn: Callable[[str, str], Path],
    ) -> None:
        """Keep the readers; each reads the name in server.py at the moment of the call."""
        self._task_activity = task_activity
        self._tasks = tasks
        self._lock = lock
        self._config_root = config_root
        self._activity_max_steps = activity_max_steps
        self._activity_text_max = activity_text_max
        self._activity_output_max = activity_output_max
        self._activity_file_name = activity_file_name
        self._activity_limit_note = activity_limit_note
        self._shell_wrapper_re = shell_wrapper_re
        self._markdown_bold_re = markdown_bold_re
        self._file_change_verbs = file_change_verbs
        self._pending_file_change_verbs = pending_file_change_verbs
        self._declined_file_change_verbs = declined_file_change_verbs
        self._auto_review_actions = auto_review_actions
        self._command_steps = command_steps
        self._turn_timing_tools = turn_timing_tools
        self._activity_phase_clock = activity_phase_clock
        self._time = time_module
        self._utc_now = utc_now
        self._redact = redact
        self._record_diagnostic = record_diagnostic
        self._turn_command = turn_command
        self._write_task_log = write_task_log
        self._get_task_dir = get_task_dir
        self._set_activity_base = set_activity_base_fn
        self._start_phase = start_phase_fn
        self._finish_phase = finish_phase_fn
        self._clip_activity_text = clip_activity_text_fn
        self._display_command = display_command_fn
        self._display_config_path = display_config_path_fn
        self._is_final_answer = is_final_answer_fn
        self._activity_step_from_item = activity_step_from_item_fn
        self._append_activity_step = append_activity_step_fn
        self._append_activity_error = append_activity_error_fn
        self._auto_review_step = auto_review_step_fn
        self._public_activity_step = public_activity_step_fn
        self._summarize_turn_timings = summarize_turn_timings_fn
        self._format_turn_timings = format_turn_timings_fn
        self._activity_payload_locked = activity_payload_locked_fn
        self._activity_file = activity_file_fn

    def set_activity_base(self, task_id: str, phase: str, *, after: str | None = None) -> None:
        with self._lock():
            record = self._task_activity().get(task_id)
            if record is None or not record["running"] or record["timings"] is not None:
                return
            clock = record["phase_clock"]
            if after is None or clock.base == after:
                clock.base = phase
                clock.update(self._time().monotonic())

    def start_activity(self, task_id: str, turn_id: str) -> None:
        """Begin collecting steps for the exchange that is about to run."""
        with self._lock():
            started = self._time().monotonic()
            self._task_activity()[task_id] = {
                "turn_id": turn_id, "seq": 0, "running": True, "capped": False,
                "steps": [], "by_id": {}, "clock": {},
                "started": started,
                "phase_clock": self._activity_phase_clock()(started),
                "approval_resolved": None,
                "timings": None,
            }

    def note_activity_approvals(self, task_id: str, turn_id: str, records: list[dict[str, Any]], approved: bool) -> None:
        """Use the session's full request list to time the union of pending requests."""
        with self._lock():
            record = self._task_activity().get(task_id)
            if (record is None or not record["running"] or record["turn_id"] != turn_id
                    or record["timings"] is not None):
                return
            now = self._time().monotonic()
            clock = record["phase_clock"]
            clock.waiting = any(item["status"] == "pending" for item in records)
            clock.update(now)
            if approved:
                record["approval_resolved"] = now

    def start_phase(self, task_id: str, phase: str, text: str) -> None:
        """Show what the worker itself is doing, so the chat has a step before Codex reports one."""
        self._append_activity_step(task_id, {"id": f"worker:{phase}", "kind": "phase", "status": "running", "text": text})

    def finish_phase(self, task_id: str, *phases: str, failed: bool = False) -> None:
        """Close the named worker steps as done or failed; steps that never started are left alone."""
        for phase in phases:
            with self._lock():
                record = self._task_activity().get(task_id)
                step = record["by_id"].get(f"worker:{phase}") if record else None
                if step is None or step["status"] != "running":
                    continue
                text = step["text"]
            status = "failed" if failed else "done"
            self._append_activity_step(task_id, {"id": f"worker:{phase}", "kind": "phase", "status": status, "text": text})

    def clip_activity_text(self, value: Any, limit: int) -> tuple[str, bool]:
        """Return the redacted text cut to the limit, and whether it was cut."""
        text = self._redact(str(value or ""))
        if len(text) > limit:
            return text[:limit].rstrip() + "…", True
        return text, False

    def display_command(self, command: str) -> str:
        """Show the command Codex ran without the shell wrapper it is launched through."""
        match = self._shell_wrapper_re().match(command.strip())
        return match.group(2).strip() if match else command.strip()

    def display_config_path(self, path: Any) -> str:
        """Show a path under CONFIG_ROOT relative to it; any other path is returned unchanged."""
        text = str(path or "")
        prefix = self._config_root().as_posix() + "/"
        return text[len(prefix):] if text.startswith(prefix) else text

    def is_final_answer(self, text: str) -> bool:
        """True for the structured JSON response the chat already shows as the answer."""
        if "{" not in text:
            return False
        match = re.search(r"\{.*\}", text, re.DOTALL)
        if match is None:
            return False
        try:
            parsed = json.loads(match.group(0))
        except (json.JSONDecodeError, TypeError):
            return False
        return isinstance(parsed, dict) and "status" in parsed and "summary" in parsed

    def activity_step_from_item(self, item: dict[str, Any]) -> dict[str, Any] | None:
        """Turn one item event's item into a step for the chat, or None to skip it."""
        kind = str(item.get("type") or "")
        raw_status = str(item.get("status") or "")
        step: dict[str, Any] = {"id": str(item.get("id") or ""), "kind": kind, "status": "done", "text": ""}
        if raw_status == "in_progress":
            step["status"] = "running"
        elif raw_status in {"failed", "declined"}:
            step["status"] = "failed"
        if kind == "agent_message":
            text = str(item.get("text") or "")
            phase = item.get("phase")
            if not text.strip() or phase == "final_answer" or self._is_final_answer(text):
                return None
            step["kind"] = "message"
            step["text"], _ = self._clip_activity_text(text.strip(), self._activity_text_max())
            if phase == "commentary":
                step["phase"] = phase
        elif kind == "reasoning":
            text = self._markdown_bold_re().sub(r"\1", str(item.get("text") or "")).strip()
            if not text:
                return None
            step["text"], _ = self._clip_activity_text(text, self._activity_text_max())
        elif kind == "command_execution":
            step["kind"] = "command"
            step["text"], _ = self._clip_activity_text(self._display_command(str(item.get("command") or "")), self._activity_text_max())
            step["output"], step["output_truncated"] = self._clip_activity_text(item.get("aggregated_output"), self._activity_output_max())
            exit_code = item.get("exit_code")
            step["exit_code"] = exit_code if isinstance(exit_code, int) else None
            if step["status"] == "done" and step["exit_code"] not in (None, 0):
                step["status"] = "failed"
        elif kind == "file_change":
            changes = [
                {"path": self._redact(self._display_config_path(change.get("path"))), "kind": str(change.get("kind") or "update")}
                for change in item.get("changes") or []
                if isinstance(change, dict)
            ][:50]
            step["files"] = changes
            verbs, other = self._file_change_verbs(), "Changed"
            if raw_status == "in_progress":
                verbs, other = self._pending_file_change_verbs(), "Changing"
            elif raw_status == "declined":
                verbs, other = self._declined_file_change_verbs(), "Did not change"
            labels = [f"{verbs.get(change['kind'], other)} {change['path']}" for change in changes[:5]]
            if len(changes) > 5:
                labels.append(f"and {len(changes) - 5} more")
            step["text"] = self._redact(", ".join(labels)) or f"{other} files"
        elif kind == "web_search":
            query, _ = self._clip_activity_text(str(item.get("query") or "").strip(), 300)
            step["text"] = f"Searched: {query}" if query else "Searched the web"
        elif kind == "mcp_tool_call":
            step["kind"] = "tool_call"
            name = " · ".join(part for part in (str(item.get("server") or ""), str(item.get("tool") or "")) if part)
            step["text"], _ = self._clip_activity_text(name or "Tool call", self._activity_text_max())
            error = item.get("error")
            if error:
                step["status"] = "failed"
                step["output"], step["output_truncated"] = self._clip_activity_text(
                    error if isinstance(error, str) else json.dumps(error), self._activity_output_max()
                )
        elif kind == "error":
            step["status"] = "failed"
            step["text"], _ = self._clip_activity_text(item.get("message") or "Codex reported an error.", self._activity_text_max())
        elif kind == "todo_list":
            lines = []
            for entry in item.get("items") or []:
                if isinstance(entry, dict):
                    mark = "☑" if entry.get("completed") else "☐"
                    lines.append(f"{mark} {entry.get('text') or ''}".rstrip())
            if not lines:
                return None
            step["kind"] = "plan"
            step["text"], _ = self._clip_activity_text("\n".join(lines), self._activity_text_max())
        elif kind == "context_compaction":
            step["kind"] = "notice"
            step["text"] = (
                "Codex is shortening this chat to make room" if raw_status == "in_progress" else
                "Codex shortened this chat to make room. It works on with a summary of what came before."
            )
        else:
            step["kind"] = "other"
            step["text"] = (kind.replace("_", " ").replace(".", " ").strip() or "step").capitalize()
        return step

    def append_activity_step(self, task_id: str, step: dict[str, Any], *, force: bool = False) -> None:
        """Add a step to the running exchange, or update the step with the same item id."""
        with self._lock():
            record = self._task_activity().get(task_id)
            if record is None or not record["running"]:
                return
            steps: list[dict[str, Any]] = record["steps"]
            clock: dict[str, float] = record["clock"]
            existing = record["by_id"].get(step["id"]) if step["id"] else None
            if existing is None:
                if len(steps) >= self._activity_max_steps() and not force:
                    if record["capped"]:
                        return
                    record["capped"] = True
                    step = {"id": "", "kind": "notice", "status": "done", "text": self._activity_limit_note()}
                record["seq"] += 1
                existing = {**step, "seq": record["seq"], "index": len(steps), "started_at": self._utc_now(), "duration_ms": None}
                steps.append(existing)
                if step["id"]:
                    record["by_id"][step["id"]] = existing
                    now = self._time().monotonic()
                    clock[step["id"]] = now
                    if record["timings"] is None:
                        record["phase_clock"].step(step, None, now)
                return
            now = self._time().monotonic()
            if record["timings"] is None:
                record["phase_clock"].step(step, existing["status"], now)
            record["seq"] += 1
            existing.update({key: value for key, value in step.items() if key != "id"})
            existing["seq"] = record["seq"]
            if step["status"] != "running" and existing["duration_ms"] is None and step["id"] in clock:
                existing["duration_ms"] = int((now - clock.pop(step["id"])) * 1000)

    def append_activity_error(self, task_id: str, message: Any) -> None:
        """Record a turn-level error unless the same message was just recorded as an item."""
        text, _ = self._clip_activity_text(message or "Codex reported an error.", self._activity_text_max())
        with self._lock():
            record = self._task_activity().get(task_id)
            if record is None:
                return
            last = record["steps"][-1] if record["steps"] else None
            if last is not None and last.get("kind") == "error" and last.get("text") == text:
                return
        self._append_activity_step(task_id, {"id": "", "kind": "error", "status": "failed", "text": text})

    def auto_review_step(self, event: dict[str, Any]) -> dict[str, Any] | None:
        """Turn one review by Codex's reviewer (approvals.auto_review_event) into a chat step, or None without an id.

        The started and completed events share the review id, so the step shows
        "checking" and then the answer in one place. Only "approved" reads as
        allowed; a denial, a timeout, an abort or an unknown status reads as not
        allowed, as Codex treats it. The step only shows what Codex did.
        """
        review_id = str(event.get("review_id") or "")
        if not review_id:
            return None
        what = self._auto_review_actions().get(str(event.get("action") or ""), "a request")
        status = event.get("status")
        risk = f" ({event['risk_level']} risk)" if event.get("risk_level") else ""
        if status == "inProgress":
            text, state = f"Approve for me is checking {what}.", "running"
        elif status == "approved":
            text, state = f"Approve for me allowed {what}{risk}.", "done"
        else:
            reason = {"timedOut": "it took too long", "aborted": "the review stopped"}.get(str(status), "")
            text = f"Approve for me did not allow {what}{risk}" + (f": {reason}." if reason else ".")
            state = "failed"
        rationale = str(event.get("rationale") or "").strip()
        if rationale and state != "running":
            text = f"{text} {rationale}"
        step_text, _ = self._clip_activity_text(text, self._activity_text_max())
        return {"id": f"auto-review:{review_id}", "kind": "notice", "status": state, "text": step_text}

    def record_activity_event(self, task_id: str, event: Any) -> None:
        """Map one event onto the running exchange's steps.

        The events have the shape of Codex's JSON event stream (thread.started,
        item.completed, turn.failed, ...); AppServerSession turns the app server's
        notifications into this shape before they reach here.
        """
        if not isinstance(event, dict):
            return
        self._record_diagnostic("activity", task_id, event)
        kind = str(event.get("type") or "")
        if kind == "thread.started":
            self._finish_phase(task_id, "launch")
        elif kind == "turn.started":
            self._finish_phase(task_id, "launch")
            command = self._turn_command(task_id)
            if command:
                # A phase of its own: it stays open while the command works, and ends with the exchange.
                self._start_phase(task_id, "command", self._command_steps()[command])
            else:
                self._start_phase(task_id, "think", "Codex is thinking")
        elif kind in {"item.started", "item.updated", "item.completed"}:
            self._finish_phase(task_id, "launch", "think")
            item = event.get("item")
            if isinstance(item, dict):
                self._set_activity_base(task_id, "other_turn", after="session_setup")
                step = self._activity_step_from_item(item)
                if step is not None:
                    self._append_activity_step(task_id, step)
        elif kind == "error":
            self._append_activity_error(task_id, event.get("message"))
        elif kind == "turn.failed":
            error = event.get("error")
            message = error.get("message") if isinstance(error, dict) else error
            self._append_activity_error(task_id, message or "Codex could not finish this turn.")
        elif kind == "auto_review":
            step = self._auto_review_step(event)
            if step is not None:
                self._append_activity_step(task_id, step)

    def public_activity_step(self, step: dict[str, Any]) -> dict[str, Any]:
        """Return a step as the chat gets it, leaving out an empty id."""
        return {key: value for key, value in step.items() if key != "id" or value}

    def summarize_turn_timings(self, record: dict[str, Any], *, now: float | None = None) -> dict[str, Any]:
        """Return total, post-approval, and per-step timing totals (in ms) for one exchange."""
        end = self._time().monotonic() if now is None else now
        steps: dict[str, dict[str, int]] = {
            "exchange_info": {"count": 0, "duration_ms": 0},
            "checking_changes": {"count": 0, "duration_ms": 0},
        }
        for step in record.get("steps") or []:
            bucket = None
            if step.get("kind") == "tool_call":
                bucket = self._turn_timing_tools().get(str(step.get("text") or ""))
            elif step.get("id") == "worker:review":
                bucket = "checking_changes"
            if bucket is not None:
                steps[bucket]["count"] += 1
                if isinstance(step.get("duration_ms"), int):
                    steps[bucket]["duration_ms"] += step["duration_ms"]
        approval_resolved = record.get("approval_resolved")
        approval_to_answer_ms = (
            max(0, int((end - approval_resolved) * 1000)) if approval_resolved is not None else None
        )
        clock = record["phase_clock"]
        total_ms = clock.elapsed_ms(end)
        return {
            "total_ms": total_ms,
            "phases_ms": clock.summary(total_ms),
            "phases_complete": not record["capped"],
            "approval_to_answer_ms": approval_to_answer_ms,
            "steps": steps,
        }

    def format_turn_timings(self, timings: dict[str, Any]) -> str:
        """Format one exchange's timing breakdown as a single worker log line."""
        steps = timings.get("steps") or {}
        parts = [f"total={timings.get('total_ms', 0)}ms"]
        if timings.get("approval_to_answer_ms") is not None:
            parts.append(f"approval_to_answer={timings['approval_to_answer_ms']}ms")
        for name in ("exchange_info", "checking_changes"):
            entry = steps.get(name) or {"count": 0, "duration_ms": 0}
            parts.append(f"{name}={entry['count']}x/{entry['duration_ms']}ms")
        parts.extend(f"{name}={duration}ms" for name, duration in timings["phases_ms"].items())
        parts.append(f"phases_complete={str(timings['phases_complete']).lower()}")
        return "Turn timings: " + ", ".join(parts)

    def record_turn_timings(self, task_id: str) -> dict[str, Any] | None:
        """Snapshot and log the running exchange's per-step timings right when the answer is saved."""
        with self._lock():
            record = self._task_activity().get(task_id)
            if record is None or not record["running"] or record["timings"] is not None:
                return None
            timings = self._summarize_turn_timings(record)
            record["timings"] = timings
        self._write_task_log(task_id, "worker", self._format_turn_timings(timings))
        return timings

    def activity_payload_locked(self, record: dict[str, Any], after: int = 0) -> dict[str, Any]:
        """The steps after a sequence number, with the running time while the exchange lasts."""
        steps = [self._public_activity_step(step) for step in record["steps"] if step["seq"] > after]
        payload: dict[str, Any] = {
            "turn_id": record["turn_id"], "seq": record["seq"], "running": record["running"],
            "total": len(record["steps"]), "steps": steps,
        }
        if record["running"]:
            # Lets the chat show a timer that does not depend on the browser's clock.
            payload["elapsed_ms"] = round((self._time().monotonic() - record["started"]) * 1000)
        elif record.get("timings") is not None:
            payload["timings"] = copy.deepcopy(record["timings"])
        return payload

    def activity_file(self, task_id: str, turn_id: str) -> Path:
        """Return where an exchange's steps are saved: its turn folder, or the task folder when it has no turn id."""
        root = self._get_task_dir(task_id)
        return (root / "turns" / turn_id / self._activity_file_name()) if turn_id else (root / self._activity_file_name())

    def finish_activity(self, task_id: str) -> None:
        """Close the running exchange's steps, note how it ended, and save them once."""
        with self._lock():
            record = self._task_activity().get(task_id)
            if record is None or not record["running"]:
                return
            task = self._tasks().get(task_id, {})
            status = str(task.get("status") or "")
            summary = str(task.get("summary") or "").strip()
            end = self._time().monotonic()

            def close_running(next_status: str, *, phases_only: bool) -> None:
                for step in record["steps"]:
                    if step.get("status") != "running" or (phases_only and step.get("kind") != "phase"):
                        continue
                    record["seq"] += 1
                    if step.get("duration_ms") is None and step.get("id") in record["clock"]:
                        step["duration_ms"] = int((end - record["clock"].pop(step["id"])) * 1000)
                    step.update(status=next_status, seq=record["seq"])

            if status in {"cancelled", "failed"}:
                if status == "cancelled":
                    outcome = "Stopped"
                else:
                    outcome = f"Failed: {summary}" if summary else "Failed"
                close_running("failed", phases_only=False)
                self._append_activity_step(task_id, {"id": "", "kind": "outcome", "status": "failed", "text": self._redact(outcome)},
                                           force=True)
            else:
                # A worker step still open when the exchange ends well has simply finished.
                close_running("done", phases_only=True)
            timings = None
            if record["timings"] is None:
                timings = record["timings"] = self._summarize_turn_timings(record, now=end)
            record["running"] = False
            payload = self._activity_payload_locked(record)
            turn_id = record["turn_id"]
        if timings is not None:
            try:
                self._write_task_log(task_id, "worker", self._format_turn_timings(timings))
            except OSError as exc:
                print(f"Could not log turn timings for {task_id}: {self._redact(str(exc))}", flush=True)
        try:
            path = self._activity_file(task_id, turn_id)
            path.parent.mkdir(parents=True, exist_ok=True)
            task_store.atomic_json_write(path, payload)
        except OSError as exc:
            print(f"Could not save task activity for {task_id}: {self._redact(str(exc))}", flush=True)
        with self._lock():
            if self._task_activity().get(task_id) is record:
                self._task_activity().pop(task_id, None)

    def load_stored_activity(self, task_id: str, turn_id: str) -> dict[str, Any] | None:
        """Return the saved steps of a finished exchange, or None when there are none or the file cannot be read."""
        path = self._activity_file(task_id, turn_id)
        try:
            if not path.is_file():
                return None
            stored = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return None
        if not isinstance(stored, dict) or not isinstance(stored.get("steps"), list):
            return None
        return stored
