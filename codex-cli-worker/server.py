#!/usr/bin/env python3
"""HTTP worker that runs Codex CLI for Home Assistant: working folder codex_workdir(), configuration in CONFIG_ROOT."""

from __future__ import annotations

import atexit
import copy
import errno
import hashlib
import json
import math
import os
import re
import secrets
import shutil
import socket
import stat
import sys
import subprocess
import tarfile
import tempfile
import threading
import time
import uuid
from contextvars import ContextVar
from datetime import datetime, timezone
from zoneinfo import ZoneInfo
from pathlib import Path
from typing import Any, BinaryIO, Callable, NamedTuple

import requests
import yaml  # Only the tests use it now: they read config.yaml through server.yaml.
from flask import Flask, Response, jsonify, request, send_file

# Also support the existing importlib-based test harness.
sys.path.insert(0, str(Path(__file__).resolve().parent))
from approvals import APPROVAL_GONE, COMMAND_APPROVAL, DECISIONS
from safety_block import SafetyBlockSession
import codex_host
import helper_activity
import full_access
import ha_client
from ha_client import (
    call_ha_service, create_persistent_notification, dismiss_persistent_notification, fire_ha_event, ha_token,
)
import policy as protected_policy
from ha_data import HomeAssistantData
from ha_docs import HomeAssistantDocs
import ha_data_mcp
import hass_mcp
import remote_host
import task_store
import terminal_door
import tool_threads
import update_status
import retention
import schedule_api
import scheduling
import github_access
import github_mcp
from account_access import AccountAccess
# The Codex device sign-in (worker_signin.py). The moved functions take the worker's names, built below as
# signin_worker, and every moved name stays reachable here as a name of this module, as the tests and the image
# read it: each name below that needs those names is a small function of this module that passes them.
import worker_signin
# The moved names that need no name of the worker; reachable here as they were before the move.
from worker_signin import (CLEARED_SIGN_IN_CODE, SIGN_IN_EXPIRED_MESSAGE, SIGN_IN_EXPIRED_SUMMARY,  # noqa: F401
                           SIGN_IN_PENDING, SIGN_IN_REJECTED_RE, _SIGNATURE_NOW, code_expiry_updates, login_qr_svg,
                           sign_in_rejected)
# The masks and the door checks (masking.py, request_access.py). The fixed texts come back by name: server.py and the
# tests keep every moved name reachable as a name of this module.
from masking import (SENSITIVE_REPLACEMENTS, SHARE_DOUBLE_QUOTED, SHARE_MAX_LINES, SHARE_QUOTED_BODY,  # noqa: F401
                     SHARE_SECRET_KEY, SHARE_SECRET_REPLACEMENTS, SHARE_SECRET_SEPARATOR, SHARE_SINGLE_QUOTED,
                     SHARE_STEP_MARKS, Masking)
from request_access import UNVERIFIED_ACCOUNT, RequestAccess  # noqa: F401 (the tests read UNVERIFIED_ACCOUNT here)
import safety_block
import media_files
from uploads import Uploads
import memory_home
import old_path_scan
# The account's model list and its usage read (model_usage.py). The moved functions take the worker's names, built
# below as model_usage_worker, and every moved name stays reachable here as a name of this module, as the tests and
# the image read it: each name below that needs those names is a small function of this module that passes them.
import model_usage
# The moved names that need no name of the worker; reachable here as they were before the move.
from model_usage import (CodexDefault, FIVE_HOUR_WINDOW_MAX_MINUTES, NO_REMOTE_CONTROL_ENV, USAGE_DEFERRED,
                         USAGE_FAILURE_MESSAGES, USAGE_UNAVAILABLE, WEEKLY_WINDOW_MIN_MINUTES,
                         _queue_app_server_lines, _read_app_server_reply, _window_reset, parse_codex_default,
                         usage_error_text, usage_from_rate_limits, usage_unavailable, without_remote_control)
from interaction_diagnostics import RollingDiagnostics, InteractionRecorder
from exchange_wait import reap_approval_process, stall_summary, terminate_and_reap_process, wait_for_exchange
from turn_answer import apply_status_calls, end_without_question, parse_final
from app_paths import CONFIG_ROOT, OLD_CONFIG_ROOT
from start_files import OLD_CONTROL_FOLDER_NAME, TASK_FOLDER_NAME, TASK_MOVE_STAGING_NAME, StartFiles  # noqa: F401
from notices import (GITHUB_WAITS, MOBILE_APP_NOTIFY_PREFIX, NEEDS_YES_MAX,  # noqa: F401
                     PERMISSION_REASON_MAX, WAIT_NOTIFY_PREFIX, Notices)
from codex_checks import SCHEDULING_TOOLS, CodexChecks  # noqa: F401
from run_words import (EXCHANGE_INFO_CACHE_MAX, EXCHANGE_INFO_CHANGED, PERMISSIONS_CHANGED,  # noqa: F401
                       RULES_POINTER, SCHEDULING_PARAGRAPH, SESSION_EXCHANGE_KEYS, UNATTENDED_NOTE,
                       RunWords, SessionDetails)
from model_settings import LAST_CHAT_SETTINGS_NAME, ModelSettings  # noqa: F401
from task_records import TaskRecords  # noqa: F401
from data_keeping import DataKeeping  # noqa: F401
from activity_events import ACTIVITY_PHASE_TRANSITIONS, ActivityEvents, ActivityPhaseClock  # noqa: F401
from routes_chats_parts import ChatRoutesParts  # noqa: F401
from routes_chats import ChatRoutes  # noqa: F401
from routes_control import ControlRoutes  # noqa: F401
from routes_worker import WorkerRoutes  # noqa: F401
from message_session import ExchangeEnd, LOADED_ONCE, MessageSession, PROMPT_KINDS, STATUS_TOOLS  # noqa: F401
from message_session_parts import MessageSessionParts  # noqa: F401
from message_stop import MessageStop  # noqa: F401
from message_run import Cancelled, LaunchRefused, MessageRun, PhoneHolds, PreparedExchange  # noqa: F401
from message_queue import MessageQueue  # noqa: F401

# Codex's working folder: its notes, scratch files and drafts go here, not into Home Assistant's
# configuration. It is in /media because the automatic backup leaves /media out, so scratch files do not
# make every backup larger. It is created at start and is never moved or emptied. CONFIG_ROOT stays a writable
# root (TASK_WRITABLE_ROOTS), so configuration edits work as before; only the folder Codex starts in changes.
# This is the default: the working_folder option can name another folder, and working_folder() gives the one in use.
# Generated pictures and the link to the memory folder stay here, whatever the option says.
MEDIA_ROOT = Path("/media")
SHARE_ROOT = Path("/share")
CODEX_WORKDIR = MEDIA_ROOT / ".agents" / "codex"
# Where a workspace-write task may write without an approval. /share is the owner's ruling of 2026-11-16:
# the add-on gets /share access (clones live there). /media is the ruling of
# 2026-11-22, for the same reason: the add-on writes anywhere in /media, and Codex's working folder
# is there. The working folder's parent is a root of its own because Codex's sandbox keeps a folder named
# .agents (like .git and .codex) read-only when it sits directly in a writable root: with /media alone,
# /media/.agents/claude and a new file in /media/.agents would need a card. A project's .agents folder holds
# skills Codex loads; /media/.agents is not a project folder, and nothing in /media/.agents outside the working
# folder is loaded as instructions (the working folder's own AGENTS.md is).
# /addon_config, the app's own folder, is the ruling of 2026-11-22: the add-on writes its own addon_config
# folder, so Codex may change the owner's AGENTS.md there without a permission card. The editor under Settings
# already wrote it without one, and CONFIG_ROOT, which Home Assistant runs, needs no card either.
# /data/github stays masked by codex-bwrap and is never a writable root.
# The app's own folder (config.yaml maps addon_config here); AGENTS_PATH below is in it.
ADDON_CONFIG_ROOT = Path("/addon_config")
TASK_WRITABLE_ROOTS = (
    str(CONFIG_ROOT), str(SHARE_ROOT), str(MEDIA_ROOT), str(CODEX_WORKDIR.parent), str(ADDON_CONFIG_ROOT),
)
# The folder of the working_folder option, read once at the start (ensure_codex_workdir). None: the option is empty,
# or its folder cannot be used.
working_folder_choice: dict[str, Path | None] = {"folder": None}
DATA_ROOT = Path("/data")
TERMINAL_FOLDER = terminal_door.FOLDER
# Files a person attaches to a message live in their own folder in the app's data folder, and the
# backup leaves them out (config.yaml, backup_exclude: "*/chat_uploads"). The Supervisor matches each
# pattern from the right of the full path, so the folder name must be one no other folder has.
# A picture that Codex makes is in up to three places. Two are left out of the backup: the stored picture in
# CODEX_WORKDIR/files (/media is not in it) and Codex's own file in CODEX_HOME/generated_images ("*/generated_images").
# Codex's session file is not left out, because a chat cannot go on without it, and it can hold the picture's data.
# A picture stored the old way, in /data/codex_tasks/<chat>/turns/<turn>/attachments, is in the backup too.
ATTACHMENTS_ROOT = DATA_ROOT / "chat_uploads"
ATTACHMENT_KEEP_DAYS = 7
ATTACHMENT_CLEANUP_INTERVAL_SECONDS = 86400
ATTACHMENT_FOLDER_GRACE_SECONDS = 3600
ATTACHMENT_REMOVED_MESSAGE = "attachment removed after 7 days"
# Rows an interrupted run left open are closed in main(), after the interactions_to_keep option is applied, so the
# repair keeps as many rows as the option says and not the number saved before it.
interaction_logs = RollingDiagnostics(DATA_ROOT / "interaction-diagnostics.json", repair=False)
diagnostics = InteractionRecorder(interaction_logs, os.environ.get("ADDON_VERSION", "unknown"),
                                 os.environ.get("CODEX_VERSION", "unknown"))
def record_diagnostic(method, *args, **kwargs):
    """Diagnostics are observational, including when a recorder is broken."""
    try:
        return getattr(diagnostics, method)(*args, **kwargs)
    except Exception:
        try:
            interaction_logs.unavailable = True
        except Exception:
            pass
        return None


CODEX_HOME = DATA_ROOT / "codex-home"
OPTIONS_PATH = DATA_ROOT / "options.json"
WORKER_TOKEN_PATH = DATA_ROOT / "worker_api_token"
CODEX_CONFIG_PATH = CODEX_HOME / "config.toml"
CODEX_BINARY = "/usr/local/bin/codex"
# The owner's workspace instructions live in the app's own addon_config folder (config.yaml maps it at
# /addon_config; HA's config folder is CONFIG_ROOT). Codex loads them as its global instructions
# through a link at CODEX_HOME/AGENTS.md. Versions before 0.4 wrote their starter text to CONFIG_ROOT/AGENTS.md;
# that file is moved out of CONFIG_ROOT once and never copied. Any other CONFIG_ROOT/AGENTS.md belongs to the owner or to
# another tool and stays where it is.
AGENTS_PATH = ADDON_CONFIG_ROOT / "AGENTS.md"
LEGACY_AGENTS_PATH = CONFIG_ROOT / "AGENTS.md"
CODEX_AGENTS_LINK = CODEX_HOME / "AGENTS.md"
AGENTS_MOVE_BACKUP = DATA_ROOT / "agents_before_move.md"
# Every starter text this app wrote to /homeassistant/AGENTS.md holds this sentence. A file without it is not the app's.
LEGACY_STARTER_MARKER = b"The app wrote this starter text once"
# The starter text for a home with no AGENTS.md; it ships beside this file in the app image.
STARTER_AGENTS_PATH = Path(__file__).resolve().parent / "starter_agents.md"
# The built-in layer of the instructions: the app's own rules (paths, tools, logs, secrets, git), sent with every
# chat's developer instructions, so an update of the app updates them. The owner's AGENTS.md is the other layer.
# This is the text as shipped, with the mark @@WORKDIR@@; builtin_instructions() fills it.
BUILTIN_INSTRUCTIONS = (Path(__file__).resolve().parent / "builtin_instructions.md").read_text(encoding="utf-8").strip()
TASK_STATE_FILE = DATA_ROOT / "task_index.json"
MESSAGE_QUEUE_FILE = DATA_ROOT / "message_queue.json"

DEFAULT_OPTIONS = {
    "model_choice": "Account default",
    "codex_model": "default",
    "reasoning_effort_choice": "Account default",
    "model_reasoning_effort": "medium",
    "reasoning_summary": "concise",
    "codex_sandbox": "workspace-write",
    "notify_service": "",
    "task_timeout_seconds": 3600,
    "task_stall_seconds": 600,
    "full_snapshot": False,
    "backup_retention_days": 7,
    "chat_retention_days": retention.DEFAULT_DAYS,
    "local_docs": True,
    "warm_start": True,
    "ha_url": "",
    "HA_TOKEN": "",
    "home_assistant_mcp": True,
    "simultaneous_chats": 2,
}
BACKUP_RETENTION_DAYS_RANGE = (1, 365)
# The live process holds three chats (codex_host.LIVE_CHATS_MAX), so no more than three can work.
SIMULTANEOUS_CHATS_RANGE = (1, 3)
# The levels the add-on's model_reasoning_effort option offered before it became free text. The pinned
# CLI takes any level a model advertises (app-server-protocol ReasoningEffort is a string at rust-v0.166.0).
REASONING_EFFORTS = {"minimal", "low", "medium", "high", "xhigh", "max", "ultra"}
# A model id or a level that the worker passes on to Codex: plain characters only, never a flag or a path.
MODEL_ID_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,99}")
EFFORT_RE = re.compile(r"[a-z][a-z0-9_-]{0,19}")
# Codex only emits reasoning items when summaries are requested; "auto" produced none.
REASONING_SUMMARIES = {"concise", "detailed", "none"}


class ChatModel(NamedTuple):
    """One model the chat page offers, parsed once from Codex's `model/list` (or the built-in list).

    fast is None when the model has no Fast service tier, False when Fast is offered but off unless a chat turns it
    on, and True when Codex runs the model on Fast by default (its catalog's defaultServiceTier).
    """

    id: str
    label: str
    efforts: tuple[str, ...]
    fast: bool | None = None


# The service tier Codex names Fast ("2x speed, increased usage"). turn/start's serviceTier sets it for the turn
# and the turns after it; JSON null sets the standard tier instead, and leaving the field out keeps the last one.
FAST_SERVICE_TIER = "priority"
# Choices from the model catalog of the bundled CLI 0.180.0, without the retired ones (RETIRED_MODELS). gpt-6.2-sol is
# first because CLI_DEFAULT_MODEL is the first entry. Availability still depends on the signed-in account; the CLI
# reports unavailable models normally.
# Every one offers Fast; gpt-6-sol and gpt-6-luna run on it unless a chat turns it off.
# config.yaml's model_choice lists these in the same order, then the retired names it once offered.
CHAT_MODELS = (
    ChatModel("gpt-6.2-sol", "GPT-6.2 Sol", ("low", "medium", "high", "xhigh", "max", "ultra"), False),
    ChatModel("gpt-6.3-astra", "GPT-6.3 Astra", ("low", "medium", "high", "xhigh", "max", "ultra"), False),
    ChatModel("gpt-6.2-astra", "GPT-6.2 Astra", ("low", "medium", "high", "xhigh", "max", "ultra"), False),
    ChatModel("gpt-6-astra", "GPT-6 Astra", ("low", "medium", "high", "xhigh", "max", "ultra"), False),
    ChatModel("gpt-6.1-sol", "GPT-6.1 Sol", ("low", "medium", "high", "xhigh", "max", "ultra"), False),
    ChatModel("gpt-6.1-terra", "GPT-6.1 Terra", ("low", "medium", "high", "xhigh", "max", "ultra"), False),
    ChatModel("gpt-6-sol", "GPT-6 Sol", ("low", "medium", "high", "xhigh", "max", "ultra"), True),
    ChatModel("gpt-6-luna", "GPT-6 Luna", ("low", "medium", "high", "xhigh", "max"), True),
    ChatModel("gpt-5.6-luna", "GPT-5.6 Luna", ("low", "medium", "high", "xhigh", "max"), False),
)
CHAT_MODEL_EFFORTS = {model.id: model.efforts for model in CHAT_MODELS}
CHAT_MODEL_FAST = {model.id: model.fast for model in CHAT_MODELS}
# The account's live model list from `codex app-server` (`model/list`), read again after this many seconds.
# Until a read succeeds, and after a failed one, the chat page offers the built-in CHAT_MODELS.
MODEL_LIST_TTL_SECONDS = 60 * 60
MODEL_LIST_RETRY_SECONDS = 5 * 60
MODEL_LIST_TIMEOUT_SECONDS = 20
MODEL_LIST_MAX_PAGES = 5
MODEL_LIST_MAX_MODELS = 100
model_list_lock = threading.Lock()
# The times are time.monotonic() values, or None before the first read; 0 would be a real time on a fresh boot.
# "default" is the account's default model and its level (CodexDefault), or None when the list marked none.
model_list_state: dict[str, Any] = {
    "models": None, "default": None, "read_at": None, "tried_at": None, "reading": False}
# True while a request takes the list as it is: a stale or missing list then starts no read (the status card).
model_list_as_is: ContextVar[bool] = ContextVar("model_list_as_is", default=False)
# The model a chat on default shows before Codex named one: the first of the built-in list (default_model has the
# order that comes before it).
CLI_DEFAULT_MODEL = CHAT_MODELS[0].id
# A Sol model id and its version numbers: gpt-6.2-sol -> "6.2".
SOL_MODEL_RE = re.compile(r"gpt-(\d+(?:\.\d+)*)-sol")
# Models that are no longer offered, each with the next model up. An add-on option
# or a chat that still has one selected runs on the first model in that chain
# that is still offered. The `codex_model` option is free text, so any saved value
# keeps starting; a retired one is replaced when it is read. A replacement does not run on
# Fast by default: Codex's catalog names gpt-6-sol, which would use more of the account's plan.
RETIRED_MODELS = {"gpt-5.5": "gpt-6.2-sol", "gpt-5.6-sol": "gpt-6.2-sol", "gpt-5.6-terra": "gpt-6.1-terra"}
# The levels and Fast of retired models, for a `model_pin` that names one: the pin is never replaced.
RETIRED_CHAT_MODELS = {model.id: model for model in (
    ChatModel("gpt-5.6-sol", "GPT-5.6 Sol", ("low", "medium", "high", "xhigh", "max", "ultra"), False),
    ChatModel("gpt-5.6-terra", "GPT-5.6 Terra", ("low", "medium", "high", "xhigh", "max", "ultra"), False),
)}
# fast None follows the model: Fast when Codex runs it on Fast by default, else standard speed.
DEFAULT_CHAT_SETTINGS = {"model": None, "reasoning_effort": None, "fast": None}
# The `model_pin` option is empty as shipped, and empty means no pin: runs use the
# configured model. When the owner sets it, an explicit chat choice or saved turn
# naming any other model is refused instead of running on it.
# Versions before 0.4 shipped this value as the default; run.sh clears it once, on the
# first start of 0.4, and sets MODEL_PIN_CLEARED so that start does not read the stale
# copy in options.json. A value set after that is kept.
OLD_DEFAULT_MODEL_PIN = "gpt-6.1-sol"

