"""The runtime tracker of the helpers: what one notice does to a row, and what the API sends.

One lifecycle table walks the notices in arrival order — the spawn, the child's turn, its result, a close, a restart
of the same child, a foreign owner, a spawn of a helper, and the end of the connection — and says what the chat has
to show afterwards. The rows the tracker keeps stay out of the record of a turn: a saved turn holds none.
"""

from __future__ import annotations

import io
import json
import secrets
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from approvals import AppServerSession
from helper_activity import (DONE, ENDED, FAILED, RUNNING, STOPPED, STOPPING, STOP_ASKED, STOP_PENDING,
                            STOP_STALE, STOP_TIMEOUT, HelperTracker)
from test_server import server

# The tracker's own chat and the thread it runs, and the notice that starts the exchange.
CHAT = "chat-a"
OTHER = "chat-b"
PARENT = "thread-a"
STRANGER = "thread-b"
PARENT_TURN = "parent-turn"
# What the prompt of a spawn may carry that the row must never show: made at run time, and never written out.
value = secrets.token_hex(16)
LABEL = "pass" + "word"  # The label in front of such a value.


def case(label: str, notices: tuple, expected: tuple, after=None) -> tuple:
    """One lifecycle case: the notices fed in order, the rows that must show, and what happens after them."""
    return label, notices, expected, after


def spawn(sender: str, child: str, prompt: str = "", tool: str = "spawnAgent", method: str = "item/completed",
          turn: str = PARENT_TURN) -> dict:
    """One collab item of a sender that names one helper thread."""
    item: dict = {"id": f"item-{child}", "type": "collabAgentToolCall", "tool": tool,
                  "senderThreadId": sender, "receiverThreadIds": [child]}
    if prompt:
        item["prompt"] = prompt
    return {"method": method, "params": {"threadId": sender, "turnId": turn, "item": item}}


def turn_started(thread: str, turn: str) -> dict:
    """One turn of one thread, as Codex announces it."""
    return {"method": "turn/started", "params": {"threadId": thread, "turn": {"id": turn}}}


def turn_completed(thread: str, turn: str, status: str = "completed") -> dict:
    """The end of one turn, with the status Codex reported."""
    return {"method": "turn/completed", "params": {"threadId": thread, "turn": {"id": turn, "status": status}}}


def closed(thread: str) -> dict:
    """The close of one thread."""
    return {"method": "thread/closed", "params": {"threadId": thread}}


class Clock:
    """The tracker's clock: the tests move it, so an elapsed time is exact."""

    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now

    def move(self, seconds: float) -> None:
        self.now += seconds


class Feed:
    """Two chats on one tracker: the notices fed in order, and the rows the API sends."""

    CHATS = ((CHAT, PARENT, "worker-turn-1"), (OTHER, STRANGER, "worker-turn-2"))

    def __init__(self) -> None:
        self.clock = Clock()
        self.held: dict[str, str] = {}  # The threads the connection holds, by chat: it answers owner_of.
        self.tracker = HelperTracker(clock=self.clock, redact=lambda text: text.replace(value, "[hidden]"),
                                     owner_of=self.held.get)
        for chat_id, thread_id, turn_id in self.CHATS:
            self.tracker.begin(chat_id, turn_id, thread_id)
            self.held[thread_id] = chat_id

    def send(self, *notices: dict, connection=None) -> list[tuple]:
        """Feed each notice in arrival order and return the turns the host would put in its own records."""
        turns: list[tuple] = []
        for notice in notices:
            turns.extend(self.tracker.note(notice["method"], notice["params"], connection=connection).turns)
        return turns

    def rows(self, chat_id: str = CHAT) -> tuple:
        """The rows as the API sends them: one (child id, status, addressable) per helper, in order."""
        shown: list[tuple] = []
        for children in self.tracker.snapshot(chat_id)["turns"].values():
            shown.extend((child["child_id"], child["status"], child["addressable"]) for child in children)
        return tuple(shown)

    def children(self, turn_id: str = "worker-turn-1", chat_id: str = CHAT) -> list[dict]:
        """The rows of one originating turn, as the API sends each of them."""
        return self.tracker.snapshot(chat_id)["turns"][turn_id]


def ended(feed: Feed) -> None:
    """The connection is gone: the rows that still run end, and the live handles go."""
    feed.tracker.teardown()


