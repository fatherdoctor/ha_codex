"""Durable schedules and their run log; no process or network calls."""
from __future__ import annotations

import contextlib
import json
import math
import os
from pathlib import Path
import re
import sqlite3
import threading
import time
import uuid
from collections.abc import Iterator
from datetime import datetime, timedelta, timezone
from typing import Any, NamedTuple, Protocol
from zoneinfo import ZoneInfo

import policy

# Build-time switch for scheduled runs. While it is True (the 0.4 series), the pages offer schedules, Codex gets
# the scheduling tools and saved schedules fire. Set it to False to hide all of it again: the code and the saved
# schedules then stay in place, and nothing fires.
SCHEDULED_RUNS = True

MAX_SCHEDULES = 100
MAX_PROPOSALS = 20
MAX_DAILY_RUNS = 64
MAX_SCHEDULE_DAILY_RUNS = 24
MAX_RUNS = 500
RUNS_PER_SCHEDULE = 5
# Fields only the owner's editor may set: the chat a schedule was made in, and its model.
OWNER_FIELDS = frozenset({'chat_id', 'model'})
# How far ahead a cron line is searched. February 29 on one weekday can be 40 years apart: 2100 has no such day.
CRON_YEARS = 40
ZONE_UNAVAILABLE = 'Home Assistant time zone is unavailable; schedule entry is paused.'
# The refusal of a change that carries a revision that is not the row's: the row changed since the window read it.
STALE_CHANGE = 'This schedule changed since you opened it. Open the changed schedule again before changing it.'
CHAT_ID = re.compile(r'(?:[A-Za-z0-9][A-Za-z0-9._-]{0,127})?')
MODEL_ID = re.compile(r'[A-Za-z0-9][A-Za-z0-9._-]{0,79}')


class Busy(ValueError):
    """The worker is running other work, so a due schedule waits and stays due."""


class Stale(ValueError):
    """A change carries the revision the window opened with, but the row changed since: it is refused, so the draft stays."""


class Placed(NamedTuple):
    """Where the worker started a run: the chat (task id) and the exchange (turn id) in it."""
    task_id: str
    turn_id: str


ACTIVE = ('reserved', 'queued', 'running', 'waiting_for_approval', 'waiting_for_input')
ACTIVE_VALUES = '(' + ','.join('?' for _ in ACTIVE) + ')'


class TaskRunner(Protocol):
    """What the Engine uses to start and follow a scheduled run's task.

    schedule_api.Worker gives this for the add-on. The Engine also reads an optional `dispatch_slot()` context
    manager with getattr, so a runner without one (such as a test double) still works.
    """

    def busy(self, chat_id: str = '') -> bool: ...
    def snapshot(self, task_id: str) -> dict[str, Any] | None: ...
    def submit(self, task_id: str, prompt: str, mode: str, name: str, schedule_id: str,
               model: str | None = None, chat_id: str = '') -> Placed: ...


def text(value: Any, label: str, limit: int) -> str:
    """Return the value stripped, or refuse it when it is not text, is blank or is longer than the limit."""
    if not isinstance(value, str) or not value.strip() or len(value) > limit:
        raise ValueError(f'{label} must be nonempty text, at most {limit} characters.')
    return value.strip()


def cron_fields(expression: Any) -> tuple[list[set[int]], bool, bool]:
    """Parse five numeric cron fields into their sets of values.

    Return the minute, hour, day, month and weekday sets (Sunday is 0), and whether the day-of-month and the weekday
    fields start with a wildcard; cron matches either day field only when neither does.
    """
    expression = text(expression, 'cron', 256)
    parts = expression.split()
    if len(parts) != 5:
        raise ValueError('Use five numeric cron fields: minute hour day month weekday (Home Assistant time).')
    fields: list[set[int]] = []
    for part, low, high in zip(parts, (0, 0, 1, 1, 0), (59, 23, 31, 12, 7)):
        values: set[int] = set()
        for item in part.split(','):
            base, *steps = item.split('/')
            if len(steps) > 1 or (steps and (not steps[0].isdigit() or int(steps[0]) < 1)):
                raise ValueError('Invalid cron step.')
            step = int(steps[0]) if steps else 1
            if base == '*':
                start, end = low, high
            elif '-' in base:
                edges = base.split('-')
                if len(edges) != 2 or not all(v.isdigit() for v in edges):
                    raise ValueError('Invalid cron range.')
                start, end = map(int, edges)
            elif base.isdigit():
                start = int(base); end = high if steps else start
            else:
                raise ValueError('Cron fields must use numbers, *, lists, ranges or steps.')
            if not low <= start <= end <= high or step > high - low + 1:
                raise ValueError('Cron value is out of range.')
            values.update(range(start, end + 1, step))
        fields.append(values)
    fields[4] = {0 if day == 7 else day for day in fields[4]}
    # A leading wildcard keeps the other day field restrictive, including */N.
    return fields, parts[2].startswith('*'), parts[4].startswith('*')