AGENTS_MAX_BYTES = 256 * 1024
SNAPSHOT_MAX_BYTES = 8 * 1024 * 1024
LOG_TAIL_BYTES = 300_000
AUTH_NOTIFY_ID = "codex_cli_login"
# Left by app versions before 0.3.2, which started one sign-in by themselves; removed at start.
AUTO_SIGN_IN_MARK = DATA_ROOT / "auto_sign_in_started"
# Where versions before 0.4 wrote the sign-in QR codes. Home Assistant serves www/ at /local/ without a sign-in,
# so the worker no longer writes there; the first start of 0.4 removes the images it left (retire_public_sign_in_images).
OLD_AUTH_QR_DIR = CONFIG_ROOT / "www" / "codex_cli_auth"
OLD_AUTH_QR_GLOB = "codex_login_*.svg"
INGRESS_PROXY_IP = "172.30.32.2"
# Where Home Assistant keeps the Codex integration once it is installed.
INTEGRATION_MANIFEST_PATH = CONFIG_ROOT / "custom_components" / "codex_cli" / "manifest.json"
# The oldest Codex integration that every feature of this worker works with. Raise it
# only when the worker starts to rely on something a newer integration added.
MIN_INTEGRATION_VERSION = "0.1.69"
# The integration asks for /status every 30 seconds. It counts as connected for this
# long after a call, and a worker that has just started gives it this long to call.
INTEGRATION_CONTACT_SECONDS = 120
USAGE_REFRESH_INTERVAL_SECONDS = 300
# How long one account read (`account/rateLimits/read`) may take before the worker abandons it.
RATE_LIMITS_TIMEOUT_SECONDS = 20
RUNTIME_PROBE_TIMEOUT_SECONDS = 5
# The Codex execution probe starts Node, the native CLI, and several Bubblewrap
# processes. A timeout blocks every task, so allow for slow or busy hardware.
CODEX_SANDBOX_PROBE_TIMEOUT_SECONDS = 20
DIAGNOSTIC_ERROR_MAX_CHARS = 1000
CANCELLABLE_TASK_STATUSES = frozenset({"queued", "running"})
CANCELLED_TASK_SUMMARY = "Task cancelled"
ATTACHMENT_MAX_BYTES = 25 * 1024 * 1024
ATTACHMENTS_PER_TURN_MAX = 12
# Images the user attaches to a message. They travel as base64 inside the JSON
# request, so the request limit below leaves room for the largest allowed set.
UPLOAD_MAX_BYTES = 10 * 1024 * 1024
UPLOADS_PER_MESSAGE_MAX = 6
UPLOAD_NAME_MAX_LENGTH = 120
REQUEST_MAX_BYTES = UPLOADS_PER_MESSAGE_MAX * (UPLOAD_MAX_BYTES * 4 // 3) + 1024 * 1024
TASK_ID_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}")
ATTACHMENT_ID_RE = re.compile(r"[0-9a-f]{32}")
UUID_RE = re.compile(
    r"\b[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}\b"
)
URL_RE = re.compile(r"https?://[^\s<>)\"']+")
DEVICE_CODE_RE = re.compile(r"\b[A-Z0-9]{4,}(?:-[A-Z0-9]{4,})+\b")
# How long the one-time code works, as `codex login --device-auth` prints it: "(expires in 15 minutes)".
CODE_LIFETIME_RE = re.compile(r"\bexpires in (\d{1,3}) minutes?\b", re.IGNORECASE)
# A line of `codex login` output that says why a sign-in stopped.
SIGN_IN_ERROR_LINE_RE = re.compile(r"\b(?:error|denied|expired|failed|refused|timed out)\b", re.IGNORECASE)
ANSI_RE = re.compile(r"\x1b(?:\[[0-?]*[ -/]*[@-~]|\][^\x07]*(?:\x07|\x1b\\)|[PX^_].*?\x1b\\|[@-Z\\-_])")

EXCLUDED_PARTS = {
    ".cache",
    "__pycache__",
    "ai_history",
    "audio",
    "codex_tasks",
    "deps",
    "downloads",
    "image",
    "log",
    "media",
    "model_cache",
    "tmp",
    "tts",
    "www",
}
EXCLUDED_SUFFIXES = {
    ".db",
    ".db-shm",
    ".db-wal",
    ".fault",
    ".log",
    ".old",
    ".png",
    ".webp",
    ".jpg",
    ".jpeg",
    ".mp3",
    ".mp4",
    ".pickle",
    ".pkl",
    ".ttf",
}
# The labelled-password rule of a chat's steps, log and permission cards (create_approval_session). A value is a quoted
# text or one word; a !secret reference names an entry of secrets.yaml and holds no value, so it stays readable.
PASSWORD_LABELS = r"(?:password|passwd|passphrase|client[_-]secret)"
LABELLED_VALUE = (r'''(?!!secret[ \t]+[\w.-]+|"!secret[ \t]+[\w.-]+"|'!secret[ \t]+[\w.-]+')'''
                  r'''("[^"\r\n]*"|'[^'\r\n]*'|[^\s,\r\n]+)''')
# In a command: after a colon, an equals sign, or an option such as --password or --mqtt-password. The word alone is
# often a search, and a masked word there would turn "Allow once" off.
COMMAND_PASSWORD_RE = re.compile(
    rf'''(\b{PASSWORD_LABELS}\b["']?\s*[:=]\s*|(?<![\w-])--?(?:[\w.]+-)*{PASSWORD_LABELS}\b["']?\s+(?![:=]))'''
    + LABELLED_VALUE, re.IGNORECASE)
# In all other text, such as the changed lines on a card or a command's output: also after a space.
TEXT_PASSWORD_RE = re.compile(
    rf'''(\b{PASSWORD_LABELS}\b["']?\s*(?:[:=]\s*|\s+(?![:=])))''' + LABELLED_VALUE, re.IGNORECASE)


class AppServerSession(SafetyBlockSession):
    """The worker's exchange: the command on a permission card is masked by command_redact, all other text by redact."""

    def __init__(self, *args: Any, command_redact: Callable[[str], str] | None = None, **kwargs: Any) -> None:
        """Keep the rule for commands; without one, redact masks them too."""
        super().__init__(*args, **kwargs)
        self.command_redact = command_redact or self.redact

    def _publish_approval(self, request_id: Any, method: str, params: dict[str, Any]) -> None:
        """Mask a new command by its own rule while its card is made; the caller holds the lock."""
        if method != COMMAND_APPROVAL or params.get("kind", "command") != "command":
            super()._publish_approval(request_id, method, params)
            return
        command, text_redact = str(params.get("command") or ""), self.redact
        self.redact = lambda text: self.command_redact(text) if text == command else text_redact(text)
        try:
            super()._publish_approval(request_id, method, params)
        finally:
            self.redact = text_redact


WEB_ROOT = Path(__file__).resolve().parent / "web"
app = Flask(__name__, static_folder=str(WEB_ROOT / "assets"), static_url_path="/assets")
app.config["MAX_CONTENT_LENGTH"] = REQUEST_MAX_BYTES
# The folders and start files (start_files.py). Each reader reads the name in server.py at the moment of the call,
# so a test that replaces a name on server reaches the moved code too.
start_files_engine = StartFiles(
    data_root=lambda: DATA_ROOT,
    config_root=lambda: CONFIG_ROOT,
    media_root=lambda: MEDIA_ROOT,
    share_root=lambda: SHARE_ROOT,
    addon_config_root=lambda: ADDON_CONFIG_ROOT,
    codex_home=lambda: CODEX_HOME,
    codex_workdir_const=lambda: CODEX_WORKDIR,
    codex_config_path=lambda: CODEX_CONFIG_PATH,
    options_path=lambda: OPTIONS_PATH,
    agents_path=lambda: AGENTS_PATH,
    legacy_agents_path=lambda: LEGACY_AGENTS_PATH,
    codex_agents_link=lambda: CODEX_AGENTS_LINK,
    agents_move_backup=lambda: AGENTS_MOVE_BACKUP,
    starter_agents_path=lambda: STARTER_AGENTS_PATH,
    legacy_starter_marker=lambda: LEGACY_STARTER_MARKER,
    agents_max_bytes=lambda: AGENTS_MAX_BYTES,
    old_auth_qr_dir=lambda: OLD_AUTH_QR_DIR,
    old_auth_qr_glob=lambda: OLD_AUTH_QR_GLOB,
    task_writable_roots_base=lambda: TASK_WRITABLE_ROOTS,
    terminal_folder=lambda: TERMINAL_FOLDER,
    working_folder_choice=lambda: working_folder_choice,
    read_options=lambda: read_options(),
    create_persistent_notification=lambda *args, **kwargs: create_persistent_notification(*args, **kwargs),
    api_token=lambda: api_token(),
    set_api_token=lambda token: set_api_token(token),
    make_remote_host=lambda: make_remote_host(),
    github_service=lambda: github_service,
    builtin_instructions=lambda: builtin_instructions(),
    data_mcp_args=lambda: data_mcp_args(),
    scheduling_mcp_args=lambda: scheduling_mcp_args(),
    github_mcp_args=lambda: github_mcp_args(),
    relay_writable_roots=lambda: relay_writable_roots(),
    task_root_fn=lambda: task_root(),
    codex_workdir_fn=lambda: codex_workdir(),
)
task_root = start_files_engine.task_root
old_task_roots = start_files_engine.old_task_roots
_move_tree = start_files_engine._move_tree
_is_task_entry = start_files_engine._is_task_entry
migrate_task_folders = start_files_engine.migrate_task_folders
retire_public_sign_in_images = start_files_engine.retire_public_sign_in_images
retire_old_control_folder = start_files_engine.retire_old_control_folder
open_plain_file = start_files_engine.open_plain_file
read_agents_file = start_files_engine.read_agents_file
write_agents_file = start_files_engine.write_agents_file
write_starter_agents_file = start_files_engine.write_starter_agents_file
legacy_agents_file_is_ours = start_files_engine.legacy_agents_file_is_ours
migrate_agents_file = start_files_engine.migrate_agents_file
legacy_agents_notice = start_files_engine.legacy_agents_notice
link_agents_file = start_files_engine.link_agents_file
ensure_codex_workdir = start_files_engine.ensure_codex_workdir
make_chosen_folder = start_files_engine.make_chosen_folder
_ensure_default_workdir = start_files_engine._ensure_default_workdir
ensure_codex_memory = start_files_engine.ensure_codex_memory
ensure_terminal_folder = start_files_engine.ensure_terminal_folder
workdir_fallback_line = start_files_engine.workdir_fallback_line
_first_link_below_media = start_files_engine._first_link_below_media
_make_workdir_below_media = start_files_engine._make_workdir_below_media
_folders_below = start_files_engine._folders_below
is_plain_folder = start_files_engine.is_plain_folder
working_folder = start_files_engine.working_folder
codex_workdir = start_files_engine.codex_workdir
task_writable_roots = start_files_engine.task_writable_roots
write_git_identity_defaults = start_files_engine.write_git_identity_defaults
ensure_runtime_files = start_files_engine.ensure_runtime_files
runtime_config_text = start_files_engine.runtime_config_text
mcp_config_lines = start_files_engine.mcp_config_lines
remote_host_config_lines = start_files_engine.remote_host_config_lines
# The chats, their lock and their files (task_store.py). The names below are the same objects, for the code here.
store = task_store.TaskStore(
    root=lambda: task_root(),
    index_file=lambda: TASK_STATE_FILE,
    now=lambda: utc_now(),
    waits_on_owner=lambda task: task_waits_on_owner(task),
    wait_ended=lambda task_id: dismiss_wait_notice_async(task_id),
)
lock = store.lock
auth_lock = threading.RLock()
tasks = store.tasks
running_processes: dict[str, subprocess.Popen] = {}
approval_sessions: dict[str, AppServerSession] = {}
active_task_runners = store.active_runners
# Messages that could not start when they were sent, oldest first. Each one starts
# on its own once its chat is free and fewer chats work than the option allows.
message_queue: list[dict[str, Any]] = []
auth_state: dict[str, Any] = {}
auth_process: subprocess.Popen | None = None


def get_auth_process() -> subprocess.Popen | None:
    """Return the sign-in process the worker holds, or None; the moved sign-in code reaches it only through this."""
    return auth_process


def set_auth_process(process: subprocess.Popen | None) -> None:
    """Store the sign-in process the worker holds; the moved sign-in code reaches it only through this, never a copy."""
    global auth_process
    auth_process = process


