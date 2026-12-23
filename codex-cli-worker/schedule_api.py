"""Owner-only schedule management, and the schedule tools Codex reaches over a local socket."""
from __future__ import annotations

import copy
import json
import os
import socketserver
import threading
import time
from collections import defaultdict
from collections.abc import Callable
from contextlib import AbstractContextManager
from dataclasses import dataclass
from functools import partial, update_wrapper, wraps
from pathlib import Path
from typing import Any, Protocol

from flask import Flask, jsonify, request
from flask.typing import ResponseReturnValue
from werkzeug.wrappers import Response

import retention
import scheduling
from task_store import TaskStore

CHATS_PER_SCHEDULE = 5


class PolicyCheck(Protocol):
    """The part of policy.py that a scheduled run uses."""

    def policy_problem(self, options: dict[str, Any]) -> str: ...


class ExchangeLookup(Protocol):
    """The part of ha_data.HomeAssistantData that the scheduling socket uses."""

    def exchange_for(self, thread_id: str) -> tuple[str | None, str | None]: ...


@dataclass
class ScheduleWorker:
    """What this module uses of the worker: its Flask app, the chat store, sign-in checks and task start.

    server.py builds one with its own objects and functions, each passed by name, so a search finds every use.
    tests/test_scheduling.py fails when the code below reads a name that is not a field here.
    """

    app: Flask
    # The chats and their lock, which also guards `message_queue`.
    store: TaskStore
    message_queue: list[dict[str, Any]]
    ha_data: ExchangeLookup
    protected_policy: PolicyCheck
    CONTINUABLE_STATUSES: frozenset[str]
    DEFAULT_CHAT_SETTINGS: dict[str, Any]
    # The app's data folder, read at each use as the chat store reads its folders.
    data_root: Callable[[], Path]
    # (task_id) -> whether no turn can start in this chat now: it works, or as many chats work as the owner allows.
    # With an empty task_id only the number counts. Call under the store's lock.
    full_locked: Callable[[str], bool]
    # (task_id, still_due) -> (outcome, message).
    delete_chat: Callable[..., tuple[str, str]]
    # (action) -> (the Home Assistant administrator who asks, or None with the refusal).
    ingress_admin: Callable[..., tuple[dict[str, str] | None, str]]
    new_turn: Callable[[str], dict[str, Any]]
    # (task_id, title, prompt, settings, turn).
    open_task: Callable[[str, str, str, dict[str, Any], dict[str, Any]], None]
    # (task_id, task, turn, settings).
    open_turn: Callable[[str, dict[str, Any], dict[str, Any], dict[str, Any]], None]
    # (payload, task) -> the chat settings, or ValueError.
    parse_chat_settings: Callable[..., dict[str, Any]]
    read_options: Callable[[], dict[str, Any]]
    record_background_start_failure: Callable[[str, Exception], None]
    redact: Callable[[str], str]
    session_available: Callable[[str], bool]
    # Wraps a route so that it runs only for an Ingress request or one with the worker API token.
    require_auth: Callable[[Callable[..., ResponseReturnValue]], Callable[..., ResponseReturnValue]]
    resolve_chat_settings: Callable[[dict[str, Any], dict[str, Any]], dict[str, Any]]
    # The Home Assistant IANA time zone name, or None while Home Assistant gives none.
    schedule_timezone: Callable[[], str | None]
    # (task_id, prompt, session_id, reply) -> the runner thread.
    start_background_task: Callable[..., threading.Thread]
    # (task) -> whether nobody attends the chat's current exchange. Call under the store's lock.
    unattended_run: Callable[[dict[str, Any]], bool]
    update_task: Callable[..., bool]


