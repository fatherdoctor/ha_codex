"""A stop ends the helpers of a chat too (issue 550).

Stop interrupts the running turn of a chat and each running turn of its helpers: a Codex sub-agent, and a helper of
a helper. A helper that starts after the stop ends at once, the turns of another chat are left alone, a wait for a
helper that does not end sleeps instead of spinning, a stop that ends the process wakes the cancel that waits, a
pause and a stopped process forget the turns of the helpers, and on the start path (warm_start off) the stop ends the
process, which takes the helpers with it.

The sessions here are the real approvals.AppServerSession, because it is the session that sends the interrupts at a
stop; the fake process and its lines come from test_codex_host.
"""

from __future__ import annotations

import json
import sys
import threading
import time
import unittest
from pathlib import Path
from typing import Any
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from approvals import AppServerSession  # noqa: E402
from helper_activity import HelperRow  # noqa: E402
from test_codex_host import HostTest, WAIT, spawn_item, wait_until  # noqa: E402


def spawn_line(sender: str, child: str) -> dict:
    """The item that names the helper thread Codex started for one sender."""
    line = spawn_item(sender, child)
    line["method"] = "item/completed"
    line["params"]["item"]["tool"] = "spawnAgent"
    return line


def turn_started(thread_id: str, turn_id: str) -> dict:
    """One turn of one thread, as Codex announces it."""
    return {"method": "turn/started", "params": {"threadId": thread_id, "turn": {"id": turn_id}}}


def turn_completed(thread_id: str, turn_id: str) -> dict:
    """The end of one turn, as Codex reports it after an interrupt."""
    return {"method": "turn/completed", "params": {"threadId": thread_id, "turn": {"id": turn_id,
                                                                       "status": "interrupted"}}}


def interrupts(messages: list[dict]) -> list[tuple[str, str]]:
    """The turns that turn/interrupt asked Codex to stop, in the order the process got them."""
    return [(message["params"]["threadId"], message["params"]["turnId"]) for message in messages
            if message.get("method") == "turn/interrupt"]


class CountedNotice(threading.Condition):
    """The host's notice, counting its waits, so a test can tell a sleeping wait from a spinning one."""

    def __init__(self, lock: Any) -> None:
        super().__init__(lock)
        self.waits = 0

    def wait(self, timeout: float | None = None) -> bool:
        self.waits += 1
        return bool(super().wait(timeout))


class OwnedInput:
    """The process input of one exchange: the lines written to it, and whether it was closed."""

    def __init__(self) -> None:
        self.sent: list[dict] = []
        self.closed = False

    def write(self, text: str) -> None:
        self.sent.extend(json.loads(line) for line in text.splitlines())

    def flush(self) -> None:
        pass

    def close(self) -> None:
        self.closed = True