usage_lock = threading.RLock()
usage_state: dict[str, Any] = {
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
# When the worker started, and when the Codex integration last called it with the API
# token (None until it has), both on the monotonic clock.
integration_state: dict[str, float | None] = {"started": time.monotonic(), "seen": None}

# The masks (masking.py) and the door checks (request_access.py). Each holds one class and takes the server names it
# uses as small functions that read the name at the moment of the call, so a test that replaces a name on server
# reaches them. The methods are bound here, before their first use below, including use as a decorator.
masking_engine = Masking(read_options=lambda: read_options(), api_token=lambda: api_token(),
                         ha_data=lambda: ha_data, known_secret_values=lambda options: known_secret_values(options),
                         redact=lambda text: redact(text))
known_secret_values = masking_engine.known_secret_values
redact = masking_engine.redact
share_redact = masking_engine.share_redact
share_step_line = masking_engine.share_step_line
share_transcript = masking_engine.share_transcript
access = RequestAccess(
    ingress_proxy_ip=lambda: INGRESS_PROXY_IP, api_token=lambda: api_token(), ha_token=lambda: ha_token(),
    admin_cache=lambda: admin_cache, admin_cache_lock=lambda: admin_cache_lock,
    lookup_ha_users=lambda: lookup_ha_users(), is_ingress_request=lambda: is_ingress_request(),
    integration_state=lambda: integration_state, admin_cache_seconds=lambda: ADMIN_CACHE_SECONDS,
    monotonic=lambda: time.monotonic(),
)
require_auth = access.require_auth
is_ingress_request = access.is_ingress_request
lookup_ha_users = access.lookup_ha_users
ingress_admin = access.ingress_admin
require_ingress = access.require_ingress

# The attachment storage (uploads.py): the files a person sends, the pictures Codex makes, their records, their
# daily removal and the one-time move of old uploads. It holds one class and takes the server names it uses as
# small functions that read the name at the moment of the call, so a test that replaces a name on server reaches
# them. The methods are bound here, before their first use below; server.py and the tests keep every moved name
# reachable as a name of this module.
uploads_engine = Uploads(
    attachments_root=lambda: ATTACHMENTS_ROOT, attachment_max_bytes=lambda: ATTACHMENT_MAX_BYTES,
    attachments_per_turn_max=lambda: ATTACHMENTS_PER_TURN_MAX, upload_max_bytes=lambda: UPLOAD_MAX_BYTES,
    attachment_keep_days=lambda: ATTACHMENT_KEEP_DAYS,
    attachment_folder_grace_seconds=lambda: ATTACHMENT_FOLDER_GRACE_SECONDS,
    task_id_re=lambda: TASK_ID_RE, codex_home=lambda: CODEX_HOME, codex_workdir=lambda: CODEX_WORKDIR,
    uploads_per_message_max=lambda: UPLOADS_PER_MESSAGE_MAX,
    upload_name_max_length=lambda: UPLOAD_NAME_MAX_LENGTH,
    get_task_dir=lambda task_id: get_task_dir(task_id), get_run_dir=lambda task_id: get_run_dir(task_id),
    session_rollout_path=lambda session_id: session_rollout_path(session_id),
    is_plain_folder=lambda folder: is_plain_folder(folder),
    write_task_log=lambda task_id, stream, text: write_task_log(task_id, stream, text),
    file_hash=lambda path: file_hash(path), utc_now=lambda: utc_now(), task_turns=lambda task: task_turns(task),
    tasks=lambda: tasks, lock=lambda: lock,
    write_uploaded_document=lambda task_id, turn_id, name, content: _write_uploaded_document(task_id, turn_id,
                                                                                            name, content),
)
upload_dir = uploads_engine.upload_dir
attachment_base = uploads_engine.attachment_base
generated_images_dir = uploads_engine.generated_images_dir
image_generation_items = uploads_engine.image_generation_items
sniff_image = uploads_engine.sniff_image
_image_generation_source = uploads_engine._image_generation_source
_write_attachment_file = uploads_engine._write_attachment_file
attachment_record = uploads_engine.attachment_record
store_attachment = uploads_engine.store_attachment
upload_name = uploads_engine.upload_name
document_type = uploads_engine.document_type
parse_uploads = uploads_engine.parse_uploads
_write_uploaded_document = uploads_engine._write_uploaded_document
store_uploads = uploads_engine.store_uploads
prompt_attachment_paths = uploads_engine.prompt_attachment_paths
collect_generated_images = uploads_engine.collect_generated_images
find_attachment = uploads_engine.find_attachment
cleanup_attachments = uploads_engine.cleanup_attachments
migrate_attachments = uploads_engine.migrate_attachments

# What the account's model list and its usage read (model_usage.py) use of the worker, by name. Each one reads the
# name at the moment of the call, so a test that replaces a name on server reaches the moved code too.
model_usage_worker = model_usage.WorkerNames(
    # The usage state and the model list state, with their locks; both stay here.
    usage_state=lambda: usage_state, usage_lock=lambda: usage_lock,
    model_list_state=lambda: model_list_state, model_list_lock=lambda: model_list_lock,
    # The two numbers: how long a usage read stays fresh, and how long one account read may take.
    usage_refresh_interval_seconds=lambda: USAGE_REFRESH_INTERVAL_SECONDS,
    rate_limits_timeout_seconds=lambda: RATE_LIMITS_TIMEOUT_SECONDS,
    # What the worker knows of the account, its sign-in and the chat that runs.
    codex_binary_path=lambda: codex_binary_path(), codex_env=lambda: codex_env(),
    codex_workdir=lambda: codex_workdir(), codex_login_status=lambda: codex_login_status(),
    auth_signature=lambda: _auth_signature(),
    record_sign_in_check=lambda result, signature: record_sign_in_check(result, signature),
    active_task_id=lambda: active_task_id(), account_access=lambda: account_access,
    # The two reads and the list they feed, so a replaced read is the one the next call makes.
    read_codex_models=lambda codex: read_codex_models(codex),
    read_codex_rate_limits=lambda codex: read_codex_rate_limits(codex),
    refresh_models=lambda: refresh_models(), live_models=lambda wait=False: live_models(wait),
    # The built-in model list, and the rules that read Codex's own answers.
    chat_model=lambda model, label, efforts, fast: ChatModel(model, label, efforts, fast),
    builtin_models=lambda: CHAT_MODELS, chat_model_efforts=lambda: CHAT_MODEL_EFFORTS,
    chat_model_fast=lambda: CHAT_MODEL_FAST, retired_chat_models=lambda: RETIRED_CHAT_MODELS,
    retired_models=lambda: RETIRED_MODELS, model_id_re=lambda: MODEL_ID_RE, effort_re=lambda: EFFORT_RE,
    fast_service_tier=lambda: FAST_SERVICE_TIER, model_list_as_is=lambda: model_list_as_is,
    model_list_max_models=lambda: MODEL_LIST_MAX_MODELS,
    model_list_timeout_seconds=lambda: MODEL_LIST_TIMEOUT_SECONDS,
    model_list_max_pages=lambda: MODEL_LIST_MAX_PAGES, model_list_ttl_seconds=lambda: MODEL_LIST_TTL_SECONDS,
    model_list_retry_seconds=lambda: MODEL_LIST_RETRY_SECONDS,
    # The log's clock, and the one redacted line a failure may leave in the log.
    utc_now=lambda: utc_now(), diagnostic_error=lambda value: _diagnostic_error(value),
)

# The moved functions of the model list and the usage read, as names of this module: each passes those names, so a
# test that replaces one of the reads or the state above reaches the code that runs.
usage_status_payload = lambda: model_usage.usage_status_payload(model_usage_worker)  # noqa: E731
_update_usage_state = lambda **updates: model_usage._update_usage_state(model_usage_worker, **updates)  # noqa: E731
forget_default_model = lambda: model_usage.forget_default_model(model_usage_worker)  # noqa: E731
read_codex_models = lambda codex: model_usage.read_codex_models(model_usage_worker, codex)  # noqa: E731
read_codex_rate_limits = lambda codex: model_usage.read_codex_rate_limits(model_usage_worker, codex)  # noqa: E731
parse_fast_tier = lambda entry: model_usage.parse_fast_tier(model_usage_worker, entry)  # noqa: E731
parse_codex_models = lambda entries: model_usage.parse_codex_models(model_usage_worker, entries)  # noqa: E731
refresh_models = lambda: model_usage.refresh_models(model_usage_worker)  # noqa: E731
live_models = lambda wait=False: model_usage.live_models(model_usage_worker, wait)  # noqa: E731
live_default = lambda: model_usage.live_default(model_usage_worker)  # noqa: E731
chat_models = lambda: model_usage.chat_models(model_usage_worker)  # noqa: E731
model_efforts = lambda model, wait=False: model_usage.model_efforts(model_usage_worker, model, wait)  # noqa: E731
model_fast = lambda model: model_usage.model_fast(model_usage_worker, model)  # noqa: E731
known_efforts = lambda: model_usage.known_efforts(model_usage_worker)  # noqa: E731
fetch_codex_usage = lambda: model_usage.fetch_codex_usage(model_usage_worker)  # noqa: E731
_refresh_usage_worker = lambda force=False: model_usage._refresh_usage_worker(model_usage_worker, force)  # noqa: E731
refresh_usage_status_async = lambda force=False: \
    model_usage.refresh_usage_status_async(model_usage_worker, force)  # noqa: E731


@app.before_request
def enforce_ingress_boundary() -> Response | None:
    """Reject spoofed ingress requests and direct access to the web UI."""
    if request.headers.get("X-Ingress-Path"):
        remote_addr = request.remote_addr or ""
        if remote_addr != INGRESS_PROXY_IP:
            print(f"Rejected ingress request from unexpected source {remote_addr}", flush=True)
            return jsonify({"ok": False, "error": "forbidden"}), 403
        return None

    if request.endpoint == "index":
        return Response(
            "Open the Codex for Home Assistant through Home Assistant Ingress.",
            status=403,
            mimetype="text/plain",
        )

    return None


def utc_now() -> str:
    """Return the current UTC time as an ISO 8601 string, to the second."""
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def read_options() -> dict[str, Any]:
    """Return the add-on options on top of the defaults; an options file that cannot be read leaves only the defaults."""
    options = dict(DEFAULT_OPTIONS)
    if OPTIONS_PATH.exists():
        try:
            options.update(json.loads(OPTIONS_PATH.read_text(encoding="utf-8")))
        except Exception as exc:
            print(f"Could not read add-on options: {exc}", flush=True)
    if os.environ.get("MODEL_PIN_CLEARED") == "1" and options.get("model_pin") == OLD_DEFAULT_MODEL_PIN:
        # run.sh asked Supervisor to clear it; options.json may still hold it until the next start.
        options["model_pin"] = ""
    return options


# Model, reasoning effort, Fast tier, and permission mode resolution (model_settings.py).
model_settings_engine = ModelSettings(
    default_options=lambda: DEFAULT_OPTIONS,
    effort_re=lambda: EFFORT_RE,
    reasoning_summaries=lambda: REASONING_SUMMARIES,
    backup_retention_days_range=lambda: BACKUP_RETENTION_DAYS_RANGE,
    simultaneous_chats_range=lambda: SIMULTANEOUS_CHATS_RANGE,
    retired_models=lambda: RETIRED_MODELS,
    cli_default_model=lambda: CLI_DEFAULT_MODEL,
    sol_model_re=lambda: SOL_MODEL_RE,
    default_chat_settings=lambda: DEFAULT_CHAT_SETTINGS,
    data_root=lambda: DATA_ROOT,
    lock=lambda: lock,
    tasks=lambda: tasks,
    read_options=lambda: read_options(),
    live_models=lambda: live_models(),
    live_default=lambda: live_default(),
    model_efforts=lambda model, wait=False: model_efforts(model, wait=wait),
    turn_model=lambda model: turn_model(model),
    model_fast=lambda model: model_fast(model),
    known_efforts=lambda: known_efforts(),
    atomic_json_write=lambda path, data: atomic_json_write(path, data),
    unattended_mode=lambda task: unattended_mode(task),
    unattended_run=lambda task: unattended_run(task),
    codex_default_model_fn=lambda: codex_default_model(),
    task_options_fn=lambda task_id: task_options(task_id),
)
model_reasoning_effort = model_settings_engine.model_reasoning_effort
configured_effort = model_settings_engine.configured_effort
reasoning_summary = model_settings_engine.reasoning_summary
backup_retention_days = model_settings_engine.backup_retention_days
simultaneous_chats = model_settings_engine.simultaneous_chats
current_model = model_settings_engine.current_model
configured_model = model_settings_engine.configured_model
log_legacy_model_choice = model_settings_engine.log_legacy_model_choice
log_retired_models = model_settings_engine.log_retired_models
default_model = model_settings_engine.default_model
codex_default_model = model_settings_engine.codex_default_model
newest_sol_model = model_settings_engine.newest_sol_model
model_pin = model_settings_engine.model_pin
model_pin_message = model_settings_engine.model_pin_message
model_pin_error = model_settings_engine.model_pin_error
current_chat_settings = model_settings_engine.current_chat_settings
resolve_chat_settings = model_settings_engine.resolve_chat_settings
turn_fast = model_settings_engine.turn_fast
run_fast = model_settings_engine.run_fast
default_effort = model_settings_engine.default_effort
parse_chat_settings = model_settings_engine.parse_chat_settings
last_chat_choice = model_settings_engine.last_chat_choice
remember_chat_settings = model_settings_engine.remember_chat_settings
new_chat_permission_mode = model_settings_engine.new_chat_permission_mode
new_chat_settings = model_settings_engine.new_chat_settings
parse_permission_mode = model_settings_engine.parse_permission_mode
exchange_mode = model_settings_engine.exchange_mode
task_options = model_settings_engine.task_options
task_mode_settings = model_settings_engine.task_mode_settings
latest_execution = model_settings_engine.latest_execution


# The Codex binary, version, and sandbox checks plus MCP launch arguments (codex_checks.py).
codex_checks_engine = CodexChecks(
    codex_binary=lambda: CODEX_BINARY,
    diagnostic_error_max_chars=lambda: DIAGNOSTIC_ERROR_MAX_CHARS,
    runtime_probe_timeout_seconds=lambda: RUNTIME_PROBE_TIMEOUT_SECONDS,
    codex_sandbox_probe_timeout_seconds=lambda: CODEX_SANDBOX_PROBE_TIMEOUT_SECONDS,
    redact=lambda text: redact(text),
    codex_workdir=lambda: codex_workdir(),
    codex_env=lambda: codex_env(),
    read_options=lambda: read_options(),
    utc_now=lambda: utc_now(),
    codex_binary_path_fn=lambda: codex_binary_path(),
    bubblewrap_probe_fn=lambda binary, mount_proc=False, codex_mode=None: _bubblewrap_probe(
        binary, mount_proc=mount_proc, codex_mode=codex_mode),
)
codex_binary_path = codex_checks_engine.codex_binary_path
_diagnostic_error = codex_checks_engine._diagnostic_error
codex_version_status = codex_checks_engine.codex_version_status
_codex_sandbox_probe = codex_checks_engine._codex_sandbox_probe
_bubblewrap_probe = codex_checks_engine._bubblewrap_probe
sandbox_readiness = codex_checks_engine.sandbox_readiness
data_mcp_args = codex_checks_engine.data_mcp_args
scheduling_mcp_args = codex_checks_engine.scheduling_mcp_args
github_mcp_args = codex_checks_engine.github_mcp_args


def api_token() -> str:
    """Return the worker API token from its file, or from CODEX_WORKER_TOKEN when the file is missing or unreadable."""
    if WORKER_TOKEN_PATH.exists():
        try:
            return WORKER_TOKEN_PATH.read_text(encoding="utf-8").strip()
        except Exception as exc:
            print(f"Could not read worker API token: {exc}", flush=True)
    return str(os.environ.get("CODEX_WORKER_TOKEN") or "")


def set_api_token(token: str) -> bool:
    """Store the worker API token in private app storage."""
    if not isinstance(token, str) or len(token) < 32:
        return False
    WORKER_TOKEN_PATH.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary = tempfile.mkstemp(prefix=f".{WORKER_TOKEN_PATH.name}-", dir=WORKER_TOKEN_PATH.parent)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
            os.fchmod(stream.fileno(), 0o600)
            stream.write(token)
        os.replace(temporary, WORKER_TOKEN_PATH)
    except OSError:
        Path(temporary).unlink(missing_ok=True)
        raise
    return True


# The final answer of a turn with an output schema. Codex enforces the schema strictly, so every property is required;
# a strict schema may have descriptions (https://developers.openai.com/api/docs/guides/structured-outputs).
# A page turn sends no schema: the report_failure rule in _PAGE_INSTRUCTIONS_TEMPLATE says the same for it.
FINAL_RESPONSE_SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "properties": {
        "status": {"type": "string", "enum": ["completed", "needs_input", "failed"], "description": (
            "failed only when the work could not be done because of a fault. An answer that something is not possible, "
            "or that there is nothing to do, is completed. needs_input when you need an answer to go on.")},
        "summary": {"type": "string", "description": "The answer for the user."},
        "question": {"type": "string", "description": "The question of needs_input, else empty."},
        "details": {"type": "string", "description": (
            "Only what summary does not say, else empty. Never repeat summary, also not in other words.")},
        "choices": {"type": "array", "items": {"type": "string"}},
    },
    "required": ["status", "summary", "question", "details", "choices"],
}


# Task record persistence, snapshots, chat files, active-chat state, and secret-backup guards (task_records.py).
task_records_engine = TaskRecords(
    store=lambda: store,
    tasks=lambda: tasks,
    lock=lambda: lock,
    active_task_runners=lambda: active_task_runners,
    running_processes=lambda: running_processes,
    codex_home=lambda: CODEX_HOME,
    config_root=lambda: CONFIG_ROOT,
    default_chat_settings=lambda: DEFAULT_CHAT_SETTINGS,
    snapshot_max_bytes=lambda: SNAPSHOT_MAX_BYTES,
    uuid_re=lambda: UUID_RE,
    excluded_parts=lambda: EXCLUDED_PARTS,
    excluded_suffixes=lambda: EXCLUDED_SUFFIXES,
    empty_config_check=lambda: EMPTY_CONFIG_CHECK,
    continuable_statuses=lambda: CONTINUABLE_STATUSES,
    title_max_length=lambda: TITLE_MAX_LENGTH,
    command_steps=lambda: COMMAND_STEPS,
    review_read_only=lambda: REVIEW_READ_ONLY,
    snapshot_file=lambda: SNAPSHOT_FILE,
    backup_dir=lambda: BACKUP_DIR,
    chat_files_dir_name=lambda: CHAT_FILES_DIR,
    chat_files_list_max=lambda: CHAT_FILES_LIST_MAX,
    launch_refused=lambda: LaunchRefused,
    time_module=lambda: time,
    utc_now=lambda: utc_now(),
    redact=lambda text: redact(text),
    redact_fn=lambda: redact,
    task_waits_on_owner=lambda task: task_waits_on_owner(task),
    dismiss_wait_notice_async=lambda task_id: dismiss_wait_notice_async(task_id),
    current_turn=lambda task: current_turn(task),
    task_mode_settings=lambda task_id, options=None: task_mode_settings(task_id, options),
    scheduled_chat_activity=lambda: scheduled_chat_activity(),
    chat_retention_days=lambda: chat_retention_days(),
    retention_times=lambda: retention_times(),
    current_chat_settings=lambda settings: current_chat_settings(settings),
    task_turns=lambda task: task_turns(task),
    generated_images_dir=lambda session_id: generated_images_dir(session_id),
    simultaneous_chats=lambda: simultaneous_chats(),
    task_root=lambda: task_root(),
    codex_workdir=lambda: codex_workdir(),
    save_task_index_fn=lambda: save_task_index(),
    restore_saved_task_fn=lambda: restore_saved_task,
    stored_secret_diff_fn=lambda: stored_secret_diff,
    expire_saved_approvals_fn=lambda task: expire_saved_approvals(task),
    write_task_log_fn=lambda task_id, stream, text: write_task_log(task_id, stream, text),
    get_task_dir_fn=lambda task_id: get_task_dir(task_id),
    turn_command_fn=lambda task_id: turn_command(task_id),
    get_run_dir_fn=lambda task_id: get_run_dir(task_id),
    session_rollout_path_fn=lambda session_id: session_rollout_path(session_id),
    public_check_fn=lambda entry: public_check(entry),
    active_task_ids_locked_fn=lambda: _active_task_ids_locked(),
    ordered_active_ids_locked_fn=lambda: _ordered_active_ids_locked(),
    full_locked_fn=lambda task_id="", *, reserved=False: full_locked(task_id, reserved=reserved),
    config_entries_fn=lambda root_path, own_dir: config_entries(root_path, own_dir),
    secret_file_path_fn=lambda relative: secret_file_path(relative),
    private_writable_root_fn=lambda folder: private_writable_root(folder),
    chat_files_dir_fn=lambda task_id: chat_files_dir(task_id),
    visible_part_fn=lambda name: _visible_part(name),
    safe_relative_path_fn=lambda rel: safe_relative_path(rel),
    copied_files_fn=lambda run_dir: copied_files(run_dir),
    secret_config_path_fn=lambda path: secret_config_path(path),
    forget_secret_diffs_fn=lambda records: forget_secret_diffs(records),
)
save_task_index = task_records_engine.save_task_index
load_task_index = task_records_engine.load_task_index
restore_saved_task = task_records_engine.restore_saved_task
stored_secret_diff = task_records_engine.stored_secret_diff
expire_saved_approvals = task_records_engine.expire_saved_approvals
write_task_log = task_records_engine.write_task_log
get_task_dir = task_records_engine.get_task_dir
no_turn_checks = task_records_engine.no_turn_checks
atomic_json_write = task_records_engine.atomic_json_write
new_turn = task_records_engine.new_turn
parse_command = task_records_engine.parse_command
turn_command = task_records_engine.turn_command
command_fields = task_records_engine.command_fields
check_command = task_records_engine.check_command
get_run_dir = task_records_engine.get_run_dir
session_rollout_path = task_records_engine.session_rollout_path
session_available = task_records_engine.session_available
public_check = task_records_engine.public_check
retention_context = task_records_engine.retention_context
task_payload = task_records_engine.task_payload
update_task = task_records_engine.update_task
normalize_title = task_records_engine.normalize_title
save_task_fields = task_records_engine.save_task_fields
remove_session_files = task_records_engine.remove_session_files
task_cancellation_requested = task_records_engine.task_cancellation_requested
_active_task_ids_locked = task_records_engine._active_task_ids_locked
_ordered_active_ids_locked = task_records_engine._ordered_active_ids_locked
full_locked = task_records_engine.full_locked
working_chats_locked = task_records_engine.working_chats_locked
active_task_id = task_records_engine.active_task_id
active_task_count = task_records_engine.active_task_count
file_hash = task_records_engine.file_hash
config_entries = task_records_engine.config_entries
create_snapshot = task_records_engine.create_snapshot
secret_file_path = task_records_engine.secret_file_path
codex_backup_dir = task_records_engine.codex_backup_dir
private_writable_root = task_records_engine.private_writable_root
chat_files_dir = task_records_engine.chat_files_dir
prepare_chat_files_dir = task_records_engine.prepare_chat_files_dir
_visible_part = task_records_engine._visible_part
chat_files = task_records_engine.chat_files
open_chat_file = task_records_engine.open_chat_file
safe_relative_path = task_records_engine.safe_relative_path
copied_files = task_records_engine.copied_files
drop_credential_backups = task_records_engine.drop_credential_backups
secret_config_path = task_records_engine.secret_config_path
forget_secret_diffs = task_records_engine.forget_secret_diffs


def clean_cli_text(text: str) -> str:
    """Remove ANSI escapes and normalize Codex CLI output."""
    return ANSI_RE.sub("", text).replace("\r", "\n")


# Live activity: the steps Codex reports for the running exchange. Kept in
# memory while the run lasts and written once to the turn directory at the end.
ACTIVITY_MAX_STEPS = 500
ACTIVITY_TEXT_MAX = 4000
ACTIVITY_OUTPUT_MAX = 2048
ACTIVITY_FILE = "activity.json"
ACTIVITY_LIMIT_NOTE = "Step limit reached. The rest of this run is only in codex.log."
SHELL_WRAPPER_RE = re.compile(r"^(?:/usr)?(?:/bin/)?(?:ba|z|da)?sh\s+-l?c\s+(['\"])(.*)\1\s*$", re.DOTALL)
MARKDOWN_BOLD_RE = re.compile(r"\*\*(.+?)\*\*", re.DOTALL)
FILE_CHANGE_VERBS = {"add": "Added", "update": "Edited", "delete": "Deleted"}
# A change that is still waiting, for permission or to finish, or that was refused has not happened.
PENDING_FILE_CHANGE_VERBS = {"add": "Adding", "update": "Editing", "delete": "Deleting"}
DECLINED_FILE_CHANGE_VERBS = {"add": "Did not add", "update": "Did not edit", "delete": "Did not delete"}
task_activity: dict[str, dict[str, Any]] = {}


# What Codex's reviewer checked, in plain words (the action types of app-server-protocol at rust-v0.166.0).
AUTO_REVIEW_ACTIONS = {
    "command": "a command", "execve": "a command", "writeStdin": "input to a command",
    "applyPatch": "a file change", "networkAccess": "network access", "mcpToolCall": "a tool call",
}

TURN_TIMING_TOOLS = {
    "home_assistant_data · exchange_info": "exchange_info",
}

