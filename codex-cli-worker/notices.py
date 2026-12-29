"""The Home Assistant notifications the worker sends when a chat waits on its owner, or when a scheduled run stops early.

This module holds the notification helpers and the unattended-run predicates they read. It never imports server:
Notices receives small reader functions that read the worker's names at the moment of the call, so a test that replaces
a name on server reaches this code too. The notification lock and the chats stay in server.py.
"""
from __future__ import annotations

import copy
import threading
from typing import Any, Callable

import github_mcp

# Only the companion app's notify services take buttons, a tag, and the clear_notification message.
MOBILE_APP_NOTIFY_PREFIX = "notify.mobile_app_"
NEEDS_YES_MAX = 5
# What the notice of a scheduled run says when the step that needs a yes is a call of one of these tools.
GITHUB_WAITS = {f"{github_mcp.SERVER_NAME}.{github_mcp.PUSH_TOOL}": "a push to GitHub waits for your answer",
                f"{github_mcp.SERVER_NAME}.{github_mcp.WRITE_TOOL}": "a text for GitHub waits for your answer"}
# A chat that waits on the owner, for an answer or for a permission decision, has one notice, under its own id.
# The notice is dismissed as soon as the chat no longer waits. A failure or a finished answer makes no notice.
WAIT_NOTIFY_PREFIX = "codex_cli_wait_"
PERMISSION_REASON_MAX = 200


