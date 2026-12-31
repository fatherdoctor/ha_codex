"""Startup recovery through the chat page and task API."""
import errno
import json
import os
import sqlite3
import subprocess
import time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

import pytest

from app_folders import isolated_app_folders
from test_server import server

import retention
from worker_constants import RETENTION_TIMES_NAME


@pytest.mark.parametrize(
    ("failure", "available", "error"),
    [
        ("git", 0, subprocess.CalledProcessError(1, ["git", "config"])),
        # The failed step removed its temporary folder, so one block is free again.
        ("git", 1, subprocess.CalledProcessError(1, ["git", "config"])),
        ("config", 0, OSError(errno.ENOSPC, "write failed")),
        ("database", 0, sqlite3.OperationalError("database write failed")),
        ("git", 1_000_000, subprocess.CalledProcessError(1, ["git", "config"])),
        ("config", 128, PermissionError(errno.EACCES, "permission denied")),
        (None, 1_000_000, None),
    ],
    ids=["git-full", "git-one-block-left", "config-full", "database-full", "git-error", "config-denied", "healthy"],
)
def test_start_with_saved_chats(tmp_path, monkeypatch, capsys, failure, available, error):
    with isolated_app_folders(server, tmp_path), patch.dict(server.state.tasks, clear=True), \
            patch.dict(server.state.model_list_state), monkeypatch.context() as start:
        # The stand-ins, threading.Thread among them, end here: a fixture that ends later may wait for a real thread.
        run_start(start, capsys, failure, available, error)


def run_start(monkeypatch, capsys, failure, available, error):
    monkeypatch.setattr(server, "startup_notice", "")
    monkeypatch.setattr(server, "make_worker_undumpable", lambda: True)
    monkeypatch.setattr(server, "codex_version_status", lambda: {"version": "test"})
    monkeypatch.setattr(server, "sandbox_readiness", lambda: {"message": "test"})
    monkeypatch.setattr(server, "write_full_access_requirements_at_start", Mock())
    monkeypatch.setattr(server.remote_host, "socket_folder", lambda _: server.paths.data_root / "daemon")
    monkeypatch.setattr(server.schedule_service.worker, "schedule_timezone", lambda: None)
    for name in ("auto_start_login_if_needed", "resume_remote_control", "start_next_queued"):
        monkeypatch.setattr(server, name, Mock())
    def finish_task(task_id, _prompt):
        server.state.active_task_runners.discard(task_id)

    monkeypatch.setattr(server, "start_background_task", finish_task)
    monkeypatch.setattr(server.threading, "Thread", Mock())
    monkeypatch.setattr(server.atexit, "register", Mock())
    monkeypatch.setattr(server.schedule_service, "start", Mock())
    sockets = [Mock(), Mock(), Mock()]
    for service, serve in zip((server.ha_data, server.schedule_service, server.github_service), sockets, strict=True):
        monkeypatch.setattr(service, "serve", serve)

    folder = server.get_task_dir("saved-chat")
    folder.mkdir(parents=True)
    (folder / "task.json").write_text(json.dumps({
        "task_id": folder.name, "status": "completed", "prompt": "Review this example",
        "created_at": "2000-01-01T00:00:00+00:00",
    }), encoding="utf-8")
    backup = folder / server.SNAPSHOT_FILE
    backup.touch()
    # A chat past its age whose warning is over, and a recent pass, so this start's pass may delete it.
    expired = server.get_task_dir("expired-chat")
    expired.mkdir(parents=True)
    (expired / "task.json").write_text(json.dumps({
        "task_id": expired.name, "status": "completed", "created_at": "2000-01-01T00:00:00+00:00",
        retention.WARNED_SINCE: "2000-01-02T00:00:00+00:00",
    }), encoding="utf-8")
    server.paths.data_root.mkdir(parents=True, exist_ok=True)
    (server.paths.data_root / RETENTION_TIMES_NAME).write_text(
        json.dumps({"last_pass": time.time()}), encoding="utf-8")
    full = available <= 1
    page_server = Mock()
    monkeypatch.setattr(server.app, "run", page_server)
    statvfs = os.statvfs

    def disk_space(path):
        if path == server.paths.data_root:
            return SimpleNamespace(f_bavail=available, f_frsize=4096)
        return statvfs(path)

    monkeypatch.setattr(os, "statvfs", disk_space)
    if failure == "git":
        monkeypatch.setattr(server.start_files_engine, "write_git_identity_defaults", Mock(side_effect=error))
    elif failure == "config":
        write_text = Path.write_text

        def write(path, *args, **kwargs):
            if path == server.paths.codex_config_path:
                raise error
            return write_text(path, *args, **kwargs)

        monkeypatch.setattr(Path, "write_text", write)
    elif failure == "database":
        monkeypatch.setattr(server.scheduling, "Store", Mock(side_effect=error))

    if error and not full:
        with pytest.raises(type(error)):
            server.main()
        page_server.assert_not_called()
        return

    server.main()
    page_server.assert_called_once()
    client = server.app.test_client()
    ingress = {"headers": {"X-Ingress-Path": "/app"}, "environ_overrides": {"REMOTE_ADDR": server.INGRESS_PROXY_IP}}
    page = client.get("/", **ingress)
    assert page.status_code == 200
    message = client.post("/tasks", json={"prompt": "Review this chat"}, **ingress)
    if not full:
        assert message.json["ok"]
        for serve in sockets:
            serve.assert_called_once()
        return

    assert message.status_code == 503
    notice = message.json["error"]
    assert "Free space" in notice and "restart" in notice
    assert notice in page.get_data(as_text=True)
    assert capsys.readouterr().out.splitlines().count(notice) == 1
    assert not backup.exists()
    # With unreadable schedules the pass deletes no chat: one of them may still be in use.
    assert expired.exists() == (failure == "database")
    for serve in sockets:
        serve.assert_not_called()
    chat = client.get("/tasks/saved-chat", **ingress)
    assert chat.json["task"]["turns"][0]["message"] == "Review this example"
    # The chat can free less than the index needs; the deletion still has to finish.
    if failure == "database":
        server.state.tasks["legacy-chat"] = {"task_id": "legacy-chat", "status": "completed"}
    server.save_task_index()
    partial = server.paths.task_state_file.with_suffix(".tmp")

    def save_partly():
        partial.touch()
        raise OSError(errno.ENOSPC, "write failed")

    monkeypatch.setattr(server.store, "save_index", save_partly)
    assert client.delete("/tasks/saved-chat", **ingress).json["deleted"]
    assert not folder.exists() and not partial.exists()
    server.state.tasks.clear()
    server.load_task_index()
    assert "saved-chat" not in server.state.tasks
    assert ("expired-chat" in server.state.tasks) == (failure == "database")
    assert ("legacy-chat" in server.state.tasks) == (failure == "database")
