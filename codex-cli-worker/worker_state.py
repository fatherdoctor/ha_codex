"""Worker filesystem paths, locks, and shared mutable runtime state."""

from __future__ import annotations

from contextvars import ContextVar
from dataclasses import dataclass, field
import os
from pathlib import Path
import threading
import time
from typing import Any

from app_paths import CONFIG_ROOT
from interaction_diagnostics import InteractionRecorder, RollingDiagnostics
import terminal_door
from worker_constants import DEFAULT_OPTIONS


def _default_usage_state() -> dict[str, Any]:
    """Return a fresh initial Codex usage state dictionary."""
    return {
        "status": "unavailable",
        "updated_at": "",
        "five_hour_limit": "",
        "five_hour_percent": "",
        "five_hour_reset": "",
        "five_hour_reset_at": "",
        "weekly_limit": "",
        "weekly_percent": "",
        "weekly_reset": "",
        "weekly_reset_at": "",
        "context_remaining": "",
        "context_percent": "",
        "raw_excerpt": "",
        "error": "",
        "source": "",
        "note": "",
        "rate_limits_error": "",
        "_updated_monotonic": 0.0,
        "_refreshing": False,
    }


@dataclass
class WorkerPaths:
    """Filesystem paths owned by the worker; isolated in tests via app_folders."""

    config_root: Path = CONFIG_ROOT
    media_root: Path = Path("/media")
    share_root: Path = Path("/share")
    codex_workdir: Path = Path("/media/.agents/codex")
    addon_config_root: Path = Path("/addon_config")
    data_root: Path = Path("/data")
    terminal_folder: Path = terminal_door.FOLDER
    attachments_root: Path = Path("/data/chat_uploads")
    codex_home: Path = Path("/data/codex-home")
    options_path: Path = Path("/data/options.json")
    worker_token_path: Path = Path("/data/worker_api_token")
    codex_config_path: Path = Path("/data/codex-home/config.toml")
    agents_path: Path = Path("/addon_config/AGENTS.md")
    legacy_agents_path: Path = CONFIG_ROOT / "AGENTS.md"
    codex_agents_link: Path = Path("/data/codex-home/AGENTS.md")
    agents_move_backup: Path = Path("/data/agents_before_move.md")
    starter_agents_path: Path = Path(__file__).resolve().parent / "starter_agents.md"
    task_state_file: Path = Path("/data/task_index.json")
    message_queue_file: Path = Path("/data/message_queue.json")
    auto_sign_in_mark: Path = Path("/data/auto_sign_in_started")
    old_auth_qr_dir: Path = CONFIG_ROOT / "www" / "codex_cli_auth"
    integration_manifest_path: Path = CONFIG_ROOT / "custom_components" / "codex_cli" / "manifest.json"
    web_root: Path = Path(__file__).resolve().parent / "web"

    @property
    def steer_queue_file(self) -> Path:
        """Messages kept out of the queue that older workers dispatch."""
        return self.message_queue_file.with_name("steer_queue.json")


@dataclass
class WorkerState:
    """Locks, mutable collections, caches, recorders, and per-server options."""

    lock: threading.RLock = field(default_factory=threading.RLock)
    auth_lock: threading.RLock = field(default_factory=threading.RLock)
    usage_lock: threading.RLock = field(default_factory=threading.RLock)
    model_list_lock: threading.Lock = field(default_factory=threading.Lock)
    sign_in_check_lock: threading.Lock = field(default_factory=threading.Lock)
    notification_lock: threading.RLock = field(default_factory=threading.RLock)
    backup_cleanup_lock: threading.Lock = field(default_factory=threading.Lock)
    admin_cache_lock: threading.Lock = field(default_factory=threading.Lock)
    schedule_timezone_lock: threading.Lock = field(default_factory=threading.Lock)

    tasks: dict[str, Any] = field(default_factory=dict)
    running_processes: dict[str, Any] = field(default_factory=dict)
    approval_sessions: dict[str, Any] = field(default_factory=dict)
    active_task_runners: set[str] = field(default_factory=set)
    message_queue: list[dict[str, Any]] = field(default_factory=list)
    auth_state: dict[str, Any] = field(default_factory=dict)
    usage_state: dict[str, Any] = field(default_factory=_default_usage_state)
    integration_state: dict[str, float | None] = field(
        default_factory=lambda: {"started": time.monotonic(), "seen": None}
    )
    model_list_state: dict[str, Any] = field(
        default_factory=lambda: {"models": None, "default": None, "read_at": None, "tried_at": None, "reading": False}
    )
    model_list_as_is: ContextVar[bool] = field(
        default_factory=lambda: ContextVar("model_list_as_is", default=False)
    )
    task_activity: dict[str, dict[str, Any]] = field(default_factory=dict)
    sign_in_check: dict[str, Any] = field(
        default_factory=lambda: {"result": "", "auth_signature": None, "checked_at": ""}
    )
    exchange_info_cache: dict[str, dict[str, Any]] = field(default_factory=dict)
    task_sign_in_signatures: dict[str, Any] = field(default_factory=dict)
    task_log_starts: dict[str, int] = field(default_factory=dict)
    admin_cache: dict[str, tuple[float, dict[str, str]]] = field(default_factory=dict)
    taken_back: set[str] = field(default_factory=set)
    schedule_timezone_cache: dict[str, Any] = field(default_factory=lambda: {"name": None, "until": 0.0})
    working_folder_choice: dict[str, Path | None] = field(default_factory=lambda: {"folder": None})
    addon_slug: str | None = None
    live_codex: Any = None
    shared_handoff: str = ""
    shared_handoff_error: str = ""
    host_inputs: dict[str, str] = field(default_factory=dict)
    auth_process: Any = None
    default_options: dict[str, Any] = field(default_factory=lambda: dict(DEFAULT_OPTIONS))
    interaction_logs: RollingDiagnostics = field(
        default_factory=lambda: RollingDiagnostics(Path("/data/interaction-diagnostics.json"), repair=False)
    )
    diagnostics: InteractionRecorder | None = None

    def __post_init__(self) -> None:
        if self.diagnostics is None:
            self.diagnostics = InteractionRecorder(
                self.interaction_logs,
                os.environ.get("ADDON_VERSION", "unknown"),
                os.environ.get("CODEX_VERSION", "unknown"),
            )