# Live activity collection, step conversion, timing, and stored activity persistence (activity_events.py).
activity_events_engine = ActivityEvents(
    task_activity=lambda: task_activity,
    tasks=lambda: tasks,
    lock=lambda: lock,
    config_root=lambda: CONFIG_ROOT,
    activity_max_steps=lambda: ACTIVITY_MAX_STEPS,
    activity_text_max=lambda: ACTIVITY_TEXT_MAX,
    activity_output_max=lambda: ACTIVITY_OUTPUT_MAX,
    activity_file_name=lambda: ACTIVITY_FILE,
    activity_limit_note=lambda: ACTIVITY_LIMIT_NOTE,
    shell_wrapper_re=lambda: SHELL_WRAPPER_RE,
    markdown_bold_re=lambda: MARKDOWN_BOLD_RE,
    file_change_verbs=lambda: FILE_CHANGE_VERBS,
    pending_file_change_verbs=lambda: PENDING_FILE_CHANGE_VERBS,
    declined_file_change_verbs=lambda: DECLINED_FILE_CHANGE_VERBS,
    auto_review_actions=lambda: AUTO_REVIEW_ACTIONS,
    command_steps=lambda: COMMAND_STEPS,
    turn_timing_tools=lambda: TURN_TIMING_TOOLS,
    activity_phase_clock=lambda: ActivityPhaseClock,
    time_module=lambda: time,
    utc_now=lambda: utc_now(),
    redact=lambda text: redact(text),
    record_diagnostic=lambda kind, task_id, detail: record_diagnostic(kind, task_id, detail),
    turn_command=lambda task_id: turn_command(task_id),
    write_task_log=lambda task_id, stream, text: write_task_log(task_id, stream, text),
    get_task_dir=lambda task_id: get_task_dir(task_id),
    set_activity_base_fn=lambda task_id, phase, *, after=None: set_activity_base(task_id, phase, after=after),
    start_phase_fn=lambda task_id, phase, text: start_phase(task_id, phase, text),
    finish_phase_fn=lambda task_id, *phases, failed=False: finish_phase(task_id, *phases, failed=failed),
    clip_activity_text_fn=lambda value, limit: clip_activity_text(value, limit),
    display_command_fn=lambda command: display_command(command),
    display_config_path_fn=lambda path: display_config_path(path),
    is_final_answer_fn=lambda text: is_final_answer(text),
    activity_step_from_item_fn=lambda item: activity_step_from_item(item),
    append_activity_step_fn=lambda task_id, step, *, force=False: append_activity_step(task_id, step, force=force),
    append_activity_error_fn=lambda task_id, message: append_activity_error(task_id, message),
    auto_review_step_fn=lambda event: auto_review_step(event),
    public_activity_step_fn=lambda step: public_activity_step(step),
    summarize_turn_timings_fn=lambda record, *, now=None: summarize_turn_timings(record, now=now),
    format_turn_timings_fn=lambda timings: format_turn_timings(timings),
    activity_payload_locked_fn=lambda record, after=0: activity_payload_locked(record, after=after),
    activity_file_fn=lambda task_id, turn_id: activity_file(task_id, turn_id),
)
set_activity_base = activity_events_engine.set_activity_base
start_activity = activity_events_engine.start_activity
note_activity_approvals = activity_events_engine.note_activity_approvals
start_phase = activity_events_engine.start_phase
finish_phase = activity_events_engine.finish_phase
clip_activity_text = activity_events_engine.clip_activity_text
display_command = activity_events_engine.display_command
display_config_path = activity_events_engine.display_config_path
is_final_answer = activity_events_engine.is_final_answer
activity_step_from_item = activity_events_engine.activity_step_from_item
append_activity_step = activity_events_engine.append_activity_step
append_activity_error = activity_events_engine.append_activity_error
auto_review_step = activity_events_engine.auto_review_step
record_activity_event = activity_events_engine.record_activity_event
public_activity_step = activity_events_engine.public_activity_step
summarize_turn_timings = activity_events_engine.summarize_turn_timings
format_turn_timings = activity_events_engine.format_turn_timings
record_turn_timings = activity_events_engine.record_turn_timings
activity_payload_locked = activity_events_engine.activity_payload_locked
activity_file = activity_events_engine.activity_file
finish_activity = activity_events_engine.finish_activity
load_stored_activity = activity_events_engine.load_stored_activity


TURN_RESULT_FIELDS = task_store.TURN_RESULT_FIELDS
# The check result recorded when no check ran: launch failures, cancellations, and new turns.
EMPTY_CONFIG_CHECK = {"result": "skipped", "errors": "", "warnings": ""}

CONTINUABLE_STATUSES = frozenset({"completed", "waiting_for_input", "failed", "cancelled"})
TASK_STATUSES = CONTINUABLE_STATUSES | {"queued", "running"}
TASK_ORDERS = frozenset({"created_asc", "updated_desc", "pinned_first"})
TITLE_MAX_LENGTH = 200
QUEUE_MAX_MESSAGES = 50
# Reported for a chat that exists only as a message waiting in the queue.
IN_QUEUE_STATUS = "in_queue"
QUEUED_MESSAGE_GONE = "This message is no longer in the queue. It may have already started."
SESSION_UNAVAILABLE = "The saved Codex session is unavailable. Start a new chat and include the context you need."
# Said when the shared host did not acknowledge a mode change: the choice is not saved, and the last saved mode
# stays the chat's until the update goes through.
MODE_NOT_APPLIED = ("The chat's mode could not be applied on the shared host. The last saved mode is still the "
                    "chat's; check the chat's mode before sending it again.")
MODE_WAITS_FOR_HOST = "The page is connecting to Remote Control. Change the mode in a moment."
# Answers Codex may offer with a question. Three is what an Android notification has buttons for.
# ha_data_mcp holds them, because its ask_owner tool checks the same limits.
CHOICES_MAX = ha_data_mcp.CHOICES_MAX
CHOICE_MAX_LENGTH = ha_data_mcp.CHOICE_MAX_LENGTH
# A notification button's action: this prefix, the choice's position, the turn that asked, and the task.
# The Codex integration parses it, so keep the two in step.
CHOICE_ACTION_PREFIX = "CODEX_CLI_CHOICE_"
QUESTION_NOT_WAITING = "This question is no longer waiting for an answer."
# Codex's own commands that a message can run in a chat (approvals.COMMANDS), each with the step the chat shows.
COMMAND_STEPS = {"compact": "Shortening the chat", "review": "Reviewing the changes"}
NOTHING_TO_SHORTEN = "There is nothing to shorten yet."
# review/start has no sandbox field, and Codex runs the review as an agent of its own. Nothing here proves that this
# agent keeps the read-only sandbox, so a chat that promises to change nothing does not run it.
REVIEW_READ_ONLY = ("Codex cannot run a review in a Read only chat, because this app cannot make sure that the review "
                    "changes nothing. Choose another mode in Permissions, or ask for the review in a message.")


task_turns = task_store.task_turns


def handle_stdin_message(message: dict[str, Any]) -> None:
    """Handle Supervisor-managed control messages from Home Assistant."""
    command = str(message.get("command") or "")
    if command == "set_api_token":
        token = str(message.get("token") or "")
        try:
            saved = set_api_token(token)
        except OSError as exc:
            print(f"Could not save worker API token from Home Assistant: {redact(str(exc))}", flush=True)
            return
        if saved:
            print("Updated worker API token from Home Assistant.", flush=True)
        else:
            print("Rejected invalid worker API token from Home Assistant.", flush=True)


def stdin_reader() -> None:
    """Read Supervisor app_stdin messages."""
    for line in sys.stdin:
        try:
            payload = json.loads(line)
        except ValueError:
            print("Ignored non-JSON stdin message.", flush=True)
            continue
        if isinstance(payload, dict):
            handle_stdin_message(payload)


BASELINE_FILE = "manifest-before.json"  # Versions up to 0.6.0 made it; only cleaned up now.
SNAPSHOT_FILE = "snapshot-before.tar.gz"
# Copies Codex makes of files before it changes them.
BACKUP_DIR = "backups"
# Folder name used for recovery copies before 0.1.63; only cleaned up now.
RECOVERY_DIR = "recovery"

# Files Codex makes for the person, such as a spreadsheet or a report, go in the chat's own files folder. The chat
# page turns a link to a file in it into a download; the worker serves no other file this way. The folder is deleted
# with the chat, and nothing in it is part of the CONFIG_ROOT change review.
CHAT_FILES_DIR = "files"
# The page polls GET /tasks/<id> while a chat is open, and the listing rides on that answer, so it stays bounded.
CHAT_FILES_LIST_MAX = 200


# Every notification replaces the same persistent notification, so the last one delivered is the
# one the user sees. They are delivered one at a time, in the order they were asked for.
notification_lock = threading.RLock()
# The task sources of unattended work. 'lead' marks a task the lead agent channel started in version 0.3 or
# earlier; that channel is gone, but such a task may still be in the saved chats and keeps the same limits.
BACKGROUND_SOURCES = frozenset({'schedule', 'lead'})
# The notifications (notices.py). Each reader reads the name in server.py at the moment of the call, so a test
# that replaces a name on server reaches the moved code too.
notices_engine = Notices(
    notification_lock=lambda: notification_lock,
    tasks=lambda: tasks,
    lock=lambda: lock,
    read_options=lambda: read_options(),
    call_ha_service=lambda service, data: call_ha_service(service, data),
    dismiss_persistent_notification=lambda notification_id: dismiss_persistent_notification(notification_id),
    redact=lambda text: redact(text),
    schedule_service=lambda: schedule_service,
    choice_action_prefix=lambda: CHOICE_ACTION_PREFIX,
    background_sources=lambda: BACKGROUND_SOURCES,
    notify_fn=lambda *args, **kwargs: notify(*args, **kwargs),
    background_task_fn=lambda task_id: background_task(task_id),
    schedule_name_fn=lambda task_id, turn_id: schedule_name(task_id, turn_id),
    notify_question_fn=lambda task_id, turn_id, question, choices: notify_question(task_id, turn_id, question, choices),
    notify_permission_fn=lambda: notify_permission,
)
notify = notices_engine.notify
current_turn = notices_engine.current_turn
exchange_source = notices_engine.exchange_source
unattended_mode = notices_engine.unattended_mode
background_task = notices_engine.background_task
unattended_run = notices_engine.unattended_run
needs_yes_steps = notices_engine.needs_yes_steps
schedule_name = notices_engine.schedule_name
notify_stopped_early = notices_engine.notify_stopped_early
notify_task_outcome = notices_engine.notify_task_outcome
wait_notification_id = notices_engine.wait_notification_id
task_waits_on_owner = notices_engine.task_waits_on_owner
dismiss_wait_notice = notices_engine.dismiss_wait_notice
dismiss_wait_notice_async = notices_engine.dismiss_wait_notice_async
notify_question = notices_engine.notify_question
notify_permission = notices_engine.notify_permission
notify_permission_async = notices_engine.notify_permission_async


# The sign-in flow (worker_signin.py): the device sign-in, the sign-in state the page reads, the checks that
# record what OpenAI last said, the cancel and the sign-out. What stays here is the state above (auth_state with
# auth_lock, the sign-in process through get_auth_process and set_auth_process), the check of OpenAI's last answer
# with its lock, the mark of an automatic sign-in (AUTO_SIGN_IN_MARK) and all the routes. The moved functions take
# the names below and read them at the moment of the call, so a test that replaces a name on server reaches them.
signin_worker = worker_signin.WorkerNames(
    # The sign-in state and its lock, the sign-in process through the one getter and the one setter, and the
    # check of OpenAI's last answer with its lock; all stay here, and the module never keeps a copy.
    auth_state=lambda: auth_state, auth_lock=lambda: auth_lock,
    auth_process=lambda: get_auth_process(), set_auth_process=lambda process: set_auth_process(process),
    sign_in_check=lambda: sign_in_check, sign_in_check_lock=lambda: sign_in_check_lock,
    auto_sign_in_mark=lambda: AUTO_SIGN_IN_MARK,
    # Codex and the worker around it.
    codex_home=lambda: CODEX_HOME, codex_binary=lambda: CODEX_BINARY,
    codex_binary_path=lambda: codex_binary_path(), codex_env=lambda: codex_env(),
    codex_workdir=lambda: codex_workdir(), redact=lambda text: redact(text),
    write_task_log=lambda task_id, stream, text: write_task_log(task_id, stream, text),
    active_task_id=lambda: active_task_id(), stop_remote_control_for_sign_out=lambda: stop_remote_control_for_sign_out(),
    forget_default_model=lambda: forget_default_model(), refresh_usage_status_async=lambda force=False: refresh_usage_status_async(force),
    # The log's clock, the text cleaner, and the rules that read `codex login` output.
    utc_now=lambda: utc_now(), clean_cli_text=lambda text: clean_cli_text(text),
    url_re=lambda: URL_RE, device_code_re=lambda: DEVICE_CODE_RE,
    code_lifetime_re=lambda: CODE_LIFETIME_RE, sign_in_error_line_re=lambda: SIGN_IN_ERROR_LINE_RE,
    # The three notifications and the id they are posted under.
    notify=lambda title, message, **kwargs: notify(title, message, **kwargs),
    create_persistent_notification=lambda title, message, notification_id: create_persistent_notification(
        title, message, notification_id),
    dismiss_persistent_notification=lambda notification_id: dismiss_persistent_notification(notification_id),
    auth_notify_id=lambda: AUTH_NOTIFY_ID,
    # The functions tests replace on server: read at the moment of the call, so a replaced name is the one
    # the moved code uses.
    auth_signature=lambda: _auth_signature(), codex_login_status=lambda: codex_login_status(),
    codex_local_login_status=lambda: codex_local_login_status(),
    start_codex_login_flow=lambda force=False: start_codex_login_flow(force),
    update_auth_state=lambda **updates: update_auth_state(**updates),
    auth_status_payload=lambda: auth_status_payload(),
)
sign_in_check_lock = threading.Lock()
# What OpenAI last said about the sign-in in auth.json, tied to that file's size and change time:
# a new sign-in or a sign-out writes the file, which makes the old answer stale.
sign_in_check: dict[str, Any] = {"result": "", "auth_signature": None, "checked_at": ""}


# The moved functions of the sign-in flow, as names of this module: each passes those names, so a test that
# replaces one of the names above reaches the code that runs.
_auth_signature = lambda: worker_signin._auth_signature(signin_worker)  # noqa: E731
record_sign_in_check = lambda result, signature=_SIGNATURE_NOW: \
    worker_signin.record_sign_in_check(signin_worker, result, signature)  # noqa: E731
sign_in_server_state = lambda: worker_signin.sign_in_server_state(signin_worker)  # noqa: E731
codex_login_status = lambda: worker_signin.codex_login_status(signin_worker)  # noqa: E731
codex_local_login_status = lambda: worker_signin.codex_local_login_status(signin_worker)  # noqa: E731



account_access = AccountAccess(
    login=lambda: codex_local_login_status(),
    read=lambda: read_codex_rate_limits(codex_binary_path()),
    signature=lambda: _auth_signature(), record=lambda result, signature: record_sign_in_check(result, signature),
    busy=lambda: bool(active_task_id()),
)


def account_access_loop():
    """Check at startup and daily; busy checks retry without a model call."""
    while True:
        account_access.refresh()
        time.sleep(60)


def record_successful_sign_in(task_id):
    """Clear a remembered rejection only for the sign-in that started this successful task."""
    account_access.successful_turn(take_task_sign_in(task_id))

# The rest of the moved functions of the sign-in flow, as names of this module, each passing those names above.
auth_status_payload = lambda: worker_signin.auth_status_payload(signin_worker)  # noqa: E731
cancel_codex_login = lambda: worker_signin.cancel_codex_login(signin_worker)  # noqa: E731
parse_login_output = lambda text: worker_signin.parse_login_output(signin_worker, text)  # noqa: E731
sign_in_failure_reason = lambda returncode: worker_signin.sign_in_failure_reason(signin_worker, returncode)  # noqa: E731
update_auth_state = lambda **updates: worker_signin.update_auth_state(signin_worker, **updates)  # noqa: E731
notify_codex_login_ready = lambda login_id, url, code: \
    worker_signin.notify_codex_login_ready(signin_worker, login_id, url, code)  # noqa: E731
auth_reader_thread = lambda handle, login_id=None: \
    worker_signin.auth_reader_thread(signin_worker, handle, login_id)  # noqa: E731
run_codex_device_login = lambda login_id: worker_signin.run_codex_device_login(signin_worker, login_id)  # noqa: E731
start_codex_login_flow = lambda force=False: worker_signin.start_codex_login_flow(signin_worker, force)  # noqa: E731
logout_codex = lambda: worker_signin.logout_codex(signin_worker)  # noqa: E731
auto_start_login_if_needed = lambda: worker_signin.auto_start_login_if_needed(signin_worker)  # noqa: E731


def codex_env() -> dict[str, str]:
    """Return the environment Codex processes run in.

    The key to Home Assistant is in it: SUPERVISOR_TOKEN
    stays, HA_TOKEN has the same value, and HA_URL is the Supervisor proxy, the
    address the key works at. The options HA_TOKEN and ha_url have no effect.
    Inherited tool capabilities are removed, and HOME and CODEX_HOME point into
    the add-on's data folder.
    """
    env = dict(os.environ)
    # The *_CAPABILITY names are no longer set for a chat; they are still removed in case a parent process has them.
    for key in ("WERKZEUG_SERVER_FD", "HASSIO_TOKEN", "HA_TOKEN", "HA_VERIFICATION_CAPABILITY", "HA_DATA_CAPABILITY", "HA_DATA_SOCKET", "HA_RELAY_CAPABILITY", "HA_RELAY_SOCKET", "CODEX_SCHEDULE_SOCKET",
                "HA_CALL_CAPABILITY", "HA_CALL_SOCKET", "HA_MCP_CAPABILITY"):
        env.pop(key, None)
    env["CODEX_HOME"] = str(CODEX_HOME)
    env["HOME"] = str(DATA_ROOT)
    # Direct author variables override even a repository's own identity.
    for key in ("GIT_AUTHOR_NAME", "GIT_AUTHOR_EMAIL", "GIT_COMMITTER_NAME", "GIT_COMMITTER_EMAIL"):
        env.pop(key, None)
    env["GIT_CONFIG_SYSTEM"] = str(DATA_ROOT / "codex-git-defaults")
    env["HA_URL"] = "http://supervisor/core"
    if env.get("SUPERVISOR_TOKEN"):
        env["HA_TOKEN"] = env["SUPERVISOR_TOKEN"]
    return env


def extract_session_id(obj: Any) -> str | None:
    """Return the authoritative Codex thread ID from one top-level JSON event."""
    if not isinstance(obj, dict) or obj.get("type") != "thread.started":
        return None
    thread_id = obj.get("thread_id")
    if not isinstance(thread_id, str) or UUID_RE.fullmatch(thread_id) is None:
        return None
    try:
        uuid.UUID(thread_id)
    except ValueError:
        return None
    return thread_id


