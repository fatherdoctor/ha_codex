"""Local browser fixture. No Codex process or Home Assistant request is made."""
from __future__ import annotations

import importlib.util
import io
import json
import struct
import os
import tempfile
import threading
import time
import uuid
import zlib
from pathlib import Path

from app_server_fixture import SANDBOX_TYPES, StubAppServer
from werkzeug.middleware.dispatcher import DispatcherMiddleware
from werkzeug.serving import run_simple
from werkzeug.wrappers import Response


def preview_png(width=320, height=200):
    """Build a small PNG without third-party libraries."""
    def chunk(tag, data):
        """Frame one PNG chunk with its length and CRC."""
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)

    rows = []
    for y in range(height):
        row = bytearray(b"\x00")
        for x in range(width):
            sky = y < height * 0.6
            row += bytes((150, 200, 240) if sky else (110, 170, 90))
            if not sky and (x // 16 + y // 16) % 2:
                row[-3:] = bytes((90, 150, 75))
        rows.append(bytes(row))
    header = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", header) + chunk(b"IDAT", zlib.compress(b"".join(rows))) + chunk(b"IEND", b"")


def preview_save(message):
    """Return the invented tool call arguments that a message asks for, or None.

    The fixture sends them as the arguments of a home_assistant_mcp write tool question.
    "Request permission to call the automation editor" saves a porch light automation; with "clipped" its config is
    longer than the page shows, and with "which fails" the allowed call fails. "Request permission to call the device
    editor" names a plug and puts it in a room.
    """
    if message.startswith("Request permission to call the device editor"):
        return {"operation": "name_room", "device_id": "invented_plug",
                "name": "Reading lamp plug", "area": "Living room"}
    if not message.startswith("Request permission to call the automation editor"):
        return None
    action = {"action": "light.turn_on", "target": {"entity_id": "light.porch"}}
    if "clipped" in message:
        action["alias"] = "x" * 40000
    return {"operation": "save", "title": "Porch light at sunset",
            "sentence": "Turns on the porch light when the sun sets.", "request": "Turn on the porch light at sunset",
            "config": {"triggers": [{"trigger": "sun", "event": "sunset"}], "conditions": [], "actions": [action],
                       "mode": "single"}}


def preview_question(message):
    """Return the invented question of a tool server that a message asks for, or None.

    "Request permission to ask a question" sends a form of a text, a choice and a yes or no, with markup in its text.
    "Request permission to open a link" sends an address. Neither is Codex's own form, so neither has an approval kind.
    """
    if message.startswith("Request permission to ask a question"):
        return {"mode": "form", "message": "Which lamp do you mean?\n<img src=x onerror=alert(1)> **not bold**",
                "requestedSchema": {"type": "object", "required": ["room"], "properties": {
                    "room": {"type": "string", "title": "Room", "description": "Where the lamp stands"},
                    "color": {"type": "string", "title": "Color", "oneOf": [
                        {"const": "warm", "title": "Warm white"}, {"const": "cold", "title": "Cold white"}]},
                    "quiet": {"type": "boolean", "title": "Only at night", "default": False}}}}
    if message.startswith("Request permission to open a link"):
        return {"mode": "url", "message": "Open this page to connect the lamp.", "elicitationId": "preview-link",
                "url": "https://lamps.example.test/connect/start?step=1&lamp=kitchen%20ceiling#begin"}
    return None


# The answer of every exchange that runs on a stand-in, and how long one waits for the check to end its turn.
STAND_IN_ANSWER = "The invented garden lights are set. Nothing else was changed."
STAND_IN_WAIT_SECONDS = 120


def stand_in_text(params):
    """Return the text of a turn/start or turn/steer request, as the worker sent it."""
    return "\n".join(str(item.get("text") or "") for item in params.get("input") or []
                     if isinstance(item, dict) and item.get("type") == "text")


class HeldTurnStandIn(StubAppServer):
    """The Codex program of one exchange in a browser check that runs whole exchanges: it holds its turn open.

    The worker's own routes and runner run around it, so a waiting message can be promoted into the turn that
    really runs. `requests` keeps every message the worker sent; `turns` and `steered` the texts of its turns and
    of the texts added to the running one; `session_id` the thread it reports. With `holds` off the turn ends at
    once. Everything here is the check's own invented text: no household data is read and nothing is sent outside.
    """

    def __init__(self, holds=True, answer=STAND_IN_ANSWER, sessions=None):
        super().__init__(str(uuid.uuid4()), None)
        self.holds, self.answer, self.sessions = holds, answer, sessions
        self.turn_id = ""
        self.turns, self.steered = [], []
        self.open_turn = False

    def note_thread(self, session_id):
        """Take the thread this exchange runs on, and leave the rollout file Codex leaves for a new one."""
        self.session_id = str(session_id or self.session_id)
        if self.sessions is not None and not (self.sessions / f"rollout-{self.session_id}.jsonl").exists():
            (self.sessions / f"rollout-{self.session_id}.jsonl").write_text("{}\n", encoding="utf-8")

    def write(self, line):
        """Answer one request of the worker; a held turn stays open until release_turn ends it."""
        message = json.loads(line)
        self.requests.append(message)
        method, params = message.get("method"), message.get("params") or {}
        if method == "initialize":
            self.emit(id=message["id"], result={})
        elif method in {"thread/start", "thread/resume"}:
            # A resumed thread keeps the id the worker named, as Codex does.
            self.note_thread(params.get("threadId") if method == "thread/resume" else "")
            self.emit(id=message["id"], result={
                "thread": {"id": self.session_id}, "approvalPolicy": "on-request", "approvalsReviewer": "user",
                "sandbox": {"type": SANDBOX_TYPES[params.get("sandbox") or "workspace-write"]},
            })
        elif method == "turn/start":
            self.start_turn_held(message, params)
        elif method == "turn/steer":
            self.steered.append(stand_in_text(params))
            self.emit(id=message["id"], result={"turn": {"id": params.get("expectedTurnId") or self.turn_id}})
        return len(line)

    def start_turn_held(self, message, params):
        """Answer turn/start; the turn waits for release_turn, or ends at once when this stand-in does not hold."""
        self.turn_id = f"stand-turn-{len(self.turns)}"
        self.turns.append(stand_in_text(params))
        self.open_turn = True
        turn = {"id": self.turn_id}
        self.emit(id=message["id"], result={"turn": turn})
        self.emit(method="turn/started", params={"threadId": self.session_id, "turn": turn})
        if not self.holds:
            self.release_turn()

    def release_turn(self):
        """End the open turn with the answer, as Codex ends a turn; False when no turn is open."""
        if not self.open_turn:
            return False
        self.open_turn = False
        self.emit(method="item/completed", params={
            "threadId": self.session_id, "turnId": self.turn_id,
            "item": {"id": "stand-answer", "type": "agentMessage", "phase": "final_answer", "text": self.answer},
        })
        self.emit(method="turn/completed", params={
            "threadId": self.session_id, "turn": {"id": self.turn_id, "status": "completed"}})
        return True

    def readline(self):
        """Return the next line for the worker, or "" once the stand-in is closed; a held turn waits longer."""
        return self.messages.get(timeout=STAND_IN_WAIT_SECONDS)

    def report(self):
        """Return what this stand-in received, for the check to read."""
        return {"thread_id": self.session_id, "turns": list(self.turns), "steered": list(self.steered),
                "open_turn": self.open_turn}


class TerminalStandIn:
    """Answers for terminal/ and terminal/status in place of the app's own routes, which need ttyd and tmux.

    The modes: "off" is the option off (404), "on" works, "busy" works while another window looks at the terminal,
    "refused" is a person who is no administrator (403), and "page-fails" has a status but no page (503).
    """

    MODES = ("off", "on", "busy", "refused", "page-fails")
    # Like ttyd's page, it takes the keyboard by itself and asks before the browser loads another page in its place.
    PAGE = """<!doctype html><html lang="en"><title>Terminal stand-in</title>
<body style="margin:0;background:#111;color:#eee"><textarea aria-label="Terminal input"></textarea>
<script>document.querySelector("textarea").focus();
addEventListener("beforeunload", event => { event.preventDefault(); event.returnValue = "Close?"; });</script></body></html>"""

    def __init__(self, mode):
        self.choose(mode)

    def choose(self, mode):
        """Use another mode from the next request on."""
        if mode not in self.MODES:
            raise ValueError(f"the terminal's mode is one of {', '.join(self.MODES)}")
        self.mode = mode

    def answer(self, name):
        """Return the answer for one path below terminal/, in the form terminal_door.py gives it."""
        if self.mode == "off" or name not in ("", "status"):
            return Response("Not Found", status=404, mimetype="text/html")
        if self.mode == "refused":
            return Response("Only a Home Assistant administrator can open the terminal.", status=403, mimetype="text/plain")
        if name == "status":
            return Response(json.dumps({"running": True, "windows": int(self.mode == "busy")}), mimetype="application/json")
        if self.mode == "page-fails":
            return Response("The terminal is not available. The app's log says why.", status=503, mimetype="text/plain")
        return Response(self.PAGE, mimetype="text/html")


def main():
    """Serve the chat UI with simulated conversations under an Ingress-style prefix."""
    os.environ.setdefault("ADDON_VERSION", "0.6.0-beta.1")
    spec = importlib.util.spec_from_file_location("web_fixture_server", Path(__file__).resolve().parents[1] / "server.py")
    server = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(server)
    with tempfile.TemporaryDirectory(prefix="codex-chat-preview-") as temp:
        root = Path(temp)
        # Scheduled runs are on; a test of the pages without them starts the fixture with CODEX_FIXTURE_SCHEDULED_RUNS=0.
        server.scheduling.SCHEDULED_RUNS = os.environ.get("CODEX_FIXTURE_SCHEDULED_RUNS") != "0"
        server.paths.data_root = root
        # Never start a Codex program that this computer has.
        server.CODEX_BINARY = str(root / "no-codex")
        server.paths.config_root = root
        # These were fixed from /data when the module loaded, so point them at the temporary folder too.
        server.paths.attachments_root = root / "chat_uploads"
        # Full access keeps its setting and writes the requirements in the temporary folder, never in /data or /etc.
        server.full_access.SETTING_PATH = root / "full_access.json"
        server.full_access.REQUIREMENTS_PATH = root / "codex-etc" / "requirements.toml"
        from interaction_diagnostics import RollingDiagnostics, InteractionRecorder
        server.state.interaction_logs = RollingDiagnostics(root / "interaction-diagnostics.json")
        server.state.diagnostics = InteractionRecorder(server.state.interaction_logs, "0.1.81.2", "0.166.0")
        server.state.diagnostics.begin("synthetic", "addon_page", "gpt-6.1-sol")
        server.state.diagnostics.event("synthetic", {"kind": "tool", "name": "read", "result": "done"})
        server.state.diagnostics.finish("synthetic", "done")
        server.task_root = server.start_files_engine.task_root = lambda: root / "tasks"
        server.paths.task_state_file = root / "index.json"
        server.paths.message_queue_file = root / "queue.json"
        server.paths.agents_path = root / "AGENTS.md"
        # The add-on options live in the temporary folder too; a browser check sets them with POST fixture/options.
        server.paths.options_path = root / "options.json"
        # The browser checks of the queue need one chat at a time; a check of two sets simultaneous_chats there.
        server.state.default_options["simultaneous_chats"] = 1
        server.paths.codex_home = root / "codex-home"
        server.api_token = lambda: "preview-only"
        signed_in = {"status_ok": True, "message": "Signed in (local preview)"}
        server.auth_status_payload = lambda: {
            "status": "authenticated", "message": "Signed in (local preview)", "pending": False, "codex_login": signed_in,
        }
        if os.environ.get("CODEX_FIXTURE_SIGN_IN") == "pending":
            # Show the page as it looks while a sign-in waits for its code to be entered.
            server.state.auth_state.update({"login_id": "preview", "verification_url": "https://auth.openai.com/codex/device"})
            server.auth_status_payload = lambda: {
                "status": "waiting_for_user", "pending": True, "login_id": "preview", "user_code": "ABCD-EFGH2",
                "verification_url": "https://auth.openai.com/codex/device", "qr_path": "auth/qr.svg?login=preview",
                "codex_login": {"status_ok": False, "message": "Not logged in"},
            }
        server.fire_ha_event = lambda *args: (True, "")
        server.notify = lambda *args, **kwargs: None
        server.refresh_usage_status_async = lambda **kwargs: None
        # No Supervisor here: no update banner unless a browser test answers /update-status itself.
        server.update_status.read = lambda token: server.update_status.UpdateStatus(None, None)
        server.lookup_ha_users = lambda: [{"id": "preview-admin", "name": "Preview", "is_active": True,
                                           "system_generated": False, "group_ids": ["system-admin"]}]
        # Connected unless POST fixture/integration says otherwise, so the line about
        # the integration stays out of the other checks.
        import worker_constants
        integration = {"state": "ok", "version": worker_constants.MIN_INTEGRATION_VERSION,
                       "minimum_version": worker_constants.MIN_INTEGRATION_VERSION}
        server.integration_status = lambda: dict(integration)
        # Plenty left of the 5-hour quota and almost none of the weekly one, so both bar colors show.
        server.state.usage_state.update(status="ok", five_hour_percent="64", five_hour_reset="19:20",
                                        weekly_percent="3", weekly_reset="12:00 on 8 Oct")
        session_id = "019fc242-910a-7c92-a17d-54c014e19fc4"
        sessions = server.paths.codex_home / "sessions"
        sessions.mkdir(parents=True)
        (sessions / f"rollout-preview-{session_id}.jsonl").write_text("{}\n")

        def preview_events(text):
            """The events, in the shape record_activity_event reads, that a short review of the config would produce."""
            command = "/bin/sh -lc 'cat /homeassistant/automations.yaml'"
            return [
                {"type": "item.completed", "item": {"id": "item_0", "type": "reasoning", "text": "**Checking the automation**"}},
                {"type": "item.completed", "item": {"id": "item_1", "type": "agent_message", "text": "I'll read the automation before changing anything."}},
                {"type": "item.started", "item": {"id": "item_2", "type": "command_execution", "command": command,
                                                  "aggregated_output": "", "exit_code": None, "status": "in_progress"}},
                {"type": "item.completed", "item": {"id": "item_2", "type": "command_execution", "command": command,
                                                    "aggregated_output": "- alias: Evening lights\n  trigger:\n    - platform: sun\n      event: sunset\n",
                                                    "exit_code": 0, "status": "completed"}},
                {"type": "item.completed", "item": {"id": "item_2b", "type": "agent_message",
                                                    "text": "The file reads fine. See the [Home Assistant docs](https://www.home-assistant.io/docs/automation/) next."}},
                {"type": "item.completed", "item": {"id": "item_3", "type": "file_change", "status": "completed",
                                                    "changes": [{"path": "/homeassistant/automations.yaml", "kind": "update"}]}},
                {"type": "item.completed", "item": {"id": "item_4", "type": "agent_message",
                                                    "text": json.dumps({"status": "completed", "summary": text, "question": "", "details": ""})}},
            ]

        @server.app.post('/fixture/studio-pairing')
        def studio_pairing():
            from remote_host import qr_data_url
            return {'qr': qr_data_url('https://chatgpt.com/codex/pair?pairing_code=SAMPLE-NOT-VALID')}

        release = threading.Event()
        # What the stand-in host and the chats did since POST fixture/phone-holds, in order.
        take_back_steps = []

        def spreadsheet_answer(task_id):
            """Save an invented workbook and a hidden file in the chat's files folder; answer with links."""
            folder = server.chat_files_dir(task_id)
            (folder / "2025").mkdir(parents=True, exist_ok=True)
            (folder / "2025" / "park visits.xlsx").write_bytes(b"PK\x03\x04 invented workbook")
            (folder / ".notes.txt").write_text("hidden")
            return (f"**Done.** [Download the workbook]({folder}/2025/park%20visits.xlsx)\n\n"
                    f"Not offered: [secrets](/homeassistant/secrets.yaml), [hidden]({folder}/.notes.txt), "
                    f"[missing]({folder}/missing.xlsx) and [outside]({folder}/../task.json).")

        def reports_answer(task_id):
            """Save two invented reports that share one name in different year folders, beside a hidden file; answer
            with a link to each, so the page has two file cards with one name to tell apart."""
            folder = server.chat_files_dir(task_id)
            for year, body in (("2024", b"PK\x03\x04 invented report for 2024"),
                               ("2025", b"PK\x03\x04 invented report for 2025")):
                (folder / year).mkdir(parents=True, exist_ok=True)
                (folder / year / "park visits.xlsx").write_bytes(body)
            (folder / ".notes.txt").write_text("hidden")
            return (f"**Done.** [The 2024 report]({folder}/2024/park%20visits.xlsx) and "
                    f"[The 2025 report]({folder}/2025/park%20visits.xlsx).\n\n"
                    f"Not offered: [secrets](/homeassistant/secrets.yaml), [hidden]({folder}/.notes.txt), "
                    f"[missing]({folder}/missing.xlsx) and [outside]({folder}/../task.json).")

        def finish(task_id, prompt, session_id=session_id, reply=None):
            """Simulate a run with recorded steps instead of launching Codex.

            The first chat plays its steps slowly so the browser can show them
            live. A message that starts with "Take your time" keeps its chat
            working until POST fixture/release, so the browser can queue
            messages behind it. A message that starts with "Ask me" is answered
            with a question and two choices. A message that starts with "Make a
            spreadsheet" saves an invented workbook in the chat's files folder and
            links it, beside links the page must not offer. A message that starts
            with "Make two reports" saves two invented reports that share one name
            in different year folders and links both, beside the same links the page
            must not offer. Every other chat completes at once.
            """
            summary = "Preview response: " + (reply or prompt)
            live = task_id == "preview-00"
            held = (reply or prompt).startswith("Take your time")
            asking = (reply or prompt).startswith("Ask me")
            permission = (reply or prompt).startswith("Request permission")

            def run():
                """Play the worker's and Codex's steps for one exchange, then finish it."""
                server.update_task(task_id, status="running", started_at=server.utc_now())
                # Codex saves the session of a run. The invented chats share one, and a deleted chat takes it along.
                (sessions / f"rollout-preview-{session_id}.jsonl").write_text("{}\n")
                server.start_activity(task_id, server.state.tasks[task_id].get("current_turn_id") or "")
                # The worker's own step comes first, as in a real run.
                server.start_phase(task_id, "launch", "Starting Codex")
                if live:
                    time.sleep(1.5)
                started = [{"type": "thread.started", "thread_id": session_id}, {"type": "turn.started"}]
                for event in started + preview_events(summary):
                    if live:
                        time.sleep(0.4)
                    server.record_activity_event(task_id, event)
                    if live and event["type"] == "item.started":
                        # Hold the command open long enough for the browser to show it running.
                        time.sleep(2)
                if permission:
                    answered = threading.Event()

                    class PermissionInput(io.StringIO):
                        """Wake the fixture when the real approval endpoint sends its response."""

                        def write(self, value):
                            """Record the native response and release the simulated command."""
                            result = super().write(value)
                            answered.set()
                            return result

                        def close(self):
                            """Release a cancelled request without granting it."""
                            answered.set()

                    class PermissionProcess:
                        """A live process placeholder that supports normal worker cancellation."""

                        stdin = PermissionInput()
                        returncode = None

                        def poll(self):
                            """Stay live until the fixture or cancel route ends the exchange."""
                            return self.returncode

                        def terminate(self):
                            """Stop the simulated process on cancellation."""
                            self.returncode = -15
                            answered.set()

                        kill = terminate

                        def wait(self, timeout=None):
                            """Return the code after the cancellation route stops the process."""
                            return self.returncode

                    proc = PermissionProcess()
                    server.state.running_processes[task_id] = proc
                    session = server.create_approval_session(task_id, proc, reply or prompt,
                                                            server.get_run_dir(task_id) / "final.json", None, {}, server.read_options())
                    server.state.approval_sessions[task_id] = session
                    session.thread_id, session.turn_id = session_id, "preview-native"
                    file_permission = (reply or prompt).startswith("Request permission to rename")
                    save_call = preview_save(reply or prompt)
                    question = preview_question(reply or prompt)
                    hidden_permission = (reply or prompt).startswith("Request permission with hidden")
                    if hidden_permission:
                        command = "tool --password 'private password'"
                    elif (reply or prompt).startswith("Request permission to read the energy history"):
                        # The README screenshot shows an ordinary command, without the markup the safety tests use.
                        command = 'curl "$HA_URL/api/history/period?filter_entity_id=sensor.energy" -H "Authorization: Bearer $HA_TOKEN"'
                    else:
                        command = "curl '$HA_URL/api/history/period' -H 'Authorization: Bearer $HA_TOKEN'\n# <img src=x onerror=alert(1)>"
                    if question:
                        session.receive({"id": 0, "method": "mcpServer/elicitation/request", "params": {
                            "threadId": session_id, "turnId": "preview-native", "serverName": "example_lamps",
                            "_meta": None, **question}})
                    elif (reply or prompt).startswith("Request permission to use a ChatGPT app"):
                        # Codex's request before a tool call of a ChatGPT app, as Codex 0.166.0 sends it;
                        # the repository is invented.
                        session.receive({"id": 0, "method": "mcpServer/elicitation/request", "params": {
                            "threadId": session_id, "turnId": "preview-native", "serverName": "codex_apps",
                            "mode": "form", "message": 'Allow GitHub to run tool "create_pull_request"?',
                            "requestedSchema": {"type": "object", "properties": {}},
                            "_meta": {"codex_approval_kind": "mcp_tool_call", "source": "connector",
                                      "connector_name": "GitHub", "tool_title": "Create pull request",
                                      "tool_params": {"repository_full_name": "example-owner/example-repo",
                                                      "head": "feature", "base": "main", "draft": True}}}})
                    elif save_call:
                        # A question of a write tool of home_assistant_mcp: it runs after POST fixture/release,
                        # once it is allowed.
                        release.clear()
                        session.receive({"id": 0, "method": "mcpServer/elicitation/request", "params": {
                            "threadId": session_id, "turnId": "preview-native", "serverName": "home_assistant_mcp",
                            "mode": "form",
                            "message": 'Allow the home_assistant_mcp MCP server to run tool "call_service_tool"?',
                            "requestedSchema": {"type": "object", "properties": {}},
                            "_meta": {"codex_approval_kind": "mcp_tool_call", "tool_params": save_call}}})
                    elif (reply or prompt).startswith("Request permission to call"):
                        # Codex's own request before a tool call, as Codex 0.166.0 sends it. A clipped
                        # request carries an argument longer than the page shows, so it has no Allow button.
                        text = "x" * 40000 if "clipped" in (reply or prompt) else "Dinner is ready.\n<img src=x onerror=alert(1)>"
                        session.receive({"id": 0, "method": "mcpServer/elicitation/request", "params": {
                            "threadId": session_id, "turnId": "preview-native", "serverName": "home_assistant_mcp",
                            "mode": "form", "message": 'Allow the home_assistant_mcp MCP server to run tool "call_service_tool"?',
                            "requestedSchema": {"type": "object", "properties": {}},
                            "_meta": {"codex_approval_kind": "mcp_tool_call", "tool_params": {
                                "domain": "notify", "service": "notify",
                                "data": {"title": "Kitchen", "message": text}}}}})
                    else:
                        if file_permission:
                            session.receive({"method": "item/started", "params": {
                                "threadId": session_id, "turnId": "preview-native", "item": {
                                    "id": "preview-command", "type": "fileChange", "changes": [{
                                        "path": "/other/original.yaml", "diff": "-name: Before\n+name: After",
                                        "kind": {"type": "update", "move_path": "/other/renamed.yaml"}}]}}})
                        session.receive({"id": 0, "method": "item/fileChange/requestApproval" if file_permission else "item/commandExecution/requestApproval", "params": {
                            "threadId": session_id, "turnId": "preview-native", "itemId": "preview-command",
                            "command": command,
                            "cwd": "/homeassistant", "reason": "Read historical sensor states from Home Assistant", "startedAtMs": 1,
                            # Codex lists no session answer for a plain command; the page still offers one.
                            **({} if file_permission else {"availableDecisions": ["accept", "cancel"]}),
                        }})
                    answered.wait(120)
                    if save_call:
                        allowed = server.state.tasks[task_id]["approvals"][-1]["status"] == "allowed"
                        if allowed:
                            release.wait(120)
                            release.clear()
                        done = allowed and "which fails" not in (reply or prompt)
                        session.receive({"method": "item/completed", "params": {
                            "threadId": session_id, "turnId": "preview-native", "item": {
                                "id": "preview-save", "type": "mcpToolCall", "server": "home_assistant_mcp",
                                "tool": "call_service_tool", "arguments": save_call,
                                "status": "completed" if done else "failed", "error": None}}})
                    session.close()
                    with server.state.lock:
                        server.state.approval_sessions.pop(task_id, None)
                        server.state.running_processes.pop(task_id, None)
                if held:
                    release.wait(120)
                    release.clear()
                server.start_phase(task_id, "review", "Checking the changes")
                if live:
                    time.sleep(0.4)
                server.finish_phase(task_id, "review")
                if asking:
                    server.update_task(
                        task_id, status="waiting_for_input", session_id=session_id, details="",
                        summary="**Evening lights** and **Evening lights 2** do the same thing. I would remove "
                                "`Evening lights 2` from `automations.yaml` and keep the other. Nothing has been changed yet.",
                        question="Remove the duplicate automation?",
                        choices=["Go ahead", "Don't change anything"])
                else:
                    spreadsheet = (reply or prompt).startswith("Make a spreadsheet")
                    reports = (reply or prompt).startswith("Make two reports")
                    server.update_task(task_id, status="completed", session_id=session_id,
                                       summary=reports_answer(task_id) if reports
                                       else spreadsheet_answer(task_id) if spreadsheet else summary,
                                       details="", question="", completed_at=server.utc_now())
                server.finish_activity(task_id)
                server.state.active_task_runners.discard(task_id)
                take_back_steps.append("answer")
                # The real runner starts the next queued message when it ends, and the host after a Take back.
                server.start_next_queued()
                server.start_host_after_take_back(task_id)

            if live or held or permission:
                threading.Thread(target=run, daemon=True).start()
            else:
                run()

        def release_held():
            """Let the chat that is being held finish."""
            release.set()
            return {"ok": True}

        def set_integration():
            """Set the state of the Codex integration that the status reports, from the "state" of the JSON body."""
            integration["state"] = str((server.request.get_json(silent=True) or {}).get("state") or "ok")
            return {"ok": True}

        # The runner and the preflight as they are: a check that runs whole exchanges uses the real runner on its
        # stand-ins, and the fixture comes back to its own simulated runner below when that check is done.
        real_background_task, real_codex_process = server.start_background_task, server.start_codex_process
        real_sandbox_readiness = server.sandbox_readiness
        warm_start_default = server.state.default_options.get("warm_start")
        server.start_background_task = finish
        server.app.add_url_rule("/fixture/release", "fixture_release", release_held, methods=["POST"])

        # A check of whole exchanges (browser_send_now.cjs) runs the real runner with a stand-in for the Codex
        # program of each exchange, so the worker's own routes, queue and steer are the ones under test.
        stands, hold_turns = [], True

        def start_stand_in(task_id, args):
            """Start one exchange on a stand-in instead of a Codex program, and register it as a running process."""
            stand = HeldTurnStandIn(holds=hold_turns, sessions=server.paths.codex_home / "sessions")
            with server.state.lock:
                server.state.running_processes[task_id] = stand
            stands.append(stand)
            return stand

        @server.app.post("/fixture/app-server")
        def fixture_app_server():
            """Run whole exchanges on a stand-in for the Codex program, or put the fixture back.

            {"on": true} starts the stand-ins from the next exchange on, each holding its turn until
            POST fixture/app-server/release ends it. {"on": false} restores the fixture.
            """
            nonlocal hold_turns
            if not (server.request.get_json(silent=True) or {}).get("on"):
                # The fixture runs the rest of the checks on its own simulated runner, not on the real one.
                server.start_background_task = finish
                server.start_codex_process = real_codex_process
                server.sandbox_readiness = real_sandbox_readiness
                server.state.default_options["warm_start"] = warm_start_default
                stands.clear()
                return server.jsonify({"ok": True, "stands": []})
            stands.clear()
            hold_turns = True
            server.start_background_task = real_background_task
            server.start_codex_process = start_stand_in
            # The preflight probes a program this machine has none of; a stand-in runs no command at all.
            server.sandbox_readiness = lambda: {"required": True, "ready": True, "state": "ready",
                                                "message": "The stand-in runs no command."}
            # One exchange owns its stand-in: the live process is not started beside it.
            server.state.default_options["warm_start"] = False
            return server.jsonify({"ok": True, "answer": STAND_IN_ANSWER})

        @server.app.get("/fixture/app-server")
        def fixture_app_server_report():
            """Return what the stand-ins received: the thread of each, its turns, its added texts, and whether one waits."""
            return server.jsonify({"holds": hold_turns, "stands": [stand.report() for stand in stands]})

        @server.app.post("/fixture/app-server/release")
        def fixture_app_server_release():
            """End the reply a stand-in holds; every later exchange then finishes at once."""
            nonlocal hold_turns
            stand = next((item for item in stands if item.open_turn), None)
            hold_turns = False
            return server.jsonify({"released": bool(stand is not None and stand.release_turn())})

        def remove_uploads():
            """Delete the stored uploads, as the daily cleanup does after 7 days."""
            removed = 0
            for path in server.paths.attachments_root.rglob("*"):
                if path.is_file():
                    path.unlink()
                    removed += 1
            return {"removed": removed}

        server.app.add_url_rule("/fixture/remove-uploads", "fixture_remove_uploads", remove_uploads, methods=["POST"])
        server.app.add_url_rule("/fixture/integration", "fixture_integration", set_integration, methods=["POST"])

        # The helpers of the browser checks: rows under the worker's own tracker, so the page's helper group has
        # its initial per-turn snapshot and the real stop route has rows to answer for. --------------------------------
        class HelperConnection:
            """Stands in for the connection that owns a helper row: its interrupt goes out and is accepted."""

            generation = 0  # A connection of this generation can still take a request.

            def __init__(self):
                """Start with no interrupt of its own."""
                self.interrupted = []

            def interrupt_turn(self, child_id, turn_id, request_id):
                """Record the interrupt of one child turn, and accept it."""
                self.interrupted.append((child_id, turn_id, request_id))
                return True

        def seed_helpers(task_id, children):
            """Replace the runtime rows of one chat with the given children, each under its originating turn."""
            connection = HelperConnection()
            now = server.helper_tracker.clock()
            server.helper_tracker.clear(task_id)
            for child in children:
                status = str(child.get("status") or server.helper_activity.RUNNING)
                elapsed = float(child.get("elapsed_ms") or 0)
                running = status == server.helper_activity.RUNNING
                row = server.helper_activity.HelperRow(
                    chat_id=task_id,
                    child_id=str(child.get("child_id") or ""),
                    turn_id=str(child.get("turn_id") or ""),
                    label=str(child.get("label") or ""),
                    status=status,
                    started=now - elapsed / 1000.0,
                    ended=None if running else now,
                    turn=str(child.get("turn") or "") if running else "",
                    revision=server.helper_tracker._next_run_revision(),
                    connection=connection,
                )
                server.helper_tracker.rows.append(row)
            server.helper_tracker._touch(task_id)
            return server.helper_tracker.snapshot(task_id)

        @server.app.post("/fixture/helpers")
        @server.require_auth
        def fixture_helpers():
            """Seed the helper rows of one chat from the JSON body: task_id and a list of children, each with a
            child_id, an originating turn_id, a label, a status, an elapsed_ms and, while it runs, its turn."""
            payload = server.request.get_json(silent=True) or {}
            task_id = str(payload.get("task_id") or "")
            with server.state.lock:
                if server.state.tasks.get(task_id) is None:
                    return server.jsonify({"ok": False, "error": "task not found"}), 404
                helpers = seed_helpers(task_id, payload.get("children") or [])
            return server.jsonify({"ok": True, "helpers": helpers})

        @server.app.post("/fixture/helpers/end")
        @server.require_auth
        def fixture_helper_end():
            """End one seeded helper run, as Codex ending its turn does: the run takes the status asked for,
            its final duration freezes, and any stop that waits lets go."""
            payload = server.request.get_json(silent=True) or {}
            task_id = str(payload.get("task_id") or "")
            child_id = str(payload.get("child_id") or "")
            status = str(payload.get("status") or server.helper_activity.STOPPED)
            with server.state.lock:
                row = server.helper_tracker.run(task_id, child_id)
                if row is None:
                    return server.jsonify({"ok": False, "error": "no such helper"}), 404
                server.helper_tracker.end_stop(task_id, child_id)
                row.status = status
                row.ended = server.helper_tracker.clock()
                row.turn = ""
                row.revision = server.helper_tracker._next_run_revision()
                server.helper_tracker._touch(task_id)
                helpers = server.helper_tracker.snapshot(task_id)
            return server.jsonify({"ok": True, "helpers": helpers})

        @server.app.post("/fixture/helpers/restart")
        @server.require_auth
        def fixture_helper_restart():
            """Start a new run of one seeded helper, as a new child turn does: the clock starts again."""
            payload = server.request.get_json(silent=True) or {}
            task_id = str(payload.get("task_id") or "")
            child_id = str(payload.get("child_id") or "")
            turn = str(payload.get("turn") or "")
            with server.state.lock:
                row = server.helper_tracker.run(task_id, child_id)
                if row is None:
                    return server.jsonify({"ok": False, "error": "no such helper"}), 404
                server.helper_tracker.end_stop(task_id, child_id)
                row.status = server.helper_activity.RUNNING
                row.started = server.helper_tracker.clock()
                row.ended = None
                row.turn = turn
                row.revision = server.helper_tracker._next_run_revision()
                server.helper_tracker._touch(task_id)
                helpers = server.helper_tracker.snapshot(task_id)
            return server.jsonify({"ok": True, "helpers": helpers})

        examples = [
            ("A quieter evening routine", "Review my evening lighting automation. Suggest improvements before making changes.",
             "Your evening routine looks good. There are two small changes that would make it easier to maintain.",
             "1. Use a single scene for the living room lights so brightness and color stay together.\n\n2. Add a condition that checks whether anyone is home before the routine runs.\n\nThe automation currently triggers at sunset. A 20-minute offset would keep the lights from coming on too early."),
            ("Check the energy dashboard", "Check my energy dashboard configuration.", "The dashboard configuration is valid.", "The electricity sensors are reporting the expected units."),
            ("Kitchen motion lights", "Review the kitchen motion sensor.", "The motion sensor is available.", ""),
        ]
        image_example = ("A sheep for the garden dashboard", "Generate a small cartoon image of a sheep on grass for my dashboard.",
                         "Here is a cartoon sheep standing on grass. It is attached below.", "")
        # Markdown in a sent message and in an answer, as the chat formats both.
        markdown_example = (
            "Sunset offset for the evening lights",
            "Make `automation.evening_lights` start **20 minutes before sunset**. This is the trigger I have now:\n\n"
            "```yaml\ntrigger:\n  - platform: sun\n    event: sunset\n```",
            "**Done.** `automation.evening_lights` now starts 20 minutes before sunset.",
            "## What changed\n\n"
            "- Added an `offset` to the sun trigger in `automations.yaml`.\n"
            "- Left the *scene* and brightness settings as they were.\n\n"
            "```yaml\ntrigger:\n  - platform: sun\n    event: sunset\n    offset: \"-00:20:00\"\n"
            "action:\n  - service: notify.mobile_app\n    data:\n"
            "      message: \"The evening lights came on 20 minutes before sunset, as the routine now asks.\"\n```\n\n"
            "| Check | Result |\n|:--|:--|\n| Configuration | Valid |\n| `automation.evening_lights` | `on`<br>since 18:42 |\n\n"
            "### Next steps\n\n"
            "1. Reload automations from **Developer tools**.\n"
            "2. Watch the lights at sunset tonight.\n\n"
            "> A negative offset runs before the event, a positive one after it.\n\n"
            "See the [sun trigger documentation](https://www.home-assistant.io/docs/automation/trigger/#sun-trigger).",
        )
        for index in range(25):
            title, message, summary, details = (
                image_example if index == 2 else markdown_example if index == 4 else examples[index % 3])
            # Each saved chat owns its session, as in production, so deleting one leaves the others resumable.
            task_session = f"{session_id[:-4]}{index:04x}"
            (sessions / f"rollout-preview-{task_session}.jsonl").write_text("{}\n")
            turn = server.new_turn(message)
            turn["prompt_attachments"] = []
            if index == 1:
                # The user attached a screenshot of the card they asked about.
                upload_id = "7a3b9c1d2e4f5a6b7c8d9e0f1a2b3c4d"
                target = root / "tasks" / "preview-01" / "turns" / turn["turn_id"] / "attachments" / f"{upload_id}.png"
                target.parent.mkdir(parents=True)
                target.write_bytes(preview_png(240, 160))
                turn["prompt_attachments"] = [server.attachment_record(
                    "preview-01", upload_id, target, "image/png", name="energy-card.png", origin="user")]
            attachments = []
            if index == 2:
                attachment_id = "5f1d3c9e8b7a4c2d9e0f1a2b3c4d5e6f"
                target = root / "tasks" / "preview-02" / "turns" / turn["turn_id"] / "attachments" / f"{attachment_id}.png"
                target.parent.mkdir(parents=True)
                target.write_bytes(preview_png())
                attachments = [{"attachment_id": attachment_id, "kind": "image", "name": "codex-image-5f1d3c9e.png",
                                "mime_type": "image/png", "size": target.stat().st_size, "sha256": server.file_hash(target),
                                "created_at": "2026-09-18T10:00:00+00:00", "revised_prompt": "A cartoon sheep on grass",
                                "generation_id": "exec-preview", "path": target.relative_to(root / "tasks" / "preview-02").as_posix(),
                                "url": f"/tasks/preview-02/attachments/{attachment_id}"}]
            extra = {}
            if index == 1:
                # What /status says about how full this chat is.
                extra["token_usage"] = {"last_tokens": 104000, "total_tokens": 150000, "context_window": 272000}
                extra["config_check"] = {"result": "valid", "errors": "", "warnings": ""}
                extra["verification"] = [
                    {"operation": "entity", "status": "passed", "entity_id": "sensor.energy", "state": "42", "expected_state": "42",
                     "message": "Fresh entity state readback.", "attributes": {"unit_of_measurement": "kWh"}},
                    {"operation": "dashboard_readback", "status": "failed", "path": "/lovelace/energy",
                     "message": "Fresh dashboard configuration readback differs from the saved configuration.", "view_count": 2},
                ]
            if index == 3:
                # A YAML edit that Home Assistant rejected. Codex saved the previous
                # version of the file, and the failed check points to it.
                saved_copy = "/homeassistant/codex_tasks/preview-03/turns/x/backups/automations.yaml"
                extra.update(config_check={"result": "invalid", "warnings": "",
                                           "errors": "Invalid config for 'automation' at automations.yaml, line 12: required key 'trigger' not provided"},
                             validation_errors=["Home Assistant configuration check failed: required key 'trigger' not provided"],
                             recovery_files=[{"path": "automations.yaml", "copy": saved_copy}],
                             verification=[{"operation": "entity", "status": "unavailable",
                                            "message": "The requested entity was not found."}])
            if index == 8:
                # An old saved chat can hold an answered request of a setup tool, which 0.7 no longer offers.
                # The page draws it as a normal card, with its answer and its time, and shows no error.
                # Not in the chat with Markdown: the README screenshots show that one.
                turn["created_at"], turn["completed_at"] = "2026-09-12T12:00:00+00:00", "2026-09-12T12:05:00+00:00"
                turn["approvals"] = [{
                    "approval_id": "saved-setup-request", "kind": "tool", "status": "denied", "can_allow": True,
                    "tool": "home_assistant_setup.automation",
                    "arguments": json.dumps({"operation": "save", "title": "Porch light at sunset",
                                             "sentence": "Turns on the porch light when the sun sets.",
                                             "request": "Turn on the porch light at sunset",
                                             "config": {"mode": "single"}, "id": "invented-1"},
                                            indent=2, sort_keys=True),
                    "scope": "Allow this one tool call once. Codex asks again before the next one.",
                    "note": "Known credentials are hidden. Allow once runs this call only; it does not change "
                            "your permission mode or approve the next call.",
                    "confirmation": {"what": 'Save the automation "Porch light at sunset".',
                                     "where": "Settings > Automations & scenes, where Home Assistant's editor reads it.",
                                     "effect": "Home Assistant updates this automation."},
                }]
            server.update_task(f"preview-{index:02}", title=title if index < 3 or index == 4 else f"Earlier chat {index}",
                               prompt=message, created_at=f"2026-09-{20 - index % 19:02}T10:00:00+00:00",
                               turns=[turn], current_turn_id=turn["turn_id"],
                               status="failed" if index == 3 else "completed",
                               session_id=task_session, summary=summary, question="",
                               details="Validation errors: Home Assistant configuration check failed. Pre-change copies of the affected files are kept for 7 days at: `/homeassistant/codex_tasks/preview-03/turns/x/backups/automations.yaml`" if index == 3 else details,
                               attachments=attachments, **extra)
            server.state.tasks[f"preview-{index:02}"]["updated_at"] = f"2026-09-{20 - index % 19:02}T10:00:00+00:00"
            if index == 0:
                # The first chat keeps the steps of its last exchange, as a finished run would.
                server.start_activity("preview-00", turn["turn_id"])
                for event in preview_events(summary):
                    server.record_activity_event("preview-00", event)
                # Older activity records can store the final plain-text answer as an unlabeled message.
                server.record_activity_event("preview-00", {"type": "item.completed", "item": {
                    "id": "saved-answer", "type": "agent_message", "text": f" {summary}\n",
                }})
                server.finish_activity("preview-00")

        @server.app.post("/fixture/options")
        @server.require_auth
        def fixture_options():
            """Replace the add-on options, as Supervisor does after a save; only the preview has this route."""
            payload = server.request.get_json(silent=True)
            if not isinstance(payload, dict):
                return server.jsonify({"ok": False, "error": "an object of options is required"}), 400
            server.paths.options_path.write_text(json.dumps(payload), encoding="utf-8")
            return server.jsonify({"ok": True})

        # A chat whose thread the phone holds, opened one by one by a browser check of Take back.
        held_chats = iter(range(1, 100))

        @server.app.post("/fixture/phone-holds")
        @server.require_auth
        def fixture_phone_holds():
            """Open a chat whose thread the phone holds, as the worker records it: the sentence in place of the
            raw active-writer error, and the message kept. A stand-in host runs with the saved choice on; with
            {"slow_stop": true} its first stop reaches the limit."""
            slow_stops = [True] if (server.request.get_json(silent=True) or {}).get("slow_stop") else []

            def run_host(arguments, **_options):
                """Answer the host's commands as Codex does."""
                step = arguments[-1] if arguments[-1] == "version" else arguments[1]
                if step == "stop" and slow_stops:
                    slow_stops.pop()
                    take_back_steps.append("slow stop")
                    return 124, ""
                if step != "version":
                    take_back_steps.append(step)
                return 0, json.dumps({"status": {"stop": "stopped", "start": "connected"}.get(step, "running")})

            take_back_steps.clear()
            host = server.remote_control_supervisor = server.make_remote_host()
            host.run, host.signed_in, host.workdir_factory = run_host, lambda: True, lambda: str(root)
            host.state_path.write_text(json.dumps({"enabled": True}), encoding="utf-8")
            index = next(held_chats)
            task_id = f"preview-held-{index:02}"
            task_session = f"{session_id[:-4]}{0x60 + index:04x}"
            (sessions / f"rollout-preview-{task_session}.jsonl").write_text("{}\n")
            message = f"Turn on the reading lamp from my phone ({index})."
            turn = server.new_turn(message)
            server.update_task(
                task_id, title=f"Remote Control holds this chat {index}", prompt=message,
                created_at=server.utc_now(), turns=[turn], current_turn_id=turn["turn_id"],
                status="failed", session_id=task_session, summary=server.PHONE_HAS_CHAT,
                question="", details="", error="", completed_at=server.utc_now(), phone_holds_chat=True)
            return {"ok": True, "task_id": task_id, "message": message}

        @server.app.get("/fixture/phone-holds")
        @server.require_auth
        def fixture_take_back_steps():
            """Return what happened since the chat was opened, and the state of the stand-in host."""
            host = server.remote_control_supervisor.snapshot()
            return {"steps": take_back_steps, "state": host["state"], "enabled": host["enabled"]}

        # CODEX_FIXTURE_TERMINAL names the first mode of the terminal's stand-in; POST fixture/terminal changes it.
        # Without the variable the app's own routes answer 404, because the option is off, and the page has no row.
        terminal_mode = os.environ.get("CODEX_FIXTURE_TERMINAL")
        terminal = TerminalStandIn(terminal_mode) if terminal_mode else None
        if terminal:
            @server.app.post("/fixture/terminal")
            def fixture_terminal():
                """Choose how the terminal answers, from the "mode" of the JSON body."""
                terminal.choose((server.request.get_json(silent=True) or {}).get("mode"))
                return {"ok": True}

        # A prefix checks that every browser URL works under Home Assistant Ingress.
        mounted =DispatcherMiddleware(Response("Open /preview/", status=404), {"/preview": server.app})

        def ingress(environ, start_response):
            """Mark every request as if it arrived through Home Assistant Ingress."""
            before, below, name = environ.get("PATH_INFO", "").partition("/preview/terminal/")
            if terminal and below and not before:
                return terminal.answer(name)(environ, start_response)
            environ["HTTP_X_INGRESS_PATH"] = "/preview"
            environ["REMOTE_ADDR"] = server.INGRESS_PROXY_IP
            # Supervisor names the signed-in user; the preview's user is an administrator.
            environ["HTTP_X_REMOTE_USER_ID"] = "preview-admin"
            return mounted(environ, start_response)

        # A browser test that needs a fixture of its own starts it on another port.
        run_simple("127.0.0.1", int(os.environ.get("CODEX_FIXTURE_PORT", "9137")), ingress, threaded=True, use_reloader=False)


if __name__ == "__main__":
    main()