class StopEndsHelpers(HostTest):
    """The turns of a chat's helpers end at its stop, and no other chat's turn does (issue 550)."""

    CHAINS = ((1, "one helper"), (2, "a helper of a helper"))

    def setUp(self) -> None:
        super().setUp()
        self.addCleanup(self.cancel_timers)

    @staticmethod
    def cancel_timers() -> None:
        """A late helper's interrupt starts a timer; end it, so no thread stays behind the test."""
        for thread in threading.enumerate():
            if isinstance(thread, threading.Timer):
                thread.cancel()
                thread.join(WAIT)

    def exchange(self, chat_id: str, own_turn: bool = True) -> tuple[AppServerSession, str]:
        """Wake a chat and give it a session whose turn runs, as the warm host runs one exchange.

        own_turn=False leaves the chat's own turn without an id: turn/start went out and no reply named the turn yet.
        """
        parent = self.wake(chat_id)
        session = AppServerSession(self.host.writer, lock=self.host.lock, thread_params={"threadId": parent},
                                   turn_params={"input": []}, on_event=lambda event: None,
                                   on_approvals=lambda records: None, on_final=lambda text: None,
                                   is_active=lambda: True, redact=lambda text: text, owns_connection=False)
        self.host.attach(chat_id, session)
        session.start()
        if own_turn:
            self.codex.emit(turn_started(parent, f"turn-{chat_id}"))
            self.assertTrue(wait_until(lambda: session.turn_id), session.error)
        return session, parent

    def helpers(self, chat_id: str, count: int, sender: str, prefix: str = "child") -> list[tuple[str, str]]:
        """Start `count` helpers, each the one before the last one's helper, and one turn of each of them."""
        threads: list[tuple[str, str]] = []
        for number in range(count):
            child = f"{prefix}-{chat_id}-{number}"
            self.codex.emit(spawn_line(sender, child))
            self.codex.emit(turn_started(child, f"turn-{child}"))
            threads.append((child, f"turn-{child}"))
            sender = child
        self.assertTrue(wait_until(lambda: all(self.host.chat(chat_id).child_turns.get(thread) == turn
                                               for thread, turn in threads)),
                        self.host.chat(chat_id).child_turns)
        return threads

    def sent_turns(self, first: int = 0) -> list[tuple[str, str]]:
        """The turns that turn/interrupt asked Codex to stop, from one place in what the process got."""
        return interrupts(self.codex.sent[first:])

    def deaf_helper(self, chat_id: str = "chat-a") -> tuple[str, list[tuple[str, str]]]:
        """A chat whose own turn has ended while one helper turn runs and does not end: cancel says False."""
        session, parent = self.exchange(chat_id)
        children = self.helpers(chat_id, 1, parent)
        self.codex.emit(turn_completed(parent, f"turn-{chat_id}"))
        self.assertTrue(session.finished.wait(WAIT))  # The session itself has read the end of its turn.
        self.assertFalse(self.host.cancel(chat_id, timeout=0.1))
        self.assertEqual(self.sent_turns(), children)  # The session had ended, so the host sent the interrupt.
        return parent, children

    def end(self, chat_id: str, parent: str, children: list[tuple[str, str]]) -> None:
        """Let the turns of a chat end, as Codex does after an interrupt."""
        for thread_id, turn_id in [(parent, f"turn-{chat_id}"), *children]:
            self.codex.emit(turn_completed(thread_id, turn_id))

    def later(self, chat_id: str, parent: str, children: list[tuple[str, str]]) -> None:
        """End the turns of that chat a short time from now, after the stop has sent its interrupts."""
        timer = threading.Timer(0.2, self.end, args=(chat_id, parent, children))
        self.addCleanup(timer.cancel)
        timer.start()

    def test_a_stop_ends_the_turn_of_each_helper(self) -> None:
        self.start()
        for count, name in self.CHAINS:
            with self.subTest(chain=name):
                chat_id = f"chat-{count}"
                session, parent = self.exchange(chat_id)
                children = self.helpers(chat_id, count, parent)
                self.later(chat_id, parent, children)
                written = len(self.codex.sent)  # One process serves every row, so only this stop's lines count.
                self.assertTrue(self.host.cancel(chat_id, timeout=WAIT), session.error)
                self.assertEqual(self.sent_turns(written), [(parent, f"turn-{chat_id}"), *children])
                self.assertEqual(self.host.chat(chat_id).child_turns, {})  # Each ended turn left the chat's list.
                self.assertFalse(self.host.chat(chat_id).working)

    def test_a_stop_leaves_the_turns_of_another_chat_alone(self) -> None:
        self.start()
        _, parent = self.exchange("chat-a")
        working, other_parent = self.exchange("chat-b")
        children = self.helpers("chat-a", 1, parent)
        self.helpers("chat-b", 1, other_parent)
        self.later("chat-a", parent, children)
        self.assertTrue(self.host.cancel("chat-a", timeout=WAIT))
        self.assertEqual(self.sent_turns(), [(parent, "turn-chat-a"), *children])
        self.assertIsNone(self.host.chat("chat-a").session)
        self.assertFalse(self.host.chat("chat-a").working)
        self.assertIs(self.host.chat("chat-b").session, working)
        self.assertTrue(working.turn_running)
        self.assertFalse(self.host.chat("chat-b").stopping)
        self.assertTrue(self.host.chat("chat-b").working)

    def test_a_helper_that_starts_after_the_stop_ends_at_once(self) -> None:
        self.start()
        session, parent = self.exchange("chat-a")
        outcome: list[bool] = []
        stop = threading.Thread(target=lambda: outcome.append(self.host.cancel("chat-a", timeout=WAIT)),
                                name="stop-caller", daemon=True)
        stop.start()
        self.assertTrue(wait_until(lambda: (parent, "turn-chat-a") in self.sent_turns()), session.error)
        children = self.helpers("chat-a", 1, parent)  # Codex starts a helper now, after the stop.
        self.assertTrue(wait_until(lambda: children[0] in self.sent_turns()), self.sent_turns())
        self.end("chat-a", parent, children)
        stop.join(WAIT)
        self.assertEqual(outcome, [True])
        self.assertEqual(self.sent_turns(), [(parent, "turn-chat-a"), *children])

    def test_a_stop_ends_a_helper_whose_turn_started_before_its_spawn_item(self) -> None:
        self.start()
        _, parent = self.exchange("chat-a")
        children = [("child-early", "turn-early")]
        self.codex.emit(turn_started(*children[0]))
        self.codex.emit(spawn_line(parent, "child-early"))
        self.assertTrue(wait_until(lambda: self.host.chat("chat-a").child_turns))
        self.later("chat-a", parent, children)
        self.assertTrue(self.host.cancel("chat-a", timeout=WAIT))
        self.assertEqual(self.sent_turns(), [(parent, "turn-chat-a"), *children])

    def test_stop_ends_a_nested_helper_announced_before_its_parent(self) -> None:
        self.start()
        _, parent = self.exchange("chat-a")
        self.codex.emit(turn_started("child", "turn-child"))
        self.codex.emit(turn_started("nested", "turn-nested"))
        self.codex.emit(spawn_line("child", "nested"))
        self.codex.emit(spawn_line(parent, "child"))
        children = [("child", "turn-child"), ("nested", "turn-nested")]
        self.assertTrue(wait_until(lambda: len(self.host.chat("chat-a").child_turns) == 2))
        self.later("chat-a", parent, children)
        self.assertTrue(self.host.cancel("chat-a", timeout=WAIT))
        self.assertCountEqual(self.sent_turns(), [(parent, "turn-chat-a"), *children])

    def test_a_helper_that_starts_after_cancel_returns_can_trigger_restart(self) -> None:
        self.start()
        _, parent = self.exchange("chat-a")
        self.later("chat-a", parent, [])
        self.assertTrue(self.host.cancel("chat-a", timeout=WAIT))
        self.host.detach("chat-a")
        with patch("codex_host.INTERRUPT_TIMEOUT", 0.1):
            self.codex.emit(spawn_line(parent, "child"))
            self.codex.emit(turn_started("child", "turn-child"))
            self.assertTrue(wait_until(lambda: self.processes[0].reaped))
        self.assertIn(("child", "turn-child"), self.sent_turns())

    def test_a_helper_that_starts_after_the_session_closed_ends_and_is_waited_for(self) -> None:
        """The Stop route closes the session before the exchange's own thread calls cancel."""
        self.start()
        session, parent = self.exchange("chat-a")
        session.close()
        children = self.helpers("chat-a", 1, parent)
        self.assertTrue(wait_until(lambda: children[0] in self.sent_turns()))
        self.codex.emit(turn_completed(parent, "turn-chat-a"))
        self.assertTrue(wait_until(lambda: session._turn_ended))
        self.assertTrue(session.turn_running)  # So the worker still calls cancel, which waits for the helper.
        self.codex.emit(turn_completed(*children[0]))
        self.assertTrue(wait_until(lambda: not session.turn_running))

    def test_a_deaf_helper_gets_the_restart_when_the_chat_turn_ends_late(self) -> None:
        self.start()
        _, parent = self.exchange("chat-a")
        self.helpers("chat-a", 1, parent)
        _, other_parent = self.exchange("chat-b")
        self.assertFalse(self.host.cancel("chat-a", timeout=0.1))
        self.codex.emit(turn_completed(parent, "turn-chat-a"))
        self.codex.emit(turn_completed(other_parent, "turn-chat-b"))
        self.assertTrue(wait_until(lambda: not self.host.chat("chat-b").turn_running))
        self.host.detach("chat-b")  # No other chat works now, so the due restart runs.
        self.assertTrue(self.processes[0].reaped)
        self.host.wait_ended("chat-a")
        self.assertFalse(self.host.chat("chat-a").working)

    def test_a_stop_ends_a_helpers_turn_when_the_chat_turn_has_no_id_yet(self) -> None:
        """Nothing is sent for the chat's own turn whose reply has not named it, but a helper's turn ends."""
        self.start()
        _, parent = self.exchange("chat-a", own_turn=False)
        children = self.helpers("chat-a", 1, parent)
        self.assertFalse(self.host.cancel("chat-a", timeout=0.1))  # The chat's own turn was asked for, not named.
        self.assertEqual(self.sent_turns(), children)
        self.assertTrue(self.host.chat("chat-a").overdue)

    def test_a_stopped_process_forgets_the_helpers_turns_of_an_older_exchange(self) -> None:
        self.start()
        _, parent = self.exchange("chat-a")
        self.helpers("chat-a", 1, parent)
        self.codex.emit(turn_completed(parent, "turn-chat-a"))  # The message ended; its helper still runs.
        self.assertTrue(wait_until(lambda: not self.host.chat("chat-a").turn_running))
        self.host.detach("chat-a")
        self.on = False
        self.assertFalse(self.host.ready_for_message())  # The owner's switch off ends the process.
        self.assertTrue(self.processes[0].reaped)
        self.on = True
        self.assertTrue(self.host.ready_for_message())  # The next message takes a new process.
        _, parent = self.exchange("chat-a")
        written = len(self.codex.sent)  # From here on, every interrupt is this stop's own, or one it must not send.
        children = self.helpers("chat-a", 1, parent, prefix="late")  # Another helper, in the new process.
        self.later("chat-a", parent, children)
        self.assertTrue(self.host.cancel("chat-a", timeout=WAIT))
        self.assertEqual(self.sent_turns(written), [(parent, "turn-chat-a"), *children])

    def test_a_helper_thread_that_closed_ends_no_turn_at_a_stop(self) -> None:
        self.start()
        _, parent = self.exchange("chat-a")
        children = self.helpers("chat-a", 1, parent)
        self.codex.emit({"method": "thread/closed", "params": {"threadId": children[0][0]}})
        self.assertTrue(wait_until(lambda: not self.host.chat("chat-a").child_turns))
        self.codex.emit(turn_completed(parent, "turn-chat-a"))
        self.assertTrue(self.host.cancel("chat-a", timeout=WAIT))
        self.assertEqual(self.sent_turns(), [(parent, "turn-chat-a")])

    def test_a_stop_while_the_exchange_is_being_prepared_ends_nothing(self) -> None:
        """A session that has not sent turn/start has no turn to end, and its stop must not fail."""
        self.start()
        parent = self.wake("chat-a")
        session = AppServerSession(self.host.writer, lock=self.host.lock, thread_params={"threadId": parent},
                                   turn_params={"input": []}, on_event=lambda event: None,
                                   on_approvals=lambda records: None, on_final=lambda text: None,
                                   is_active=lambda: True, redact=lambda text: text, owns_connection=False)
        self.host.attach("chat-a", session)  # Attached, while its turn/start has not gone out.
        self.assertTrue(self.host.cancel("chat-a", timeout=WAIT))
        self.assertEqual(interrupts(self.codex.sent), [])
        self.assertIsNone(self.host.chat("chat-a").session)

    def test_a_new_exchange_of_a_stopped_chat_ends_no_helper_turn_at_its_start(self) -> None:
        self.start()
        _, parent = self.exchange("chat-a")
        children = self.helpers("chat-a", 1, parent)
        self.later("chat-a", parent, children)
        self.assertTrue(self.host.cancel("chat-a", timeout=WAIT))  # This chat was stopping.
        _, parent = self.exchange("chat-a")  # A new exchange of the same chat.
        written = len(self.codex.sent)
        late = self.helpers("chat-a", 1, parent, prefix="late")
        self.assertEqual(self.sent_turns(written), [])  # Its helper runs on: nothing is being stopped now.
        self.later("chat-a", parent, late)
        self.assertTrue(self.host.cancel("chat-a", timeout=WAIT))
        self.assertEqual(self.sent_turns(written), [(parent, "turn-chat-a"), *late])

    def test_a_pause_forgets_the_helper_turns_of_a_chat(self) -> None:
        self.start()
        _, parent = self.exchange("chat-a")
        self.helpers("chat-a", 1, parent)
        self.codex.emit(turn_completed(parent, "turn-chat-a"))  # The message ended; its helper still runs.
        self.assertTrue(wait_until(lambda: not self.host.chat("chat-a").turn_running))
        self.host.detach("chat-a")
        self.host.pause("chat-a")
        self.assertEqual(self.host.chat("chat-a").child_turns, {})

    def test_a_host_reap_leaves_the_helpers_of_a_chat_on_its_own_process_alone(self) -> None:
        """The host's connection going away ends its own chats' helpers, but a chat that runs on a process of its own
        is another connection: its running helper, thread and turn are left as they were."""
        self.start()
        parent = self.wake("chat-a")
        self.codex.emit(spawn_item(parent, "child-a"))
        self.assertTrue(wait_until(lambda: self.host.chat("chat-a").child_threads))
        self.assertTrue(self.host.helpers.live("chat-a"))
        # A chat on a process of its own has a running helper in the same tracker; this host does not hold it.
        self.host.helpers.threads["child-ded"] = "chat-ded"
        self.host.helpers.rows.append(
            HelperRow(chat_id="chat-ded", child_id="child-ded", turn_id="w-ded", label="ded", started=0.0))
        self.host.close()
        self.assertFalse(self.host.helpers.live("chat-a"))  # The host's own helper ended with its connection.
        self.assertTrue(self.host.helpers.live("chat-ded"))  # The other connection's helper is untouched.

    def test_a_stop_wakes_a_cancel_that_waits_for_a_helper_turn(self) -> None:
        """The process going away ends the wait at once; the cancel does not sit out its whole timeout."""
        self.start()
        self.deaf_helper()
        outcome: list[Any] = []
        started = time.monotonic()

        def cancel_chat() -> None:
            outcome.append(self.host.cancel("chat-a", timeout=3.0))

        thread = threading.Thread(target=cancel_chat, name="stop-caller", daemon=True)
        thread.start()
        self.addCleanup(thread.join, WAIT)
        time.sleep(0.1)  # The cancel waits for the helper turn by now, and its timeout is 3.0.
        self.host.stop("the test stops the process")
        thread.join(WAIT)
        self.assertEqual(outcome, [True])
        self.assertLess(time.monotonic() - started, 1.0)

    def test_a_wait_for_a_deaf_helper_turn_sleeps_rather_than_spins(self) -> None:
        """The chat's own turn is over and a helper ignores the interrupt: the wait sleeps on the notice."""
        self.start()
        parent, children = self.deaf_helper()
        self.exchange("chat-b")  # Another chat works, so no process is taken while the wait runs.
        notice, ended = CountedNotice(self.host.lock), threading.Event()
        self.host._notice = notice

        def wait_for_it() -> None:
            self.host.wait_ended("chat-a")
            ended.set()

        thread = threading.Thread(target=wait_for_it, name="wait-ended", daemon=True)
        thread.start()
        try:
            self.assertTrue(wait_until(lambda: notice.waits > 0, timeout=1.0), "the wait sleeps on the notice")
        finally:
            self.codex.emit(turn_completed(children[0][0], children[0][1]))  # The helper ends, whatever the test says.
            thread.join(WAIT)
        self.assertTrue(ended.is_set())
        self.assertFalse(self.host.chat("chat-a").working)


