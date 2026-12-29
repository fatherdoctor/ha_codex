"""Exercise the private historical-data bridge through real Unix sockets."""
import json
import os
from pathlib import Path
import socket
import stat
import threading
from unittest.mock import patch

import pytest
import pytest_socket

from test_ha_data import START, END, THREAD, data_engine
import tool_threads
from ha_data_mcp import fetch, respond


@pytest.mark.skipif(not hasattr(socket, "AF_UNIX"), reason="Unix data socket")
def test_mcp_bridge_authenticates_to_owner_only_worker_socket(tmp_path, monkeypatch):
    """Use the actual stdio bridge's forwarding code, refusing an unknown thread and an ended exchange."""
    pytest_socket.socket_allow_hosts(["127.0.0.1"], allow_unix_socket=True)
    engine = data_engine(tmp_path / "exports")
    engine.begin("chat")
    tool_threads.CHATS.bind("chat", THREAD)
    path = tmp_path / "data.sock"
    monkeypatch.setenv("HA_DATA_SOCKET", str(path))
    args = {"entity_ids": ["sensor.kitchen"], "start_time": START, "end_time": END}
    with patch.object(engine, "history", return_value={"status": "observed", "state": "42"}) as history:
        service = engine.serve(path)
        try:
            assert stat.S_IMODE(os.stat(path).st_mode) == 0o600
            receipt = fetch("history", args, THREAD)
            assert receipt["status"] == "observed" and receipt["delivery"] == "file"
            export = Path(receipt["file"]["path"])
            assert export.is_relative_to(engine.export_root)
            assert json.loads(export.read_bytes()) == {"status": "observed", "state": "42"}
            assert fetch("history", args, "00000000-0000-0000-0000-000000000000")["status"] == "unavailable"
            engine.end("chat")
            assert not export.exists()
            assert fetch("history", args, THREAD)["status"] == "unavailable"
            history.assert_called_once()
        finally:
            tool_threads.CHATS.release("chat")
            service.shutdown()
            service.server_close()


@pytest.mark.skipif(not hasattr(socket, "AF_UNIX"), reason="Unix data socket")
def test_house_reference_crosses_the_socket_for_the_running_chat_only(tmp_path, monkeypatch):
    """Call the tool as Codex does against a fake house; another thread and an ended exchange read nothing."""
    pytest_socket.socket_allow_hosts(["127.0.0.1"], allow_unix_socket=True)
    engine = data_engine(tmp_path / "exports")
    engine.begin("chat")
    tool_threads.CHATS.bind("chat", THREAD)
    path = tmp_path / "data.sock"
    monkeypatch.setenv("HA_DATA_SOCKET", str(path))
    house = [{"entity_id": "light.den", "state": "on", "attributes": {"friendly_name": "Den lamp"}}]

    def call(thread_id):
        """Send tools/call with the thread ID in the place where Codex puts it."""
        answer = respond({"method": "tools/call", "params": {
            "name": "house_reference", "arguments": {}, "_meta": {"threadId": thread_id}}})
        return answer["isError"], json.loads(answer["content"][0]["text"])

    with patch("relay_reads.fetch_states", return_value=house) as states:
        service = engine.serve(path)
        try:
            failed, receipt = call(THREAD)
            assert not failed and receipt["count"] == 1
            export = Path(receipt["file"]["path"])
            assert json.loads(export.read_bytes()) == {"entities": [{"entity_id": "light.den", "name": "Den lamp"}]}
            assert call("00000000-0000-0000-0000-000000000000")[0]
            engine.end("chat")
            assert not export.exists()
            assert call(THREAD)[0]
            states.assert_called_once()
        finally:
            tool_threads.CHATS.release("chat")
            service.shutdown()
            service.server_close()


@pytest.mark.skipif(not hasattr(socket, "AF_UNIX"), reason="Unix data socket")
def test_parallel_query_is_refused_and_cancelled_read_is_discarded(tmp_path, monkeypatch):
    """Keep one active read and discard its late data when the user cancels the exchange."""
    pytest_socket.socket_allow_hosts(["127.0.0.1"], allow_unix_socket=True)
    engine = data_engine(tmp_path / "exports")
    engine.begin("chat")
    tool_threads.CHATS.bind("chat", THREAD)
    path = tmp_path / "data.sock"
    monkeypatch.setenv("HA_DATA_SOCKET", str(path))
    entered, release = threading.Event(), threading.Event()
    first_result = []
    args = {"entity_ids": ["sensor.kitchen"], "start_time": START, "end_time": END}

    def read(_query):
        """Hold the backend response while another client arrives and the user cancels."""
        entered.set()
        if not release.wait(5):
            raise RuntimeError("Test query was not released")
        return {"status": "observed", "state": "private-old-result"}

    with patch.object(engine, "history", side_effect=read) as history:
        service = engine.serve(path)
        first = threading.Thread(target=lambda: first_result.append(fetch("history", args, THREAD)))
        try:
            first.start()
            assert entered.wait(3)
            assert fetch("history", args, THREAD) == {"status": "unavailable", "message": "Another historical data query is running"}
            with engine.store.lock:
                engine.store.tasks["chat"]["cancellation_requested"] = True
            release.set()
            first.join(3)
            assert not first.is_alive()
            assert first_result == [{"status": "unavailable", "message": "Data capability expired"}]
            assert engine.queries == {} and engine.capabilities == {}
            assert not engine.export_root.exists()
            history.assert_called_once()
        finally:
            tool_threads.CHATS.release("chat")
            release.set()
            first.join(5)
            service.shutdown()
            service.server_close()


@pytest.mark.skipif(not hasattr(socket, "AF_UNIX"), reason="Unix data socket")
@pytest.mark.parametrize("raw", [b"{invalid}\n", b"[]\n", b"x" * 16385 + b"\n"])
def test_malformed_socket_requests_cannot_reach_home_assistant(tmp_path, raw):
    """Bound and reject raw transport input before any authenticated API read."""
    pytest_socket.socket_allow_hosts(["127.0.0.1"], allow_unix_socket=True)
    engine = data_engine(tmp_path / "exports")
    path = tmp_path / "data.sock"
    with patch.object(engine, "history") as history:
        service = engine.serve(path)
        try:
            with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as client:
                client.settimeout(3)
                client.connect(str(path))
                client.sendall(raw)
                with client.makefile("rb") as response:
                    assert json.loads(response.readline())["status"] == "unavailable"
            history.assert_not_called()
        finally:
            service.shutdown()
            service.server_close()
