"""The Remote Control host: Codex's three commands with a fake command and a fake clock, and the page's join to a
host that takes the connection and answers nothing. No Codex runs."""
from __future__ import annotations

import json
import os
import re
import secrets
import socket
import sys
import tempfile
import threading
import time
import unittest
from collections.abc import Callable
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath

WORKER = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(WORKER))
import remote_host

NAMES = {remote_host.START: "start", remote_host.PAIR: "pair", remote_host.STOP: "stop",
         remote_host.VERSION: "version", remote_host.REFRESH: "refresh"}
TUESDAY = datetime(2026, 12, 22, 9, tzinfo=timezone.utc).timestamp()
DAY = 86400
GOOD = (0, {"status": "connected", "serverName": "Kite house", "timedOut": False})
WAITING = (0, {"status": "connecting", "serverName": "Kite house", "timedOut": True})
RUNS, DOWN = (0, {"status": "running"}), (1, "")
CODEX_TEXT = "text of Codex"


class House:
    """One RemoteHost in a temporary folder, with a scripted Codex and a clock that only the test moves."""

    def __init__(self, test, enabled=False, copy=False):
        folder = tempfile.TemporaryDirectory()
        test.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.now = TUESDAY
        self.signed_in = True
        self.gone = False  # Whether nothing listens on the host's socket.
        self.ran, self.limits, self.kept = [], {}, 0
        # For each command, its answers in turn; the last one repeats.
        self.answers = {"start": [GOOD], "stop": [(0, {"status": "stopped"})], "version": [RUNS],
                        "refresh": [(0, {"status": "noUpdate"})], "pair": [DOWN]}
        self.hold = ""  # The command that waits until it is cancelled or released.
        self.entered, self.release = threading.Event(), threading.Event()
        self.saved = self.root / "remote_control.json"
        if enabled:
            self.saved.write_text(json.dumps({"enabled": True}), encoding="utf-8")
        self.host = remote_host.RemoteHost(
            run=self.run, codex_home=self.root / "codex-home", state_path=self.saved, name_factory=lambda: "Kite house",
            signed_in=lambda: self.signed_in, workdir_factory=lambda: str(self.root), keep_folders=self.keep,
            zone=lambda: timezone.utc, clock=lambda: self.now, ticks=lambda: self.now, pause=self.pause,
            private_socket_folder=self.root / "socket", gone=lambda: self.gone)
        if copy:
            self.host.program.parent.mkdir(parents=True)
            self.host.program.write_text("a copy", encoding="utf-8")

    def keep(self):
        self.kept += 1

    def pause(self, event, seconds):
        self.now += seconds
        return event.is_set()

    def run(self, arguments, *, cwd, timeout, cancelled):
        assert cwd == str(self.root)
        name = NAMES[tuple(arguments)]
        self.ran.append(name)
        self.limits[name] = timeout
        if name == self.hold:
            self.entered.set()
            deadline = time.monotonic() + 10
            while not cancelled.is_set() and not self.release.is_set() and time.monotonic() < deadline:
                time.sleep(0.005)
            if cancelled.is_set():
                return remote_host.NO_ANSWER, ""
        answers = self.answers[name]
        code, answer = answers.pop(0) if len(answers) > 1 else answers[0]
        return code, answer if isinstance(answer, str) else json.dumps(answer)

    def settled(self):
        """Wait until no start is under way, and return the state."""
        deadline = time.monotonic() + 10
        while self.host.snapshot()["state"] == "starting" and time.monotonic() < deadline:
            time.sleep(0.005)
        with self.host.turn:  # The start's thread gives the turn back just after it sets the state.
            return self.host.snapshot()

    def started(self):
        self.host.start()
        return self.settled()