class Worker:
    """The scheduling.TaskRunner that starts a scheduled run as an ordinary task of the worker."""

    def __init__(self, worker: ScheduleWorker, due_chat: Callable[[], str] = lambda: '') -> None:
        """due_chat gives the chat that the next due run continues, or '' (Service.due_chat)."""
        self.worker = worker
        self.due_chat = due_chat

    def dispatch_slot(self) -> AbstractContextManager[Any]:
        """Return the worker lock, which the Engine holds while it picks and starts a due run."""
        return self.worker.store.lock

    def busy(self) -> bool:
        """Say whether a due run must wait: every place is taken, a message waits, or the run's own chat works.

        Without the last check the Engine would reserve the run, meet Busy in submit and write a deferred run at
        each pass, for as long as that chat works.
        """
        with self.worker.store.lock:
            return self.worker.full_locked(self.due_chat()) or bool(self.worker.message_queue)

    def snapshot(self, task_id: str) -> dict[str, Any] | None:
        """Return a copy of the task's record, or None when there is no such task."""
        with self.worker.store.lock:
            return copy.deepcopy(self.worker.store.tasks.get(task_id))

    def old_schedule_chats(self, store: scheduling.Store) -> set[str]:
        """Find chats older than the five most recent openings per schedule. Call under the worker lock.

        A chat opened before the first start of a version with this cleanup is not counted and never found.
        """
        by_schedule = defaultdict(list)
        for task_id, task in self.worker.store.tasks.items():
            schedule_id = task.get('schedule_id')
            if task.get('task_source') != 'schedule' or not schedule_id:
                continue
            created = retention.seconds_of(task.get('created_at'))
            if created is not None and created >= store.chat_cleanup_from:
                by_schedule[schedule_id].append((created, task_id))
        return {task_id for chats in by_schedule.values()
                for _, task_id in sorted(chats, reverse=True)[CHATS_PER_SCHEDULE:]}

    def trim_schedule_chats(self, store: scheduling.Store) -> None:
        """Remove older schedule-only chats through the normal chat deletion path."""
        with self.worker.store.lock:
            candidates = self.old_schedule_chats(store)

        def still_due(task_id: str) -> bool:
            # delete_chat calls this with the worker lock. A concurrent reply can save a turn or queue one.
            task = self.worker.store.tasks[task_id]
            turns = task.get('turns') or []
            if (task.get('pinned') or task.get('history_incomplete') or task.get('reply_history')
                    or task.get('status') not in {'completed', 'failed', 'cancelled', 'interrupted'}
                    or len(turns) != 1 or turns[0].get('task_source') != 'schedule'):
                return False
            if any(entry['task_id'] == task_id for entry in self.worker.message_queue):
                return False
            return task_id in self.old_schedule_chats(store) and task_id not in store.protected_chat_ids()

        for task_id in candidates:
            if task_id and scheduling.CHAT_ID.fullmatch(task_id):
                self.worker.delete_chat(task_id, still_due)

    def submit(self, task_id: str, prompt: str, mode: str, name: str, schedule_id: str,
               model: str | None = None, chat_id: str = '') -> scheduling.Placed:
        """Start a run through the normal task path; its metadata is durable before the runner starts.

        model is the schedule's own model, or None to follow the add-on's. chat_id
        is the chat the schedule was made in: the run continues that chat while it
        can (see continuable), else it starts the new chat task_id. The run keeps
        the schedule's mode and model, never the chat's own, so the chat's saved
        settings stay as they are for the owner's next message. Returns
        scheduling.Placed.
        """
        options = self.worker.read_options()
        problem = self.worker.protected_policy.policy_problem(options)
        if problem:
            raise ValueError('The configured sandbox policy refuses this task.')
        with self.worker.store.lock:
            if self.worker.full_locked(chat_id) or self.worker.message_queue:
                raise scheduling.Busy('The assistant is busy.')
            settings = dict(self.worker.DEFAULT_CHAT_SETTINGS)
            if model:
                settings['model'] = model
            turn = self.worker.new_turn(prompt)
            # The exchange carries its own source and mode, so a run in the owner's chat is unattended
            # only for this exchange (server.unattended_mode).
            turn.update(task_source='schedule', background_mode=mode)
            turn['execution_settings'] = self.worker.resolve_chat_settings(settings, options)
            source = self.continuable(chat_id)
            if source is not None:
                self.continue_chat(chat_id, source, turn)
                return scheduling.Placed(chat_id, turn['turn_id'])
            self.worker.store.active_runners.add(task_id)
            try:
                self.worker.open_task(task_id, name, prompt, settings, turn)
                self.worker.update_task(task_id, background_mode=mode, schedule_id=schedule_id, task_source='schedule',
                                        unread=True)
                self.worker.start_background_task(task_id, prompt)
            except Exception as exc:
                self.worker.record_background_start_failure(task_id, exc)
                raise
            return scheduling.Placed(task_id, turn['turn_id'])

    def continuable(self, chat_id: str) -> dict[str, Any] | None:
        """Return the saved chat a run may continue, or None for a new chat; call with the lock held.

        None when no chat is named, or the chat is deleted, archived, still has an
        exchange that has not ended, or has no Codex session to resume.
        """
        task = self.worker.store.tasks.get(chat_id) if chat_id else None
        if task is None or task.get('archived') or task.get('status') not in self.worker.CONTINUABLE_STATUSES:
            return None
        session_id = str(task.get('session_id') or '')
        return task if session_id and self.worker.session_available(session_id) else None

    def continue_chat(self, chat_id: str, task: dict[str, Any], turn: dict[str, Any]) -> None:
        """Add the run to the chat as its next exchange, mark the chat unread and start it; call with the lock held."""
        self.worker.store.active_runners.add(chat_id)
        try:
            self.worker.open_turn(chat_id, task, turn,
                                  task.get('chat_settings') or dict(self.worker.DEFAULT_CHAT_SETTINGS))
            self.worker.update_task(chat_id, unread=True)
            self.worker.start_background_task(chat_id, str(task.get('prompt') or ''), session_id=task['session_id'],
                                              reply=turn['message'])
        except Exception as exc:
            self.worker.record_background_start_failure(chat_id, exc)
            raise

