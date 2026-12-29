"""The account's model list and the usage read that comes with it: the two `codex app-server` reads
(`model/list` and `account/rateLimits/read`), the live model list the chat page offers, and the usage state the
page and the sensors read.

This code was moved out of server.py. Each function here takes the worker's names as its first argument, a
`WorkerNames` that server.py builds once for itself, and reads them at the moment of the call: every reader of that
object reads the name in server.py then, so a test that replaces a name on server reaches the moved code too. The
state (the two dicts and their locks), the two numbers, the model settings and the built-in model list stay in
server.py, and this module never imports server.py.

An error OpenAI's service answers with never leaves this module: `fetch_codex_usage` keeps that text to itself,
and only the fixed texts of USAGE_FAILURE_MESSAGES reach the page and the sensors.
"""
from __future__ import annotations

import json
import queue
import subprocess
import threading
import time
from contextlib import suppress
from datetime import datetime
from typing import Any, Callable, NamedTuple, TextIO

from account_access import rejected_sign_in_error
from exchange_wait import terminate_and_reap_process


class WorkerNames:
    """The names of server.py that the moved code reads.

    Each one is a small function that reads the name in server.py at the moment of the call, so a test that
    replaces a name on server reaches the moved code too. They are the two dicts with their locks, the two numbers,
    what the worker knows of the account and of the running chat, the two reads and the model list they feed, the
    built-in model list with the rules that parse Codex's answer, and the log's clock with its diagnostic line.
    """

    def __init__(self, usage_state: Callable[[], dict[str, Any]], usage_lock: Callable[[], Any],
                 model_list_state: Callable[[], dict[str, Any]], model_list_lock: Callable[[], Any],
                 usage_refresh_interval_seconds: Callable[[], int],
                 rate_limits_timeout_seconds: Callable[[], int],
                 codex_binary_path: Callable[[], str | None], codex_env: Callable[[], dict[str, str]],
                 codex_workdir: Callable[[], str], codex_login_status: Callable[[], dict[str, Any]],
                 auth_signature: Callable[[], Any], record_sign_in_check: Callable[[str, Any], bool],
                 active_task_id: Callable[[], str | None], account_access: Callable[[], Any],
                 read_codex_models: Callable[[str], list[dict[str, Any]]],
                 read_codex_rate_limits: Callable[[str], dict[str, Any]], refresh_models: Callable[[], None],
                 live_models: Callable[..., tuple[Any, ...] | None],
                 chat_model: Callable[..., Any], builtin_models: Callable[[], tuple[Any, ...]],
                 chat_model_efforts: Callable[[], dict[str, tuple[str, ...]]],
                 chat_model_fast: Callable[[], dict[str, bool | None]],
                 retired_chat_models: Callable[[], dict[str, Any]], retired_models: Callable[[], dict[str, str]],
                 model_id_re: Callable[[], Any], effort_re: Callable[[], Any], fast_service_tier: Callable[[], str],
                 model_list_as_is: Callable[[], Any], model_list_max_models: Callable[[], int],
                 model_list_timeout_seconds: Callable[[], int], model_list_max_pages: Callable[[], int],
                 model_list_ttl_seconds: Callable[[], int], model_list_retry_seconds: Callable[[], int],
                 utc_now: Callable[[], str], diagnostic_error: Callable[[Any], str]) -> None:
        """Keep the readers; each reads the name in server.py at the moment of the call."""
        self.usage_state = usage_state
        self.usage_lock = usage_lock
        self.model_list_state = model_list_state
        self.model_list_lock = model_list_lock
        self.usage_refresh_interval_seconds = usage_refresh_interval_seconds
        self.rate_limits_timeout_seconds = rate_limits_timeout_seconds
        self.codex_binary_path = codex_binary_path
        self.codex_env = codex_env
        self.codex_workdir = codex_workdir
        self.codex_login_status = codex_login_status
        self.auth_signature = auth_signature
        self.record_sign_in_check = record_sign_in_check
        self.active_task_id = active_task_id
        self.account_access = account_access
        self.read_codex_models = read_codex_models
        self.read_codex_rate_limits = read_codex_rate_limits
        self.refresh_models = refresh_models
        self.live_models = live_models
        self.chat_model = chat_model
        self.builtin_models = builtin_models
        self.chat_model_efforts = chat_model_efforts
        self.chat_model_fast = chat_model_fast
        self.retired_chat_models = retired_chat_models
        self.retired_models = retired_models
        self.model_id_re = model_id_re
        self.effort_re = effort_re
        self.fast_service_tier = fast_service_tier
        self.model_list_as_is = model_list_as_is
        self.model_list_max_models = model_list_max_models
        self.model_list_timeout_seconds = model_list_timeout_seconds
        self.model_list_max_pages = model_list_max_pages
        self.model_list_ttl_seconds = model_list_ttl_seconds
        self.model_list_retry_seconds = model_list_retry_seconds
        self.utc_now = utc_now
        self.diagnostic_error = diagnostic_error