class StartTests(unittest.TestCase):
    def test_what_each_start_runs_and_shows(self):
        # Each row: the case, the answers of Codex, whether a copy exists, the commands, the state, the reason.
        rows = (
            ("good", {}, False, ["stop", "start", "version"], "ready", ""),
            ("a copy is refreshed first", {}, True, ["stop", "refresh", "start", "version"], "ready", ""),
            ("a failed refresh blocks the old copy", {"refresh": [(1, "")]}, True,
             ["stop", "refresh"], "error", "start_failed"),
            ("failed", {"start": [(1, "")], "version": [DOWN]}, False, ["stop", "start", "version"], "error", "start_failed"),
            ("no JSON", {"start": [(0, CODEX_TEXT)]}, False, ["stop", "start", "version"], "error", "start_failed"),
            ("a list", {"start": [(0, [CODEX_TEXT])]}, False, ["stop", "start", "version"], "error", "start_failed"),
            ("errored", {"start": [(0, {"status": "errored"})]}, False, ["stop", "start", "version"], "error", "start_failed"),
            ("disabled", {"start": [(0, {"status": "disabled"})]}, False, ["stop", "start", "version"], "error", "start_failed"),
            ("command timeout", {"start": [(remote_host.NO_ANSWER, ""), GOOD]}, False,
             ["stop", "start", "version"], "error", "start_failed"),
            ("exit 1 with invalid output", {"start": [(1, CODEX_TEXT), GOOD]}, False,
             ["stop", "start", "version"], "error", "start_failed"),
            ("connecting, then good", {"start": [WAITING, WAITING, GOOD]}, False,
             ["stop"] + ["start", "version"] * 3, "ready", ""),
            ("exit 1 while the host runs, then good", {"start": [(1, ""), GOOD]}, False,
             ["stop"] + ["start", "version"] * 2, "ready", ""),
            ("the stop before it fails", {"stop": [(1, "")]}, False, ["stop"], "error", "start_failed"),
        )
        for case, answers, copy, commands, state, reason in rows:
            with self.subTest(case=case):
                house = House(self, copy=copy)
                house.answers.update(answers)
                shown = house.started()
                self.assertEqual(house.ran, commands)
                self.assertEqual((shown["state"], shown["down_reason"]), (state, reason))
                self.assertEqual(bool(shown["down_since"]), state == "error")
                self.assertEqual(json.loads(house.saved.read_text()), {"enabled": True}, "a failed start keeps the choice")
                self.assertNotIn(CODEX_TEXT, json.dumps(shown))
                if "start" in commands:
                    settings = json.loads((house.root / "codex-home/app-server-daemon/settings.json").read_text())
                    self.assertIs(settings["updater"]["autoUpdateEnabled"], False)

    def test_a_start_that_fails_says_signed_out_only_after_a_clear_no(self):
        # Each row: what the sign-in check says (None: it did not finish), the reason, what the message names.
        rows = ((True, "start_failed", "internet connection"), (False, "signed_out", "Sign in"),
                (None, "start_failed", "internet connection"))
        for signed_in, reason, names in rows:
            with self.subTest(signed_in=signed_in):
                house = House(self)
                house.signed_in = signed_in
                house.answers.update({"start": [DOWN], "version": [DOWN]})
                shown = house.started()
                self.assertEqual((shown["state"], shown["down_reason"]), ("error", reason))
                self.assertIn(names, shown["message"])
                self.assertTrue(shown["enabled"], "the saved choice stays")

    def test_connecting_that_never_ends_fails_after_two_minutes(self):
        house = House(self)
        house.answers["start"] = [WAITING]
        self.assertEqual(house.started()["down_reason"], "start_failed")
        self.assertEqual(house.now - TUESDAY, 120)
        self.assertEqual(house.ran.count("start"), 8)

    def test_version_probe_shares_the_retry_deadline(self):
        house = House(self)
        house.answers["start"] = [WAITING, GOOD]

        def run(arguments, **options):
            if tuple(arguments) == remote_host.VERSION:
                house.now += options["timeout"]
            return house.run(arguments, **options)

        house.host.run = run
        self.assertEqual(house.started()["down_reason"], "start_failed")
        self.assertEqual(house.now - TUESDAY, 120)
        self.assertEqual(house.limits["version"], 15)

    def test_settings_of_the_host_that_exist_stay(self):
        house = House(self)
        house.host.settings_path.parent.mkdir(parents=True)
        house.host.settings_path.write_text("{}", encoding="utf-8")
        house.started()
        self.assertEqual(house.host.settings_path.read_text(), "{}")

    def test_another_server_name_gives_a_warning(self):
        for name, warns in (("Kite house", False), ("moss-box", True)):
            with self.subTest(name=name):
                house = House(self)
                house.answers["start"] = [(0, {"status": "connected", "serverName": name})]
                shown = house.started()
                self.assertEqual(shown["machine_name"], name)
                self.assertEqual(name in shown["name_warning"], warns)

    def test_a_start_after_a_failed_stop_stops_first_and_an_old_host_is_never_ready(self):
        house = House(self)
        house.started()
        house.answers["stop"] = [(1, "")]
        self.assertEqual(house.host.stop()["state"], "error")
        house.ran.clear()
        self.assertEqual(house.started()["down_reason"], "start_failed")
        self.assertEqual(house.ran, ["stop"])
        self.assertTrue(house.host.check())
        self.assertEqual(house.host.snapshot()["state"], "error", "the old host runs, but with old rules")
        house.answers["stop"] = [(0, {"status": "notRunning"})]
        house.ran.clear()
        self.assertEqual(house.started()["state"], "ready")
        self.assertEqual(house.ran, ["stop", "start", "version"])

    def test_resume_follows_the_saved_choice(self):
        for enabled, state, commands in ((True, "ready", ["stop", "start", "version"]), (False, "off", [])):
            with self.subTest(enabled=enabled):
                house = House(self, enabled=enabled)
                house.host.resume()
                self.assertEqual(house.settled()["state"], state)
                self.assertEqual(house.ran, commands)


