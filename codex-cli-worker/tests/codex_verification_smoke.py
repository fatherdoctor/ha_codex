"""Exercise the pinned CLI's sandbox and MCP path without an account or model call."""
import json
import os
from pathlib import Path
import secrets
import subprocess
import sys
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from chat_stores import chat_store
from ha_data import HomeAssistantData
from server import data_mcp_args
from approvals import AppServerSession
import tool_threads

NOTE = "Copy files to the invented folder porch-lamp-backup."
CALL_ID = "data_exchange_info"
PROMPT = "Read the details of this message with the exchange_info tool."


def assert_note_reached_the_model(request):
    """Require the worker's note in the tool result itself, apart from the echoed call."""
    outputs = [item for item in request["input"] if item.get("type") == "function_call_output"
               and item.get("call_id") == CALL_ID]
    assert len(outputs) == 1, f"Expected one exchange_info result, received {len(outputs)}"
    assert NOTE in json.dumps(outputs[0]["output"]), outputs[0]


def bind_reported_thread(event):
    """Bind the thread that Codex reports to the fixture's task, as run_task does for a chat."""
    if isinstance(event, dict) and event.get("type") == "thread.started":
        tool_threads.CHATS.bind("task", event.get("thread_id"))


def run_exec_binding_its_thread(args, workspace, environment):
    """Run `codex exec --json`, bind its thread as soon as Codex reports it, and return the finished process."""
    # `codex exec` waits for an open standard input to end before it starts the turn.
    proc = subprocess.Popen(args, cwd=workspace, env=environment, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                            stderr=subprocess.PIPE, text=True, bufsize=1)
    timer = threading.Timer(90, proc.kill)
    timer.start()
    stderr = []
    reader = threading.Thread(target=lambda: stderr.append(proc.stderr.read()), daemon=True)
    reader.start()
    lines = []
    try:
        for line in proc.stdout:
            lines.append(line)
            try:
                bind_reported_thread(json.loads(line))
            except ValueError:
                pass
        proc.wait()
    finally:
        timer.cancel()
        reader.join(5)
    return subprocess.CompletedProcess(args, proc.returncode, "".join(lines), "".join(stderr))