def usage_status_payload(worker: WorkerNames) -> dict[str, Any]:
    """Return a copy of the Codex usage state without the worker's internal fields."""
    with worker.usage_lock():
        payload = {k: v for k, v in worker.usage_state().items() if not k.startswith("_")}
    # Only the fixed texts of USAGE_FAILURE_MESSAGES leave the worker, even from an older cached failure.
    if payload.get("rate_limits_error"):
        category = payload.get("rate_limits_error_category")
        category = category if category in USAGE_FAILURE_MESSAGES else "unavailable"
        payload["rate_limits_error_category"] = category
        payload["rate_limits_error"] = USAGE_FAILURE_MESSAGES[category]
        payload["raw_excerpt"] = ""
    if payload.get("error"):
        payload["error"] = usage_error_text(payload.get("rate_limits_error_category", ""))
        payload["raw_excerpt"] = ""
    return payload


def _update_usage_state(worker: WorkerNames, **updates: Any) -> None:
    """Store new values in the usage state and note when it was updated."""
    with worker.usage_lock():
        usage_state = worker.usage_state()
        usage_state.update(updates)
        usage_state["updated_at"] = worker.utc_now()
        usage_state["_updated_monotonic"] = time.monotonic()


def forget_default_model(worker: WorkerNames) -> None:
    """Forget the model the live list named, as the account may have changed."""
    with worker.model_list_lock():
        worker.model_list_state()["default"] = None


# A window this long or shorter is the 5-hour one; one of a week or longer is the weekly one.
FIVE_HOUR_WINDOW_MAX_MINUTES = 24 * 60
WEEKLY_WINDOW_MIN_MINUTES = 7 * 24 * 60


def _queue_app_server_lines(stream: TextIO, lines: queue.Queue[str | None]) -> None:
    """Put each line the app-server writes on the queue, then None at end of output."""
    try:
        for line in stream:
            lines.put(line)
    except (OSError, ValueError):
        pass
    finally:
        lines.put(None)


def _read_app_server_reply(lines: queue.Queue[str | None], request_id: int, deadline: float) -> dict[str, Any]:
    """Return the result of one app-server request, skipping notices; raise on an error, a timeout or EOF.

    The lines come from a reader thread, so several messages that arrive in one chunk are each seen
    at once (a select on the pipe would not see the ones already buffered by the text reader).
    """
    while True:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            break
        try:
            line = lines.get(timeout=remaining)
        except queue.Empty:
            break
        if line is None:
            raise RuntimeError("Codex closed the usage connection")
        message = json.loads(line)
        if message.get("id") != request_id:
            continue
        if "error" in message:
            raise RuntimeError(str((message["error"] or {}).get("message") or "usage read failed"))
        return message.get("result") or {}
    raise TimeoutError("Codex did not answer the usage read in time")


# Codex's own name for the switch that keeps Remote Control out of an app-server. Only the host may offer the house to
# the ChatGPT app. It is not in codex_env, which the host's own commands use too.
NO_REMOTE_CONTROL_ENV = "CODEX_INTERNAL_APP_SERVER_REMOTE_CONTROL_DISABLED"