class StopOnTheStartPath(unittest.TestCase):
    """With warm_start off one exchange owns its process: a stop ends that process, and its helpers with it."""

    def test_the_start_path_ends_the_process_that_holds_the_helpers(self) -> None:
        writer = OwnedInput()
        session = AppServerSession(writer, lock=threading.RLock(), thread_params={}, turn_params={"input": []},
                                   on_event=lambda event: None, on_approvals=lambda records: None,
                                   on_final=lambda text: None, is_active=lambda: True, redact=lambda text: text)
        session.start()
        session.receive({"id": "worker-1", "result": {}})
        session.receive({"id": "worker-2", "result": {"thread": {"id": "thread-a"}}})
        session.receive({"id": "worker-3", "result": {"turn": {"id": "turn-a"}}})
        session.receive({"method": "item/completed", "params": {"threadId": "thread-a", "item": {
            "type": "collabAgentToolCall", "id": "item-1", "tool": "spawnAgent",
            "senderThreadId": "thread-a", "receiverThreadIds": ["child-1"]}}})
        self.assertEqual(session.child_threads, {"child-1"})  # The helper is known; the host fills no turn for it.
        self.assertEqual(session.child_turns, {})
        session.close()
        self.assertEqual(interrupts(writer.sent), [("thread-a", "turn-a")])
        self.assertTrue(writer.closed)  # The process ends with the exchange, and the helper with it.


if __name__ == "__main__":
    unittest.main()