def main():
    """Run both CLI transports: the worker's private tool answers while shell networking stays sandboxed."""
    binary = os.environ.get("HA_TEST_CODEX", "/usr/local/bin/codex")
    assert "0.179.0" in subprocess.check_output([binary, "--version"], text=True)
    # The private socket must be outside both the workspace and writable /tmp, just
    # like /data is outside /homeassistant in the app container.
    cache = Path.home() / ".cache"
    cache.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="ha-mcp-test-", dir=cache) as root:
        root = Path(root)
        workspace = root / "workspace"
        workspace.mkdir()
        store = chat_store({"task": {"status": "running", "current_turn_id": "turn"}})
        private_values = [secrets.token_hex(16), secrets.token_hex(16)]
        data = HomeAssistantData(store, root / "exports", ha_token=lambda: private_values[0],
                                 api_token=lambda: private_values[1], read_options=lambda: {},
                                 redact=lambda value: value)
        # The exchange id stays in the worker; Codex's tool calls name the chat by its thread id, which the
        # fixture binds when Codex reports it, as run_task does.
        private_values.append(data.begin("task"))
        data.set_exchange_info("task", {"backups": NOTE})
        data_path = str(root / "data.sock")
        data_service = data.serve(data_path)
        received = []
        fixture_errors = []

        class Provider(BaseHTTPRequestHandler):
            """Call exchange_info once in each CLI run, then answer."""

            def log_message(self, *_args):
                """Keep request logging out of the smoke test's output."""
                pass

            def do_POST(self):
                """Stream one tool call and a final message for each CLI run.

                Prewarm requests get an empty completion and are not counted.
                """
                request = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                if request.get("generate") is False:
                    self.send_response(200)
                    self.send_header("Content-Type", "text/event-stream")
                    self.end_headers()
                    self.wfile.write(b'event: response.completed\ndata: {"type":"response.completed","response":{"id":"prewarm"}}\n\n')
                    return
                received.append(request)
                if len(received) % 2 == 1:
                    namespace = next((tool for tool in request["tools"] if tool.get("name") == "mcp__home_assistant_data"), None)
                    if not namespace or not any(tool.get("name") == "exchange_info" for tool in namespace["tools"]):
                        self.send_error(400, "Data tool missing")
                        return
                    item = {"type": "function_call", "call_id": CALL_ID, "namespace": namespace["name"],
                            "name": "exchange_info", "arguments": "{}"}
                else:
                    try:
                        assert_note_reached_the_model(request)
                    except AssertionError as exc:
                        # Finish the fixture turn so the caller reports the real
                        # failure immediately, without HTTP retries and huge logs.
                        fixture_errors.append(str(exc)[:2000])
                    item = {"type": "message", "role": "assistant", "status": "completed",
                            "content": [{"type": "output_text", "text": "Done", "annotations": []}]}
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.end_headers()
                for event in (
                    {"type": "response.created", "response": {"id": "resp_fixture"}},
                    {"type": "response.output_item.added", "output_index": 0, "item": item},
                    {"type": "response.output_item.done", "output_index": 0, "item": item},
                    {"type": "response.completed", "response": {"id": "resp_fixture", "status": "completed", "output": [item]}},
                ):
                    self.wfile.write(("event: " + event["type"] + "\ndata: " + json.dumps(event) + "\n\n").encode())
                self.wfile.flush()

        provider = ThreadingHTTPServer(("127.0.0.1", 0), Provider)
        threading.Thread(target=provider.serve_forever, daemon=True).start()
        try:
            runs = 0
            for mode in ("workspace-write", "read-only"):
                home = root / mode
                home.mkdir()
                environment = {key: os.environ[key] for key in ("PATH", "LD_LIBRARY_PATH") if key in os.environ}
                environment.update(CODEX_HOME=str(home), HOME=str(home))
                probe = subprocess.run([binary, "sandbox", "-c", f'sandbox_mode="{mode}"', "--", sys.executable, "-c",
                    "import socket; print('socket-probe-started', flush=True); "
                    "s=socket.socket(socket.AF_UNIX); s.connect(" + repr(data_path) + ")"],
                    cwd=workspace, env=environment, capture_output=True, text=True, timeout=30)
                assert "socket-probe-started" in probe.stdout, probe
                assert probe.returncode != 0 and "Operation not permitted" in probe.stderr, probe
                # The test supplies the private socket path to the trusted MCP process.
                config_args = ["-c", 'model_provider="fixture"',
                        "-c", 'model_providers.fixture.name="Fixture"',
                        "-c", f'model_providers.fixture.base_url="http://127.0.0.1:{provider.server_port}/v1"',
                        "-c", 'model_providers.fixture.wire_api="responses"',
                        "-c", 'model_providers.fixture.requires_openai_auth=false',
                        "-c", 'check_for_update_on_startup=false',
                        *data_mcp_args(),
                        "-c", 'mcp_servers.home_assistant_data.env.HA_DATA_SOCKET=' + json.dumps(data_path)]
                args = [binary, "exec", "--sandbox", mode, "--skip-git-repo-check", "--json", "--model", "gpt-5.1-codex",
                        "-c", 'approval_policy="never"', *config_args, PROMPT]
                result = run_exec_binding_its_thread(args, workspace, environment)
                runs += 1
                assert not fixture_errors, fixture_errors
                assert result.returncode == 0, (result.stdout, result.stderr)
                assert len(received) == 2 * runs, (len(received), result.stdout, result.stderr)
                # Sandboxed production tasks now use app-server. Verify the
                # trusted MCP bridge still works without shell networking.
                with (root / "app-server.log").open("w+") as errors:
                    proc = subprocess.Popen([binary, "app-server", *config_args], cwd=workspace, env=environment,
                                            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=errors, text=True, bufsize=1)
                    finals = []
                    approvals = []
                    approval = AppServerSession(
                        proc.stdin, lock=threading.RLock(),
                        thread_params={"cwd": str(workspace), "sandbox": mode, "model": "gpt-5.1-codex",
                                       "approvalPolicy": "on-request", "approvalsReviewer": "user"},
                        turn_params={"input": [{"type": "text", "text": PROMPT}]},
                        on_event=bind_reported_thread, on_approvals=approvals.append, on_final=finals.append,
                        is_active=lambda: proc.poll() is None, redact=lambda text: text,
                    )
                    reader = threading.Thread(target=approval.read, args=(proc.stdout,), daemon=True)
                    reader.start()
                    try:
                        approval.start()
                        assert approval.finished.wait(45), "The app-server run timed out"
                    finally:
                        approval.close()
                        try:
                            proc.wait(timeout=3)
                        except subprocess.TimeoutExpired:
                            proc.terminate()
                            proc.wait(timeout=5)
                        reader.join(3)
                    errors.seek(0)
                    runs += 1
                    assert approval.returncode == 0 and finals, (approval.error, errors.read())
                    assert not any(approvals), approvals
                    assert not fixture_errors, fixture_errors
                    assert len(received) == 2 * runs, len(received)
            tool_threads.CHATS.release("task")
            data.end("task")
            seen = json.dumps(received)
            assert not any(value in seen for value in private_values), "A private value reached the model"
            print("Pinned CLI passed: the private socket is denied to shell commands, and exchange_info answered without "
                  "approvals through exec and app-server in both sandbox modes.")
        finally:
            data_service.shutdown()
            data_service.server_close()
            provider.shutdown()
            provider.server_close()


if __name__ == "__main__":
    main()