def without_remote_control(env: dict[str, str]) -> dict[str, str]:
    """Return the environment for a `codex app-server` that the worker starts itself."""
    return {**env, NO_REMOTE_CONTROL_ENV: "1"}


def _with_app_server(
    worker: WorkerNames,
    codex: str,
    timeout: float,
    request_fn: Callable[[Callable[[dict[str, Any]], None], queue.Queue[str | None], float], Any],
) -> Any:
    """Start `codex app-server`, complete initialization, run `request_fn`, and clean up the child and its pipes."""
    proc = subprocess.Popen(
        [codex, "app-server", "--config", "check_for_update_on_startup=false"],
        cwd=worker.codex_workdir(), env=without_remote_control(worker.codex_env()),
        stdin=subprocess.PIPE, stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL, text=True, bufsize=1,
    )
    reader: threading.Thread | None = None
    try:
        assert proc.stdin is not None and proc.stdout is not None
        deadline = time.monotonic() + timeout
        lines: queue.Queue[str | None] = queue.Queue()
        reader = threading.Thread(target=_queue_app_server_lines, args=(proc.stdout, lines), daemon=True)
        reader.start()

        def send(message: dict[str, Any]) -> None:
            proc.stdin.write(json.dumps(message) + "\n")
            proc.stdin.flush()

        send({"id": 1, "method": "initialize", "params": {"clientInfo": {
            "name": "home_assistant_worker", "title": "Home Assistant", "version": "1"}}})
        _read_app_server_reply(lines, 1, deadline)
        send({"method": "initialized"})
        return request_fn(send, lines, deadline)
    finally:
        if proc.stdin is not None:
            with suppress(OSError, ValueError):
                proc.stdin.close()
        terminate_and_reap_process(proc, terminate_timeout=3, kill_timeout=2)
        if reader is not None:
            reader.join(timeout=1)
        if (reader is None or not reader.is_alive()) and proc.stdout is not None:
            with suppress(OSError, ValueError):
                proc.stdout.close()


def read_codex_rate_limits(worker: WorkerNames, codex: str) -> dict[str, Any]:
    """Ask `codex app-server` for the account's rate limits (`account/rateLimits/read`) and return its result."""
    def request(send: Callable[[dict[str, Any]], None], lines: queue.Queue[str | None],
                deadline: float) -> dict[str, Any]:
        send({"id": 2, "method": "account/rateLimits/read", "params": {}})
        return _read_app_server_reply(lines, 2, deadline)

    return _with_app_server(worker, codex, worker.rate_limits_timeout_seconds(), request)


def read_codex_models(worker: WorkerNames, codex: str) -> list[dict[str, Any]]:
    """Ask `codex app-server` for the account's model list (`model/list`, every page) and return its entries."""
    def request(send: Callable[[dict[str, Any]], None], lines: queue.Queue[str | None],
                deadline: float) -> list[dict[str, Any]]:
        entries: list[dict[str, Any]] = []
        cursor = None
        for page in range(worker.model_list_max_pages()):
            send({"id": 2 + page, "method": "model/list", "params": {"cursor": cursor} if cursor else {}})
            result = _read_app_server_reply(lines, 2 + page, deadline)
            data = result.get("data")
            if not isinstance(data, list):
                raise RuntimeError("Codex sent a model list without entries")
            entries.extend(entry for entry in data if isinstance(entry, dict))
            cursor = result.get("nextCursor")
            if not isinstance(cursor, str) or not cursor:
                break
        return entries

    return _with_app_server(worker, codex, worker.model_list_timeout_seconds(), request)


def parse_fast_tier(worker: WorkerNames, entry: dict[str, Any]) -> bool | None:
    """Return a `model/list` entry's Fast state as ChatModel.fast: None without the Fast tier, else its default."""
    tiers = entry.get("serviceTiers")
    tier_id = worker.fast_service_tier()
    if not isinstance(tiers, list) or not any(
            isinstance(tier, dict) and tier.get("id") == tier_id for tier in tiers):
        return None
    return entry.get("defaultServiceTier") == tier_id