PAGE_LIMIT = 20
DEFAULT_PAGE_LIMIT = 10


def page_arguments(operation: str, args: dict[str, Any]) -> tuple[int, int]:
    """Return (offset, limit) for a list_schedules call.

    A limit outside 1-20 is clamped rather than refused, so a model that asks
    for 50 gets the first 20 and a next_offset to continue from. A value that
    is not a whole number is refused with its reason, since guessing what the
    caller meant would be worse.
    """
    if set(args) - {'offset', 'limit'}:
        raise ValueError(f'{operation} accepts only offset and limit.')
    maximum = scheduling.LISTED
    offset = args.get('offset', 0)
    limit = args.get('limit', DEFAULT_PAGE_LIMIT)
    # bool is a subclass of int; true and false are not page numbers.
    if type(offset) is not int or not 0 <= offset <= maximum:
        raise ValueError(f'offset must be a whole number from 0 to {maximum}.')
    if type(limit) is not int:
        raise ValueError(f'limit must be a whole number; up to {PAGE_LIMIT} items are returned per page.')
    return offset, min(max(limit, 1), PAGE_LIMIT)


def proposal_answer(item: dict[str, Any], zone: str) -> dict[str, Any]:
    """Tell Codex what happens to its proposal, with the next run in the home's time zone.

    Codex repeats this answer to the owner, so the time is written out in the
    Home Assistant time zone (a reply once gave the owner a UTC time).
    """
    if item['approved']:
        message = 'This one-time wakeup is on. It runs in this chat at next_run. Tell the owner that time as written.'
    else:
        message = ('Waiting for owner approval on the Codex page. '
                   'Tell the owner times in the Home Assistant time zone, as next_run shows.')
    return {'ok': True, 'schedule_id': item['id'], 'approved': item['approved'], 'enabled': item['enabled'],
            'next_run': scheduling.local_text(item['next_due'], zone), 'timezone': zone, 'message': message}