class Notices:
    """Notifications for waiting chats and unattended runs."""

    def __init__(
        self,
        *,
        notification_lock: Callable[[], threading.RLock],
        tasks: Callable[[], dict[str, Any]],
        lock: Callable[[], Any],
        read_options: Callable[[], dict[str, Any]],
        call_ha_service: Callable[[str, dict[str, Any]], tuple[bool, str]],
        dismiss_persistent_notification: Callable[[str], Any],
        redact: Callable[[str], str],
        schedule_service: Callable[[], Any],
        choice_action_prefix: Callable[[], str],
        background_sources: Callable[[], frozenset[str]],
        notify_fn: Callable[..., None],
        background_task_fn: Callable[[str], bool],
        schedule_name_fn: Callable[[str, str], str],
        notify_question_fn: Callable[[str, str, str, list[str]], None],
        notify_permission_fn: Callable[[], Callable[[str, dict[str, Any], threading.Event], None]],
    ) -> None:
        """Keep the readers; each reads the name in server.py at the moment of the call."""
        self._notification_lock = notification_lock
        self._tasks = tasks
        self._lock = lock
        self._read_options = read_options
        self._call_ha_service = call_ha_service
        self._dismiss_persistent_notification = dismiss_persistent_notification
        self._redact = redact
        self._schedule_service = schedule_service
        self._choice_action_prefix = choice_action_prefix
        self._background_sources = background_sources
        self._notify = notify_fn
        self._background_task = background_task_fn
        self._schedule_name = schedule_name_fn
        self._notify_question = notify_question_fn
        self._notify_permission = notify_permission_fn

    def notify(self, title: str, message: str, *, still_wanted: Callable[[], bool] | None = None,
               notification_id: str = "codex_cli_worker", push_tag: str = "") -> None:
        """Send a notification through the configured notify service; without one, or when it fails, show a persistent one.

        Notifications go out one at a time, so one that is slow to deliver cannot
        arrive after a later one. `still_wanted` is asked before each attempt, and a
        notification that is out of date by then is dropped. It is asked while the
        notification lock is held and must not take the worker lock, which some
        callers hold while they send their notification. A `push_tag` tags a push to
        the companion app, so that the push can be cleared later.
        """
        with self._notification_lock():
            service = str(self._read_options().get("notify_service") or "")
            if service:
                if still_wanted is not None and not still_wanted():
                    return
                data: dict[str, Any] = {"title": title, "message": message}
                if push_tag and service.startswith(MOBILE_APP_NOTIFY_PREFIX):
                    data["data"] = {"tag": push_tag}
                ok, detail = self._call_ha_service(service, data)
                if ok:
                    return
                print(f"Notification through {service} failed: {detail}", flush=True)
            if still_wanted is not None and not still_wanted():
                return
            self._call_ha_service(
                "persistent_notification.create",
                {"title": title, "message": message, "notification_id": notification_id},
            )

    def current_turn(self, task: dict[str, Any]) -> dict[str, Any]:
        """Return the chat's current exchange, or an empty dict when its exchange list does not hold it."""
        return next((item for item in task.get('turns') or [] if item.get('turn_id') == task.get('current_turn_id')), {})

    def exchange_source(self, task: dict[str, Any]) -> str | None:
        """Return the task_source of the chat's current exchange: the exchange's own, else the chat's."""
        return self.current_turn(task).get('task_source') or task.get('task_source')

    def unattended_mode(self, task: dict[str, Any]) -> str | None:
        """Return the schedule's saved mode (a key of protected_policy.MODES) for the chat's current exchange, or None.

        A chat that a schedule started is unattended for good. A scheduled run in a
        chat the owner made marks only its own exchange, so the owner's next message
        runs in the chat's own mode again. The mode an exchange really runs in comes
        from exchange_mode: a person's later message runs in the chat's saved mode,
        also in a chat that a schedule started.
        """
        turn = self.current_turn(task)
        if turn.get('task_source') in self._background_sources():
            return turn.get('background_mode') or task.get('background_mode') or 'default'
        if task.get('task_source') in self._background_sources():
            return task.get('background_mode') or 'default'
        return None

    def background_task(self, task_id: str) -> bool:
        with self._lock():
            return self.unattended_mode(self._tasks().get(task_id, {})) is not None

    def unattended_run(self, task: dict[str, Any]) -> bool:
        """Return whether nobody attends the chat's current exchange, so a step that needs a yes is refused at once.

        unattended_mode also holds for a person's later message in a chat that a schedule opened. But a person sent that
        message and can answer, so it runs in the chat's own mode (exchange_mode) and its requests wait for the answer. In
        such a chat only the first exchange, or one that carries the source itself, is the schedule's.
        """
        if self.unattended_mode(task) is None:
            return False
        turn = self.current_turn(task)
        return not turn or turn.get('task_source') in self._background_sources() or turn is task['turns'][0]

    def needs_yes_steps(self, records: list[dict[str, Any]]) -> list[dict[str, str]]:
        """Return the first refused steps of a scheduled run, in the plain words of their (redacted) confirmation."""
        refused = [item for item in records if item.get("status") == "needs_yes"]
        return [{"approval_id": item["approval_id"], **{key: item["confirmation"][key] for key in ("what", "where", "effect")}}
                for item in refused[:NEEDS_YES_MAX]]

    def schedule_name(self, task_id: str, turn_id: str) -> str:
        """Return the name of the schedule that started this exchange, else the chat's title."""
        try:
            name = self._schedule_service().engine().store.schedule_name(task_id, turn_id)
        except Exception as exc:
            print(f"Could not read the schedule's name: {self._redact(str(exc))}", flush=True)
            name = ""
        return self._redact(name or str(self._tasks().get(task_id, {}).get("title") or "A scheduled run"))

    def notify_stopped_early(self, task_id: str, question: str = "") -> None:
        """Send the one notice of a scheduled run that ended with a step that needs a yes, or else with a question.

        When a refused step is a push or a text for GitHub, the notice says so. Any other run sends none. A person's
        message in a chat that a schedule opened is not a run: its question waits.
        """
        with self._lock():
            task = self._tasks().get(task_id, {})
            turn = self.current_turn(task)
            turn_id, refused = str(turn.get("turn_id") or ""), bool(turn.get("needs_yes"))
            asked = bool(question) and self.unattended_run(task)
            tools = {item.get("tool") for item in task.get("approvals") or []
                     if item.get("status") == "needs_yes" and item.get("turn_id") == turn_id}
        if refused:
            title = "Codex needs permission"
            step = next((words for tool, words in GITHUB_WAITS.items() if tool in tools), "a step needs your yes")
            text = f"stopped early: {step}. Open the Codex chat to review it."
        elif asked:
            title = "Codex needs input"
            text = f"ended with a question: {self._redact(question)} Open the Codex chat to answer it."
        else:
            return
        notice_id = self.wait_notification_id(task_id)
        self._notify(title, f"{self._schedule_name(task_id, turn_id)} {text} Task: {task_id}",
                     notification_id=notice_id, push_tag=notice_id)

    def notify_task_outcome(self, task_id, status, summary, turn_id='', question='', choices=None):
        """Notify about a finished turn only when it waits on the owner: a question.

        A completed answer and a failure send nothing; the owner reads both in the
        chat. Background work reports in its run log; it pushes once, at its end,
        when a step was refused because it needs a yes or when it ended with a question.
        """
        asked = (question or 'Codex needs your input.') if status == 'needs_input' else ''
        if self._background_task(task_id):
            self.notify_stopped_early(task_id, asked)
            return
        if asked:
            self._notify_question(task_id, turn_id, asked, choices or [])

    def wait_notification_id(self, task_id: str) -> str:
        """Return the id of the one notice a waiting chat has."""
        return f"{WAIT_NOTIFY_PREFIX}{task_id}"

    def task_waits_on_owner(self, task: dict[str, Any] | None) -> bool:
        """Return whether a chat waits on the owner: a question to answer, or a permission request still pending."""
        if not task:
            return False
        status = task.get("status")
        if status == "waiting_for_input":
            return True
        if status in {"completed", "failed", "cancelled"}:
            return False
        return any(isinstance(item, dict) and item.get("status") == "pending" for item in task.get("approvals") or [])

    def dismiss_wait_notice(self, task_id: str) -> None:
        """Dismiss the notice of a chat that no longer waits, and clear its push on the companion app.

        It takes the notification lock, so a notice that was being sent when the
        wait ended is sent first and then dismissed; one that was not sent yet sees
        that the wait ended and is dropped. The dismissal runs late, on its own
        thread: if the chat waits again by then, its new notice stays. A dismissal
        that fails is not tried again.
        """
        notice_id = self.wait_notification_id(task_id)
        with self._notification_lock():
            # Read without the worker lock, as still_waiting in notify_question does.
            if self.task_waits_on_owner(self._tasks().get(task_id)):
                return
            self._dismiss_persistent_notification(notice_id)
            service = str(self._read_options().get("notify_service") or "")
            if service.startswith(MOBILE_APP_NOTIFY_PREFIX):
                self._call_ha_service(service, {"message": "clear_notification", "data": {"tag": notice_id}})

    def dismiss_wait_notice_async(self, task_id: str) -> None:
        """Dismiss the notice from its own thread, so a slow Home Assistant cannot hold up the caller."""
        threading.Thread(target=self.dismiss_wait_notice, args=(task_id,), daemon=True).start()

    def notify_question(self, task_id: str, turn_id: str, question: str, choices: list[str]) -> None:
        """Notify that Codex waits for an answer, and offer its choices.

        A mobile app notify service gets one button per choice; the Codex
        integration sends the tapped one back as the reply. Any other service, and
        the persistent notification, lists the choices in the text.
        """
        title = "Codex needs input"
        notice_id = self.wait_notification_id(task_id)
        question = self._redact(question)
        choices = [self._redact(choice) for choice in choices]

        def still_waiting() -> bool:
            """Whether the question still waits; read without the worker lock, which the caller may hold."""
            task = self._tasks().get(task_id)
            return self.task_waits_on_owner(task) and str((task or {}).get("current_turn_id") or "") == turn_id

        with self._notification_lock():
            if not still_waiting():
                return
            service = str(self._read_options().get("notify_service") or "")
            if choices and turn_id and service.startswith(MOBILE_APP_NOTIFY_PREFIX):
                actions = [
                    {"action": f"{self._choice_action_prefix()}{index}_{turn_id}_{task_id}", "title": choice}
                    for index, choice in enumerate(choices)
                ]
                push = {"actions": actions, "tag": notice_id}
                ok, detail = self._call_ha_service(
                    service, {"title": title, "message": f"{question} Task: {task_id}", "data": push}
                )
                if ok:
                    return
                print(f"Notification with choices through {service} failed: {detail}", flush=True)
            options = f" Options: {'; '.join(choices)}." if choices else ""
            self._notify(title, f"{question}{options} Task: {task_id}", still_wanted=still_waiting,
                         notification_id=notice_id, push_tag=notice_id)

    def notify_permission(self, task_id: str, approval: dict[str, Any], withdrawn: threading.Event) -> None:
        """Notify that a task waits for a permission decision.

        The notification only points to the chat: the decision needs the complete
        action, which the chat shows. It carries the already redacted reason and
        never the command or the diff. `withdrawn` is set once the request no longer
        waits; a notification not delivered by then is dropped, so it cannot replace
        a later one about the task's question or failure.
        """
        subject = {"file_change": "a file change", "tool": "a tool request",
                   "question": "a question from a tool"}.get(approval.get("kind"), "a command")
        reason = " ".join(str(approval.get("reason") or "").split())
        if len(reason) > PERMISSION_REASON_MAX:
            reason = reason[:PERMISSION_REASON_MAX].rstrip() + "…"
        if reason and reason[-1] not in ".!?…":
            reason += "."
        detail = f" Reason: {reason}" if reason else ""
        notice_id = self.wait_notification_id(task_id)
        self._notify(
            "Codex needs permission",
            f"Codex is waiting for your decision on {subject}.{detail} Open the Codex chat to review it. Task: {task_id}",
            still_wanted=lambda: not withdrawn.is_set(),
            notification_id=notice_id,
            push_tag=notice_id,
        )

    def notify_permission_async(self, task_id: str, approval: dict[str, Any], withdrawn: threading.Event) -> None:
        """Send the permission notification from its own thread.

        Requests are saved while the worker lock is held, and a slow Home
        Assistant must not hold up the lock or the exchange.
        """
        threading.Thread(
            target=self._notify_permission(), args=(task_id, copy.deepcopy(approval), withdrawn), daemon=True,
        ).start()