def parse_codex_models(worker: WorkerNames, entries: list[dict[str, Any]]) -> tuple[Any, ...]:
    """Return a ChatModel for each model the picker shows: not hidden, with a plain id and levels.

    An entry with a field of the wrong type is left out, not guessed at; so is a model with no level.
    The account's default model comes first, as Codex orders its own picker.
    """
    model_id_re, effort_re = worker.model_id_re(), worker.effort_re()
    retired, limit = worker.retired_models(), worker.model_list_max_models()
    models: list[Any] = []
    seen: set[str] = set()
    for entry in sorted(entries, key=lambda item: item.get("isDefault") is not True):
        model, label, levels = entry.get("id"), entry.get("displayName"), entry.get("supportedReasoningEfforts")
        if entry.get("hidden") is not False or not isinstance(model, str) or not model_id_re.fullmatch(model):
            continue
        if model in seen or model in retired or not isinstance(levels, list):
            continue
        efforts = tuple(dict.fromkeys(
            level.get("reasoningEffort") for level in levels if isinstance(level, dict)
            and isinstance(level.get("reasoningEffort"), str) and effort_re.fullmatch(level["reasoningEffort"])))
        if not efforts:
            continue
        label = label.strip() if isinstance(label, str) and label.strip() and label.isprintable() else model
        models.append(worker.chat_model(model, label[:100], efforts, parse_fast_tier(worker, entry)))
        seen.add(model)
        if len(models) >= limit:
            break
    return tuple(models)


class CodexDefault(NamedTuple):
    """The model Codex's live list marks as the account's default, and the level Codex gives it."""

    model: str
    effort: str


def parse_codex_default(entries: list[dict[str, Any]],
                        models: tuple[Any, ...]) -> CodexDefault | None:
    """Return the entry marked isDefault as a CodexDefault, or None when no offered model is marked.

    Its level is defaultReasoningEffort when the model offers it, else medium when offered, else its first level.
    """
    offered = {model.id: model.efforts for model in models}
    for entry in entries:
        model = entry.get("id")
        if entry.get("isDefault") is True and model in offered:
            effort = entry.get("defaultReasoningEffort")
            efforts = offered[model]
            if effort not in efforts:
                effort = "medium" if "medium" in efforts else efforts[0]
            return CodexDefault(model, effort)
    return None


def refresh_models(worker: WorkerNames) -> None:
    """Read the live model list once and keep it; on a failure keep the last good list (or none)."""
    codex = worker.codex_binary_path()
    models = default = None
    try:
        if codex:
            entries = worker.read_codex_models(codex)
            models = parse_codex_models(worker, entries) or None
            default = parse_codex_default(entries, models or ())
    except Exception as exc:  # noqa: BLE001 - any failure leaves the built-in or last good list in use
        print(f"Could not read the model list from Codex: {worker.diagnostic_error(exc)}", flush=True)
    with worker.model_list_lock():
        model_list_state = worker.model_list_state()
        model_list_state["reading"] = False
        model_list_state["tried_at"] = time.monotonic()
        if models:
            model_list_state.update(models=models, default=default, read_at=time.monotonic())


def live_models(worker: WorkerNames, wait: bool = False) -> tuple[Any, ...] | None:
    """Return the account's live model list, or None until a read succeeded.

    A stale or missing list starts one read in the background, at most one at a time and not more often
    than the worker's retry interval after a failure. With wait=True and no list yet, the caller reads it now
    (bounded by the worker's read limit), as a check that refuses a model needs it.
    """
    now = time.monotonic()
    with worker.model_list_lock():
        state = worker.model_list_state()
        fresh = state["read_at"] is not None and now - state["read_at"] < worker.model_list_ttl_seconds()
        due = not worker.model_list_as_is().get() and not fresh and not state["reading"] and (
            state["tried_at"] is None or now - state["tried_at"] >= worker.model_list_retry_seconds())
        if due:
            state["reading"] = True
        models = state["models"]
    if due and wait and models is None:
        worker.refresh_models()
        with worker.model_list_lock():
            return worker.model_list_state()["models"]
    if due:
        threading.Thread(target=worker.refresh_models, name="model-list", daemon=True).start()
    return models