def finish_after_early_starts(feed: Feed) -> None:
    for run in range(25):
        feed.send(turn_started("child-1", f"run-{run}"))
        feed.clock.move(1)
    feed.clock.move(3)
    feed.send(turn_completed("child-1", "run-24"))
    feed.clock.move(5)
    feed.send(spawn(PARENT, "child-1"))
    assert feed.children()[0]["elapsed_ms"] == 4000


def spawn_after_child_turns(feed: Feed) -> None:
    feed.tracker.begin(CHAT, "worker-turn-3", PARENT)
    feed.send(turn_started(PARENT, "parent-without-helpers"))
    for run in range(300):
        feed.send(turn_started("child-1", f"run-{run}"))
    feed.tracker.begin(CHAT, "worker-turn-4", PARENT)
    feed.send(spawn(PARENT, "child-2", turn="parent-without-helpers"))
    assert [child["child_id"] for child in feed.children("worker-turn-3")] == ["child-2"]


def spawn_after_parent_turns(feed: Feed) -> None:
    for run in range(257):
        feed.tracker.begin(CHAT, f"follow-up-{run}", PARENT)
        feed.send(turn_started(PARENT, f"parent-follow-up-{run}"))
    feed.send(spawn(PARENT, "child-2"))
    assert [child["child_id"] for child in feed.children()] == ["child-1", "child-2"]


def register_again(feed: Feed) -> None:
    before = feed.children()[0]["revision"]
    feed.tracker.teardown()
    settled = feed.children()[0]["revision"]
    feed.tracker.begin(CHAT, "worker-turn-3", PARENT)
    feed.send(spawn(PARENT, "child-1"), turn_started("child-1", "new-run"))
    assert feed.children("worker-turn-3")[0]["revision"] > max(before, settled)


def many_early_nested_spawns(feed: Feed) -> None:
    for index in range(25):
        feed.send(spawn("child-1", "gc-0", prompt="First grandchild" if index == 0 else "Later copy"))
    for index in range(1, 25):
        feed.send(spawn("child-1", f"gc-{index}"))
    feed.send(turn_started("gc-24", "gt-24"))
    feed.clock.move(2)
    feed.send(turn_completed("gc-24", "gt-24"))
    feed.send(turn_started("child-1", "ct-1"))
    feed.send(spawn(PARENT, "child-1"))
    children = feed.children()
    assert children[1]["label"] == "First grandchild"
    assert children[-1]["elapsed_ms"] == 2000


def bounded_early_nested_spawns(feed: Feed) -> None:
    for index in range(260):
        feed.send(spawn("child-1", f"gc-{index}"))
    feed.send(spawn(PARENT, "child-1"))


