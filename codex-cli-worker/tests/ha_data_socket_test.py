"""Exercise the worker's exchange bridge through real Unix sockets."""
import json
import os
import socket
import stat

import pytest
import pytest_socket

from test_ha_data import THREAD, data_engine
import tool_threads
from ha_data_mcp import fetch


@pytest.mark.skipif(not hasattr(socket, "AF_UNIX"), reason="Unix data socket")
@pytest.mark.parametrize("outcome", ["ended", "cancelled"])
def test_mcp_bridge_authenticates_to_owner_only_worker_socket(tmp_path, monkeypatch, outcome):
    """Use the actual stdio bridge's forwarding code; an unknown thread and an exchange that stopped get nothing."""
    pytest_socket.socket_allow_hosts(["127.0.0.1"], allow_unix_socket=True)
    engine = data_engine(tmp_path / "exports")
    engine.begin("chat")
    engine.set_exchange_info("chat", {"backup_folder": "example-folder"})
    tool_threads.CHATS.bind("chat", THREAD)
    path = tmp_path / "data.sock"
    monkeypatch.setenv("HA_DATA_SOCKET", str(path))
    service = engine.serve(path)
    try:
        assert stat.S_IMODE(os.stat(path).st_mode) == 0o600
        assert fetch("exchange_info", {}, THREAD) == {
            "status": "observed", "operation": "exchange_info", "backup_folder": "example-folder"}
        refused = {"status": "unavailable", "message": "Invalid or expired data request"}
        assert fetch("exchange_info", {}, "00000000-0000-0000-0000-000000000000") == refused
        if outcome == "ended":
            engine.end("chat")
        else:
            with engine.store.lock:
                engine.store.tasks["chat"]["cancellation_requested"] = True
        assert fetch("exchange_info", {}, THREAD) == refused
    finally:
        tool_threads.CHATS.release("chat")
        service.shutdown()
        service.server_close()


@pytest.mark.skipif(not hasattr(socket, "AF_UNIX"), reason="Unix data socket")
@pytest.mark.parametrize("raw", [b"{invalid}\n", b"[]\n", b"x" * 16385 + b"\n"])
def test_malformed_socket_requests_are_refused(tmp_path, raw):
    """Bound and reject raw transport input."""
    pytest_socket.socket_allow_hosts(["127.0.0.1"], allow_unix_socket=True)
    engine = data_engine(tmp_path / "exports")
    path = tmp_path / "data.sock"
    service = engine.serve(path)
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as client:
            client.settimeout(3)
            client.connect(str(path))
            client.sendall(raw)
            with client.makefile("rb") as response:
                assert json.loads(response.readline())["status"] == "unavailable"
    finally:
        service.shutdown()
        service.server_close()