def live_default(worker: WorkerNames) -> CodexDefault | None:
    """Return the account's default model and level from the live list, or None before a read or when none is marked."""
    worker.live_models()
    with worker.model_list_lock():
        return worker.model_list_state()["default"]


def chat_models(worker: WorkerNames) -> tuple[Any, ...]:
    """Return the models the chat page offers: the live list when Codex gave one, else the built-in list."""
    return worker.live_models() or worker.builtin_models()


def model_efforts(worker: WorkerNames, model: Any, wait: bool = False) -> tuple[str, ...] | None:
    """Return the levels a model offers, or None for a model neither list knows.

    The live list wins; a model only the built-in list has keeps its levels, so a saved chat on it
    still runs (Codex itself reports a model the account cannot use). Only a model_pin still asks for a retired one.
    """
    if not isinstance(model, str):
        return None
    retired = worker.retired_chat_models()
    if model in retired:
        return retired[model].efforts
    built_in = worker.chat_model_efforts()
    live = {entry.id: entry.efforts for entry in worker.live_models(wait=wait and model not in built_in) or ()}
    return live.get(model) or built_in.get(model)


def model_fast(worker: WorkerNames, model: Any) -> bool | None:
    """Return a model's ChatModel.fast: from the live list when it has the model, else from the built-in list."""
    if not isinstance(model, str):
        return None
    retired = worker.retired_chat_models()
    if model in retired:
        return retired[model].fast
    live = {entry.id: entry.fast for entry in worker.live_models() or ()}
    return live[model] if model in live else worker.chat_model_fast().get(model)


def known_efforts(worker: WorkerNames) -> set[str]:
    """Return every level that some offered model supports."""
    return {effort for model in (*worker.builtin_models(), *(worker.live_models() or ()))
            for effort in model.efforts}


def _window_reset(resets_at: Any, weekly: bool, now: datetime) -> tuple[str, str]:
    """Return a reset time in the form the Codex CLI writes it ("17:22", "13:31 on 15 Nov") and as an ISO time."""
    try:
        when = datetime.fromtimestamp(int(resets_at), tz=now.tzinfo)
    except (TypeError, ValueError, OverflowError, OSError):
        return "", ""
    text = f"{when:%H:%M} on {when.day} {when:%b}" if weekly else f"{when:%H:%M}"
    return text, when.isoformat()


def usage_from_rate_limits(result: dict[str, Any], now: datetime | None = None) -> dict[str, str]:
    """Map an `account/rateLimits/read` result onto the usage fields the sensors read.

    Each window is placed by its length, not by its slot: a plan with one weekly window sends it as
    `primary` with no `secondary`. Percentages are what is left, as the chat sidebar shows them.
    The context figures belong to a conversation, not the account, so they stay empty here.
    """
    now = now or datetime.now().astimezone()
    limits = result.get("rateLimits") if isinstance(result.get("rateLimits"), dict) else {}
    usage = {key: "" for key in ("five_hour_limit", "five_hour_percent", "five_hour_reset", "five_hour_reset_at",
                                 "weekly_limit", "weekly_percent", "weekly_reset", "weekly_reset_at",
                                 "context_remaining", "context_percent", "raw_excerpt")}
    found = []
    for slot in ("primary", "secondary"):
        window = limits.get(slot)
        if not isinstance(window, dict):
            continue
        try:
            minutes = int(window["windowDurationMins"])
            left = max(0, min(100, 100 - round(float(window["usedPercent"]))))
        except (KeyError, TypeError, ValueError):
            continue
        if minutes <= FIVE_HOUR_WINDOW_MAX_MINUTES:
            name, label, weekly = "five_hour", "5h", False
        elif minutes >= WEEKLY_WINDOW_MIN_MINUTES:
            name, label, weekly = "weekly", "weekly", True
        else:
            continue
        reset, reset_at = _window_reset(window.get("resetsAt"), weekly, now)
        usage.update({f"{name}_limit": f"{label} {left}%", f"{name}_percent": str(left),
                      f"{name}_reset": reset, f"{name}_reset_at": reset_at})
        found.append(f"{label} {left}% left" + (f" (resets {reset})" if reset else ""))
    usage["raw_excerpt"] = "account/rateLimits/read: " + ("; ".join(found) or "no usage window")
    return usage