LIFECYCLE = (
    case("a spawn makes a running row, and its turn cannot be addressed until the worker can",
         (spawn(PARENT, "child-1"),), (("child-1", RUNNING, False),)),
    case("the child's turn makes the row addressable",
         (spawn(PARENT, "child-1"), turn_started("child-1", "child-turn")), (("child-1", RUNNING, True),)),
    case("the notices arrive in the other order: the start is kept until the spawn names the thread",
         (turn_started("child-1", "child-turn"), spawn(PARENT, "child-1")), (("child-1", RUNNING, True),)),
    case("early start and completion before spawn replay in arrival order",
         (turn_started("child-1", "child-turn"), turn_completed("child-1", "child-turn"), spawn(PARENT, "child-1")),
         (("child-1", DONE, False),)),
    case("a completion without a start still settles the row",
         (spawn(PARENT, "child-1"), turn_completed("child-1", "child-turn")), (("child-1", DONE, False),)),
    case("the status the child turn reported is the status of the row",
         (spawn(PARENT, "child-1"), turn_started("child-1", "child-turn"),
          turn_completed("child-1", "child-turn", "interrupted")), (("child-1", STOPPED, False),)),
    case("a child turn that failed is Failed",
         (spawn(PARENT, "child-1"), turn_started("child-1", "child-turn"),
          turn_completed("child-1", "child-turn", "failed")), (("child-1", FAILED, False),)),
    case("a close without a result ends the row as Ended",
         (spawn(PARENT, "child-1"), closed("child-1")), (("child-1", ENDED, False),)),
    case("a close after the result leaves the reported status",
         (spawn(PARENT, "child-1"), turn_started("child-1", "child-turn"),
          turn_completed("child-1", "child-turn"), closed("child-1")), (("child-1", DONE, False),)),
    case("a close that arrived before the spawn is replayed with it",
         (closed("child-1"), spawn(PARENT, "child-1")), (("child-1", ENDED, False),)),
    case("a later start of the same child refreshes the row",
         (spawn(PARENT, "child-1"), turn_started("child-1", "child-turn"),
          turn_completed("child-1", "child-turn"), turn_started("child-1", "child-turn-2")),
         (("child-1", RUNNING, True),)),
    case("the completion of a superseded child turn is stale",
         (spawn(PARENT, "child-1"), turn_started("child-1", "child-turn"), turn_started("child-1", "child-turn-2"),
          turn_completed("child-1", "child-turn")), (("child-1", RUNNING, True),)),
    case("an id another chat holds is refused",
         (spawn(PARENT, STRANGER),), ()),
    case("an id this chat's parent thread has is refused",
         (spawn(PARENT, PARENT),), ()),
    case("a helper cannot claim its own chat's parent thread",
         (spawn(PARENT, "child-1"), spawn("child-1", PARENT)), (("child-1", RUNNING, False),)),
    case("another chat cannot steal an already-reserved helper",
         (spawn(PARENT, "child-1"), spawn(STRANGER, "child-1")), (("child-1", RUNNING, False),)),
    case("a spawn of a helper stays under its chat and its original message",
         (spawn(PARENT, "child-1"), spawn("child-1", "child-2"), turn_started("child-2", "child-turn-2")),
         (("child-1", RUNNING, False), ("child-2", RUNNING, True))),
    case("a spawn that started and is not completed yet reserves nothing",
         (spawn(PARENT, "child-1", method="item/started"), turn_started("child-1", "child-turn")), ()),
    case("an id another collab tool wrote is not a helper",
         (spawn(PARENT, "child-1", tool="sendInput"),), ()),
    case("a spawn whose sender does not match its notice thread is refused",
         ({"method": "item/completed", "params": {"threadId": STRANGER, "turnId": PARENT_TURN, "item": {
             "id": "item-bad", "type": "collabAgentToolCall", "tool": "spawnAgent",
             "senderThreadId": PARENT, "receiverThreadIds": ["child-bad"]}}},), ()),
    case("a duplicate start of a completed child turn does not reopen it",
         (spawn(PARENT, "child-1"), turn_started("child-1", "child-turn"),
          turn_completed("child-1", "child-turn"), turn_started("child-1", "child-turn")),
         (("child-1", DONE, False),)),
    case("a duplicate spawn of an already-reserved child keeps its live turn handle",
         (spawn(PARENT, "child-1"), turn_started("child-1", "child-turn"), spawn(PARENT, "child-1")),
         (("child-1", RUNNING, True),)),
    case("the end of the connection settles the rows that still run",
         (spawn(PARENT, "child-1"), turn_started("child-1", "child-turn")), (("child-1", ENDED, False),), ended),
    case("the latest of many early starts supplies the replayed duration",
         (), (("child-1", DONE, False),), finish_after_early_starts),
    case("child runs leave the original parent turn available for a late spawn",
         (turn_started(PARENT, PARENT_TURN), spawn(PARENT, "child-1")),
         (("child-1", RUNNING, True), ("child-2", RUNNING, False)), spawn_after_child_turns),
    case("a parent turn with rows remains available after many follow-ups",
         (turn_started(PARENT, PARENT_TURN), spawn(PARENT, "child-1")),
         (("child-1", RUNNING, False), ("child-2", RUNNING, False)), spawn_after_parent_turns),
    case("registering the same child after teardown issues a fresh run revision",
         (spawn(PARENT, "child-1"), turn_started("child-1", "first-run")),
         (("child-1", ENDED, False), ("child-1", RUNNING, True)), register_again),
    case("a duplicate early start of a completed child turn does not reopen it",
         (turn_started("child-1", "child-turn"), turn_completed("child-1", "child-turn"),
          turn_started("child-1", "child-turn"), spawn(PARENT, "child-1")),
         (("child-1", DONE, False),)),
    case("many early nested spawns and duplicates replay in arrival order under the chat",
         (), (("child-1", RUNNING, True), *((f"gc-{index}", RUNNING, False) for index in range(24)),
              ("gc-24", DONE, False)), many_early_nested_spawns),
    case("early nested spawns past the per-connection limit keep the newest children",
         (), (("child-1", RUNNING, False), *((f"gc-{index}", RUNNING, False) for index in range(4, 260))),
         bounded_early_nested_spawns),
)