class StopAndBusyTests(unittest.TestCase):
    def test_both_stops_end_the_host_and_only_one_keeps_the_choice(self):
        # The words each stop leaves in the state: the plain off line, and the general line that says the choice stays.
        cases = (("stop", False, "Remote Control is off."),
                 ("stop_keeping_choice", True, "Remote Control stopped; the saved choice stays."))
        for name, choice, message in cases:
            with self.subTest(name=name):
                house = House(self)
                house.started()
                stop = house.host.stop if name == "stop" else house.host.stop_keeping_choice
                shown = stop()
                self.assertEqual((shown["state"], shown["enabled"], shown["down_since"]), ("off", choice, ""))
                self.assertEqual(shown["message"], message)
                self.assertEqual((house.ran[-1], house.limits["stop"], house.limits["start"]), ("stop", 30, 90))

    def test_a_stop_ends_a_start_that_still_runs(self):
        house = House(self)
        house.hold = "start"
        self.assertEqual(house.host.start()["state"], "starting")
        self.assertTrue(house.entered.wait(10))
        self.assertEqual(house.host.stop()["state"], "off")
        self.assertEqual(house.ran, ["stop", "start", "stop"])
        self.assertFalse(house.host.enabled())

    def test_a_stop_that_a_newer_start_overtakes_does_not_end_the_new_host(self):
        house = House(self)
        house.started()
        house.ran.clear()
        with house.host.turn:  # Another step has the turn, so the stop and the start both wait.
            stop = threading.Thread(target=house.host.stop, daemon=True)
            stop.start()
            deadline = time.monotonic() + 10
            while house.host.snapshot()["state"] != "off" and time.monotonic() < deadline:
                time.sleep(0.005)
            self.assertEqual(house.host.snapshot()["state"], "off")
            self.assertEqual(house.host.start()["state"], "starting")
        self.assertEqual(house.settled()["state"], "ready")
        stop.join(10)
        self.assertFalse(stop.is_alive())
        self.assertEqual(house.ran, ["stop", "start", "version"], "the old host stops once, before the new start")
        self.assertEqual((house.host.snapshot()["state"], house.host.enabled()), ("ready", True))

    def test_one_command_at_a_time(self):
        house = House(self)
        house.hold = "start"
        house.host.start()
        self.assertTrue(house.entered.wait(10))
        self.assertEqual(house.host.start()["state"], "starting")
        ok, shown = house.host.pair()
        self.assertEqual((ok, shown["state"]), (False, "starting"))
        self.assertTrue(shown["error"])
        self.assertFalse(house.host.check(), "a check waits for the next turn")
        house.release.set()
        self.assertEqual(house.settled()["state"], "ready")
        self.assertEqual(house.ran, ["stop", "start", "version"])