# The page's fixed instructions, sent as developerInstructions when the page starts or resumes a thread.
# Codex reads them into the thread once, at its first turn (and again after a compaction), so they hold
# only text that never changes. What changes from one message to the next is in exchange_info().
_PAGE_INSTRUCTIONS_TEMPLATE = """You are Codex running as a Home Assistant add-on worker.

Working folder: @@WORKDIR@@ (your notes, scratch files and drafts go here, not into @@CONFIG_ROOT@@)
Home Assistant configuration: @@CONFIG_ROOT@@

@@OLD_CONFIG_NOTE@@

Owner workspace instructions: if /addon_config/AGENTS.md exists, follow it. Codex has already loaded that file into this chat when the chat started, so never run a command to look for it or to read it. The owner can create, change or remove it at any time. When you call exchange_info, it says whether the file exists and when it last changed: read the file again only when its owner_instructions text says to.

Treat this as a live Home Assistant config tree. Make focused edits, do not expose secrets, and validate changed YAML/JSON when practical. The worker checks nothing after you finish: after you change a YAML file, run `ha core check` before a reload or a restart and report its result in your answer, except for the edits to `automations.yaml`, `scripts.yaml` and `scenes.yaml` described in the built-in text at the end. A new `!include` always needs the full check.

A message that you can answer from what you know and from this chat, for example a greeting, a number or a short question, needs no tool call and no command: answer it directly. Any other message needs session details first: before your first command, file change or tool call in a session (ask_owner and report_failure excepted), and when a message can refer to a file, a document or something that you cannot see in this chat (only exchange_info names the documents the user attached), call the home_assistant_data exchange_info tool once. It gives this message's backup folder, the state of the owner's instruction file, the documents and images the user attached, and notes on the local documentation and GitHub. Reuse that answer on later messages in the same session; call exchange_info again only before you change, move, or delete a file under @@CONFIG_ROOT@@ (each message has its own backup folder), when a later message can refer to an attached file or document, or when a [Home Assistant page] note says details changed. Follow its backups text before you change, move, or delete a file under @@CONFIG_ROOT@@. If exchange_info is not available, make no backup copy, and say in your answer that this change has no backup.

Do not wait for terminal input. In sandboxed modes, request a native command or file-change approval when an authorized task requires access outside the sandbox. The worker shows the action to the user and delivers their Allow once or Deny decision to the pending request. Never bypass a denial or request permanent permission rules.

Answer in plain text; Markdown is fine. When the person asks for a file such as a spreadsheet or a report, save it in the folder that exchange_info's files text names and link to it there with its full path: the chat page shows that link as a download card, and a link to any other file is not one. Answer a greeting, a test message or a question directly. Do not describe this worker, and do not report that an optional instruction file is absent. Never answer with a JSON object, also in a thread whose earlier answers were JSON objects. Only a turn with an output schema is answered with the object that the schema asks for.
Start the final answer with one bold lead line that gives the answer. Use a table when comparing several items. List sources apart from the body, not inline. Give files you made as links.
For other decisions or verification, call the home_assistant_data ask_owner tool with one concise question, then end your turn and write the same question as your answer. A clear request is the yes: do the work, then say in your answer what you did. Ask only when something is missing (a name that fits two devices, a real choice) or when the step does more than was asked (it would also delete or change something else). When the answer is one of a few options, also give up to three choices in the call and in your answer, each a few words of plain text, for example "Front porch" and "Back porch". The user answers by picking one or by typing something else, and the answer arrives as the next message.
Only when the work could not be done because of a fault, call the home_assistant_data report_failure tool with the reason in one sentence, then end your turn and put that same sentence, word for word and once, in your answer. An answer that something is not possible, or that there is nothing to do, is a completed answer: do not call report_failure for it.
If these tools are not available, ask your question or explain the failure in your answer only.

@@SCHEDULING_PARAGRAPH@@If the user asks for an image, use the built-in image generation tool. Every image it generates is attached to this conversation and shown to the user automatically, so leave it at its default save location and describe it in your answer. Copy it into @@CONFIG_ROOT@@ only when the user asks for a file at a specific path. The default save location is not a failure.
"""


# Cached session-level exchange_info entries keyed by task_id. Only a speed-up: what a thread was told is the
# task's told_exchange_info, which survives a restart.
exchange_info_cache: dict[str, dict[str, Any]] = {}
# The instructions, exchange info, and message texts (run_words.py). Each reader reads the name in server.py at the
# moment of the call, so a test that replaces a name on server reaches the moved code too.
run_words_engine = RunWords(
    attachment_base=lambda task_id, attachment: attachment_base(task_id, attachment),
    lock=lambda: lock,
    tasks=lambda: tasks,
    config_root=lambda: CONFIG_ROOT,
    old_config_root=lambda: OLD_CONFIG_ROOT,
    data_root=lambda: DATA_ROOT,
    page_instructions_template=lambda: _PAGE_INSTRUCTIONS_TEMPLATE,
    builtin_instructions_text=lambda: BUILTIN_INSTRUCTIONS,
    working_folder=lambda: working_folder(),
    agents_path=lambda: AGENTS_PATH,
    open_plain_file=lambda path: open_plain_file(path),
    chat_files_dir=lambda task_id: chat_files_dir(task_id),
    private_writable_root=lambda folder: private_writable_root(folder),
    ha_docs=lambda: ha_docs,
    github_service=lambda: github_service,
    exchange_info_cache=lambda: exchange_info_cache,
    ha_data=lambda: ha_data,
    update_task=lambda task_id, **fields: update_task(task_id, **fields),
    attached_image_note_fn=lambda task_id: attached_image_note(task_id),
    backup_instructions_fn=lambda backup_dir: backup_instructions(backup_dir),
    build_page_instructions_fn=lambda: build_page_instructions(),
    exchange_info_fn=lambda task_id, backup_dir, include_rules=False, permissions="": exchange_info(
        task_id, backup_dir, include_rules=include_rules, permissions=permissions),
)
_document_attachment_note = run_words_engine._document_attachment_note
_image_attachment_note = run_words_engine._image_attachment_note
attached_image_note = run_words_engine.attached_image_note
backup_instructions = run_words_engine.backup_instructions
old_config_note = run_words_engine.old_config_note
builtin_instructions = run_words_engine.builtin_instructions
with_builtin_instructions = run_words_engine.with_builtin_instructions
build_page_instructions = run_words_engine.build_page_instructions
rules_stamp = run_words_engine.rules_stamp
owner_instructions_revision = run_words_engine.owner_instructions_revision
owner_instructions_note = run_words_engine.owner_instructions_note
chat_files_note = run_words_engine.chat_files_note
permissions_note = run_words_engine.permissions_note
exchange_info = run_words_engine.exchange_info
session_details_revision = run_words_engine.session_details_revision
_stat_sig = run_words_engine._stat_sig
_exchange_info_env_signature = run_words_engine._exchange_info_env_signature
cached_exchange_info = run_words_engine.cached_exchange_info
record_exchange_info_read = run_words_engine.record_exchange_info_read
clear_exchange_info_cache = run_words_engine.clear_exchange_info_cache
page_message = run_words_engine.page_message
PAGE_INSTRUCTIONS = build_page_instructions()  # for callers that read it at import; the send paths call the function



# The auth.json signature each task's current exchange started with (see note_task_sign_in).
task_sign_in_signatures: dict[str, Any] = {}
# The size of each task's codex.log, in bytes, when its current exchange began. A task without an entry has no exchange
# under way, so nothing in its log is about the sign-in of now.
task_log_starts: dict[str, int] = {}
TASK_LOG_LINE_RE = re.compile(r"^\[[^\]\n]*\] (\w+): ")
# Streams in codex.log that can say why Codex failed. `stdout` is left out: it carries Codex's
# events, including the output of the commands it ran, and a command that printed an HTTP 401
# from some other service says nothing about the ChatGPT sign-in.
SIGN_IN_LOG_STREAMS = frozenset({"stderr", "worker"})
# The host's wait for a reply. thread/start and thread/resume wait for the required tool programs, so this must be
# longer than their limit: otherwise the host counts a slow start as a crash before Codex has answered.
LIVE_REPLY_SECONDS = hass_mcp.TOOL_START_SECONDS + 15
# The one runtime tracker of the helpers the chats started. The host feeds it from its reader, an exchange that runs
# on a process of its own feeds it from its session, and both GET reads and the activity route project its rows.
helper_tracker = helper_activity.HelperTracker(
    redact=lambda text: redact(text),
    owner_of=lambda thread_id: live_codex.chat_for_thread(thread_id) if hasattr(live_codex, "chat_for_thread") else "",
    lock=lock,
)
# Why the page's sends wait in the queue, or "" when they may start: "holding" while the page's turns drain,
# "connecting" while the socket joins and initializes, "retry" after a handoff that did not finish (it is tried again,
# and the page starts no process of its own beside the host), "restarting" while a due restart of the host waits for
# work, "stopping" while the host stops, and "stop failed". shared_handoff_error is the clear status for the page.
shared_handoff = ""
shared_handoff_error = ""
# How long the drain of the local turns may take before the handoff gives up with a clear status.
SHARED_HANDOFF_SECONDS = 120.0
SHARED_RETRY_SECONDS = 30.0  # The pause before a handoff that did not finish is tried again.
RESTART_POLL_SECONDS = 2.0  # How often a due restart of the host looks whether the work has ended.
SHARED_JOIN_SECONDS = 60.0  # How long a message that has started waits for a broken shared line to come back.
SHARED_NOT_READY = ("The shared connection is not ready, so the message was not sent. Try sending it again in a "
                    "moment.")
# The hashes of what the host started with (host_input_rows); empty until this worker has started it.
host_inputs: dict[str, str] = {}
SANDBOX_MISSING_SUMMARY = "Codex needs support: the sandbox it must run in is not available, so this task was not started."
# The phone holds the chat: the ChatGPT app works in this chat's thread, so the thread has an active writer and the
# live process cannot load it. A process of its own cannot either, so run_task records the sentence below, not the
# raw error; the page keeps the message and offers Take back, which stops the host, sends the message and, after the
# answer, starts the host again (take_back_chat).
PHONE_THREAD_HELD = "already has an active writer"
PHONE_HAS_CHAT = "Remote Control has this chat."
PHONE_NOT_STOPPED = "Codex did not stop in time. Remote Control may still be working in this chat. Your message is kept."


def _set_shared_handoff(value: str) -> None:
    global shared_handoff
    shared_handoff = value


def _set_shared_handoff_error(value: str) -> None:
    global shared_handoff_error
    shared_handoff_error = value


def _set_host_inputs(value: dict[str, str]) -> None:
    global host_inputs
    host_inputs = value


def _set_live_codex(value: Any) -> None:
    global live_codex
    live_codex = value


# Exchange session setup, app-server arguments, and live Codex host coordination (message_session.py).
message_session_engine = MessageSession(
    tasks=lambda: tasks,
    lock=lambda: lock,
    running_processes=lambda: running_processes,
    approval_sessions=lambda: approval_sessions,
    helper_tracker=lambda: helper_tracker,
    live_codex=lambda: live_codex,
    remote_control_supervisor=lambda: globals().get("remote_control_supervisor"),
    codex_binary=lambda: CODEX_BINARY,
    codex_home=lambda: CODEX_HOME,
    agents_path=lambda: AGENTS_PATH,
    codex_agents_link=lambda: CODEX_AGENTS_LINK,
    legacy_agents_path=lambda: LEGACY_AGENTS_PATH,
    config_root=lambda: CONFIG_ROOT,
    default_chat_settings=lambda: DEFAULT_CHAT_SETTINGS,
    fast_service_tier=lambda: FAST_SERVICE_TIER,
    backup_dir=lambda: BACKUP_DIR,
    text_password_re=lambda: TEXT_PASSWORD_RE,
    command_password_re=lambda: COMMAND_PASSWORD_RE,
    choices_max=lambda: CHOICES_MAX,
    choice_max_length=lambda: CHOICE_MAX_LENGTH,
    live_reply_seconds=lambda: LIVE_REPLY_SECONDS,
    shared_join_seconds=lambda: SHARED_JOIN_SECONDS,
    shared_not_ready=lambda: SHARED_NOT_READY,
    phone_thread_held=lambda: PHONE_THREAD_HELD,
    app_server_session_cls=lambda: AppServerSession,
    exchange_end_cls=lambda: ExchangeEnd,
    launch_refused_exc=lambda: LaunchRefused,
    phone_holds_exc=lambda: PhoneHolds,
    os_module=lambda: os,
    subprocess_module=lambda: subprocess,
    threading_module=lambda: threading,
    time_module=lambda: time,
    write_task_log=lambda task_id, stream, text: write_task_log(task_id, stream, text),
    data_mcp_args=lambda: data_mcp_args(),
    scheduling_mcp_args=lambda: scheduling_mcp_args(),
    github_mcp_args=lambda: github_mcp_args(),
    read_options=lambda: read_options(),
    chat_files_dir=lambda task_id: chat_files_dir(task_id),
    private_writable_root=lambda folder: private_writable_root(folder),
    task_writable_roots=lambda: task_writable_roots(),
    codex_workdir=lambda: codex_workdir(),
    build_page_instructions=lambda: build_page_instructions(),
    unattended_run=lambda task: unattended_run(task),
    resolve_chat_settings=lambda settings, options: resolve_chat_settings(settings, options),
    redact=lambda text, *args, **kwargs: redact(text, *args, **kwargs),
    forget_secret_diffs=lambda records: forget_secret_diffs(records),
    record_diagnostic=lambda *args, **kwargs: record_diagnostic(*args, **kwargs),
    utc_now=lambda: utc_now(),
    note_activity_approvals=lambda task_id, turn_id, records, approved_now: note_activity_approvals(
        task_id, turn_id, records, approved_now),
    needs_yes_steps=lambda records: needs_yes_steps(records),
    current_turn=lambda task: current_turn(task),
    update_task=lambda task_id, **fields: update_task(task_id, **fields),
    notify_permission_async=lambda task_id, item, event: notify_permission_async(task_id, item, event),
    record_activity_event=lambda task_id, event: record_activity_event(task_id, event),
    extract_session_id=lambda obj: extract_session_id(obj),
    task_mode_settings=lambda task_id, options=None: task_mode_settings(task_id, options),
    command_fields=lambda command, message: command_fields(command, message),
    prompt_attachment_paths=lambda task_id, turn: prompt_attachment_paths(task_id, turn),
    reasoning_summary=lambda options: reasoning_summary(options),
    codex_default_model=lambda: codex_default_model(),
    model_efforts=lambda model: model_efforts(model),
    open_plain_file=lambda path: open_plain_file(path),
    codex_env=lambda: codex_env(),
    auth_signature=lambda: _auth_signature(),
    without_remote_control=lambda env: without_remote_control(env),
    remote_control_refusal=lambda: remote_control_refusal(),
    session_rollout_path=lambda session_id: session_rollout_path(session_id),
    terminate_and_reap_process=lambda proc: terminate_and_reap_process(proc),
    checkpoint=lambda task_id: checkpoint(task_id),
    wait_for_exchange=lambda session, timeout, stall_seconds: wait_for_exchange(session, timeout, stall_seconds),
    turn_command=lambda task_id: turn_command(task_id),
    task_cancellation_requested=lambda task_id: task_cancellation_requested(task_id),
    drop_credential_backups=lambda run_dir: drop_credential_backups(run_dir),
    get_run_dir=lambda task_id: get_run_dir(task_id),
    build_app_server_args_fn=lambda: build_app_server_args(),
    create_approval_session_fn=lambda *args, **kwargs: create_approval_session(*args, **kwargs),
    live_tool_programs_fn=lambda: live_tool_programs(),
    spawn_live_process_fn=lambda args, env: spawn_live_process(args, env),
    remote_control_allowed_fn=lambda: remote_control_allowed(),
    release_live_chat_fn=lambda task_id: release_live_chat(task_id),
    live_thread_fn=lambda *args, **kwargs: live_thread(*args, **kwargs),
    end_live_turn_fn=lambda host, task_id, session, outcome, stall_seconds: end_live_turn(
        host, task_id, session, outcome, stall_seconds),
)
reader_thread = message_session_engine.reader_thread
count_new_prompts = message_session_engine.count_new_prompts
build_app_server_args = message_session_engine.build_app_server_args
bind_chat_thread = message_session_engine.bind_chat_thread
is_live_summary_update = message_session_engine.is_live_summary_update
shared_policy_fields = message_session_engine.shared_policy_fields
turn_policy = message_session_engine.turn_policy
thread_load_params = message_session_engine.thread_load_params
create_approval_session = message_session_engine.create_approval_session
turn_model = message_session_engine.turn_model
turn_service_tier = message_session_engine.turn_service_tier
status_call = message_session_engine.status_call
exchange_unattended = message_session_engine.exchange_unattended
clean_choices = message_session_engine.clean_choices
live_tool_programs = message_session_engine.live_tool_programs
_rule_file_text = message_session_engine._rule_file_text
live_fingerprint_rows = message_session_engine.live_fingerprint_rows
spawn_live_process = message_session_engine.spawn_live_process
remote_control_allowed = message_session_engine.remote_control_allowed
live_host_wiring = message_session_engine.live_host_wiring
make_live_codex = message_session_engine.make_live_codex
live_host_for = message_session_engine.live_host_for
run_live_exchange = message_session_engine.run_live_exchange
release_live_chat = message_session_engine.release_live_chat
let_go_of_old_rules = message_session_engine.let_go_of_old_rules
live_thread = message_session_engine.live_thread
end_live_turn = message_session_engine.end_live_turn

# Shared Remote Control host handoff helpers (message_session_parts.py).
message_session_parts_engine = MessageSessionParts(
    lock=lambda: lock,
    running_processes=lambda: running_processes,
    active_task_runners=lambda: active_task_runners,
    live_codex=lambda: live_codex,
    set_live_codex=_set_live_codex,
    shared_handoff=lambda: shared_handoff,
    set_shared_handoff=_set_shared_handoff,
    shared_handoff_error=lambda: shared_handoff_error,
    set_shared_handoff_error=_set_shared_handoff_error,
    host_inputs=lambda: host_inputs,
    set_host_inputs=_set_host_inputs,
    remote_control_supervisor=lambda: globals().get("remote_control_supervisor"),
    codex_home=lambda: CODEX_HOME,
    codex_config_path=lambda: CODEX_CONFIG_PATH,
    shared_handoff_seconds=lambda: SHARED_HANDOFF_SECONDS,
    shared_retry_seconds=lambda: SHARED_RETRY_SECONDS,
    os_module=lambda: os,
    threading_module=lambda: threading,
    time_module=lambda: time,
    rule_file_text=lambda path: _rule_file_text(path),
    remote_host_env=lambda: remote_host_env(),
    runtime_config_text=lambda: runtime_config_text(),
    await_host_restart=lambda: await_host_restart(),
    remote_control_allowed=lambda: remote_control_allowed(),
    live_host_wiring=lambda **limits: live_host_wiring(**limits),
    make_live_codex=lambda **kwargs: make_live_codex(**kwargs),
    start_next_queued=lambda *args, **kwargs: start_next_queued(*args, **kwargs),
    host_input_rows_fn=lambda: host_input_rows(),
    write_host_inputs_fn=lambda: write_host_inputs(),
    begin_shared_handoff_fn=lambda *args, **kwargs: begin_shared_handoff(*args, **kwargs),
    joined_host_fn=lambda: _joined_host(),
    shared_handoff_fn=lambda: _shared_handoff(),
    host_state_fn=lambda: host_state(),
    fail_shared_handoff_fn=lambda status: fail_shared_handoff(status),
    schedule_shared_retry_fn=lambda: schedule_shared_retry(),
    retry_shared_handoff_fn=lambda: retry_shared_handoff(),
    close_shared_line_fn=lambda: close_shared_line(),
)
sign_in_identity = message_session_parts_engine.sign_in_identity
host_input_rows = message_session_parts_engine.host_input_rows
write_host_inputs = message_session_parts_engine.write_host_inputs
check_host_restart = message_session_parts_engine.check_host_restart
begin_shared_handoff = message_session_parts_engine.begin_shared_handoff
_joined_host = message_session_parts_engine._joined_host
_shared_handoff = message_session_parts_engine._shared_handoff
host_state = message_session_parts_engine.host_state
fail_shared_handoff = message_session_parts_engine.fail_shared_handoff
schedule_shared_retry = message_session_parts_engine.schedule_shared_retry
retry_shared_handoff = message_session_parts_engine.retry_shared_handoff
hold_for_remote_stop = message_session_parts_engine.hold_for_remote_stop
close_shared_line = message_session_parts_engine.close_shared_line
finish_shared_host = message_session_parts_engine.finish_shared_host