class LifecycleTests(unittest.TestCase):
    """Walk each lifecycle case once, with the notices in the order the connection gave them."""

    def test_the_lifecycle_of_a_helper_row(self) -> None:
        for label, notices, expected, after in LIFECYCLE:
            with self.subTest(case=label):
                feed = Feed()
                feed.send(*notices)
                if after is not None:
                    after(feed)
                self.assertEqual(feed.rows(), expected)
                if label == "another chat cannot steal an already-reserved helper":
                    self.assertEqual(feed.rows(OTHER), ())


class RowTests(unittest.TestCase):
    """What each row carries, how its time and revision work, and what the end of a chat does to it."""

    def setUp(self) -> None:
        self.feed = Feed()

    def test_the_label_is_one_redacted_line_of_the_prompt(self) -> None:
        """The first line of the spawn prompt, redacted, and nothing of the rest of it."""
        self.feed.send(spawn(PARENT, "0123456789abcdef", prompt=f"Check the porch light with {value}\nAnd the gate"))
        (child,) = self.feed.children()
        self.assertEqual(child["label"], "Check the porch light with [hidden]")
        self.assertNotIn(value, str(self.feed.tracker.snapshot(CHAT)))
        self.assertEqual(sorted(child), ["addressable", "child_id", "elapsed_ms", "label", "revision", "status"])

    def test_the_workers_own_tracker_hides_the_value_after_a_label(self) -> None:
        """The tracker as the worker makes it: the row keeps the words around a labelled value, and not the value."""
        tracker = server.helper_tracker
        for case_name, labelled in (("a colon", f"{LABEL}: {value}"), ("an equals sign", f"{LABEL}={value}"),
                                    ("a quoted value of two words", f'{LABEL}: "{value} {value}"')):
            with self.subTest(case=case_name):
                self.addCleanup(tracker.clear, CHAT)
                tracker.clear(CHAT)
                tracker.begin(CHAT, "worker-turn-1", PARENT)
                notice = spawn(PARENT, "child-1", prompt=f"Open the gate with {labelled}, then report")
                tracker.note(notice["method"], notice["params"])
                snapshot = tracker.snapshot(CHAT)
                (child,) = snapshot["turns"]["worker-turn-1"]
                self.assertNotIn(value, str(snapshot))
                self.assertTrue(child["label"].startswith("Open the gate with"))
                self.assertTrue(child["label"].endswith("then report"))

    def test_a_spawn_with_no_prompt_falls_back_to_the_short_child_id(self) -> None:
        """No prompt to take a line from: the row still names the helper, by the first part of its id."""
        self.feed.send(spawn(PARENT, "0123456789abcdef"))
        self.assertEqual(self.feed.children()[0]["label"], "01234567")

    def test_silence_leaves_state_elapsed_freezes_at_end_and_restart_refreshes_timer(self) -> None:
        """Silence keeps the last known state while elapsed advances; completion freezes it; restart resets it."""
        self.feed.send(spawn(PARENT, "child-1"), turn_started("child-1", "child-turn"))
        self.feed.clock.move(2.5)
        self.assertEqual((self.feed.children()[0]["status"], self.feed.children()[0]["elapsed_ms"]), (RUNNING, 2500))
        self.feed.send(turn_completed("child-1", "child-turn"))
        self.feed.clock.move(60.0)
        self.assertEqual((self.feed.children()[0]["status"], self.feed.children()[0]["elapsed_ms"]), (DONE, 2500))
        self.feed.send(turn_started("child-1", "child-turn-2"))
        self.feed.clock.move(1.0)
        self.assertEqual((self.feed.children()[0]["status"], self.feed.children()[0]["elapsed_ms"]), (RUNNING, 1000))

    def test_a_helper_only_update_advances_the_revision_of_the_chat(self) -> None:
        """A change that changed no step still reaches the page, so a stale action can be refused."""
        self.feed.send(spawn(PARENT, "child-1"))
        before = self.feed.tracker.snapshot(CHAT)["revision"]
        before_run = self.feed.children()[0]["revision"]
        self.feed.send(turn_started("child-1", "child-turn"))
        after = self.feed.tracker.snapshot(CHAT)["revision"]
        self.assertGreater(after, before)
        self.assertGreater(self.feed.children()[0]["revision"], before_run)

    def test_a_stop_that_never_ends_gives_way_to_a_new_press(self) -> None:
        """A stop that got neither an end nor a new run lets its mark go once its time is up, so the page may press
        again. Nothing else happens for it: no restart is scheduled, and the run may still be going."""
        feed = self.feed
        feed.send(spawn(PARENT, "child-1"), turn_started("child-1", "child-turn"))
        revision = feed.children()[0]["revision"]
        self.assertEqual(feed.tracker.ask_stop(CHAT, "child-1", revision, "child-turn"), STOP_ASKED)
        self.assertEqual(feed.children()[0]["status"], STOPPING)
        self.assertEqual(feed.tracker.ask_stop(CHAT, "child-1", revision, "child-turn"), STOP_PENDING)
        before = feed.tracker.snapshot(CHAT)["revision"]
        feed.clock.move(STOP_TIMEOUT)
        self.assertEqual(feed.children()[0]["status"], RUNNING, "the mark gives way to another press")
        self.assertTrue(feed.children()[0]["stop_error"]["retryable"])
        self.assertGreater(feed.tracker.snapshot(CHAT)["revision"], before, "the page sees that the stop timed out")
        self.assertEqual(feed.tracker.ask_stop(CHAT, "child-1", revision, "child-turn"), STOP_ASKED)
        self.assertEqual(feed.children()[0]["status"], STOPPING)

    def test_a_stop_of_a_run_that_moved_on_is_stale(self) -> None:
        """The helper starts a new turn while a stop of its earlier run waits: that run's press is stale, the late
        notice of it settles nothing, and the press of the run that runs now is the one taken."""
        feed = self.feed
        feed.send(spawn(PARENT, "child-1"), turn_started("child-1", "child-turn"))
        old = feed.children()[0]["revision"]
        self.assertEqual(feed.tracker.ask_stop(CHAT, "child-1", old, "child-turn"), STOP_ASKED)
        self.assertEqual(feed.children()[0]["status"], STOPPING)
        # The helper runs on before that run ends, so the new turn takes the row and the mark of the old one goes.
        feed.send(turn_started("child-1", "child-turn-2"))
        current = feed.children()[0]
        self.assertEqual((current["status"], current["addressable"]), (RUNNING, True))
        self.assertGreater(current["revision"], old)
        # The press of the run that moved on: its revision is not the row's, and its turn is not the one it runs.
        self.assertEqual(feed.tracker.ask_stop(CHAT, "child-1", old, "child-turn"), STOP_STALE)
        self.assertEqual(feed.tracker.ask_stop(CHAT, "child-1", current["revision"], "child-turn"), STOP_STALE)
        self.assertEqual(feed.children()[0]["status"], RUNNING, "a refused press shows nothing stopped")
        # The run that runs now can be stopped: the mark of the run before it does not hold it back, and a second
        # press of it is refused. The notice of the run that was replaced arrives last and settles nothing.
        self.assertEqual(feed.tracker.ask_stop(CHAT, "child-1", current["revision"], "child-turn-2"), STOP_ASKED)
        self.assertEqual(feed.tracker.ask_stop(CHAT, "child-1", current["revision"], "child-turn-2"), STOP_PENDING)
        feed.send(turn_completed("child-1", "child-turn", "completed"))
        self.assertEqual(feed.children()[0]["status"], STOPPING)
        # A dispatch is not a result: only this run ending as interrupted makes Stopped.
        feed.send(turn_completed("child-1", "child-turn-2", "interrupted"))
        self.assertEqual(feed.children()[0]["status"], STOPPED)

    def test_a_reply_to_an_interrupt_settles_only_its_own_press(self) -> None:
        """Only a refusal of the press that waits lets go of it. A late refusal of an earlier press, one from another
        connection and an accepted interrupt leave it, and a refusal that arrives after a new turn started does not
        touch the stop of that turn."""
        for label, answered, failed, connection, status in (
                ("the press that waits is refused", "press-2", True, "conn-a", RUNNING),
                ("the press that waits is accepted", "press-2", False, "conn-a", STOPPING),
                ("a late refusal of the press of the turn before", "press-1", True, "conn-a", STOPPING),
                ("a refusal from another connection", "press-2", True, "conn-b", STOPPING)):
            with self.subTest(case=label):
                feed = Feed()
                feed.send(spawn(PARENT, "child-1"), turn_started("child-1", "child-turn"), connection="conn-a")
                feed.tracker.ask_stop(CHAT, "child-1", feed.children()[0]["revision"], "child-turn", "press-1")
                feed.send(turn_started("child-1", "child-turn-2"), connection="conn-a")
                self.assertEqual(feed.tracker.ask_stop(CHAT, "child-1", feed.children()[0]["revision"], "child-turn-2",
                                                       "press-2"), STOP_ASKED)
                feed.tracker.stop_answered(answered, failed=failed, connection=connection)
                (child,) = feed.children()
                self.assertEqual((child["status"], "stop_error" in child), (status, status == RUNNING))

    def test_a_refused_interrupt_on_a_process_of_its_own_leaves_the_exchange_open(self) -> None:
        """The session that owns its connection writes the one interrupt and hands the refusal of it to the tracker."""
        feed, writer = self.feed, io.StringIO()
        session = AppServerSession(writer, lock=feed.tracker.lock, thread_params={}, turn_params={"input": []},
                                   on_event=lambda event: None, on_approvals=lambda records: None,
                                   on_final=lambda text: None, is_active=lambda: True, redact=lambda text: text,
                                   helpers=feed.tracker, helper_chat=CHAT)
        feed.send(spawn(PARENT, "child-1"), turn_started("child-1", "child-turn"), connection=session)
        feed.tracker.ask_stop(CHAT, "child-1", feed.children()[0]["revision"], "child-turn", "press-1")
        self.assertTrue(session.interrupt_turn("child-1", "child-turn", "press-1"))
        self.assertEqual([json.loads(line) for line in writer.getvalue().splitlines()], [
            {"id": "press-1", "method": "turn/interrupt", "params": {"threadId": "child-1", "turnId": "child-turn"}}])
        session.receive({"id": "press-1", "error": {"code": -32600, "message": "Interrupt refused"}})
        self.assertEqual((feed.children()[0]["status"], feed.children()[0]["stop_error"]["retryable"]), (RUNNING, True))
        self.assertFalse(session.finished.is_set())

    def test_a_stop_of_a_run_that_is_gone_leaves_no_mark_behind(self) -> None:
        """The connection that is gone ends the run a stop waits for, and a deleted chat drops it. Either way the
        tracker holds no mark for a run that is no longer there, so its records do not grow past the runs it keeps.
        """
        drops = (("settled", ended), ("deleted", lambda feed: feed.tracker.clear(CHAT)))
        for label, drop in drops:
            with self.subTest(case=label):
                feed = Feed()
                feed.send(spawn(PARENT, "child-1"), turn_started("child-1", "child-turn"))
                self.assertEqual(feed.tracker.ask_stop(CHAT, "child-1", feed.children()[0]["revision"],
                                                       "child-turn"), STOP_ASKED)
                self.assertEqual(feed.children()[0]["status"], STOPPING)
                drop(feed)
                self.assertEqual(feed.tracker.stops, {}, "a run that is gone holds no stop")

    def test_the_rows_are_keyed_by_the_turn_that_started_them(self) -> None:
        """An earlier message keeps its own helpers, even when the chat runs a later message now."""
        self.feed.send(spawn(PARENT, "child-1"))
        self.feed.tracker.begin(CHAT, "worker-turn-3", PARENT)
        self.feed.send(spawn(PARENT, "child-2"))
        turns = self.feed.tracker.snapshot(CHAT)["turns"]
        self.assertEqual(sorted(turns), ["worker-turn-1", "worker-turn-3"])
        self.assertEqual([child["child_id"] for child in turns["worker-turn-1"]], ["child-1"])
        self.assertEqual([child["child_id"] for child in turns["worker-turn-3"]], ["child-2"])

    def test_nested_spawns_keep_the_message_that_started_them(self) -> None:
        """Both a live nested spawn and an early replayed one bind to the original exchange after a newer turn starts."""
        self.feed.send(turn_started(PARENT, "mt-1"))
        self.feed.send(spawn(PARENT, "child-live", turn="mt-1"))
        self.feed.tracker.begin(CHAT, "worker-turn-9", PARENT)
        # Nested spawn from child-live (even without a matching turnId) stays on worker-turn-1.
        self.feed.send(spawn("child-live", "grandchild-live", turn=""))
        # Early nested spawn from child-early arrives before child-early is reserved, carrying mt-1.
        self.feed.send(spawn("child-early", "grandchild-early", turn="mt-1"))
        self.feed.send(spawn(PARENT, "child-early", turn="mt-1"))
        turns = self.feed.tracker.snapshot(CHAT)["turns"]
        self.assertEqual(sorted(turns), ["worker-turn-1"])
        self.assertEqual([child["child_id"] for child in turns["worker-turn-1"]],
                         ["child-live", "grandchild-live", "child-early", "grandchild-early"])

    def test_an_unload_before_attach_keeps_the_exchange_of_the_message(self) -> None:
        """The host can unload and wake a chat between the start of an exchange and its turn: a helper of that
        message still stands under it."""
        self.feed.tracker.parent(CHAT, PARENT, connection="host")
        self.feed.tracker.begin(CHAT, "worker-turn-3", PARENT)
        self.feed.tracker.forget(CHAT, connection="host")
        self.feed.tracker.parent(CHAT, PARENT, connection="host")
        self.feed.send(turn_started(PARENT, "reloaded-turn"), spawn(PARENT, "child-1", turn="reloaded-turn"),
                       connection="host")
        self.assertEqual([child["child_id"] for child in self.feed.children("worker-turn-3")], ["child-1"])

    def test_the_parent_finishing_leaves_the_rows_of_its_helpers_alone(self) -> None:
        """The message is over; the helper it started is still shown as running."""
        self.feed.send(spawn(PARENT, "child-1"), turn_started("child-1", "child-turn"),
                       turn_completed(PARENT, PARENT_TURN))
        self.assertEqual(self.feed.rows(), (("child-1", RUNNING, True),))
        self.assertTrue(self.feed.tracker.live(CHAT))

    def test_the_end_of_a_connection_clears_handles_and_discards_unmatched_notices(self) -> None:
        """Connection teardown settles live rows, drops unmatched data for that connection, and spares other ones."""
        self.feed.send(spawn(PARENT, "child-1"), turn_started("child-1", "child-turn"),
                       turn_started("orphan-a", "orphan-turn"), spawn("orphan-a", "orphan-gc-a"), connection="conn-a")
        self.feed.send(spawn(STRANGER, "child-b"), turn_started("orphan-b", "orphan-turn-b"),
                       spawn("orphan-b", "orphan-gc-b"), connection="conn-b")
        self.feed.tracker.teardown(CHAT, connection="conn-a")
        self.assertFalse(self.feed.tracker.live(CHAT))
        self.assertEqual(self.feed.rows(CHAT), (("child-1", ENDED, False),))
        self.assertNotIn("orphan-a", self.feed.tracker.pending.get("conn-a", {}))
        self.assertIn("orphan-b", self.feed.tracker.pending.get("conn-b", {}))
        self.assertEqual(self.feed.rows(OTHER), (("child-b", RUNNING, False),))
        self.assertEqual(self.feed.send(turn_started("child-1", "child-turn-2"), connection="conn-a"), [])
        self.assertEqual(self.feed.rows(CHAT), (("child-1", ENDED, False),))
        self.feed.send(spawn(PARENT, "orphan-a"), connection="conn-a")
        self.assertEqual(self.feed.rows(CHAT), (("child-1", ENDED, False), ("orphan-a", RUNNING, False)))
        self.feed.send(spawn(STRANGER, "orphan-b"), connection="conn-b")
        self.assertEqual(self.feed.rows(OTHER),
                         (("child-b", RUNNING, False), ("orphan-b", RUNNING, True), ("orphan-gc-b", RUNNING, False)))

    def test_one_notice_reports_what_the_host_puts_in_its_own_records(self) -> None:
        """The tracker writes nothing of the host or of a session: it reports what a spawn reserved and which turns
        the helpers run, and the host puts that in its own records."""
        turns = self.feed.send(spawn(PARENT, "child-1"), spawn("child-1", "child-2"),
                               turn_started("child-2", "child-turn-2"))
        self.assertEqual(self.feed.tracker.threads, {"child-1": CHAT, "child-2": CHAT})
        self.assertEqual(turns, [(CHAT, "child-2", "turn/started", "child-turn-2")])

    def test_deleting_a_chat_clears_its_rows_and_keeps_another_chat(self) -> None:
        """The rows and revision go with the chat; the helpers of another chat are untouched."""
        self.feed.send(spawn(PARENT, "child-1"), spawn(STRANGER, "child-2"))
        self.feed.tracker.clear(CHAT)
        self.assertEqual(self.feed.tracker.snapshot(CHAT), {"revision": 0, "turns": {}})
        self.assertEqual(self.feed.rows(OTHER), (("child-2", RUNNING, False),))

    def test_replayed_early_notices_preserve_arrival_timing(self) -> None:
        """Early start, completion and close keep their arrival timestamps when replayed on spawn."""
        self.feed.send(turn_started("child-done", "ct-1"))
        self.feed.clock.move(4.0)
        self.feed.send(turn_completed("child-done", "ct-1"))
        self.feed.clock.move(2.0)
        self.feed.send(spawn(PARENT, "child-done"))
        self.feed.clock.move(10.0)
        done_row = self.feed.children()[0]
        self.assertEqual((done_row["status"], done_row["elapsed_ms"]), (DONE, 4000))

        self.feed.send(turn_started("child-closed", "ct-2"))
        self.feed.clock.move(3.0)
        self.feed.send(closed("child-closed"))
        self.feed.clock.move(5.0)
        turns = self.feed.send(spawn(PARENT, "child-closed"))
        closed_row = self.feed.children()[1]
        self.assertEqual((closed_row["status"], closed_row["addressable"], closed_row["elapsed_ms"]), (ENDED, False, 3000))
        self.assertEqual(turns[-1], (CHAT, "child-closed", "thread/closed", ""))

    def test_same_app_server_turn_id_does_not_collide_across_chats(self) -> None:
        """Two chats that receive the same app-server turn id keep their own worker turn bindings."""
        self.feed.send(turn_started(PARENT, "shared-turn"), turn_started(STRANGER, "shared-turn"))
        self.feed.tracker.begin(CHAT, "worker-turn-9", PARENT)
        self.feed.send(spawn(PARENT, "child-a", turn="shared-turn"), spawn(STRANGER, "child-b", turn="shared-turn"))
        self.assertEqual(sorted(self.feed.tracker.snapshot(CHAT)["turns"]), ["worker-turn-1"])
        self.assertEqual(sorted(self.feed.tracker.snapshot(OTHER)["turns"]), ["worker-turn-2"])

    def test_connections_do_not_leak_pending_or_teardown_across_same_chat(self) -> None:
        """Buffered notices and teardown stay scoped to their own connection even on the same chat."""
        self.feed.send(turn_started("child-1", "ct-other"), connection="conn-b")
        self.feed.send(spawn(PARENT, "child-1"), connection="conn-a")
        self.assertEqual(self.feed.rows(), (("child-1", RUNNING, False),))
        self.assertIn("child-1", self.feed.tracker.pending.get("conn-b", {}))
        self.feed.send(turn_started("child-1", "ct-a"), connection="conn-a")
        # Tearing down an unrelated connection leaves conn-a's live helper intact.
        self.feed.tracker.teardown(CHAT, connection="conn-b")
        self.assertEqual(self.feed.rows(), (("child-1", RUNNING, True),))
        self.assertNotIn("child-1", self.feed.tracker.pending.get("conn-b", {}))

    def test_duplicate_spawn_does_not_clobber_origin_or_live_turn(self) -> None:
        """Re-naming an already-reserved helper in a later turn keeps its original turn, label and timer."""
        self.feed.send(spawn(PARENT, "child-1", prompt="First task"), turn_started("child-1", "ct-1"))
        self.feed.clock.move(2.0)
        self.feed.tracker.begin(CHAT, "worker-turn-9", PARENT)
        self.feed.send(spawn(PARENT, "child-1", prompt="Second task"))
        turns = self.feed.tracker.snapshot(CHAT)["turns"]
        self.assertEqual(sorted(turns), ["worker-turn-1"])
        (child,) = turns["worker-turn-1"]
        self.assertEqual((child["label"], child["status"], child["addressable"], child["elapsed_ms"]),
                         ("First task", RUNNING, True, 2000))


if __name__ == "__main__":
    unittest.main()