USAGE_FAILURE_MESSAGES = {
    "unavailable": "Codex usage could not be read.",
    "sign_in_rejected": "Codex reported an expired or revoked sign-in. Sign in again.",
    "missing_window": "The usage read named no supported usage window.",
    "no_codex": "The Codex CLI was not found.",
    "signed_out": "Codex is not signed in.",
}
USAGE_UNAVAILABLE = "Codex usage is unavailable."
USAGE_DEFERRED = "A Codex task is running; usage refresh is deferred until it finishes."


def usage_error_text(category: str) -> str:
    """Return the usage error the page and the sensors show: unavailable, with the reason when one is known."""
    reason = USAGE_FAILURE_MESSAGES.get(category, "")
    return f"{USAGE_UNAVAILABLE} {reason}" if reason else USAGE_UNAVAILABLE


def usage_unavailable(category: str) -> dict[str, Any]:
    """Return a usage state with no figures, marked unavailable with the reason for the given failure."""
    empty = {key: "" for key in ("five_hour_limit", "five_hour_percent", "five_hour_reset", "five_hour_reset_at",
                                 "weekly_limit", "weekly_percent", "weekly_reset", "weekly_reset_at",
                                 "context_remaining", "context_percent", "raw_excerpt")}
    return {"status": "unavailable", "error": usage_error_text(category), **empty, "source": "", "note": "",
            "rate_limits_error": USAGE_FAILURE_MESSAGES[category], "rate_limits_error_category": category}


def fetch_codex_usage(worker: WorkerNames) -> dict[str, Any]:
    """Return the usage state from the account's own rate-limit read, or unavailable with the reason.

    While a task runs the result is "deferred": only the status and its message change, so the last figures stay.
    """
    if worker.active_task_id():
        return {"status": "deferred", "error": USAGE_DEFERRED}
    codex = worker.codex_binary_path()
    if not codex:
        return usage_unavailable("no_codex")
    if not worker.codex_login_status().get("status_ok"):
        return usage_unavailable("signed_out")
    # The sign-in the read is made with; an answer is dropped if auth.json changes before it comes.
    signature = worker.auth_signature()
    try:
        metadata = worker.read_codex_rate_limits(codex)
        usage = usage_from_rate_limits(metadata)
        worker.account_access().observe_metadata(metadata, signature)
        # OpenAI answered with this sign-in, so it is still accepted.
        worker.record_sign_in_check("ok", signature)
        if usage["five_hour_limit"] or usage["weekly_limit"]:
            return {"status": "ok", "error": "", **usage, "source": "rate_limits", "note": "", "rate_limits_error": "",
                    "rate_limits_error_category": ""}
        return usage_unavailable("missing_window")
    except Exception as exc:  # noqa: BLE001 - any failure leaves usage unavailable
        # Classify in memory, then discard the upstream text: even a redactor cannot
        # know every account identifier or future credential spelling.
        rejected = rejected_sign_in_error(exc) and worker.record_sign_in_check("rejected", signature)
        return usage_unavailable("sign_in_rejected" if rejected else "unavailable")


def _refresh_usage_worker(worker: WorkerNames, force: bool = False) -> None:
    """Fetch and store the usage status, unless a refresh is running or, when not forced, the last one is recent."""
    with worker.usage_lock():
        usage_state = worker.usage_state()
        if usage_state.get("_refreshing"):
            return
        if not force:
            last = float(usage_state.get("_updated_monotonic") or 0.0)
            if last and (time.monotonic() - last) < worker.usage_refresh_interval_seconds():
                return
        usage_state["_refreshing"] = True

    try:
        result = fetch_codex_usage(worker)
        _update_usage_state(worker, **result)
    finally:
        with worker.usage_lock():
            usage_state["_refreshing"] = False


def refresh_usage_status_async(worker: WorkerNames, force: bool = False) -> None:
    """Start a background thread that refreshes the usage status."""
    thread = threading.Thread(target=_refresh_usage_worker, args=(worker, force), daemon=True)
    thread.start()