class PairTests(unittest.TestCase):
    def test_a_malformed_qr_value_keeps_the_manual_code(self):
        house = House(self)
        house.started()
        value = secrets.token_hex(4)
        house.answers["pair"] = [(0, {"manualPairingCode": value, "pairingCode": chr(0xD800),
                                     "expiresAt": TUESDAY + 600})]
        ok, shown = house.host.pair()
        self.assertTrue(ok)
        self.assertEqual((shown["pairing_code"], shown["pairing_url"]), (value, ""))

    def test_a_code_shows_until_its_end(self):
        house = House(self)
        house.started()
        value, opaque = secrets.token_hex(4), secrets.token_hex(16) + "/+"
        house.answers["pair"] = [(0, {"manualPairingCode": value, "pairingCode": opaque, "expiresAt": TUESDAY + 600})]
        ok, shown = house.host.pair()
        self.assertTrue(ok)
        url = "https://chatgpt.com/codex/pair?pairing_code=" + opaque.replace("/", "%2F").replace("+", "%2B")
        # Each row: seconds after the pairing, the code and the address that the page gets.
        for seconds, code, address in ((0, value, url), (599, value, url), (600, "", ""), (601, "", "")):
            with self.subTest(seconds=seconds):
                house.now = TUESDAY + seconds
                shown = house.host.snapshot()
                self.assertEqual((shown["pairing_code"], shown["pairing_url"]), (code, address))
                self.assertFalse(not code and shown["pairing_qr"])
                self.assertNotIn(value, " ".join(shown["log"]))

    def test_an_answer_without_a_usable_code_is_refused(self):
        value = secrets.token_hex(4)
        rows = (
            ("exit code 1", DOWN),
            ("no code to type", (0, {"pairingCode": value, "expiresAt": TUESDAY + 600})),
            ("a code of another form", (0, {"manualPairingCode": f"<{value}>", "expiresAt": TUESDAY + 600})),
            ("no end", (0, {"manualPairingCode": value})),
            ("an end in the past", (0, {"manualPairingCode": value, "expiresAt": TUESDAY - 1})),
        )
        for case, answer in rows:
            with self.subTest(case=case):
                house = House(self)
                house.started()
                house.answers["pair"] = [answer]
                ok, shown = house.host.pair()
                self.assertFalse(ok)
                self.assertTrue(shown["error"])
                self.assertEqual(shown["pairing_code"], "")
                self.assertNotIn(value, json.dumps(shown))

    def test_no_pairing_while_the_choice_is_off(self):
        house = House(self)
        ok, shown = house.host.pair()
        self.assertFalse(ok)
        self.assertTrue(shown["error"])
        self.assertEqual(house.ran, [])