def local_timestamp(date: datetime, zone: str) -> float:
    """Use the first repeated occurrence and reject nonexistent local wall times."""
    aware = date.replace(tzinfo=ZoneInfo(zone), fold=0)
    stamp = aware.timestamp()
    if datetime.fromtimestamp(stamp, ZoneInfo(zone)).replace(tzinfo=None) != date:
        raise ValueError('This local time does not exist because of a clock change.')
    return stamp


def next_due(spec: dict[str, Any], after: float, zone: str = 'UTC') -> float | None:
    """Return the first time after `after` when the schedule is due, or None when a one-off time has passed.

    Cron follows Home Assistant wall time; repeated minutes run only once.
    """
    if spec['kind'] == 'once':
        return spec['at'] if spec['at'] > after else None
    if spec['kind'] == 'interval':
        return after + spec['seconds']
    fields, dom_any, dow_any = cron_fields(spec['expression'])
    minutes, hours, days, months, weekdays = fields
    start = datetime.fromtimestamp(after, ZoneInfo(zone)).replace(tzinfo=None, hour=0, minute=0, second=0, microsecond=0)
    for offset in range(CRON_YEARS * 366 + 1):
        day = start + timedelta(days=offset)
        if day.month not in months:
            continue
        dom = day.day in days; dow = (day.weekday() + 1) % 7 in weekdays
        if not ((dom and dow) if dom_any or dow_any else (dom or dow)):
            continue
        for hour in sorted(hours):
            for minute in sorted(minutes):
                try:
                    stamp = local_timestamp(day.replace(hour=hour, minute=minute), zone)
                except ValueError:
                    continue
                if stamp > after:
                    return stamp
    raise ValueError(f'Cron has no occurrence in the next {CRON_YEARS} years.')


def starts_approved(owner: bool, spec: dict[str, Any]) -> bool:
    """Return whether a schedule runs without the owner's approval.

    The owner's own schedules run as saved. A one-time wakeup that Codex
    proposes runs once, at its time, as the next message in the chat it came
    from, and a step of that run that needs a permission is refused, as in any
    scheduled run. A repeating proposal waits for the owner, because it would go
    on running by itself.
    """
    return owner or spec['kind'] == 'once'


# A one-time schedule that ran is off with no next run; it cannot run again until the owner edits it, so it does
# not use up a place under MAX_SCHEDULES (otherwise every wakeup Codex ever set would fill the owner's room).
SPENT = "enabled=0 AND next_due IS NULL AND json_extract(spec, '$.kind')='once'"
# Codex's list_schedules pages end here. Rows that are not spent are at most this many (MAX_SCHEDULES approved
# plus MAX_PROPOSALS), and Store.schedules() puts them first, so spent history can never push one past the end.
LISTED = MAX_SCHEDULES + MAX_PROPOSALS


def counted(db: sqlite3.Connection, approved: int, schedule_id: str = '') -> int:
    """Return how many schedules hold a place under the limit of their kind (approved or proposals)."""
    return db.execute(f'SELECT count(*) FROM schedules WHERE approved=? AND id!=? AND NOT ({SPENT})',
                      (approved, schedule_id)).fetchone()[0]


def local_text(stamp: float, zone: str) -> str:
    """Say a time in the home's time zone, for example 'Tuesday, November 24, 2026 at 6:50 PM CST'."""
    moment = datetime.fromtimestamp(stamp, ZoneInfo(zone))
    hour = moment.hour % 12 or 12
    return f'{moment:%A, %B} {moment.day}, {moment.year} at {hour}:{moment:%M %p %Z}'


