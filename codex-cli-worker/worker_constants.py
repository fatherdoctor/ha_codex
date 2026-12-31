"""Fixed, immutable, non-Path worker constants shared by server.py and the split worker modules."""

from __future__ import annotations

import re
from typing import Any, NamedTuple

import hass_mcp
import helper_activity
import retention

ATTACHMENT_KEEP_DAYS = 7
ATTACHMENT_CLEANUP_INTERVAL_SECONDS = 86400
ATTACHMENT_FOLDER_GRACE_SECONDS = 3600
ATTACHMENT_REMOVED_MESSAGE = "attachment removed after 7 days"

# Every starter text this app wrote to /homeassistant/AGENTS.md holds this sentence. A file without it is not the app's.
LEGACY_STARTER_MARKER = b"The app wrote this starter text once"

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

AGENTS_MAX_BYTES = 256 * 1024
SNAPSHOT_MAX_BYTES = 8 * 1024 * 1024
LOG_TAIL_BYTES = 300_000
AUTH_NOTIFY_ID = "codex_cli_login"
OLD_AUTH_QR_GLOB = "codex_login_*.svg"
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

# What Codex's reviewer checked, in plain words (the action types of app-server-protocol at rust-v0.166.0).
AUTO_REVIEW_ACTIONS = {
    "command": "a command", "execve": "a command", "writeStdin": "input to a command",
    "applyPatch": "a file change", "networkAccess": "network access", "mcpToolCall": "a tool call",
}

TURN_TIMING_TOOLS = {
    "home_assistant_data · exchange_info": "exchange_info",
}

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

TASK_LOG_LINE_RE = re.compile(r"^\[[^\]\n]*\] (\w+): ")
# Streams in codex.log that can say why Codex failed. `stdout` is left out: it carries Codex's
# events, including the output of the commands it ran, and a command that printed an HTTP 401
# from some other service says nothing about the ChatGPT sign-in.
SIGN_IN_LOG_STREAMS = frozenset({"stderr", "worker"})
# The host's wait for a reply. thread/start and thread/resume wait for the required tool programs, so this must be
# longer than their limit: otherwise the host counts a slow start as a crash before Codex has answered.
LIVE_REPLY_SECONDS = hass_mcp.TOOL_START_SECONDS + 15
# How long the drain of the local turns may take before the handoff gives up with a clear status.
SHARED_HANDOFF_SECONDS = 120.0
SHARED_RETRY_SECONDS = 30.0  # The pause before a handoff that did not finish is tried again.
RESTART_POLL_SECONDS = 2.0  # How often a due restart of the host looks whether the work has ended.
SHARED_JOIN_SECONDS = 60.0  # How long a message that has started waits for a broken shared line to come back.
SHARED_NOT_READY = ("The shared connection is not ready, so the message was not sent. Try sending it again in a "
                    "moment.")
# The reason of this message stands in its details; the add-on's log gets the result of the check at each start only.
SANDBOX_MISSING_SUMMARY = (
    "Codex needs support: the sandbox it must run in is not available, so this task was not started. Send the message "
    "again: a busy system can fail this check once. If it fails again, the reason is in the details below, and the app's "
    "**Log** tab shows the result of the check from the app's last start. The guide on the app's **Documentation** tab "
    "says how to report it.")
# The phone holds the chat: the ChatGPT app works in this chat's thread, so the thread has an active writer and the
# live process cannot load it. A process of its own cannot either, so run_task records the sentence below, not the
# raw error; the page keeps the message and offers Take back, which stops the host, sends the message and, after the
# answer, starts the host again (take_back_chat).
PHONE_THREAD_HELD = "already has an active writer"
PHONE_HAS_CHAT = "Remote Control has this chat."
PHONE_NOT_STOPPED = "Codex did not stop in time. Remote Control may still be working in this chat. Your message is kept."

# Only needed while an exchange runs; exchanges from before 0.1.63 left them behind.
WORKING_FILES = (BASELINE_FILE, "manifest-after.json")
BACKUP_ARTIFACTS = (SNAPSHOT_FILE, BACKUP_DIR, RECOVERY_DIR)
BACKUP_CLEANUP_INTERVAL_SECONDS = 3600
CHAT_RETENTION_INTERVAL_SECONDS = 3600
# When the last deletion pass ran and, during a wait after a long stop, the time before which no chat is deleted.
RETENTION_TIMES_NAME = "chat_retention.json"

SCHEDULING_MARKUP = re.compile(r"[ \t]*<!-- scheduling:begin -->.*?<!-- scheduling:end -->[ \t]*\n?", re.DOTALL)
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
HELPER_STOP_REFUSALS = {
    helper_activity.STOP_MISSING: HELPER_STOP_MISSING,
    helper_activity.STOP_IDLE: HELPER_STOP_IDLE,
    helper_activity.STOP_STALE: HELPER_STOP_STALE,
    helper_activity.STOP_PENDING: HELPER_STOP_PENDING,
}
ADMIN_CACHE_SECONDS = 60
REMOTE_NEEDS_WRITE = ('Remote Control does not run while the app option "Sandbox mode" is read-only. To use it, set the '
                      "option to workspace-write on the app's Configuration tab and restart the app.")
REMOTE_CHAT_TOOLS = ("A chat from the ChatGPT app works on files and runs commands. When the option Enable Home "
                     "Assistant MCP is on, it also has the Home Assistant tools: reads run, and each write asks in the "
                     "app; no Core API token is needed.")
SUPERVISOR_SELF_URL = "http://supervisor/addons/self"
# A Supervisor slug: the repository's prefix, an underscore, then the app's own slug.
ADDON_SLUG_RE = re.compile(r"[a-z0-9_]{1,64}")
# Said when the switch could not be saved off, or Codex's requirements could not be written back to the shipped copy.
FULL_ACCESS_STILL_ALLOWED = ("Could not turn Full access off completely. Chats on this page run in Ask for "
                             "approval, but the ChatGPT app can still use Full access. Restart the app to turn it off.")

PR_SET_DUMPABLE = 4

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