class CheckTests(unittest.TestCase):
    def test_one_bad_check_sets_the_line_and_one_good_check_clears_it(self):
        rows = (("the host was stopped", "host_down"), ("signed out", "signed_out"))
        for case, reason in rows:
            with self.subTest(case=case):
                house = House(self)
                house.started()
                house.ran.clear()
                if reason == "signed_out":
                    house.signed_in = False
                else:
                    house.answers["version"] = [DOWN]
                self.assertTrue(house.host.check())
                shown = house.host.snapshot()
                self.assertEqual((shown["state"], shown["down_reason"]), ("error", reason))
                self.assertTrue(shown["message"].startswith("The ChatGPT app can't reach this house since Tuesday. "))
                since = shown["down_since"]
                house.now += DAY
                house.host.check()
                self.assertEqual(house.host.snapshot()["down_since"], since, "the first bad check sets the day")
                house.signed_in, house.answers["version"] = True, [RUNS]
                self.assertTrue(house.host.check())
                shown = house.host.snapshot()
                self.assertEqual((shown["state"], shown["down_since"], shown["down_reason"]), ("ready", "", ""))
                self.assertNotIn("can't reach", shown["message"])
                self.assertEqual(set(house.ran), {"version", "start"}, "a check stops and replaces nothing")

    def test_only_a_clear_no_of_the_sign_in_check_calls_it_signed_out(self):
        # Each row: what the sign-in check says (None: it did not finish), the host, the state, the reason.
        rows = (
            (True, "connected", "ready", ""),
            (True, "gone", "error", "host_down"),
            (False, "connected", "error", "signed_out"),
            (False, "gone", "error", "signed_out"),
            (None, "connected", "ready", ""),
            (None, "gone", "error", "host_down"),
        )
        for signed_in, there, state, reason in rows:
            with self.subTest(signed_in=signed_in, host=there):
                house = House(self)
                self.assertEqual(house.started()["state"], "ready")
                house.signed_in = signed_in
                house.answers["version"] = [RUNS if there == "connected" else DOWN]
                self.assertTrue(house.host.check())
                shown = house.host.snapshot()
                self.assertEqual((shown["state"], shown["down_reason"]), (state, reason))

    def test_a_host_that_runs_is_ready_only_while_it_is_connected(self):
        rows = (
            ("connecting", WAITING),
            ("connected, but too late", (0, {"status": "connected", "timedOut": True})),
            ("errored", (0, {"status": "errored"})),
            ("exit code 1", DOWN),
            ("no JSON", (0, CODEX_TEXT)),
        )
        for case, answer in rows:
            for first, state in ((GOOD, "ready"), (WAITING, "error")):
                with self.subTest(case=case, first=state):
                    house = House(self)
                    house.answers["start"] = [first]
                    self.assertEqual(house.started()["state"], state)
                    house.ran.clear()
                    house.answers["start"] = [answer]
                    self.assertTrue(house.host.check())
                    shown = house.host.snapshot()
                    self.assertEqual((shown["state"], shown["down_reason"]), ("error", "start_failed"))
                    house.answers["start"] = [GOOD]
                    self.assertTrue(house.host.check())
                    self.assertEqual(house.host.snapshot()["state"], "ready")
                    self.assertEqual(house.ran, ["version", "start"] * 2, "the host that runs is not stopped")

    def test_the_day_becomes_a_date_and_needs_a_zone(self):
        house = House(self)
        house.started()
        house.answers["version"] = [DOWN]
        house.host.check()
        for days, zone, words in ((5, timezone.utc, "house since Tuesday."), (6, timezone.utc, "house since December 22."),
                                  (0, None, "this house. ")):
            with self.subTest(days=days, zone=zone):
                house.now = TUESDAY + days * DAY
                house.host.zone = lambda zone=zone: zone
                self.assertIn(words, house.host.snapshot()["message"])

    def test_nothing_runs_while_the_choice_is_off(self):
        house = House(self)
        self.assertFalse(house.host.check())
        self.assertEqual(house.ran, [])

    def test_the_loop_checks_each_day_and_each_hour_while_down(self):
        # A check of a host that is gone does not start one.
        for answer, commands in ((RUNS, ["version", "start"] * 2), (DOWN, ["version"] * 25)):
            with self.subTest(answer=answer):
                house = House(self, enabled=True)
                house.answers["version"] = [answer]
                ended = threading.Event()

                def pause(event, seconds):
                    house.now += seconds
                    return house.now > TUESDAY + DAY

                house.host.pause = pause
                house.host.watch(ended)
                self.assertEqual(house.ran, commands)
                self.assertEqual(house.kept, 24 * 60 + 1)