def owner_fields(payload: dict[str, Any]) -> dict[str, Any]:
    """Return the chat and model an owner's request names; a field left out is left out.

    Only the owner's editor sets these. The chat is where the schedule was made,
    so the page can show it there. The model is None for the add-on's own model;
    schedule_api checks a named one against the models the worker offers.
    """
    fields: dict[str, Any] = {}
    if 'chat_id' in payload:
        chat_id = payload['chat_id']
        if not isinstance(chat_id, str) or CHAT_ID.fullmatch(chat_id) is None:
            raise ValueError('chat_id must be the id of a chat, or empty.')
        fields['chat_id'] = chat_id
    if 'model' in payload:
        model = payload['model']
        if model is not None and (not isinstance(model, str) or MODEL_ID.fullmatch(model) is None):
            raise ValueError('model must be the id of a model, or null for the add-on default.')
        fields['model'] = model
    return fields


def check_revision(row: sqlite3.Row, revision: str | None) -> None:
    """Refuse a change that carries a revision that is not the saved row's, so a stale window keeps its draft.

    The check runs inside the write transaction, before the row is replaced, toggled or deleted. A change that
    carries no revision is not checked; the page's windows carry the revision they show: the editor's from when it
    opened, and kept through a background refresh, the list's from its last render.
    """
    if revision is not None and revision != row['revision']:
        raise Stale(STALE_CHANGE)


def validate(payload: Any, now: float, zone: str | None = "UTC", *, owner: bool = False) -> dict[str, Any]:
    """Check a schedule request and return its clean name, prompt, mode, spec and next due time.

    An owner's request may also name the chat and the model, and any of the four permission modes; Codex's may not
    name a chat or a model, and only default or read-only as its mode. A refusal is a ValueError whose text says why.
    """
    allowed = {'name', 'prompt', 'mode', 'spec'}
    if not isinstance(payload, dict) or set(payload) - (allowed | OWNER_FIELDS if owner else allowed):
        raise ValueError('A schedule accepts only name, prompt, mode, spec, model and chat_id.' if owner
                         else 'A schedule accepts only name, prompt, mode and spec.')
    if zone is None:
        raise ValueError(ZONE_UNAVAILABLE)
    ZoneInfo(zone)
    name = text(payload.get('name'), 'name', 80)
    prompt = text(payload.get('prompt'), 'prompt', 16000)
    if '[redacted]' in prompt:
        raise ValueError('A schedule cannot save redaction placeholders. Enter a complete new prompt.')
    mode = payload.get('mode', 'default')
    if owner:
        # Full access is saved while its switch is off too: each run looks at the switch (server.exchange_mode).
        if mode not in tuple(policy.MODES):
            raise ValueError('Mode must be Ask for approval, Approve for me, Read only or Full access.')
    elif mode not in ('default', 'read-only'):
        # Codex's one-time wakeup runs with no person's yes (starts_approved), so it cannot name a wider mode.
        raise ValueError('Mode must be default or read-only.')
    spec: Any = payload.get('spec')
    if not isinstance(spec, dict):
        raise ValueError('spec must describe interval, cron or once.')
    kind = spec.get('kind')
    if kind == 'interval' and set(spec) == {'kind', 'seconds'}:
        seconds = spec['seconds']
        if type(seconds) is not int or not 60 <= seconds <= 366 * 86400:
            raise ValueError('Interval must be an integer from 60 seconds through 366 days.')
        spec = {'kind': kind, 'seconds': seconds}
    elif kind == 'cron' and set(spec) == {'kind', 'expression'}:
        cron_fields(spec['expression'])
        spec = {'kind': kind, 'expression': ' '.join(spec['expression'].split())}
    elif kind == 'once' and set(spec) == {'kind', 'at'}:
        at = spec['at']
        if isinstance(at, str):
            try:
                date = datetime.fromisoformat(at.replace('Z', '+00:00'))
                at = local_timestamp(date, zone) if date.tzinfo is None else date.timestamp()
            except (ValueError, OverflowError):
                raise ValueError('One-off time is invalid or does not exist in the Home Assistant time zone.') from None
        if type(at) not in (int, float) or not math.isfinite(at) or not now < at <= now + 366 * 86400:
            raise ValueError('One-off time must be in the next 366 days.')
        spec = {'kind': kind, 'at': at}
    else:
        raise ValueError('Invalid schedule specification.')
    value = {'name': name, 'prompt': prompt, 'mode': mode, 'spec': spec, 'next_due': next_due(spec, now, zone)}
    value.update(owner_fields(payload))  # Empty for an agent: the check above refused these fields.
    return value


# The run log. task_id is the chat the run used: a run of a schedule made in a chat continues that chat, so many
# runs can share one. turn_id is the run's own exchange in it ('' for a run saved before version 4).
RUNS_COLUMNS = """
                    id TEXT PRIMARY KEY, schedule_id TEXT, task_id TEXT NOT NULL,
                    due REAL NOT NULL, created REAL NOT NULL, status TEXT NOT NULL,
                    error TEXT NOT NULL DEFAULT '', turn_id TEXT NOT NULL DEFAULT ''"""