class Service:
    """The schedules database and engine, the scheduler thread, and the socket that Codex's tools call."""

    def __init__(self, worker: ScheduleWorker) -> None:
        self.worker = worker
        self.runner = Worker(worker, self.due_chat)
        self._engine: scheduling.Engine | None = None
        self._path: Path | None = None
        self._lock = threading.Lock()
        self.stop = threading.Event()
        self.thread: threading.Thread | None = None

    def engine(self) -> scheduling.Engine:
        """Return the engine for the current data folder, and keep its time zone equal to Home Assistant's."""
        path = Path(self.worker.data_root()) / 'schedules.sqlite3'
        zone = self.worker.schedule_timezone()
        with self._lock:
            if path != self._path or self._engine is None:  # The second test is for the type checker only.
                self._engine = scheduling.Engine(scheduling.Store(path, zone=zone), self.runner)
                self._path = path
            elif self._engine.store.timezone != zone:
                if zone is not None:
                    self._engine.store.set_timezone(zone, time.time())
                else:
                    self._engine.store.timezone = None
            return self._engine

    def due_chat(self) -> str:
        """Return the chat that the run due first continues, or '' when none is due or it opens a new chat."""
        if self._engine is None:
            return ''
        now = time.time()
        due = [row for row in self._engine.store.schedules()
               if row['enabled'] and row['approved'] and row['next_due'] is not None and row['next_due'] <= now]
        # Of two due at the same time the first listed, as in Engine.dispatch_due.
        return str(min(due, key=lambda row: row['next_due'])['chat_id']) if due else ''

    def log_held_schedules(self) -> None:
        """Say once, at start, that scheduled runs are off and how many saved schedules wait."""
        if scheduling.SCHEDULED_RUNS:
            return
        try:
            held = len(self.engine().store.schedules())
        except Exception:
            print('Scheduled runs are off; the saved schedules could not be counted.', flush=True)
            return
        print(f'Scheduled runs are off in this version; {held} saved schedule(s) kept and not run.', flush=True)

    def dispatch(self, payload: Any) -> dict[str, Any]:
        """Propose a schedule or read the list, for the chat whose running exchange the thread id names."""
        if not isinstance(payload, dict) or set(payload) != {'operation', 'arguments', 'thread_id'}:
            raise ValueError('A scheduling request needs exactly operation, arguments and thread_id.')
        # Refresh cached HA metadata before taking the worker lock. Validate the
        # turn afterward, since it may expire while a slow HA request completes.
        store = self.engine().store
        with self.worker.store.lock:
            task_id, _exchange = self.worker.ha_data.exchange_for(payload['thread_id'])
            if task_id is None:
                raise ValueError('This exchange has ended.')
            operation, args = payload['operation'], payload['arguments']
            if not isinstance(args, dict):
                raise ValueError('Arguments must be an object.')
            if operation == 'propose_schedule':
                spec = args.get('spec')
                if (isinstance(spec, dict) and spec.get('kind') == 'once'
                        and self.worker.unattended_run(self.worker.store.tasks[task_id])):
                    # A wakeup is on when saved, so runs that set the next one would go on with no person's yes.
                    raise ValueError('A scheduled run cannot set a one-time wakeup. Say in your answer what should run '
                                     'later and when, so that the owner can ask for it.')
                item = store.save(args, owner=False, author='codex', now=time.time(), made_in=task_id)
                return proposal_answer(item, store.timezone)
            if operation == 'list_schedules':
                offset, limit = page_arguments(operation, args)
                # Spent wakeups past the first LISTED rows are left out; every active schedule and proposal is in.
                rows = store.schedules()[:scheduling.LISTED]
                page = rows[offset:offset + limit]
                for row in page:
                    for key in scheduling.OWNER_FIELDS:
                        row.pop(key, None)  # The owner's chat and model are not Codex's to read.
                    row['prompt'] = self.worker.redact(row['prompt'])[:512]
                    row['name'] = self.worker.redact(row['name'])
                    # The time in the Home Assistant zone, so Codex need not convert next_due itself.
                    row['next_run'] = (scheduling.local_text(row['next_due'], store.timezone)
                                       if row.get('next_due') is not None and store.timezone else None)
                return {'ok': True, 'timezone': store.timezone, 'items': page,
                        'next_offset': offset + limit if offset + limit < len(rows) else None,
                        'text_limit': 512}
            raise ValueError('Unsupported scheduling operation; approvals are owner-only.')

    def answer(self, raw: bytes | str) -> dict[str, Any]:
        """Run one socket request and say in plain words why it was refused.

        The ValueError and LookupError messages raised on this path are fixed
        sentences written for the caller (they never quote request or stored
        text), so they are passed on; anything else stays generic.
        """
        if len(raw) > 65536:
            return {'ok': False, 'error': 'The request is larger than 64 KiB.'}
        try:
            payload = json.loads(raw)
        except ValueError:
            return {'ok': False, 'error': 'The request is not valid JSON.'}
        # The order of these branches matters. KeyError and IndexError are LookupErrors, and
        # UnicodeError is a ValueError; their first argument is a key, an index or a codec
        # name, not a sentence, so they are caught before the branch that passes it on.
        try:
            return self.dispatch(payload)
        except (KeyError, IndexError):
            return {'ok': False, 'error': 'Invalid, refused or expired scheduling request.'}
        except UnicodeError:
            # A lone surrogate, such as JSON "\ud800", cannot be encoded for storage.
            return {'ok': False, 'error': 'The text holds a character that cannot be stored.'}
        except (ValueError, LookupError) as exc:
            reason = exc.args[0] if exc.args and isinstance(exc.args[0], str) else ''
            return {'ok': False, 'error': reason or 'Invalid, refused or expired scheduling request.'}
        except Exception:
            return {'ok': False, 'error': 'Invalid, refused or expired scheduling request.'}

    def serve(self, path: str | os.PathLike[str]) -> socketserver.ThreadingUnixStreamServer:
        """Answer the scheduling tools on a Unix socket that only this user can open, in a background thread."""
        service = self

        class Handler(socketserver.StreamRequestHandler):
            def handle(self) -> None:
                self.request.settimeout(10)
                result = service.answer(self.rfile.readline(65537))
                encoded = json.dumps(result).encode() + b'\n'
                if len(encoded) > 65536:
                    encoded = b'{"ok":false,"error":"Response too large; use a smaller page."}\n'
                try:
                    self.wfile.write(encoded)
                except OSError:
                    pass

        Path(path).unlink(missing_ok=True)
        server = socketserver.ThreadingUnixStreamServer(str(path), Handler)
        server.daemon_threads = True
        os.chmod(path, 0o600)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        return server

    def start(self) -> None:
        """Start the scheduler thread, unless it already runs."""
        if self.thread and self.thread.is_alive():
            return
        self.stop.clear()
        self.thread = threading.Thread(target=self.loop, daemon=True, name='codex-scheduler')
        self.thread.start()

    def loop(self) -> None:
        """Run a scheduler pass every 5 seconds until `stop` is set."""
        while not self.stop.is_set():
            try:
                engine = self.engine()
                engine.tick()
                if scheduling.SCHEDULED_RUNS:
                    self.runner.trim_schedule_chats(engine.store)
            except Exception:
                # Task/prompt/credential text must not enter runtime logs here.
                print('Scheduled-run tick failed; check the saved run log.', flush=True)
            self.stop.wait(5)