class GoneSocketTests(unittest.TestCase):
    """A host whose socket refuses the connection, or is gone, is looked at at once and started again."""

    def test_the_probe_tells_a_socket_that_listens_from_one_that_does_not(self):
        if os.environ.get("PYTEST_CURRENT_TEST"):
            # The Home Assistant test plugin blocks sockets: allow the Unix socket only, the network stays blocked.
            import pytest_socket
            pytest_socket.socket_allow_hosts(["127.0.0.1"], allow_unix_socket=True)
        folder = tempfile.TemporaryDirectory(dir="/tmp")  # A short path: a socket's name has a small limit.
        self.addCleanup(folder.cleanup)
        listening, closed = Path(folder.name) / "listening.sock", Path(folder.name) / "closed.sock"
        server = socket.socket(socket.AF_UNIX)
        self.addCleanup(server.close)
        server.bind(str(listening))
        server.listen(1)
        left = socket.socket(socket.AF_UNIX)
        left.bind(str(closed))
        left.close()  # The file stays, as after a host that was killed.
        rows = (("a host listens", listening, False), ("the host was killed", closed, True),
                ("the socket is not there", Path(folder.name) / "none.sock", True))
        for case, path, gone in rows:
            with self.subTest(case=case):
                self.assertEqual(remote_host.socket_gone(path), gone)

    def test_a_look_after_a_refused_connection_starts_a_host_that_is_down(self):
        # Each row: the case, the answers of Codex, signed in, whether it may start, the commands, the state at
        # once, the state and the reason once a start is over.
        look, start = ["version"], ["stop", "start", "version"]
        rows = (
            ("the host is gone and starts again", {"version": [DOWN, RUNS]}, True, True,
             look + start, "starting", "ready", ""),
            ("the host is gone and does not start", {"version": [DOWN], "start": [DOWN]}, True, True,
             look + start, "starting", "error", "start_failed"),
            ("the host is gone and no start is wanted", {"version": [DOWN]}, True, False,
             look, "error", "error", "host_down"),
            ("the host is gone and Codex is signed out", {"version": [DOWN]}, False, True,
             [], "error", "error", "signed_out"),
            ("the host still runs", {}, True, True, ["version", "start"], "ready", "ready", ""),
        )
        for case, answers, signed_in, may_start, commands, at_once, state, reason in rows:
            with self.subTest(case=case):
                house = House(self)
                self.assertEqual(house.started()["state"], "ready")
                house.ran.clear()
                house.answers.update(answers)
                house.signed_in = signed_in
                self.assertEqual(house.host.revive(start=may_start), at_once)
                shown = house.settled()
                self.assertEqual(house.ran, commands)
                self.assertEqual((shown["state"], shown["down_reason"]), (state, reason))
                self.assertTrue(house.host.enabled(), "the saved choice stays")

    def test_a_host_that_does_not_start_is_tried_again_an_hour_later(self):
        house = House(self)
        house.started()
        house.answers.update({"version": [DOWN], "start": [DOWN]})
        # Each row: the seconds since the first look, and the state that the look gives at once.
        for seconds, at_once in ((0, "starting"), (60, "error"), (3599, "error"), (3600, "starting")):
            with self.subTest(seconds=seconds):
                house.now = TUESDAY + seconds
                self.assertEqual(house.host.revive(), at_once)
                self.assertEqual(house.settled()["state"], "error")

    def test_the_loop_looks_at_once_when_the_socket_of_a_ready_host_is_gone(self):
        house = House(self, enabled=True)
        house.answers["version"] = [RUNS, DOWN, RUNS]  # The first check, the look after the probe, the new start.

        def pause(event, seconds):
            house.now += seconds
            house.gone = house.now == TUESDAY + 60  # The host goes after the first check; the new one listens.
            house.settled()  # A start that the look began is over before the next minute.
            return house.now > TUESDAY + 3 * 60

        house.host.pause = pause
        house.host.watch(threading.Event())
        self.assertEqual(house.ran, ["version", "start", "version", "stop", "start", "version"])
        self.assertEqual(house.settled()["state"], "ready")


class PrivateFilesTests(unittest.TestCase):
    def test_prepare_makes_the_folders_private_and_refuses_a_link(self):
        house = House(self)
        house.host.private_folders[1].mkdir()
        house.host.private_folders[1].chmod(0o755)
        house.host.prepare()
        for folder in house.host.private_folders:
            self.assertEqual(folder.stat().st_mode & 0o777, 0o700)
        house.host.private_folders[1].rmdir()
        house.host.private_folders[1].symlink_to(house.root, target_is_directory=True)
        with self.assertRaises(OSError):
            house.host.prepare()

    def test_the_sandbox_wrapper_hides_both_folders_of_the_socket(self):
        source = (WORKER / "codex-bwrap").read_text(encoding="utf-8")
        hidden = re.search(r'^HIDDEN_DIRS="([^"]*)"', source, re.MULTILINE).group(1).split()
        host = remote_host.RemoteHost(
            run=lambda *_args, **_options: DOWN, codex_home=Path("/data/codex-home"), state_path=Path("/data/none"),
            name_factory=str, signed_in=bool, workdir_factory=str, private_socket_folder=remote_host.socket_folder(0))
        for folder in host.private_folders:
            self.assertIn(str(folder), hidden)

    def test_the_backup_leaves_out_the_copy_and_keeps_the_pairing(self):
        text = (WORKER / "config.yaml").read_text(encoding="utf-8").split("backup_exclude:\n", 1)[1]
        patterns = re.findall(r'"([^"]+)"', re.match(r"(?:  - .*\n)+", text).group(0))
        data = PurePosixPath("/backup/data")
        rows = (
            ("codex-home/packages/app-server-daemon/current/bin/codex", True),
            ("codex-home/packages/other/file", False),
            ("codex-home/app-server-daemon/settings.json", False),
            ("codex-home/auth.json", False),
            ("codex-home/state.sqlite", False),
            ("remote_control.json", False),
        )
        for name, left_out in rows:
            with self.subTest(name=name):
                path = data / name
                found = any(part.match(pattern) for part in (path, *path.parents) if part.is_relative_to(data)
                            for pattern in patterns)
                self.assertEqual(found, left_out)