# Deferred runs only waited, so they are counted apart and give way to results under the limit of all schedules.
RANKED_RUNS = f"""
    SELECT id, status, created, ROW_NUMBER() OVER (
        PARTITION BY schedule_id, status='deferred' ORDER BY status IN {ACTIVE_VALUES} DESC, created DESC, id DESC
    ) AS position FROM runs
"""
RECENT_FINISHED_RUNS = f"""
    SELECT id FROM ({RANKED_RUNS}) WHERE position<=? AND status NOT IN {ACTIVE_VALUES}
    ORDER BY status='deferred', created DESC, id DESC LIMIT ?
"""


def day_bounds(now: float, zone: str) -> tuple[float, float]:
    """Return the start and the end of the home's calendar day, which is 23 or 25 hours long at a clock change."""
    # fold=0: where the clocks change at midnight, the day still starts at its first moment.
    start = datetime.fromtimestamp(now, ZoneInfo(zone)).replace(hour=0, minute=0, second=0, microsecond=0, fold=0)
    return start.timestamp(), (start + timedelta(days=1)).timestamp()


def schedules_at_limit(db: sqlite3.Connection, ids: list[str], start: float, end: float) -> set[str]:
    """Return which of the schedules may not run again in the day from start to end; a deferred run does not count."""
    counts = dict(db.execute("""SELECT schedule_id,count(*) FROM runs
        WHERE status!='deferred' AND created>=? AND created<? GROUP BY schedule_id""", (start, end)).fetchall())
    if sum(counts.values()) >= MAX_DAILY_RUNS:
        return set(ids)
    return {schedule_id for schedule_id in ids if counts.get(schedule_id, 0) >= MAX_SCHEDULE_DAILY_RUNS}


def prune_run_history(db: sqlite3.Connection, now: float, zone: str) -> None:
    """Remove surplus old rows once their day can no longer supply reservation counts."""
    # Keep the home's previous day too. A clock correction across midnight must not reset either limit.
    cutoff = day_bounds(day_bounds(now, zone)[0] - 1, zone)[0]
    db.execute(f"""DELETE FROM runs WHERE created<? AND status NOT IN {ACTIVE_VALUES}
        AND id NOT IN ({RECENT_FINISHED_RUNS})""",
               (cutoff, *ACTIVE, *ACTIVE, RUNS_PER_SCHEDULE, *ACTIVE, MAX_RUNS))


def upgrade_runs(db: sqlite3.Connection) -> None:
    """Upgrade a run log of schema version 3 or earlier (0.4 and before) to version 4.

    Version 3 held task_id UNIQUE, one new chat per run. SQLite cannot drop that
    constraint in place, so the table is copied once into the version 4 shape.
    A version 3 worker after a rollback still reads and writes the new table.
    """
    if 'turn_id' in {row['name'] for row in db.execute('PRAGMA table_info(runs)')}:
        return
    db.execute('ALTER TABLE runs RENAME TO runs_version_3')
    db.execute(f'CREATE TABLE runs ({RUNS_COLUMNS})')
    db.execute('INSERT INTO runs(id,schedule_id,task_id,due,created,status,error) '
               'SELECT id,schedule_id,task_id,due,created,status,error FROM runs_version_3')
    db.execute('DROP TABLE runs_version_3')


def run_status(task: dict[str, Any], turn_id: str) -> str:
    """Return a run's status as its chat records it.

    A run that later messages followed has ended: its exchange keeps its own
    outcome, and one the owner answered or moved past counts as completed.
    Otherwise (the run is the current exchange, or the chat lost its exchange
    list) the chat's status is the run's. An ended run with a step that was
    refused because it needs a yes (needs_yes) stopped early, whatever follows.
    """
    turn = next((item for item in task.get('turns') or [] if item.get('turn_id') == turn_id), None) if turn_id else None
    followed = turn is not None and task.get('current_turn_id') != turn_id
    if turn is not None and turn.get('needs_yes') and (followed or turn.get('status') not in ('queued', 'running')):
        return 'stopped_early'
    if turn is not None and followed:
        status = turn.get('status', 'completed')
        return 'completed' if status in ACTIVE else status
    pending = any(a.get('status') == 'pending' for a in task.get('approvals') or [])
    return 'waiting_for_approval' if pending else task.get('status', 'interrupted')