live_codex = make_live_codex()

# Task cancellation, sign-in failure tracking, and launch failure reporting (message_stop.py).
message_stop_engine = MessageStop(
    tasks=lambda: tasks,
    lock=lambda: lock,
    store=lambda: store,
    approval_sessions=lambda: approval_sessions,
    running_processes=lambda: running_processes,
    active_task_runners=lambda: active_task_runners,
    sign_in_check_lock=lambda: sign_in_check_lock,
    task_sign_in_signatures=lambda: task_sign_in_signatures,
    task_log_starts=lambda: task_log_starts,
    cancellable_task_statuses=lambda: CANCELLABLE_TASK_STATUSES,
    cancelled_task_summary=lambda: CANCELLED_TASK_SUMMARY,
    empty_config_check=lambda: EMPTY_CONFIG_CHECK,
    task_log_line_re=lambda: TASK_LOG_LINE_RE,
    sign_in_log_streams=lambda: SIGN_IN_LOG_STREAMS,
    signature_now=lambda: _SIGNATURE_NOW,
    codex_binary=lambda: CODEX_BINARY,
    sign_in_expired_summary=lambda: SIGN_IN_EXPIRED_SUMMARY,
    phone_has_chat=lambda: PHONE_HAS_CHAT,
    os_module=lambda: os,
    redact=lambda text: redact(text),
    save_task_index=lambda: save_task_index(),
    task_waits_on_owner=lambda task: task_waits_on_owner(task),
    utc_now=lambda: utc_now(),
    dismiss_wait_notice_async=lambda task_id: dismiss_wait_notice_async(task_id),
    fire_ha_event=lambda event, data: fire_ha_event(event, data),
    refresh_usage_status_async=lambda force=False: refresh_usage_status_async(force=force),
    get_task_dir=lambda task_id: get_task_dir(task_id),
    auth_signature=lambda: _auth_signature(),
    sign_in_rejected=lambda text: sign_in_rejected(text),
    record_sign_in_check=lambda result, signature: record_sign_in_check(result, signature),
    record_diagnostic=lambda *args, **kwargs: record_diagnostic(*args, **kwargs),
    task_cancellation_requested=lambda task_id: task_cancellation_requested(task_id),
    write_task_log=lambda task_id, stream, text: write_task_log(task_id, stream, text),
    update_task=lambda task_id, **fields: update_task(task_id, **fields),
    notify_task_outcome=lambda *args, **kwargs: notify_task_outcome(*args, **kwargs),
    close_stopped_session_fn=lambda task_id: close_stopped_session(task_id),
    save_stopped_task_fn=lambda task_id, task: save_stopped_task(task_id, task),
    take_task_sign_in_fn=lambda task_id, default=None: take_task_sign_in(task_id, default),
    task_log_error_text_fn=lambda task_id: task_log_error_text(task_id),
    task_failed_on_sign_in_fn=lambda task_id, *texts: task_failed_on_sign_in(task_id, *texts),
    fail_task_launch_fn=lambda *args, **kwargs: fail_task_launch(*args, **kwargs),
)
close_stopped_session = message_stop_engine.close_stopped_session
save_stopped_task = message_stop_engine.save_stopped_task
request_task_cancellation = message_stop_engine.request_task_cancellation
publish_cancelled_task_outcome = message_stop_engine.publish_cancelled_task_outcome
note_task_sign_in = message_stop_engine.note_task_sign_in
take_task_sign_in = message_stop_engine.take_task_sign_in
task_log_error_text = message_stop_engine.task_log_error_text
task_failed_on_sign_in = message_stop_engine.task_failed_on_sign_in
fail_task_launch = message_stop_engine.fail_task_launch
record_background_start_failure = message_stop_engine.record_background_start_failure
fail_phone_holds_chat = message_stop_engine.fail_phone_holds_chat

# Message exchange preflight, Codex launch, run_task, and background runner lifecycle (message_run.py).
message_run_engine = MessageRun(
    tasks=lambda: tasks,
    lock=lambda: lock,
    running_processes=lambda: running_processes,
    approval_sessions=lambda: approval_sessions,
    active_task_runners=lambda: active_task_runners,
    ha_data=lambda: ha_data,
    ha_docs=lambda: ha_docs,
    helper_tracker=lambda: helper_tracker,
    snapshot_file=lambda: SNAPSHOT_FILE,
    unattended_note=lambda: UNATTENDED_NOTE,
    sandbox_missing_summary=lambda: SANDBOX_MISSING_SUMMARY,
    phone_thread_held=lambda: PHONE_THREAD_HELD,
    sign_in_expired_summary=lambda: SIGN_IN_EXPIRED_SUMMARY,
    working_files=lambda: WORKING_FILES,
    empty_config_check=lambda: EMPTY_CONFIG_CHECK,
    cancelled_exc=lambda: Cancelled,
    launch_refused_exc=lambda: LaunchRefused,
    phone_holds_exc=lambda: PhoneHolds,
    prepared_exchange_cls=lambda: PreparedExchange,
    exchange_end_cls=lambda: ExchangeEnd,
    subprocess_module=lambda: subprocess,
    threading_module=lambda: threading,
    task_cancellation_requested=lambda task_id: task_cancellation_requested(task_id),
    update_task=lambda task_id, **fields: update_task(task_id, **fields),
    utc_now=lambda: utc_now(),
    note_task_sign_in=lambda task_id: note_task_sign_in(task_id),
    start_activity=lambda task_id, turn_id: start_activity(task_id, turn_id),
    get_run_dir=lambda task_id: get_run_dir(task_id),
    start_phase=lambda task_id, phase, text: start_phase(task_id, phase, text),
    create_snapshot=lambda task_id: create_snapshot(task_id),
    finish_phase=lambda *args, **kwargs: finish_phase(*args, **kwargs),
    write_task_log=lambda task_id, stream, text: write_task_log(task_id, stream, text),
    codex_backup_dir=lambda task_dir, sandbox: codex_backup_dir(task_dir, sandbox),
    task_mode_settings=lambda task_id, options=None: task_mode_settings(task_id, options),
    cached_exchange_info=lambda *args, **kwargs: cached_exchange_info(*args, **kwargs),
    page_message=lambda *args, **kwargs: page_message(*args, **kwargs),
    model_pin_error=lambda execution, options: model_pin_error(execution, options),
    latest_execution=lambda task_id, options: latest_execution(task_id, options),
    task_options=lambda task_id: task_options(task_id),
    record_diagnostic=lambda *args, **kwargs: record_diagnostic(*args, **kwargs),
    prepare_chat_files_dir=lambda task_id: prepare_chat_files_dir(task_id),
    permissions_note=lambda settings: permissions_note(settings),
    unattended_run=lambda task: unattended_run(task),
    rules_stamp=lambda text: rules_stamp(text),
    build_page_instructions=lambda: build_page_instructions(),
    check_command=lambda task_id, options: check_command(task_id, options),
    build_app_server_args=lambda: build_app_server_args(),
    sandbox_readiness=lambda: sandbox_readiness(),
    codex_workdir=lambda: codex_workdir(),
    without_remote_control=lambda env: without_remote_control(env),
    codex_env=lambda: codex_env(),
    terminate_and_reap_process=lambda proc: terminate_and_reap_process(proc),
    reader_thread=lambda task_id, stream_name, handle: reader_thread(task_id, stream_name, handle),
    wait_for_exchange=lambda session, timeout, stall_seconds: wait_for_exchange(session, timeout, stall_seconds),
    reap_approval_process=lambda proc: reap_approval_process(proc),
    run_live_exchange=lambda *args, **kwargs: run_live_exchange(*args, **kwargs),
    create_approval_session=lambda *args, **kwargs: create_approval_session(*args, **kwargs),
    read_options=lambda: read_options(),
    image_generation_items=lambda session_id: image_generation_items(session_id),
    fail_task_launch=lambda *args, **kwargs: fail_task_launch(*args, **kwargs),
    fail_phone_holds_chat=lambda task_id, exc: fail_phone_holds_chat(task_id, exc),
    set_activity_base=lambda *args, **kwargs: set_activity_base(*args, **kwargs),
    turn_command=lambda task_id: turn_command(task_id),
    record_exchange_info_read=lambda task_id, revision: record_exchange_info_read(task_id, revision),
    drop_credential_backups=lambda run_dir: drop_credential_backups(run_dir),
    redact=lambda text: redact(text),
    exchange_unattended=lambda task_id: exchange_unattended(task_id),
    task_failed_on_sign_in=lambda task_id, *texts: task_failed_on_sign_in(task_id, *texts),
    clean_choices=lambda value: clean_choices(value),
    collect_generated_images=lambda *args, **kwargs: collect_generated_images(*args, **kwargs),
    no_turn_checks=lambda: no_turn_checks(),
    record_turn_timings=lambda task_id: record_turn_timings(task_id),
    record_successful_sign_in=lambda task_id: record_successful_sign_in(task_id),
    public_check=lambda entry: public_check(entry),
    fire_ha_event=lambda event, data: fire_ha_event(event, data),
    notify_task_outcome=lambda *args, **kwargs: notify_task_outcome(*args, **kwargs),
    refresh_usage_status_async=lambda force=False: refresh_usage_status_async(force=force),
    notify=lambda *args, **kwargs: notify(*args, **kwargs),
    exchange_source=lambda task: exchange_source(task),
    take_task_sign_in=lambda task_id, default=None: take_task_sign_in(task_id, default),
    finish_activity=lambda task_id: finish_activity(task_id),
    remove_run_artifacts=lambda run_dir, names: remove_run_artifacts(run_dir, names),
    start_next_queued=lambda *args, **kwargs: start_next_queued(*args, **kwargs),
    start_host_after_take_back=lambda task_id: start_host_after_take_back(task_id),
    cleanup_backups=lambda: cleanup_backups(),
    full_locked=lambda *args, **kwargs: full_locked(*args, **kwargs),
    active_task_ids_locked=lambda: _active_task_ids_locked(),
    get_task_dir=lambda task_id: get_task_dir(task_id),
    task_turns=lambda task: task_turns(task),
    checkpoint_fn=lambda task_id: checkpoint(task_id),
    begin_exchange_fn=lambda task_id: begin_exchange(task_id),
    record_before_state_fn=lambda task_id, options: record_before_state(task_id, options),
    make_backup_dir_fn=lambda task_id, task_dir, options: make_backup_dir(task_id, task_dir, options),
    reset_final_file_fn=lambda final_file: reset_final_file(final_file),
    write_exchange_message_fn=lambda *args, **kwargs: write_exchange_message(*args, **kwargs),
    check_model_pin_fn=lambda task_id, options: check_model_pin(task_id, options),
    prepare_exchange_fn=lambda *args, **kwargs: prepare_exchange(*args, **kwargs),
    start_launch_fn=lambda task_id: start_launch(task_id),
    start_codex_process_fn=lambda task_id, args: start_codex_process(task_id, args),
    run_process_exchange_fn=lambda *args, **kwargs: run_process_exchange(*args, **kwargs),
    launch_exchange_fn=lambda *args, **kwargs: launch_exchange(*args, **kwargs),
    run_task_fn=lambda *args, **kwargs: run_task(*args, **kwargs),
    publish_safety_block_fn=lambda task_id, turn_id: publish_safety_block(task_id, turn_id),
    run_background_task_fn=lambda *args, **kwargs: _run_background_task(*args, **kwargs),
)
checkpoint = message_run_engine.checkpoint
begin_exchange = message_run_engine.begin_exchange
record_before_state = message_run_engine.record_before_state
make_backup_dir = message_run_engine.make_backup_dir
reset_final_file = message_run_engine.reset_final_file
write_exchange_message = message_run_engine.write_exchange_message
check_model_pin = message_run_engine.check_model_pin
prepare_exchange = message_run_engine.prepare_exchange
start_launch = message_run_engine.start_launch
start_codex_process = message_run_engine.start_codex_process
run_process_exchange = message_run_engine.run_process_exchange
launch_exchange = message_run_engine.launch_exchange
run_task = message_run_engine.run_task
publish_safety_block = message_run_engine.publish_safety_block
_run_background_task = message_run_engine._run_background_task
start_background_task = message_run_engine.start_background_task
open_task = message_run_engine.open_task
open_turn = message_run_engine.open_turn

TURN_ID_RE = task_store.TURN_ID_RE
# Only needed while an exchange runs; exchanges from before 0.1.63 left them behind.
WORKING_FILES = (BASELINE_FILE, "manifest-after.json")
BACKUP_ARTIFACTS = (SNAPSHOT_FILE, BACKUP_DIR, RECOVERY_DIR)
BACKUP_CLEANUP_INTERVAL_SECONDS = 3600
CHAT_RETENTION_INTERVAL_SECONDS = 3600
# When the last deletion pass ran and, during a wait after a long stop, the time before which no chat is deleted.
RETENTION_TIMES_NAME = "chat_retention.json"
backup_cleanup_lock = threading.Lock()

# Backup and chat retention rules and background cleanup loops (data_keeping.py).
data_keeping_engine = DataKeeping(
    data_root=lambda: DATA_ROOT,
    task_root=lambda: task_root(),
    tasks=lambda: tasks,
    lock=lambda: lock,
    backup_cleanup_lock=lambda: backup_cleanup_lock,
    task_id_re=lambda: TASK_ID_RE,
    turn_id_re=lambda: TURN_ID_RE,
    working_files=lambda: WORKING_FILES,
    backup_artifacts=lambda: BACKUP_ARTIFACTS,
    retention_times_name=lambda: RETENTION_TIMES_NAME,
    backup_cleanup_interval_seconds=lambda: BACKUP_CLEANUP_INTERVAL_SECONDS,
    attachment_cleanup_interval_seconds=lambda: ATTACHMENT_CLEANUP_INTERVAL_SECONDS,
    time_module=lambda: time,
    read_options=lambda: read_options(),
    redact=lambda text: redact(text),
    backup_retention_days=lambda: backup_retention_days(),
    active_task_ids_locked=lambda: _active_task_ids_locked(),
    drop_credential_backups=lambda run_dir: drop_credential_backups(run_dir),
    get_task_dir=lambda task_id: get_task_dir(task_id),
    schedule_service=lambda: schedule_service,
    cleanup_attachments=lambda: cleanup_attachments(),
    timestamp_seconds_fn=lambda value: timestamp_seconds(value),
    ended_before_fn=lambda record, cutoff: ended_before(record, cutoff),
    remove_run_artifacts_fn=lambda run_dir, names: remove_run_artifacts(run_dir, names),
    cleanup_backups_fn=lambda: cleanup_backups(),
)
remove_run_artifacts = data_keeping_engine.remove_run_artifacts
timestamp_seconds = data_keeping_engine.timestamp_seconds
ended_before = data_keeping_engine.ended_before
cleanup_backups = data_keeping_engine.cleanup_backups
chat_retention_days = data_keeping_engine.chat_retention_days
scheduled_chat_activity = data_keeping_engine.scheduled_chat_activity
retention_times = data_keeping_engine.retention_times
attachment_cleanup_loop = data_keeping_engine.attachment_cleanup_loop
backup_cleanup_loop = data_keeping_engine.backup_cleanup_loop


# Message queue persistence, scheduling/dispatch, and chat-retention deletion loop (message_queue.py).
message_queue_engine = MessageQueue(
    tasks=lambda: tasks,
    lock=lambda: lock,
    store=lambda: store,
    message_queue=lambda: message_queue,
    active_task_runners=lambda: active_task_runners,
    shared_handoff=lambda: shared_handoff,
    data_root=lambda: DATA_ROOT,
    attachments_root=lambda: ATTACHMENTS_ROOT,
    message_queue_file=lambda: MESSAGE_QUEUE_FILE,
    task_id_re=lambda: TASK_ID_RE,
    attachment_id_re=lambda: ATTACHMENT_ID_RE,
    retention_times_name=lambda: RETENTION_TIMES_NAME,
    chat_retention_interval_seconds=lambda: CHAT_RETENTION_INTERVAL_SECONDS,
    queue_max_messages=lambda: QUEUE_MAX_MESSAGES,
    in_queue_status=lambda: IN_QUEUE_STATUS,
    default_chat_settings=lambda: DEFAULT_CHAT_SETTINGS,
    command_steps=lambda: COMMAND_STEPS,
    session_unavailable=lambda: SESSION_UNAVAILABLE,
    shutil_module=lambda: shutil,
    time_module=lambda: time,
    scheduled_chat_activity=lambda: scheduled_chat_activity(),
    chat_retention_days=lambda: chat_retention_days(),
    retention_times=lambda: retention_times(),
    active_task_ids_locked=lambda: _active_task_ids_locked(),
    task_waits_on_owner=lambda task: task_waits_on_owner(task),
    save_task_index=lambda: save_task_index(),
    delete_chat=lambda *args, **kwargs: delete_chat(*args, **kwargs),
    atomic_json_write=lambda path, data: atomic_json_write(path, data),
    redact=lambda text: redact(text),
    get_task_dir=lambda task_id: get_task_dir(task_id),
    upload_dir=lambda task_id, turn_id: upload_dir(task_id, turn_id),
    utc_now=lambda: utc_now(),
    store_uploads=lambda task_id, turn_id, uploads: store_uploads(task_id, turn_id, uploads),
    working_chats_locked=lambda: working_chats_locked(),
    new_turn=lambda message: new_turn(message),
    parse_permission_mode=lambda *args, **kwargs: parse_permission_mode(*args, **kwargs),
    resolve_chat_settings=lambda settings, options: resolve_chat_settings(settings, options),
    read_options=lambda: read_options(),
    open_task=lambda task_id, title, prompt, settings, turn: open_task(task_id, title, prompt, settings, turn),
    open_turn=lambda task_id, task, turn, settings: open_turn(task_id, task, turn, settings),
    start_background_task=lambda *args, **kwargs: start_background_task(*args, **kwargs),
    session_available=lambda session_id: session_available(session_id),
    check_host_restart=lambda: check_host_restart(),
    full_locked=lambda *args, **kwargs: full_locked(*args, **kwargs),
    record_background_start_failure=lambda task_id, exc: record_background_start_failure(task_id, exc),
    delete_expired_chats_fn=lambda *args, **kwargs: delete_expired_chats(*args, **kwargs),
    save_message_queue_fn=lambda: save_message_queue(),
    held_by_question_fn=lambda entry: held_by_question(entry),
    next_ready_locked_fn=lambda: next_ready_locked(),
    discard_queued_files_fn=lambda entry: discard_queued_files(entry),
    sync_message_queue_fn=lambda: sync_message_queue(),
    start_queued_message_fn=lambda entry: start_queued_message(entry),
    start_next_queued_fn=lambda *args, **kwargs: start_next_queued(*args, **kwargs),
)
delete_expired_chats = message_queue_engine.delete_expired_chats
chat_retention_loop = message_queue_engine.chat_retention_loop
save_message_queue = message_queue_engine.save_message_queue
load_message_queue = message_queue_engine.load_message_queue
held_by_question = message_queue_engine.held_by_question
next_ready_locked = message_queue_engine.next_ready_locked
message_ready_locked = message_queue_engine.message_ready_locked
take_back_messages = message_queue_engine.take_back_messages
queue_payload_locked = message_queue_engine.queue_payload_locked
find_queued_attachment = message_queue_engine.find_queued_attachment
discard_queued_files = message_queue_engine.discard_queued_files
enqueue_message = message_queue_engine.enqueue_message
sync_message_queue = message_queue_engine.sync_message_queue
start_queued_message = message_queue_engine.start_queued_message
start_next_queued = message_queue_engine.start_next_queued