# The owner's routes. Each handler is a module-level function that takes the worker and the service first;
# register() binds them, wraps each in `owner` and then `guarded`, and adds it to the app under the handler's name.

def no_cached_scheduled_work(response: Response) -> Response:
    """Tell the browser and any proxy not to keep a copy of a schedules answer."""
    if request.path.startswith('/schedules'):
        response.headers['Cache-Control'] = 'no-store'
    return response


def clean(worker: ScheduleWorker, value: Any) -> Any:
    """Return a copy of the value with the worker's redaction applied to every string in it."""
    if isinstance(value, str):
        return worker.redact(value)
    if isinstance(value, list):
        return [clean(worker, v) for v in value]
    if isinstance(value, dict):
        return {k: clean(worker, v) for k, v in value.items()}
    return value


def body() -> dict[str, Any]:
    """Return the request's JSON object, or refuse a body that is missing, larger than 64 KiB or not an object."""
    if request.content_length is None or request.content_length > 65536:
        raise ValueError('Use a JSON request no larger than 64 KiB.')
    value = request.get_json(silent=True)
    if not isinstance(value, dict):
        raise ValueError('Expected a JSON object.')
    return value


def guarded(func: Callable[..., ResponseReturnValue]) -> Callable[..., ResponseReturnValue]:
    """Turn the errors of a route into JSON answers: busy 409, not found 404, refused 400, anything else 503."""
    @wraps(func)
    def run(*args: Any, **kwargs: Any) -> ResponseReturnValue:
        try:
            return func(*args, **kwargs)
        except scheduling.Busy as exc:
            return jsonify(ok=False, error=str(exc)), 409
        except LookupError:
            return jsonify(ok=False, error='Record not found.'), 404
        except ValueError as exc:
            return jsonify(ok=False, error=str(exc)), 400
        except Exception:
            return jsonify(ok=False, error='Could not save or read scheduled work. No action was approved.'), 503
    return run


def owner(worker: ScheduleWorker, func: Callable[..., ResponseReturnValue]) -> Callable[..., ResponseReturnValue]:
    """Run the route only with the worker API token or Ingress, and then only for a Home Assistant administrator."""
    @worker.require_auth
    @wraps(func)
    def run(*args: Any, **kwargs: Any) -> ResponseReturnValue:
        admin, refusal = worker.ingress_admin()
        if admin is None:
            return jsonify(ok=False, error=refusal), 403
        return func(*args, **kwargs)
    return run


def schedule_payload(worker: ScheduleWorker, row: dict[str, Any]) -> dict[str, Any]:
    """Return a schedule for the page, redacted, with `prompt_redacted` true when the redaction changed its prompt."""
    result = clean(worker, row)
    result['prompt_redacted'] = result['prompt'] != row['prompt']
    return result