class SilentHostJoinTests(unittest.TestCase):
    """The page's join to a host that takes the connection and answers no `initialize`, and to a host that ends the
    line while a join runs: every failed join asks for one join again and not one more, and a break that no join
    covers starts one."""

    class Side:
        """The host's side of one connection. It answers `initialize` when `answer` is on, and nothing at all
        otherwise: a host that takes the connection and says nothing back."""

        def __init__(self, answer: bool = False) -> None:
            self._condition = threading.Condition()
            self._frames: list[str | None] = []
            self.answer, self.answered, self.closed = answer, False, False

        def send(self, text: str) -> None:
            with self._condition:
                if self.closed:
                    raise OSError("the connection is closed")
                if self.answer:
                    for line in text.split("\n"):
                        if line.strip():
                            request = json.loads(line)
                            if request.get("method") == "initialize":
                                self._frames.append(json.dumps({"id": request["id"], "result": {}}))
                                self.answered = True
                                self._condition.notify_all()

        def recv(self) -> str | None:
            with self._condition:
                while not self._frames and not self.closed:
                    self._condition.wait(0.02)
                return self._frames.pop(0) if self._frames else None

        def close(self) -> None:
            with self._condition:
                self.closed = True
                self._condition.notify_all()

    def host_on(self, sides: list, answer_from: int | None,
                log: Callable[[str], None] | None = None) -> remote_host.SharedHost:
        """A page host whose connector makes one connection per try. The connection at place `answer_from` of
        `sides` and every one after it answer `initialize`; the ones before it say nothing. Each joins `sides`."""
        def connector(_path: Path) -> remote_host.HostLine:
            side = self.Side(answer=answer_from is not None and len(sides) >= answer_from)
            sides.append(side)
            return remote_host.HostLine(side)

        return remote_host.SharedHost(Path("/kept/app-server-control/app-server-control.sock"), connector=connector,
                                      lock=threading.RLock(), enabled=lambda: True, args=lambda: [], env=lambda: {},
                                      fingerprint_rows=lambda: {"sign_in": "fixture"}, redact=lambda text: text,
                                      log=log or (lambda _line: None), reply_timeout=0.2)

    @staticmethod
    def waiting() -> int:
        """The threads that join the host again: one runs a join, and the others wait for that join to end."""
        return sum(1 for thread in threading.enumerate()
                   if thread.name == "shared-host-restart" and thread.is_alive())

    @staticmethod
    def started(seen: list) -> None:
        """Remember every thread the host started to join again. Each lives long enough to be seen between two looks,
        and the list holds it, so a number the host gives to another thread is still one thread."""
        for thread in threading.enumerate():
            if thread.name == "shared-host-restart" and not any(kept is thread for kept in seen):
                seen.append(thread)

    @staticmethod
    def end(host: remote_host.SharedHost, sides: list) -> None:
        """The page left: no thread joins the host again, and no side of it waits for a frame."""
        host.leave()
        host.close()  # It waits for the thread that joins again, so none is left running.
        for side in list(sides):
            side.close()
        for thread in threading.enumerate():
            if thread.name.startswith("shared-host-"):
                thread.join(2)

    def test_a_host_that_answers_no_hello_does_not_collect_waiting_threads(self):
        # Each row: the case, the joins that have begun, and the threads the host started to join again.
        rows = (("the first join fails and a second begins", 2, 2), ("four joins begin", 4, 4),
                ("seven joins begin", 7, 7))
        for label, joins, asked in rows:
            with self.subTest(label=label):
                sides, seen = [], []
                host = self.host_on(sides, None)
                self.addCleanup(self.end, host, sides)
                self.assertFalse(host.join(), "a host that answers nothing gives the page no line")
                # One thread waits for the host after that one failed join, and not two: the two tries of a join ask
                # for one join again between them.
                self.assertEqual(self.waiting(), 1, "the failed join left one thread that waits")
                # Every join tries the socket twice, so every join adds two connections. Each of them asks for one
                # join again and not one more, so the count stays where it is while the host stays silent. The look
                # ends inside the last try of the last join, after the thread of that join was started.
                deadline = time.monotonic() + 30
                while len(sides) < joins * 2 and time.monotonic() < deadline:
                    self.started(seen)
                    time.sleep(0.005)
                self.started(seen)
                self.assertGreaterEqual(len(sides), joins * 2)
                self.assertEqual(len(seen), asked, "one thread to join again per failed join")
                self.assertLessEqual(self.waiting(), 2, "one join runs and one waits, never more")
                self.end(host, sides)  # Before the next case, so its own threads are the only ones counted.

    def test_a_join_that_came_up_and_then_broke_is_joined_again(self):
        """A thread that joined and has ended does not keep the next join from starting."""
        # Each row: the connections that say nothing before one that answers, and the connections after the end.
        rows = (("the join came up at once", 0, 2), ("a failed join came up on its retry", 1, 3))
        for label, silent, after in rows:
            with self.subTest(label=label):
                sides: list = []
                host = self.host_on(sides, silent)
                self.addCleanup(self.end, host, sides)
                self.assertTrue(host.join(), "the page joined the host")
                # A thread a failed join left waits for the lock that join holds, and ends once it is over; the join
                # that came up at once left none.
                deadline = time.monotonic() + 20
                while time.monotonic() < deadline and self.waiting():
                    time.sleep(0.005)
                self.assertEqual(self.waiting(), 0, "the thread that joined has ended")
                self.assertTrue(sides[-1].answered, "the last connection is the one that answered")
                sides[-1].close()  # The line ends, as the end of a shared connection does.
                deadline = time.monotonic() + 20
                while len(sides) < after and time.monotonic() < deadline:
                    time.sleep(0.005)
                self.assertEqual(len(sides), after, "the page joined the host again")
                self.end(host, sides)

    def test_a_line_that_breaks_while_a_join_runs_is_joined_again(self):
        """A break the reader sees while a join runs: the join that runs does not cover it, so another join starts
        and the page gets its line back."""
        sides: list = []
        started, hold = threading.Event(), threading.Event()

        def log(line: str) -> None:
            """Hold the join where it is about to say the line is up, so the break lands while the join runs."""
            if "the process started" in line:
                started.set()
                hold.wait(20)

        host = self.host_on(sides, 2, log=log)
        self.addCleanup(self.end, host, sides)
        self.addCleanup(hold.set)  # Last in, first out: the join is let go before the page leaves.
        self.assertFalse(host.join(), "the two silent connections give the page no line")
        self.assertTrue(started.wait(20), "the join that runs brought the line up")
        sides[2].close()  # The host ends the connection the join brought up, while the join still runs.
        hold.set()
        deadline = time.monotonic() + 10
        while len(sides) < 4 and time.monotonic() < deadline:
            time.sleep(0.005)
        self.assertEqual(len(sides), 4, "the page joined the host again after the break")
        self.end(host, sides)


class CommandRunnerTests(unittest.TestCase):
    """The real runner, with Python in the place of Codex."""

    def test_answer_stdin_limit_and_cancel(self):
        run = remote_host.command_runner(sys.executable, lambda: {})
        ended = threading.Event()
        ended.set()
        sleep = "import time; time.sleep(60)"
        rows = (
            ("stdin is closed", "import sys; print(repr(sys.stdin.read())); sys.exit(3)", 30, threading.Event(), (3, "''\n")),
            ("limit", sleep, 0.3, threading.Event(), (remote_host.NO_ANSWER, "")),
            ("cancelled", sleep, 30, ended, (remote_host.NO_ANSWER, "")),
        )
        for case, program, limit, cancelled, expected in rows:
            with self.subTest(case=case):
                began = time.monotonic()
                self.assertEqual(run(["-c", program], cwd="/", timeout=limit, cancelled=cancelled), expected)
                self.assertLess(time.monotonic() - began, 20)
        missing = remote_host.command_runner("/no-such-program", lambda: {})
        self.assertEqual(missing([], cwd="/", timeout=5, cancelled=threading.Event()), (remote_host.NO_ANSWER, ""))


if __name__ == "__main__":
    unittest.main()