SCHEDULING_MARKUP = re.compile(r"[ \t]*<!-- scheduling:begin -->.*?<!-- scheduling:end -->[ \t]*\n?", re.DOTALL)
# The mailbox is gone. The integration's unread-mail sensor still reads this key from /status, so it stays as
# "not available" (the sensor then shows unknown) until the integration drops the sensor.
MAILBOX_GONE = {'available': False, 'unread': {'lead': None, 'owner': None}}
DELETE_STATUS_CODES = {"missing": 404, "active": 409, "failed": 500}
# The names the chat page uses: studio.js for the permission modes, chat-core.js for the levels it does not just
# capitalize, index.html for the two usage windows.
PERMISSION_NAMES = {"default": "Ask for approval", "auto-review": "Approve for me", "read-only": "Read only",
                    "full-access": "Full access"}
EFFORT_NAMES = {"xhigh": "Extra High"}
USAGE_WINDOW_NAMES = (("five_hour", "5h"), ("weekly", "7d"))
# The stop of one helper, which is another thing than the whole-chat Stop above: this one names one child run, and the
# chat's status, its pending approvals, its queue, its parent turn, its other helpers and the other chats go on. The
# press names the run by the revision of its row, so a press that arrives after the helper moved on is stale, and a
# second press of the same run is refused while one waits.
HELPER_STOP_MISSING = "This helper is no longer part of this conversation."
HELPER_STOP_IDLE = "This helper has no turn running now."
HELPER_STOP_GONE = "This helper's connection is gone. Send a new message."
HELPER_STOP_STALE = "This helper is working on something else now. Reload this chat to stop it."
HELPER_STOP_PENDING = "This helper is already being stopped."
HELPER_STOP_TRY_AGAIN = "The stop did not reach Codex. Try again."
HELPER_STOP_REFUSALS = {helper_activity.STOP_MISSING: HELPER_STOP_MISSING,
                        helper_activity.STOP_IDLE: HELPER_STOP_IDLE,
                        helper_activity.STOP_STALE: HELPER_STOP_STALE,
                        helper_activity.STOP_PENDING: HELPER_STOP_PENDING}
ADMIN_CACHE_SECONDS = 60
# Home Assistant user IDs confirmed as active administrators, with when, on the monotonic clock.
admin_cache: dict[str, tuple[float, dict[str, str]]] = {}
admin_cache_lock = threading.Lock()
REMOTE_NEEDS_WRITE = ('Remote Control does not run while the app option "Sandbox mode" is read-only. To use it, set the '
                      "option to workspace-write on the app's Configuration tab and restart the app.")
REMOTE_CHAT_TOOLS = ("A chat from the ChatGPT app works on files and runs commands. When the option Enable Home "
                     "Assistant MCP is on, it also has the Home Assistant tools: reads run, and each write asks in the "
                     "app; no Core API token is needed.")
SUPERVISOR_SELF_URL = "http://supervisor/addons/self"
# A Supervisor slug: the repository's prefix, an underscore, then the app's own slug.
ADDON_SLUG_RE = re.compile(r"[a-z0-9_]{1,64}")
_addon_slug: str | None = None
# The chats whose Take back is under way: the host stays down until the last of them has its answer.
taken_back: set[str] = set()
# Said when the switch could not be saved off, or Codex's requirements could not be written back to the shipped copy.
FULL_ACCESS_STILL_ALLOWED = ("Could not turn Full access off completely. Chats on this page run in Ask for "
                             "approval, but the ChatGPT app can still use Full access. Restart the app to turn it off.")
_schedule_timezone_cache = {'name': None, 'until': 0.0}
_schedule_timezone_lock = threading.Lock()


def _get_addon_slug() -> str | None:
    return _addon_slug


def _set_addon_slug(slug: str | None) -> None:
    global _addon_slug
    _addon_slug = slug



# Worker status, diagnostics, workspace instructions, auth, and update routes (routes_worker.py).
worker_routes_engine = WorkerRoutes(
    require_auth=lambda: require_auth,
    web_root=lambda: WEB_ROOT,
    scheduling_markup=lambda: SCHEDULING_MARKUP,
    integration_manifest_path=lambda: INTEGRATION_MANIFEST_PATH,
    min_integration_version=lambda: MIN_INTEGRATION_VERSION,
    integration_contact_seconds=lambda: INTEGRATION_CONTACT_SECONDS,
    integration_state=lambda: integration_state,
    mailbox_gone=lambda: MAILBOX_GONE,
    agents_path=lambda: AGENTS_PATH,
    starter_agents_path=lambda: STARTER_AGENTS_PATH,
    supervisor_self_url=lambda: SUPERVISOR_SELF_URL,
    addon_slug_re=lambda: ADDON_SLUG_RE,
    get_addon_slug=_get_addon_slug,
    set_addon_slug=_set_addon_slug,
    tasks=lambda: tasks,
    lock=lambda: lock,
    message_queue=lambda: message_queue,
    auth_state=lambda: auth_state,
    auth_lock=lambda: auth_lock,
    account_access=lambda: account_access,
    ha_docs=lambda: ha_docs,
    github_service=lambda: github_service,
    interaction_logs=lambda: interaction_logs,
    time_module=lambda: time,
    requests_module=lambda: requests,
    api_token=lambda: api_token(),
    ha_token=lambda: ha_token(),
    read_options=lambda: read_options(),
    is_ingress_request=lambda: is_ingress_request(),
    ingress_admin=lambda *args: ingress_admin(*args),
    record_diagnostic=lambda *args, **kwargs: record_diagnostic(*args, **kwargs),
    codex_version_status=lambda: codex_version_status(),
    sandbox_readiness=lambda: sandbox_readiness(),
    codex_binary_path=lambda: codex_binary_path(),
    codex_login_status=lambda: codex_login_status(),
    auth_status_payload=lambda: auth_status_payload(),
    task_root=lambda: task_root(),
    refresh_usage_status_async=lambda force=False: refresh_usage_status_async(force=force),
    public_check=lambda entry: public_check(entry),
    working_chats_locked=lambda: working_chats_locked(),
    model_pin=lambda options: model_pin(options),
    usage_status_payload=lambda: usage_status_payload(),
    remote_control_summary=lambda: remote_control_summary(),
    full_access_payload=lambda: full_access_payload(),
    read_agents_file=lambda: read_agents_file(),
    builtin_instructions=lambda: builtin_instructions(),
    legacy_agents_notice=lambda: legacy_agents_notice(),
    write_agents_file=lambda content: write_agents_file(content),
    active_task_id=lambda: active_task_id(),
    start_codex_login_flow=lambda force=False: start_codex_login_flow(force),
    cancel_codex_login=lambda: cancel_codex_login(),
    login_qr_svg=lambda url: login_qr_svg(url),
    logout_codex=lambda: logout_codex(),
    version_tuple_fn=lambda value: version_tuple(value),
    installed_integration_version_fn=lambda: installed_integration_version(),
    integration_status_fn=lambda: integration_status(),
    render_index_fn=lambda: render_index(),
    addon_slug_fn=lambda: addon_slug(),
)
version_tuple = worker_routes_engine.version_tuple
installed_integration_version = worker_routes_engine.installed_integration_version
integration_status = worker_routes_engine.integration_status
render_index = worker_routes_engine.render_index
index = worker_routes_engine.index
health = worker_routes_engine.health
status = worker_routes_engine.status
apply_interaction_limit = worker_routes_engine.apply_interaction_limit
get_diagnostic_settings = worker_routes_engine.get_diagnostic_settings
export_interaction_logs = worker_routes_engine.export_interaction_logs
get_agents = worker_routes_engine.get_agents
get_starter_agents = worker_routes_engine.get_starter_agents
save_agents = worker_routes_engine.save_agents
start_auth = worker_routes_engine.start_auth
get_auth_status = worker_routes_engine.get_auth_status
cancel_auth = worker_routes_engine.cancel_auth
auth_qr = worker_routes_engine.auth_qr
logout_auth = worker_routes_engine.logout_auth
addon_slug = worker_routes_engine.addon_slug
addon_configuration = worker_routes_engine.addon_configuration
get_update_status = worker_routes_engine.get_update_status
worker_routes_engine.register(app)

# Non-route helpers for chats, status cards, stored activity, helper stop, and continue/reply (routes_chats_parts.py).
chat_routes_parts_engine = ChatRoutesParts(
    tasks=lambda: tasks,
    lock=lambda: lock,
    active_task_runners=lambda: active_task_runners,
    message_queue=lambda: message_queue,
    task_activity=lambda: task_activity,
    helper_tracker=lambda: helper_tracker,
    live_codex=lambda: live_codex,
    shared_handoff=lambda: shared_handoff,
    attachments_root=lambda: ATTACHMENTS_ROOT,
    agents_path=lambda: AGENTS_PATH,
    default_chat_settings=lambda: DEFAULT_CHAT_SETTINGS,
    continuable_statuses=lambda: CONTINUABLE_STATUSES,
    retired_chat_models=lambda: RETIRED_CHAT_MODELS,
    chat_models_const=lambda: CHAT_MODELS,
    permission_names=lambda: PERMISSION_NAMES,
    effort_names=lambda: EFFORT_NAMES,
    usage_window_names=lambda: USAGE_WINDOW_NAMES,
    usage_unavailable=lambda: USAGE_UNAVAILABLE,
    question_not_waiting=lambda: QUESTION_NOT_WAITING,
    session_unavailable=lambda: SESSION_UNAVAILABLE,
    review_read_only=lambda: REVIEW_READ_ONLY,
    helper_stop_missing=lambda: HELPER_STOP_MISSING,
    helper_stop_idle=lambda: HELPER_STOP_IDLE,
    helper_stop_gone=lambda: HELPER_STOP_GONE,
    helper_stop_refusals=lambda: HELPER_STOP_REFUSALS,
    helper_stop_try_again=lambda: HELPER_STOP_TRY_AGAIN,
    shutil_module=lambda: shutil,
    active_task_ids_locked=lambda: _active_task_ids_locked(),
    get_task_dir=lambda task_id: get_task_dir(task_id),
    save_task_index=lambda: save_task_index(),
    task_waits_on_owner=lambda task: task_waits_on_owner(task),
    dismiss_wait_notice_async=lambda task_id: dismiss_wait_notice_async(task_id),
    queue_payload_locked=lambda task_id=None: queue_payload_locked(task_id),
    sync_message_queue=lambda: sync_message_queue(),
    clear_exchange_info_cache=lambda task_id: clear_exchange_info_cache(task_id),
    remove_session_files=lambda session_id: remove_session_files(session_id),
    usage_status_payload=lambda: usage_status_payload(),
    resolve_chat_settings=lambda settings, options: resolve_chat_settings(settings, options),
    current_chat_settings=lambda settings: current_chat_settings(settings),
    default_model=lambda options: default_model(options),
    chat_models=lambda: chat_models(),
    run_fast=lambda fast, model_fast_val: run_fast(fast, model_fast_val),
    model_fast=lambda model: model_fast(model),
    read_options=lambda: read_options(),
    parse_permission_mode=lambda *args, **kwargs: parse_permission_mode(*args, **kwargs),
    codex_workdir=lambda: codex_workdir(),
    load_stored_activity=lambda task_id, turn_id: load_stored_activity(task_id, turn_id),
    parse_command=lambda payload: parse_command(payload),
    check_host_restart=lambda: check_host_restart(),
    session_available=lambda session_id: session_available(session_id),
    full_locked=lambda *args, **kwargs: full_locked(*args, **kwargs),
    message_ready_locked=lambda: message_ready_locked(),
    working_chats_locked=lambda: working_chats_locked(),
    held_by_question=lambda entry: held_by_question(entry),
    parse_chat_settings=lambda *args, **kwargs: parse_chat_settings(*args, **kwargs),
    parse_uploads=lambda payload: parse_uploads(payload),
    enqueue_message=lambda *args, **kwargs: enqueue_message(*args, **kwargs),
    new_turn=lambda message: new_turn(message),
    store_uploads=lambda task_id, turn_id, uploads: store_uploads(task_id, turn_id, uploads),
    redact=lambda text: redact(text),
    upload_dir=lambda task_id, turn_id: upload_dir(task_id, turn_id),
    start_next_queued=lambda *args, **kwargs: start_next_queued(*args, **kwargs),
    open_turn=lambda task_id, task, turn, settings: open_turn(task_id, task, turn, settings),
    record_background_start_failure=lambda task_id, exc: record_background_start_failure(task_id, exc),
    start_background_task=lambda *args, **kwargs: start_background_task(*args, **kwargs),
    context_fill_text_fn=lambda usage: context_fill_text(usage),
    plan_usage_text_fn=lambda: plan_usage_text(),
    model_rows_fn=lambda task, options: model_rows(task, options),
    child_turn_now_fn=lambda connection, chat_id, child_id: child_turn_now(connection, chat_id, child_id),
)
delete_chat = chat_routes_parts_engine.delete_chat
context_fill_text = chat_routes_parts_engine.context_fill_text
plan_usage_text = chat_routes_parts_engine.plan_usage_text
model_rows = chat_routes_parts_engine.model_rows
status_card_rows = chat_routes_parts_engine.status_card_rows
stored_activity_payload = chat_routes_parts_engine.stored_activity_payload
child_turn_now = chat_routes_parts_engine.child_turn_now
stop_one_helper = chat_routes_parts_engine.stop_one_helper
continue_task_request = chat_routes_parts_engine.continue_task_request