class Store:
    """Transactions protect occurrence reservation and owner approval from concurrent edits."""

    def __init__(self, path: str | os.PathLike[str], zone: str | None = "UTC") -> None:
        """Open or make the schedules database, owner-only, and save the Home Assistant time zone when known."""
        self.timezone = zone
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(self.path, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
        try:
            os.fchmod(fd, 0o600)
        finally:
            os.close(fd)
        with self.connect() as db:
            schema = '''
                CREATE TABLE IF NOT EXISTS schedules (
                    id TEXT PRIMARY KEY, name TEXT NOT NULL, prompt TEXT NOT NULL,
                    mode TEXT NOT NULL, spec TEXT NOT NULL, approved INTEGER NOT NULL,
                    enabled INTEGER NOT NULL, next_due REAL, updated REAL NOT NULL, revision TEXT NOT NULL,
                    author TEXT NOT NULL DEFAULT 'owner', chat_id TEXT NOT NULL DEFAULT '', model TEXT);
                CREATE TABLE IF NOT EXISTS runs ({RUNS_COLUMNS});
                CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT NOT NULL);
            '''.replace('{RUNS_COLUMNS}', RUNS_COLUMNS)
            for statement in schema.split(';'):
                if statement.strip():
                    db.execute(statement)
            # The author, chat_id and model columns are in the table from the start. A schedules table made
            # before 0.3.6 without them is not upgraded here (only test installs ever held one).
            # A file from version 0.3 or earlier also holds the tables of the lead agent channel and the
            # mailbox (mailbox, mailbox_reads, mailbox_deliveries, mailbox_threads, mail_usage, lead_pending,
            # lead_threads) and the lead token's hash in settings. Nothing reads them any more. They are
            # left in place, so an older version still finds its messages after a rollback.
            upgrade_runs(db)
            if zone is not None:  # Without a zone the home's day is unknown; the next reservation prunes.
                prune_run_history(db, time.time(), zone)
            db.execute('PRAGMA user_version=4')
            # Chats that schedules opened before this moment stay: a version that kept them all may have made them.
            db.execute("INSERT OR IGNORE INTO settings VALUES('chat_cleanup_from',?)", (str(time.time()),))
            self.chat_cleanup_from = float(
                db.execute("SELECT value FROM settings WHERE key='chat_cleanup_from'").fetchone()[0])
        if zone is not None:
            self.set_timezone(zone, time.time())

    def set_timezone(self, zone: str, now: float) -> None:
        """Save the Home Assistant time zone; when it changed, recompute future cron runs in the new zone.

        An already due, unclaimed cron run stays due so a busy chat or a restart across a zone change does not drop
        it; later occurrences are computed in the new zone once it is claimed.
        """
        ZoneInfo(zone)
        with self.connect() as db:
            previous = db.execute("SELECT value FROM settings WHERE key='ha_timezone'").fetchone()
            if (previous is None and zone != 'UTC') or (previous is not None and previous[0] != zone):
                for row in db.execute('SELECT id,spec,next_due FROM schedules WHERE enabled=1'):
                    spec = json.loads(row['spec'])
                    if spec['kind'] != 'cron':
                        continue
                    due = row['next_due']
                    if due is not None and due <= now and not db.execute(
                        "SELECT 1 FROM runs WHERE schedule_id=? AND due=? AND status!='deferred'",
                        (row['id'], due),
                    ).fetchone():
                        continue
                    db.execute('UPDATE schedules SET next_due=? WHERE id=?', (next_due(spec, now, zone), row['id']))
            db.execute("INSERT OR REPLACE INTO settings VALUES('ha_timezone',?)", (zone,))
        self.timezone = zone

    @contextlib.contextmanager
    def connect(self) -> Iterator[sqlite3.Connection]:
        """Yield a connection inside one immediate transaction: commit on success, roll back on any error."""
        db = sqlite3.connect(self.path, timeout=5)
        db.row_factory = sqlite3.Row
        if db.execute('PRAGMA journal_mode').fetchone()[0] != 'persist':
            db.execute('PRAGMA journal_mode=PERSIST')
        try:
            db.execute('BEGIN IMMEDIATE')
            yield db
            db.commit()
        except BaseException:
            db.rollback()
            raise
        finally:
            db.close()

    @staticmethod
    def schedule(row: sqlite3.Row) -> dict[str, Any]:
        """Return a saved schedule row as a dict, with its spec decoded and its flags as bools."""
        value = dict(row); value['spec'] = json.loads(value['spec'])
        value['approved'] = bool(value['approved']); value['enabled'] = bool(value['enabled'])
        return value

    def schedules(self) -> list[dict[str, Any]]:
        """Return every schedule: active ones and proposals first, then spent one-time wakeups, newest first in each."""
        with self.connect() as db:
            return [self.schedule(row) for row in db.execute(f'SELECT * FROM schedules ORDER BY ({SPENT}), updated DESC, id')]

    def save(self, payload: Any, *, owner: bool, now: float, schedule_id: str | None = None,
             author: str | None = None, made_in: str | None = None, revision: str | None = None) -> dict[str, Any]:
        """Save an owner's schedule or a Codex proposal, and return the saved row.

        An owner's schedule is saved approved and enabled; a proposal is too only when starts_approved says so (a
        one-time wakeup). With schedule_id, an owner's edit replaces that schedule; Codex cannot edit. revision is
        the revision the schedule had when the editor opened: an edit that carries an older one is refused inside
        the transaction, so a stale editor keeps its draft instead of replacing a newer change. made_in is
        the chat a Codex proposal came from: the worker sets it from the exchange that sent the proposal, never
        from Codex's arguments, so the run of a proposal continues that chat as a schedule the owner makes in a
        chat does.
        """
        value = validate(payload, now, self.timezone, owner=owner)
        if made_in is not None:
            value['chat_id'] = made_in
        author = 'owner' if owner else author
        if author not in ('owner', 'codex'):
            raise ValueError('Invalid schedule author.')
        with self.connect() as db:
            # Codex only proposes new schedules (propose_schedule); an edit of a saved one is the owner's.
            if schedule_id and not owner:
                raise LookupError('Schedule not found.')
            old = db.execute('SELECT * FROM schedules WHERE id=?', (schedule_id,)).fetchone() if schedule_id else None
            if schedule_id and old is None:
                raise LookupError('Schedule not found.')
            if old is not None:
                check_revision(old, revision)
            approved = int(starts_approved(owner, value['spec']))
            cap = MAX_SCHEDULES if approved else MAX_PROPOSALS
            if counted(db, approved, schedule_id or '') >= cap:
                raise ValueError('Approved schedule limit reached.' if approved else 'Proposal limit reached.')
            schedule_id = schedule_id or uuid.uuid4().hex
            # An edit that does not name the chat or the model keeps the saved one.
            chat_id = value.get('chat_id', old['chat_id'] if old else '')
            model = value.get('model', old['model'] if old else None)
            db.execute('INSERT OR REPLACE INTO schedules(id,name,prompt,mode,spec,approved,enabled,next_due,updated,revision,author,chat_id,model) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)', (
                schedule_id, value['name'], value['prompt'], value['mode'], json.dumps(value['spec']),
                approved, approved, value['next_due'], now, uuid.uuid4().hex, author, chat_id, model))
            return self.schedule(db.execute('SELECT * FROM schedules WHERE id=?', (schedule_id,)).fetchone())

    def action(self, schedule_id: str, action: str, now: float, revision: str | None = None) -> None:
        """Approve, pause, resume or delete a schedule; approval needs the revision the owner reviewed.

        A pause, a resume or a delete that carries a revision checks it against the saved row first, inside the
        transaction, so a change from before a newer one is refused and the newer state stays.
        """
        with self.connect() as db:
            row = db.execute('SELECT * FROM schedules WHERE id=?', (schedule_id,)).fetchone()
            if row is None:
                raise LookupError('Schedule not found.')
            if action == 'delete':
                check_revision(row, revision)
                db.execute('DELETE FROM schedules WHERE id=?', (schedule_id,)); return
            if action not in ('approve', 'pause', 'resume'):
                raise ValueError('Unknown schedule action.')
            if action == 'approve' and revision != row['revision']:
                raise ValueError('This proposal changed. Refresh and review it before approving.')
            if action != 'approve':
                check_revision(row, revision)
            if action == 'approve' and not row['approved'] and counted(db, 1) >= MAX_SCHEDULES:
                raise ValueError('Approved schedule limit reached.')
            approved = bool(row['approved']) or action == 'approve'
            if action == 'resume' and not approved:
                raise ValueError('Approve this proposal before enabling it.')
            due = row['next_due']
            if action != 'pause':
                spec, zone = json.loads(row['spec']), self.timezone
                if zone is None and spec['kind'] == 'cron':
                    raise ValueError(ZONE_UNAVAILABLE)
                due = next_due(spec, now, zone or 'UTC')  # Only cron reads the zone.
                if due is None:
                    raise ValueError('This one-off time has passed. Edit it before enabling it.')
            db.execute('UPDATE schedules SET approved=?,enabled=?,next_due=?,updated=?,revision=? WHERE id=?',
                       (int(approved), int(action != 'pause'), due, now, uuid.uuid4().hex, schedule_id))

    def waiting_for_next_day(self, now: float) -> set[str]:
        """Return the enabled schedules whose next run falls in the home's current day, after a daily limit is used up."""
        zone = self.timezone
        if zone is None:
            return set()
        start, end = day_bounds(now, zone)
        with self.connect() as db:
            ids = [row['id'] for row in
                   db.execute('SELECT id FROM schedules WHERE approved=1 AND enabled=1 AND next_due<?', (end,))]
            return schedules_at_limit(db, ids, start, end)

    def reserve(self, now: float, schedule_id: str) -> dict[str, Any] | None:
        """Claim before dispatch. Missing tasks after a crash become interrupted, never retried."""
        zone = self.timezone
        if zone is None:  # Another thread can lose the zone after the tick looked; the schedule stays due.
            return None
        with self.connect() as db:
            row = db.execute('SELECT * FROM schedules WHERE id=? AND approved=1 AND enabled=1 AND next_due<=?',
                             (schedule_id, now)).fetchone()
            if row is None:
                return None
            if db.execute(f'SELECT 1 FROM runs WHERE schedule_id=? AND status IN {ACTIVE_VALUES}', (schedule_id, *ACTIVE)).fetchone():
                return None
            if schedules_at_limit(db, [schedule_id], *day_bounds(now, zone)):
                return None
            run_id = uuid.uuid4().hex
            task_id = datetime.fromtimestamp(now, timezone.utc).strftime('%Y%m%dT%H%M%SZ-') + uuid.uuid4().hex[:8]
            db.execute('INSERT INTO runs(id,schedule_id,task_id,due,created,status) VALUES(?,?,?,?,?,?)',
                       (run_id, schedule_id, task_id, row['next_due'], now, 'reserved'))
            prune_run_history(db, now, zone)
            try:
                following = next_due(json.loads(row['spec']), now, zone)
            except ValueError:
                following = None  # No next occurrence within the bounded cron horizon.
            db.execute('UPDATE schedules SET next_due=?,enabled=? WHERE id=?', (following, int(following is not None), schedule_id))
            return {'id': run_id, 'task_id': task_id, 'schedule': self.schedule(row)}

    def defer(self, run: dict[str, Any]) -> None:
        """Undo a busy reservation without overwriting a concurrent owner edit."""
        with self.connect() as db:
            schedule = run['schedule']
            db.execute('UPDATE schedules SET enabled=1,next_due=? WHERE id=? AND revision=?',
                       (schedule['next_due'], schedule['id'], schedule['revision']))
            db.execute("UPDATE runs SET status='deferred',error='Worker became busy; occurrence remains due.' WHERE id=?", (run['id'],))

    def started(self, run_id: str, placed: Placed) -> None:
        """Record the chat and exchange the worker started a reserved run in."""
        with self.connect() as db:
            db.execute("UPDATE runs SET task_id=?,turn_id=?,status='queued' WHERE id=?",
                       (placed.task_id, placed.turn_id, run_id))

    def follow_chat(self, schedule_id: str, old_chat: str, new_chat: str) -> None:
        """Move a schedule to the chat that replaced its own, unless the owner changed the chat meanwhile."""
        with self.connect() as db:
            db.execute('UPDATE schedules SET chat_id=? WHERE id=? AND chat_id=?', (new_chat, schedule_id, old_chat))

    def finish(self, run_id: str, status: str, error: str = '') -> None:
        """Record a run's status and error."""
        with self.connect() as db:
            db.execute('UPDATE runs SET status=?,error=? WHERE id=?', (status, error[:500], run_id))

    def runs(self) -> list[dict[str, Any]]:
        """Show at most five recent runs for each schedule, unfinished ones kept first, and at most five deferred ones."""
        with self.connect() as db:
            rows = db.execute(f"""SELECT * FROM runs WHERE status IN {ACTIVE_VALUES}
                OR id IN ({RECENT_FINISHED_RUNS}) ORDER BY created DESC, id DESC""",
                              (*ACTIVE, *ACTIVE, RUNS_PER_SCHEDULE, *ACTIVE, MAX_RUNS))
            return [dict(row) for row in rows]

    def active_runs(self) -> list[dict[str, Any]]:
        """Read every unfinished run for reconciliation, independent of the history limits."""
        with self.connect() as db:
            return [dict(row) for row in db.execute(f'SELECT * FROM runs WHERE status IN {ACTIVE_VALUES}', ACTIVE)]

    def schedule_name(self, task_id: str, turn_id: str) -> str:
        """Return the name of the schedule whose run is this exchange, or '' when the run or its schedule is gone."""
        with self.connect() as db:
            row = db.execute("""SELECT schedules.name FROM runs JOIN schedules ON schedules.id=runs.schedule_id
                WHERE runs.task_id=? AND runs.turn_id=?""", (task_id, turn_id)).fetchone()
            return row[0] if row else ''

    def protected_chat_ids(self) -> set[str]:
        """Read chats that schedules still target or that an unfinished run uses."""
        with self.connect() as db:
            rows = db.execute(f"""SELECT chat_id FROM schedules WHERE chat_id!=''
                UNION SELECT task_id FROM runs WHERE status IN {ACTIVE_VALUES}""", ACTIVE)
            return {row[0] for row in rows}


class Engine:
    """One scheduler tick dispatches at most one ordinary task, never native decisions."""

    def __init__(self, store: Store, worker: TaskRunner) -> None:
        self.store = store; self.worker = worker
        self.tick_lock = threading.Lock()

    def reconcile(self) -> None:
        """Copy each unfinished run's task status into the run log; a run whose task is gone becomes interrupted."""
        for run in self.store.active_runs():
            task = self.worker.snapshot(run['task_id'])
            if task is None:
                self.store.finish(run['id'], 'interrupted', 'Worker restarted before this task was saved; not retried.')
            else:
                self.store.finish(run['id'], run_status(task, run.get('turn_id', '')))

    def submit(self, run: dict[str, Any], prompt: str, mode: str, name: str) -> str:
        """Start a reserved run; return the chat it runs in.

        A schedule made in a chat runs in that chat. When the worker had to use a
        new chat instead (the old one was deleted, archived or cannot go on), the
        schedule follows the new chat, so its later runs continue there. A busy
        worker defers the run; any other refusal fails it.
        """
        schedule = run['schedule']
        # A schedule with no model or chat of its own starts exactly as before.
        own = {key: schedule[key] for key in ('model', 'chat_id') if schedule.get(key)}
        try:
            placed = self.worker.submit(run['task_id'], prompt, mode, name, schedule['id'], **own)
        except Busy:
            self.store.defer(run)
            raise
        except ValueError as error:
            # The worker refused the request and its text says why, for example that the schedule's model is no
            # longer the pinned one. The owner needs that reason in the run line to fix the schedule.
            self.store.finish(run['id'], 'failed', f'{str(error)[:500]} Not retried.')
            raise
        except Exception:
            self.store.finish(run['id'], 'failed', 'Could not start the ordinary task. Not retried.')
            raise
        self.store.started(run['id'], placed)
        if own.get('chat_id') and placed.task_id != own['chat_id']:
            self.store.follow_chat(schedule['id'], own['chat_id'], placed.task_id)
        return placed.task_id

    def tick(self, now: float | None = None) -> None:
        """Run one scheduler pass, unless another pass holds the tick lock."""
        if not self.tick_lock.acquire(blocking=False):
            return
        try:
            now = time.time() if now is None else now
            self.reconcile()
            with getattr(self.worker, 'dispatch_slot', contextlib.nullcontext)():
                if self.store.timezone is not None:
                    self.dispatch_due(now)
        finally:
            self.tick_lock.release()

    def dispatch_due(self, now: float) -> None:
        """Start the earliest due schedule whose own chat is free, at most one per pass, when there is a free place.

        A schedule whose chat works is not reserved, so it stays due and leaves no line in the run log.
        """
        if not SCHEDULED_RUNS or self.worker.busy():
            return
        for schedule in sorted(self.store.schedules(), key=lambda s: s['next_due'] or float('inf')):
            if schedule['enabled'] and schedule['approved'] and schedule['next_due'] is not None and schedule['next_due'] <= now:
                if schedule['chat_id'] and self.worker.busy(schedule['chat_id']):
                    continue
                run = self.store.reserve(now, schedule['id'])
                if run:
                    claimed = run['schedule']
                    try:
                        self.submit(run, claimed['prompt'], claimed['mode'], claimed['name'])
                    except Busy:
                        pass
                    return