def owner_schedule(worker: ScheduleWorker, service: Service, data: dict[str, Any],
                   schedule_id: str | None = None) -> dict[str, Any]:
    """Check what only the worker knows about an owner's schedule, then return it.

    A named model must be one the chat page offers. A chat must exist when the
    schedule first names it; a schedule outlives a chat that is deleted later.
    """
    if data.get('model') is not None:
        worker.parse_chat_settings({'chat_settings': {'model': data['model']}})
    chat_id = data.get('chat_id')
    if chat_id and isinstance(chat_id, str):
        store = service.engine().store
        saved = next((row['chat_id'] for row in store.schedules() if row['id'] == schedule_id), '')
        with worker.store.lock:
            known = chat_id in worker.store.tasks
        if chat_id != saved and not known:
            raise ValueError('That chat no longer exists. Open the schedule from another chat or from Settings.')
    return data


def state(worker: ScheduleWorker, service: Service) -> ResponseReturnValue:
    """Return the page's view: the switch, schedules, runs, time zone and limits."""
    engine = service.engine()
    # A scheduler tick owns this lock while reserving and saving a task. A page
    # refresh must not mark that tiny in-flight gap interrupted.
    with engine.tick_lock:
        engine.reconcile()
        shown = scheduling.SCHEDULED_RUNS
        return jsonify(ok=True, scheduled_runs=shown,
                       schedules=[schedule_payload(worker, row) for row in engine.store.schedules()] if shown else [],
                       runs=clean(worker, engine.store.runs()) if shown else [],
                       timezone=engine.store.timezone,
                       timezone_error='' if engine.store.timezone else 'Home Assistant time zone unavailable; schedule entry and dispatch are paused.',
                       limits={'proposals': scheduling.MAX_PROPOSALS, 'schedules': scheduling.MAX_SCHEDULES, 'daily_runs': scheduling.MAX_DAILY_RUNS,
                               'schedule_daily_runs': scheduling.MAX_SCHEDULE_DAILY_RUNS})


def require_scheduled_runs() -> None:
    """Answer 404 for a change while scheduled runs are switched off."""
    if not scheduling.SCHEDULED_RUNS:
        raise LookupError()


def schedules_list(worker: ScheduleWorker, service: Service) -> ResponseReturnValue:
    """GET /schedules: the page's view."""
    return state(worker, service)


def schedules_create(worker: ScheduleWorker, service: Service) -> ResponseReturnValue:
    """POST /schedules: save a new owner's schedule, approved and enabled."""
    require_scheduled_runs()
    value = service.engine().store.save(owner_schedule(worker, service, body()), owner=True, now=time.time())
    return jsonify(ok=True, schedule=schedule_payload(worker, value)), 201


def schedules_edit(worker: ScheduleWorker, service: Service, schedule_id: str) -> ResponseReturnValue:
    """PATCH /schedules/<schedule_id>: replace a saved schedule with the owner's edit."""
    require_scheduled_runs()
    value = service.engine().store.save(owner_schedule(worker, service, body(), schedule_id), owner=True, now=time.time(), schedule_id=schedule_id)
    return jsonify(ok=True, schedule=schedule_payload(worker, value))


def schedules_action(worker: ScheduleWorker, service: Service, schedule_id: str, action: str) -> ResponseReturnValue:
    """POST /schedules/<schedule_id>/<action>: approve, pause, resume or delete; approval refuses a redacted prompt."""
    require_scheduled_runs()
    data = body()
    if set(data) - {'revision'}:
        raise ValueError('Unexpected action fields.')
    store = service.engine().store
    if action == 'approve':
        schedule = next((item for item in store.schedules() if item['id'] == schedule_id), None)
        if schedule is None:
            raise LookupError()
        if worker.redact(schedule['prompt']) != schedule['prompt']:
            raise ValueError('This proposal contains redacted text. Edit it to review a complete prompt before approving.')
    store.action(schedule_id, action, time.time(), data.get('revision'))
    return jsonify(ok=True)


# (method, URL rule, handler); the handler's name is the Flask endpoint name.
ROUTES: tuple[tuple[str, str, Callable[..., ResponseReturnValue]], ...] = (
    ('GET', '/schedules', schedules_list),
    ('POST', '/schedules', schedules_create),
    ('PATCH', '/schedules/<schedule_id>', schedules_edit),
    ('POST', '/schedules/<schedule_id>/<action>', schedules_action),
)


def register(worker: ScheduleWorker) -> Service:
    """Add the owner's schedule routes to the worker's app and return the scheduling service."""
    service = Service(worker)
    app = worker.app
    app.after_request(no_cached_scheduled_work)
    for method, rule, handler in ROUTES:
        bound = update_wrapper(partial(handler, worker, service), handler)
        app.add_url_rule(rule, endpoint=handler.__name__, view_func=guarded(owner(worker, bound)), methods=[method])
    return service