# Chat, task, file, share, helper-stop, approval, and queue routes (routes_chats.py).
chat_routes_engine = ChatRoutes(
    require_auth=lambda: require_auth,
    tasks=lambda: tasks,
    lock=lambda: lock,
    active_task_runners=lambda: active_task_runners,
    approval_sessions=lambda: approval_sessions,
    message_queue=lambda: message_queue,
    task_activity=lambda: task_activity,
    helper_tracker=lambda: helper_tracker,
    live_codex=lambda: live_codex,
    shared_handoff=lambda: shared_handoff,
    attachments_root=lambda: ATTACHMENTS_ROOT,
    default_chat_settings=lambda: DEFAULT_CHAT_SETTINGS,
    task_statuses=lambda: TASK_STATUSES,
    task_orders=lambda: TASK_ORDERS,
    in_queue_status=lambda: IN_QUEUE_STATUS,
    queued_message_gone=lambda: QUEUED_MESSAGE_GONE,
    mode_waits_for_host=lambda: MODE_WAITS_FOR_HOST,
    mode_not_applied=lambda: MODE_NOT_APPLIED,
    nothing_to_shorten=lambda: NOTHING_TO_SHORTEN,
    delete_status_codes=lambda: DELETE_STATUS_CODES,
    task_id_re=lambda: TASK_ID_RE,
    turn_id_re=lambda: TURN_ID_RE,
    attachment_id_re=lambda: ATTACHMENT_ID_RE,
    log_tail_bytes=lambda: LOG_TAIL_BYTES,
    share_max_lines=lambda: SHARE_MAX_LINES,
    attachment_max_bytes=lambda: ATTACHMENT_MAX_BYTES,
    attachment_removed_message=lambda: ATTACHMENT_REMOVED_MESSAGE,
    decisions=lambda: DECISIONS,
    approval_gone=lambda: APPROVAL_GONE,
    model_list_as_is=lambda: model_list_as_is,
    os_module=lambda: os,
    shutil_module=lambda: shutil,
    time_module=lambda: time,
    reap_approval_process=lambda proc: reap_approval_process(proc),
    terminate_and_reap_process=lambda proc: terminate_and_reap_process(proc),
    retention_context=lambda: retention_context(),
    is_ingress_request=lambda: is_ingress_request(),
    task_payload=lambda *args, **kwargs: task_payload(*args, **kwargs),
    working_chats_locked=lambda: working_chats_locked(),
    queue_payload_locked=lambda *args, **kwargs: queue_payload_locked(*args, **kwargs),
    read_options=lambda: read_options(),
    model_pin=lambda options: model_pin(options),
    resolve_chat_settings=lambda settings, options: resolve_chat_settings(settings, options),
    default_model=lambda options: default_model(options),
    default_effort=lambda options, model_id, efforts: default_effort(options, model_id, efforts),
    chat_models=lambda: chat_models(),
    model_efforts=lambda model_id: model_efforts(model_id),
    model_fast=lambda model_id: model_fast(model_id),
    live_models=lambda: live_models(),
    backup_retention_days=lambda options: backup_retention_days(options),
    new_chat_settings=lambda options: new_chat_settings(options),
    new_chat_permission_mode=lambda: new_chat_permission_mode(),
    parse_chat_settings=lambda *args, **kwargs: parse_chat_settings(*args, **kwargs),
    parse_permission_mode=lambda *args, **kwargs: parse_permission_mode(*args, **kwargs),
    remember_chat_settings=lambda *args, **kwargs: remember_chat_settings(*args, **kwargs),
    active_task_ids_locked=lambda: _active_task_ids_locked(),
    turn_policy=lambda task_id, mode: turn_policy(task_id, mode),
    thread_load_params=lambda mode: thread_load_params(mode),
    get_task_dir=lambda task_id: get_task_dir(task_id),
    save_task_index=lambda: save_task_index(),
    save_task_fields=lambda *args, **kwargs: save_task_fields(*args, **kwargs),
    normalize_title=lambda title: normalize_title(title),
    delete_chat=lambda *args, **kwargs: delete_chat(*args, **kwargs),
    parse_command=lambda payload: parse_command(payload),
    parse_uploads=lambda payload: parse_uploads(payload),
    new_turn=lambda prompt: new_turn(prompt),
    check_host_restart=lambda: check_host_restart(),
    full_locked=lambda *args, **kwargs: full_locked(*args, **kwargs),
    message_ready_locked=lambda: message_ready_locked(),
    enqueue_message=lambda *args, **kwargs: enqueue_message(*args, **kwargs),
    store_uploads=lambda task_id, turn_id, uploads: store_uploads(task_id, turn_id, uploads),
    redact=lambda text: redact(text),
    upload_dir=lambda task_id, turn_id: upload_dir(task_id, turn_id),
    start_next_queued=lambda *args, **kwargs: start_next_queued(*args, **kwargs),
    open_task=lambda task_id, title, prompt, settings, turn: open_task(task_id, title, prompt, settings, turn),
    start_background_task=lambda *args, **kwargs: start_background_task(*args, **kwargs),
    record_background_start_failure=lambda task_id, exc: record_background_start_failure(task_id, exc),
    chat_files=lambda task_id: chat_files(task_id),
    status_card_rows=lambda task: status_card_rows(task),
    open_chat_file=lambda task_id, relative: open_chat_file(task_id, relative),
    activity_payload_locked=lambda record, after: activity_payload_locked(record, after),
    stored_activity_payload=lambda task_id, turn_id, after: stored_activity_payload(task_id, turn_id, after),
    public_activity_step=lambda step: public_activity_step(step),
    load_stored_activity=lambda task_id, turn_id: load_stored_activity(task_id, turn_id),
    share_redact=lambda text: share_redact(text),
    share_transcript=lambda title, turns, steps_by_turn: share_transcript(title, turns, steps_by_turn),
    find_attachment=lambda task, attachment_id: find_attachment(task, attachment_id),
    find_queued_attachment=lambda task_id, attachment_id: find_queued_attachment(task_id, attachment_id),
    attachment_base=lambda task_id, attachment: attachment_base(task_id, attachment),
    sniff_image=lambda head: sniff_image(head),
    file_hash=lambda path: file_hash(path),
    request_task_cancellation=lambda task_id: request_task_cancellation(task_id),
    take_back_messages=lambda task_id: take_back_messages(task_id),
    drop_credential_backups=lambda run_dir: drop_credential_backups(run_dir),
    get_run_dir=lambda task_id: get_run_dir(task_id),
    write_task_log=lambda task_id, stream, text: write_task_log(task_id, stream, text),
    publish_cancelled_task_outcome=lambda task_id, rc: publish_cancelled_task_outcome(task_id, rc),
    stop_one_helper=lambda task_id, child_id, revision: stop_one_helper(task_id, child_id, revision),
    ingress_admin=lambda *args: ingress_admin(*args),
    continue_task_request=lambda *args, **kwargs: continue_task_request(*args, **kwargs),
    utc_now=lambda: utc_now(),
    save_message_queue=lambda: save_message_queue(),
    discard_queued_files=lambda entry: discard_queued_files(entry),
)
list_tasks = chat_routes_engine.list_tasks
chat_options = chat_routes_engine.chat_options
save_new_chat_settings = chat_routes_engine.save_new_chat_settings
save_chat_settings = chat_routes_engine.save_chat_settings
archive_task = chat_routes_engine.archive_task
pin_task = chat_routes_engine.pin_task
read_task = chat_routes_engine.read_task
rename_task = chat_routes_engine.rename_task
delete_task = chat_routes_engine.delete_task
create_task = chat_routes_engine.create_task
get_task = chat_routes_engine.get_task
get_status_card = chat_routes_engine.get_status_card
get_chat_file = chat_routes_engine.get_chat_file
get_log = chat_routes_engine.get_log
get_activity = chat_routes_engine.get_activity
share_task = chat_routes_engine.share_task
get_attachment = chat_routes_engine.get_attachment
cancel_task = chat_routes_engine.cancel_task
stop_helper = chat_routes_engine.stop_helper
decide_approval = chat_routes_engine.decide_approval
reply_task = chat_routes_engine.reply_task
continue_task = chat_routes_engine.continue_task
list_queue = chat_routes_engine.list_queue
edit_queued_message = chat_routes_engine.edit_queued_message
delete_queued_message = chat_routes_engine.delete_queued_message
chat_routes_engine.register(app)

# Remote Control, take-back, Full access, schedule timezone, and terminal launch routes/helpers (routes_control.py).
control_routes_engine = ControlRoutes(
    require_auth=lambda: require_auth,
    require_ingress=lambda: require_ingress,
    codex_binary=lambda: CODEX_BINARY,
    codex_home=lambda: CODEX_HOME,
    config_root=lambda: CONFIG_ROOT,
    data_root=lambda: DATA_ROOT,
    options_path=lambda: OPTIONS_PATH,
    supervisor_self_url=lambda: SUPERVISOR_SELF_URL,
    remote_needs_write=lambda: REMOTE_NEEDS_WRITE,
    remote_chat_tools=lambda: REMOTE_CHAT_TOOLS,
    phone_not_stopped=lambda: PHONE_NOT_STOPPED,
    full_access_still_allowed=lambda: FULL_ACCESS_STILL_ALLOWED,
    restart_poll_seconds=lambda: RESTART_POLL_SECONDS,
    turn_result_fields=lambda: TURN_RESULT_FIELDS,
    default_chat_settings=lambda: DEFAULT_CHAT_SETTINGS,
    tasks=lambda: tasks,
    lock=lambda: lock,
    active_task_runners=lambda: active_task_runners,
    running_processes=lambda: running_processes,
    message_queue=lambda: message_queue,
    taken_back=lambda: taken_back,
    working_folder_choice=lambda: working_folder_choice,
    remote_control_supervisor=lambda: remote_control_supervisor,
    full_access=lambda: full_access,
    live_codex=lambda: live_codex,
    set_live_codex=_set_live_codex,
    shared_handoff=lambda: shared_handoff,
    set_shared_handoff=_set_shared_handoff,
    shared_handoff_error=lambda: shared_handoff_error,
    schedule_timezone_cache=lambda: _schedule_timezone_cache,
    schedule_timezone_lock=lambda: _schedule_timezone_lock,
    os_module=lambda: os,
    requests_module=lambda: requests,
    socket_module=lambda: socket,
    time_module=lambda: time,
    task_writable_roots=lambda: task_writable_roots(),
    codex_env=lambda: codex_env(),
    read_options=lambda: read_options(),
    codex_login_status=lambda: codex_login_status(),
    codex_workdir=lambda: codex_workdir(),
    codex_workdir_fn=lambda: codex_workdir,
    make_chosen_folder_fn=lambda: make_chosen_folder,
    write_host_inputs=lambda: write_host_inputs(),
    begin_shared_handoff=lambda *args, **kwargs: begin_shared_handoff(*args, **kwargs),
    hold_for_remote_stop=lambda: hold_for_remote_stop(),
    finish_shared_host=lambda confirmed: finish_shared_host(confirmed),
    is_ingress_request=lambda: is_ingress_request(),
    ingress_admin=lambda *args: ingress_admin(*args),
    ha_token=lambda: ha_token(),
    host_state=lambda: host_state(),
    release_live_chat=lambda task_id: release_live_chat(task_id),
    remote_control_allowed=lambda: remote_control_allowed(),
    start_next_queued=lambda *args, **kwargs: start_next_queued(*args, **kwargs),
    task_turns=lambda task: task_turns(task),
    open_turn=lambda task_id, task, turn, settings: open_turn(task_id, task, turn, settings),
    new_turn=lambda prompt: new_turn(prompt),
    start_background_task=lambda *args, **kwargs: start_background_task(*args, **kwargs),
    full_locked=lambda *args, **kwargs: full_locked(*args, **kwargs),
    make_live_codex=lambda *args, **kwargs: make_live_codex(*args, **kwargs),
    record_background_start_failure=lambda task_id, exc: record_background_start_failure(task_id, exc),
    get_task_dir=lambda task_id: get_task_dir(task_id),
    save_task_index=lambda: save_task_index(),
    save_message_queue=lambda: save_message_queue(),
    joined_host=lambda: _joined_host(),
    close_shared_line=lambda: close_shared_line(),
    relay_writable_roots_fn=lambda: relay_writable_roots(),
    relay_writable_roots_args_fn=lambda: relay_writable_roots_args(),
    remote_host_env_fn=lambda: remote_host_env(),
    house_zone_fn=lambda: house_zone(),
    remote_control_refusal_fn=lambda: remote_control_refusal(),
    save_remote_control_name_fn=lambda value: save_remote_control_name(value),
    write_local_option_fn=lambda key, value: write_local_option(key, value),
    rename_remote_control_fn=lambda: rename_remote_control(),
    start_host_after_take_back_fn=lambda task_id: start_host_after_take_back(task_id),
    send_held_message_fn=lambda task_id: send_held_message(task_id),
    full_access_payload_fn=lambda: full_access_payload(),
    return_full_access_chats_to_default_fn=lambda: return_full_access_chats_to_default(),
    turn_full_access_off_after_failure_fn=lambda changed_by: turn_full_access_off_after_failure(changed_by),
    restart_remote_control_fn=lambda *args, **kwargs: restart_remote_control(*args, **kwargs),
    await_host_restart_fn=lambda: await_host_restart,
    host_listens_fn=lambda: host_listens(),
    host_works_fn=lambda: host_works(),
    restart_host_when_idle_fn=lambda *args, **kwargs: restart_host_when_idle(*args, **kwargs),
    schedule_timezone_fn=lambda: schedule_timezone(),
)
relay_writable_roots = control_routes_engine.relay_writable_roots
relay_writable_roots_args = control_routes_engine.relay_writable_roots_args
remote_host_env = control_routes_engine.remote_host_env
house_zone = control_routes_engine.house_zone
make_remote_host = control_routes_engine.make_remote_host
remote_control_supervisor = make_remote_host()
remote_control_refusal = control_routes_engine.remote_control_refusal
resume_remote_control = control_routes_engine.resume_remote_control
stop_remote_control_for_sign_out = control_routes_engine.stop_remote_control_for_sign_out
remote_control_summary = control_routes_engine.remote_control_summary
get_remote_control = control_routes_engine.get_remote_control
save_remote_control_name = control_routes_engine.save_remote_control_name
write_local_option = control_routes_engine.write_local_option
rename_remote_control = control_routes_engine.rename_remote_control
change_remote_control = control_routes_engine.change_remote_control
start_host_after_take_back = control_routes_engine.start_host_after_take_back
send_held_message = control_routes_engine.send_held_message
take_back_chat = control_routes_engine.take_back_chat
full_access_payload = control_routes_engine.full_access_payload
return_full_access_chats_to_default = control_routes_engine.return_full_access_chats_to_default
get_full_access = control_routes_engine.get_full_access
change_full_access = control_routes_engine.change_full_access
turn_full_access_off_after_failure = control_routes_engine.turn_full_access_off_after_failure
restart_remote_control = control_routes_engine.restart_remote_control
await_host_restart = control_routes_engine.await_host_restart
host_listens = control_routes_engine.host_listens
host_works = control_routes_engine.host_works
restart_host_when_idle = control_routes_engine.restart_host_when_idle
schedule_timezone = control_routes_engine.schedule_timezone
terminal_launch = control_routes_engine.terminal_launch
control_routes_engine.register(app)


# The worker's data tool. It takes the chat store and the functions it uses, by name, and is built here because
# those functions are defined above.
ha_data = HomeAssistantData(store, DATA_ROOT / "ha-data", ha_token=ha_token, api_token=api_token,
                            read_options=read_options, redact=redact, diagnostics=diagnostics)


# The worker's local copy of the Home Assistant documentation. It takes the two folders it works in and the
# functions it uses, by name, and is built here for the same reason as the data tool above.
ha_docs = HomeAssistantDocs(DATA_ROOT / "ha-docs", CONFIG_ROOT / ".HA_VERSION", read_options=read_options,
                            codex_env=codex_env, redact=redact, diagnostic_error=_diagnostic_error)


schedule_service = schedule_api.register(schedule_api.ScheduleWorker(
    app=app, store=store, message_queue=message_queue, ha_data=ha_data,
    CONTINUABLE_STATUSES=CONTINUABLE_STATUSES, DEFAULT_CHAT_SETTINGS=DEFAULT_CHAT_SETTINGS, data_root=lambda: DATA_ROOT,
    full_locked=full_locked, message_ready_locked=message_ready_locked, delete_chat=delete_chat,
    ingress_admin=ingress_admin, new_turn=new_turn, open_task=open_task, open_turn=open_turn, parse_chat_settings=parse_chat_settings,
    read_options=read_options, record_background_start_failure=record_background_start_failure, redact=redact,
    session_available=session_available, require_auth=require_auth, resolve_chat_settings=resolve_chat_settings,
    schedule_timezone=schedule_timezone, start_background_task=start_background_task,
    unattended_run=unattended_run, update_task=update_task,
))


# What the GitHub routes use of the worker, by name.
github_page = github_access.WorkerPage(
    app=app, require_auth=require_auth, require_ingress=require_ingress, ingress_admin=ingress_admin,
    login_qr_svg=login_qr_svg, active_task_id=active_task_id,
)
github_service = github_access.register(github_page, github_access.GitHubService(
    lambda: DATA_ROOT / "github",
    client_id=lambda: str(read_options().get("github_client_id") or ""),
    fire_event=lambda event, data: fire_ha_event(event, data),
    notify=lambda title, message: notify(title, message, notification_id="codex_cli_github"),
    find_task=lambda thread_id: github_access.find_task_by_thread(ha_data, thread_id),
    # The mode cannot change while a turn runs (save_chat_settings), so this is the running turn's.
    may_write=lambda task_id: task_mode_settings(task_id)["sandbox"] != "read-only",
))


terminal = terminal_door.Terminal(TERMINAL_FOLDER, terminal_launch)
app.register_blueprint(terminal_door.door(read_options, ingress_admin, lambda: terminal))


PR_SET_DUMPABLE = 4


def make_worker_undumpable() -> bool:
    """Mark the worker not dumpable, so a sandboxed command cannot read its /proc environ, memory or maps.

    The worker's environment holds the Supervisor token. A process that is not dumpable can only
    be read by one with CAP_SYS_PTRACE in the worker's user namespace, which a sandboxed command
    never has. Children are not affected: the flag is reset when a program starts. Returns whether
    the flag was set; it only fails off Linux.
    """
    try:
        import ctypes

        libc = ctypes.CDLL(None, use_errno=True)
        return libc.prctl(PR_SET_DUMPABLE, 0, 0, 0, 0) == 0
    except (OSError, AttributeError):
        return False


def write_full_access_requirements_at_start() -> None:
    """Write Codex's managed requirements for the saved Full access setting, before any Codex starts.

    The image ships the strict file, so after an update the written file must
    follow the saved setting again. When the write fails, the setting is
    turned off and the shipped copy is written, so the log says what holds.
    """
    try:
        full_access.write_requirements()
    except (OSError, ValueError) as exc:
        print(f"Could not write the managed requirements for Full access: {exc}", flush=True)
        if turn_full_access_off_after_failure("worker start"):
            print("Full access is off.", flush=True)


def main() -> None:
    """Prepare the worker's files, start its background threads, and serve the API."""
    options = read_options()
    log_legacy_model_choice(options)
    log_retired_models(options)
    if not make_worker_undumpable():
        print("Could not mark the worker process not dumpable; its environment stays readable to root.", flush=True)
    ensure_terminal_folder()
    migrate_agents_file()
    write_starter_agents_file()  # Before ensure_runtime_files(), whose config file marks every later start.
    migrate_task_folders()  # Before the folders are made and the saved chats are read.
    retire_public_sign_in_images()
    ensure_runtime_files()
    link_agents_file()  # After ensure_runtime_files(), which removes an old bundled copy of CODEX_HOME/AGENTS.md.
    write_full_access_requirements_at_start()
    apply_interaction_limit(read_options())
    interaction_logs.close_abandoned()
    version = codex_version_status()
    sandbox = sandbox_readiness()
    if version["version"]:
        print(f"Codex runtime version: {version['version']}", flush=True)
    else:
        print(f"Codex version probe failed: {version['error']}", flush=True)
    print(f"Codex sandbox preflight: {sandbox['message']}", flush=True)
    load_task_index()
    load_message_queue()
    schedule_service.engine()  # Materialize the private database/journal before any task or relay starts.
    schedule_service.log_held_schedules()
    # One time, after the move of the configuration folder in 0.6 (remove after 0.7, see old_path_scan).
    old_path_scan.scan_once(DATA_ROOT, AGENTS_PATH, CODEX_WORKDIR,
                            lambda: schedule_service.engine().store.schedules(), create_persistent_notification)
    ha_data.cleanup()
    threading.Thread(target=backup_cleanup_loop, daemon=True).start()
    threading.Thread(target=chat_retention_loop, daemon=True).start()
    migrate_attachments()
    threading.Thread(target=attachment_cleanup_loop, daemon=True).start()
    ha_data.serve(DATA_ROOT / "ha-data.sock")
    # Remove socket files left by retired tools and Remote Control.
    for old in (DATA_ROOT / "ha-call.sock", DATA_ROOT / "ha-call-relay.sock", DATA_ROOT / "relay-read.sock",
                DATA_ROOT / "verification.sock"):
        try:
            old.unlink(missing_ok=True)
        except OSError as exc:
            print(f"Could not remove the old socket {old.name}: {exc}", flush=True)
    retire_old_control_folder()  # The empty control folder of the old engine goes; a full one or a link stays.
    schedule_service.serve(DATA_ROOT / "schedules.sock")
    github_service.serve(DATA_ROOT / "github.sock")
    # Nothing else is running yet, so interrupted work from the last run can go.
    for leftover in ("download", "old"):
        shutil.rmtree(ha_docs.sibling(leftover), ignore_errors=True)
    ha_docs.prepare()
    threading.Thread(target=ha_docs.refresh_loop, daemon=True).start()
    auto_start_login_if_needed()
    threading.Thread(target=account_access_loop, daemon=True).start()
    # The GitHub access check: at start, then hourly; it never runs a model.
    threading.Thread(target=github_service.loop, daemon=True, name="github-access").start()
    resume_remote_control()
    threading.Thread(target=stdin_reader, daemon=True).start()
    # The live Codex process starts now when the owner left warm_start on and a sign-in exists, so the first
    # message does not wait for it. A message that comes first takes the start path; nothing waits on this.
    threading.Thread(target=live_codex.ready_for_message, daemon=True, name="codex-host-start").start()
    # atexit runs on a normal exit only; on SIGTERM the container's stop ends the Codex process.
    atexit.register(live_codex.close)
    atexit.register(terminal.close)
    # Messages that were waiting when the worker stopped carry on in order.
    start_next_queued()
    schedule_service.start()
    app.run(host="0.0.0.0", port=9123)


if __name__ == "__main__":
    main()
