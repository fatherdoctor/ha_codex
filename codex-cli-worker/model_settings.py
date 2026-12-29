"""Model choice, reasoning effort, Fast tier, retention/parallelism options, and permission mode settings.

This module never imports server: ModelSettings receives small reader functions that read the worker's names at the
moment of the call, so a test that replaces a name on server reaches this code too. Built-in model tables,
REASONING_EFFORTS, and state stay in server.py.
"""
from __future__ import annotations

import copy
import json
from pathlib import Path
from typing import Any, Callable

import full_access
import policy as protected_policy

# The last model, level and Fast choice the owner made in the chat page's picker. A new chat starts on it, as in the
# ChatGPT desktop app, while no model_pin and no Model option set the model. The same file keeps the permission mode
# picked last, under permission_mode; an older version ignores that key.
LAST_CHAT_SETTINGS_NAME = "last_chat_settings.json"


class ModelSettings:
    """Model, reasoning effort, Fast mode, and permission-mode resolution for chats and runs."""

    def __init__(
        self,
        *,
        default_options: Callable[[], dict[str, Any]],
        effort_re: Callable[[], Any],
        reasoning_summaries: Callable[[], set[str]],
        backup_retention_days_range: Callable[[], tuple[int, int]],
        simultaneous_chats_range: Callable[[], tuple[int, int]],
        retired_models: Callable[[], dict[str, str]],
        cli_default_model: Callable[[], str],
        sol_model_re: Callable[[], Any],
        default_chat_settings: Callable[[], dict[str, Any]],
        data_root: Callable[[], Path],
        lock: Callable[[], Any],
        tasks: Callable[[], dict[str, Any]],
        read_options: Callable[[], dict[str, Any]],
        live_models: Callable[[], Any],
        live_default: Callable[[], Any],
        model_efforts: Callable[..., Any],
        turn_model: Callable[[str], Any],
        model_fast: Callable[[str], bool | None],
        known_efforts: Callable[[], Any],
        atomic_json_write: Callable[[Path, Any], None],
        unattended_mode: Callable[[dict[str, Any]], str | None],
        unattended_run: Callable[[dict[str, Any]], bool],
        codex_default_model_fn: Callable[[], str],
        task_options_fn: Callable[[str], dict[str, Any]],
    ) -> None:
        """Keep the readers; each reads the name in server.py at the moment of the call."""
        self._default_options = default_options
        self._effort_re = effort_re
        self._reasoning_summaries = reasoning_summaries
        self._backup_retention_days_range = backup_retention_days_range
        self._simultaneous_chats_range = simultaneous_chats_range
        self._retired_models = retired_models
        self._cli_default_model = cli_default_model
        self._sol_model_re = sol_model_re
        self._default_chat_settings = default_chat_settings
        self._data_root = data_root
        self._lock = lock
        self._tasks = tasks
        self._read_options = read_options
        self._live_models = live_models
        self._live_default = live_default
        self._model_efforts = model_efforts
        self._turn_model = turn_model
        self._model_fast = model_fast
        self._known_efforts = known_efforts
        self._atomic_json_write = atomic_json_write
        self._unattended_mode = unattended_mode
        self._unattended_run = unattended_run
        self._codex_default_model_fn = codex_default_model_fn
        self._task_options_fn = task_options_fn

    def model_reasoning_effort(self, options: dict[str, Any]) -> str:
        """Return the add-on's reasoning effort, falling back to the default.

        The option is free text, so a level a new model adds works with no release. A value that is not
        a plain level name falls back to the default; a model that lacks the level runs on medium
        (resolve_chat_settings).
        """
        effort = str(options.get("model_reasoning_effort") or self._default_options()["model_reasoning_effort"]).strip().lower()
        if not self._effort_re().fullmatch(effort):
            return self._default_options()["model_reasoning_effort"]
        return effort

    def configured_effort(self, options: dict[str, Any]) -> str | None:
        """Return the level the owner set for a chat that chose none, or None to follow Codex's level for the account.

        The Reasoning effort drop-down (reasoning_effort_choice) names a level, or Custom for the free-text
        model_reasoning_effort. At Account default a free-text level other than the shipped medium still applies, as a
        saved custom model does for Model, so a level typed there is not dropped.
        """
        choice = str(options.get("reasoning_effort_choice") or "Account default").strip().lower()
        if choice == "custom":
            return self.model_reasoning_effort(options)
        if choice == "account default":
            effort = self.model_reasoning_effort(options)
            return None if effort == self._default_options()["model_reasoning_effort"] else effort
        return choice if self._effort_re().fullmatch(choice) else None

    def reasoning_summary(self, options: dict[str, Any]) -> str:
        """Return the add-on's reasoning summary level, falling back to the default."""
        value = str(options.get("reasoning_summary") or self._default_options()["reasoning_summary"]).strip().lower()
        return value if value in self._reasoning_summaries() else self._default_options()["reasoning_summary"]

    def backup_retention_days(self, options: dict[str, Any] | None = None) -> int:
        """Return how many days backups are kept, within the supported range."""
        value = (self._read_options() if options is None else options).get("backup_retention_days")
        try:
            days = int(value)
        except (TypeError, ValueError):
            days = self._default_options()["backup_retention_days"]
        low, high = self._backup_retention_days_range()
        return min(high, max(low, days))

    def simultaneous_chats(self) -> int:
        """Return how many chats can work at the same time; a missing value or one out of range gives the default."""
        value = self._read_options().get("simultaneous_chats")
        low, high = self._simultaneous_chats_range()
        if type(value) is int and low <= value <= high:
            return value
        return self._default_options()["simultaneous_chats"]

    def current_model(self, model: Any) -> Any:
        """Return the model that replaces one that is no longer offered."""
        while isinstance(model, str) and model in self._retired_models():
            model = self._retired_models()[model]
        return model

    def configured_model(self, options: dict[str, Any]) -> str:
        """Return the inherited model, preserving custom names saved before the drop-down existed."""
        pin = self.model_pin(options)
        if pin:
            return pin
        choice = str(options.get("model_choice") or "").strip() or "Account default"
        if choice in {"Account default", "custom"}:
            choice = str(options.get("codex_model") or "").strip() or "default"
        return self.current_model(choice)

    def log_legacy_model_choice(self, options: dict[str, Any]) -> None:
        """Explain the retained free-text setting once at worker startup."""
        if (options.get("model_choice", "Account default") == "Account default"
                and str(options.get("codex_model") or "").strip() not in {"", "default"}):
            print("Your saved custom model is still configured. Choose a model in the Model drop-down "
                  "or clear Custom model to use your account default.", flush=True)

    def log_retired_models(self, options: dict[str, Any]) -> None:
        """Say in one line at worker startup which options name a retired model, what runs now, and where to change it."""
        pin = self.model_pin(options)
        named = (("Model", options.get("model_choice")), ("Custom model", str(options.get("codex_model") or "").strip()),
                 ("Model pin", pin))
        retired = [f"{option} ({model})" for option, model in named if self.current_model(model) != model]
        if not retired:
            return
        advice = ""
        if self.current_model(pin) != pin:
            advice = f" The pin is kept as you typed it; {self.current_model(pin)} replaces that model."
        print(f"Retired model in the app options: {', '.join(retired)}. A chat with no model of its own now runs on "
              f"{self.configured_model(options)}.{advice} To change it, open the app's Configuration page.", flush=True)

    def default_model(self, options: dict[str, Any]) -> str:
        """Return the model a chat runs on when it has not selected one."""
        model = self.configured_model(options)
        if model in {"default", "gpt-5.3-codex"}:
            # The add-on leaves the choice to Codex: its pick for the account, else the newest Sol it offers.
            return self._codex_default_model_fn() or self.newest_sol_model(self._live_models() or ()) or self._cli_default_model()
        return model

    def codex_default_model(self) -> str:
        """Return the model Codex picks for the account, as the app server's live list marks it, or an empty string
        before a read or when the list marks none."""
        default = self._live_default()
        return default.model if default else ""

    def newest_sol_model(self, models: tuple[ChatModel, ...]) -> str:
        """Return the Sol model with the highest version in a model list, or an empty string when it has none."""
        versions = {model: tuple(int(part) for part in match.group(1).split("."))
                    for model in (entry.id for entry in models) if (match := self._sol_model_re().fullmatch(model))}
        return max(versions, key=versions.__getitem__) if versions else ""

    def model_pin(self, options: dict[str, Any]) -> str:
        """Return the model every run must use, or an empty string when the pin is off."""
        # The option ships empty, so a missing or empty value means no pin. "none" and "off"
        # are still accepted from installs that used them to turn the old default pin off.
        value = options.get("model_pin", "")
        value = value.strip() if isinstance(value, str) else ""
        return "" if value.lower() in {"", "none", "off"} else value

    def model_pin_message(self, model: str, pin: str) -> str:
        """Return the error shown when a run asks for a model other than the pinned one."""
        return (
            f"This assistant is set up to run only on {pin}, and this request asked for {model}. "
            f"Nothing was run. Choose {pin} for the chat, or change the add-on's model_pin option."
        )

    def model_pin_error(self, execution: dict[str, Any], options: dict[str, Any]) -> str:
        """Return why a run's resolved settings break the model pin, or an empty string when they keep it."""
        pin = self.model_pin(options)
        model = str((execution or {}).get("model") or "default")
        if not pin or model == pin:
            return ""
        return self.model_pin_message(model, pin)

    def current_chat_settings(self, settings: dict[str, Any]) -> dict[str, Any]:
        """Return chat selections with a model that is no longer offered replaced by the next one up."""
        settings = copy.deepcopy(settings)
        model = self.current_model(settings.get("model"))
        if model != settings.get("model"):
            settings["model"] = model
            # The replacement may not support a level the retired model did.
            if settings.get("reasoning_effort") not in (self._model_efforts(model) or ()):
                settings["reasoning_effort"] = None
        return settings

    def resolve_chat_settings(self, settings: dict[str, Any], options: dict[str, Any]) -> dict[str, Any]:
        """Resolve inheritance once per turn, without changing shared options."""
        settings = self.current_chat_settings(settings)
        model = settings.get("model") or self.configured_model(options)
        if model == "gpt-5.3-codex":
            model = "default"
        pin = self.model_pin(options)
        if pin:
            if model in {"default", self.current_model(pin)}:
                # Name the pinned model, so the CLI cannot pick another one for this run. A chat on a retired model that
                # is also the pin was moved to the replacement above; it runs on the pin, not into the error below.
                model = pin
            elif model != pin:
                raise ValueError(self.model_pin_message(model, pin))
        # A run on default names the CLI's pick only when the worker knows it (turn_model); its levels are those of that pick.
        named = self.default_model(options) if model == "default" else model
        efforts = self._model_efforts(named) or ("low", "medium", "high", "xhigh")
        effort = settings.get("reasoning_effort")
        if effort is not None and effort not in efforts:
            if settings.get("model"):
                raise ValueError("The selected reasoning level is not supported by this model.")
            # The chat follows the add-on's model, which can change under a saved level.
            # The chat then shows Medium, so the run uses it (or the first level the model offers).
            effort = "medium" if "medium" in efforts else efforts[0]
        if effort is None:
            effort = self.default_effort(options, model, efforts)
        return {"model": model, "reasoning_effort": effort, "fast": self.turn_fast(settings.get("fast"), model, named)}

    def turn_fast(self, choice: bool | None, model: str, named: str) -> bool | None:
        """Return the Fast setting of a turn. On a turn that names no model (turn_model: Codex's pick not yet seen, or a
        pick the worker does not know), the chat's own choice goes through unchanged, and a chat that chose nothing gets
        None: the worker does not know the Fast tier of a model it does not name, so it neither guesses one nor drops one."""
        if not self._turn_model(model):
            return choice
        return self.run_fast(choice, self._model_fast(named))

    def run_fast(self, choice: bool | None, offered: bool | None) -> bool | None:
        """Return whether a turn runs on Fast: None when its model has no Fast tier, else the chat's choice or the model's
        default. A chat that turned Fast on keeps the choice on a model without it, and gets Fast back on one that has it."""
        if offered is None:
            return None
        return offered if choice is None else choice

    def default_effort(self, options: dict[str, Any], model: str, efforts: tuple[str, ...]) -> str:
        """Return the level of a run whose chat chose none: the owner's level, or Codex's own for the account's model.

        With no level set (configured_effort is None), a run that follows Codex's model (default, no pin) takes the level
        Codex gives that model, as the ChatGPT apps do, and any other run takes medium. A level the owner set applies to
        every model that offers it.
        """
        effort = self.configured_effort(options)
        if effort is None:
            default = self._live_default()
            if model == "default" and default and default.effort in efforts:
                return default.effort
            effort = "medium"
        # The level may not suit the model: none offered supports minimal, and
        # neither does the model the CLI picks for default, which gets it unchanged.
        return effort if effort in efforts else ("medium" if "medium" in efforts else efforts[0])

    def parse_chat_settings(self, payload: dict[str, Any], task: dict[str, Any] | None = None) -> dict[str, Any]:
        """Return the chat settings a request carries, or else the task's saved ones, after checking them.

        A model or level of None follows the add-on default. A model that is no
        longer offered is replaced, and an unsupported choice raises ValueError.
        """
        settings = payload.get("chat_settings", (task or {}).get("chat_settings", self._default_chat_settings()))
        if not isinstance(settings, dict) or set(settings) - set(self._default_chat_settings()):
            raise ValueError("chat_settings must contain only model, reasoning_effort and fast.")
        settings = {**self._default_chat_settings(), **settings}
        model, effort = self.current_model(settings["model"]), settings["reasoning_effort"]
        if model is not None and (not isinstance(model, str) or self._model_efforts(model, wait=True) is None):
            raise ValueError("Select a supported model or use the add-on default.")
        if effort is not None and (not isinstance(effort, str) or effort not in self._known_efforts()):
            raise ValueError("Select a supported reasoning level or use the add-on default.")
        if settings["fast"] is not None and not isinstance(settings["fast"], bool):
            raise ValueError("Fast mode must be on, off or the model's default.")
        # Only after the checks: replacing a retired model drops a level its replacement lacks.
        settings = self.current_chat_settings(settings)
        self.resolve_chat_settings(settings, self._read_options())
        return settings

    def last_chat_choice(self) -> dict[str, Any]:
        """Return what the file of the last choice holds, unchecked; empty when it is missing or damaged."""
        try:
            stored = json.loads((self._data_root() / LAST_CHAT_SETTINGS_NAME).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}
        return stored if isinstance(stored, dict) else {}

    def remember_chat_settings(self, settings: dict[str, Any] | None = None, permission_mode: str | None = None) -> None:
        """Keep a choice made in the page for the next new chat; what was not chosen stays as it was. Raises OSError.

        The caller has checked the values (parse_chat_settings, parse_permission_mode). Full access is never kept.
        """
        chosen = {key: settings.get(key) for key in self._default_chat_settings()} if settings is not None else {}
        if permission_mode not in (None, protected_policy.FULL_ACCESS_MODE):
            chosen["permission_mode"] = permission_mode
        if chosen:
            with self._lock():
                self._atomic_json_write(self._data_root() / LAST_CHAT_SETTINGS_NAME, {**self.last_chat_choice(), **chosen})

    def new_chat_permission_mode(self) -> str:
        """Return the mode a new chat in the page starts with: the one picked last, else Ask for approval."""
        mode = self.last_chat_choice().get("permission_mode")
        if not isinstance(mode, str) or mode not in protected_policy.MODES or mode == protected_policy.FULL_ACCESS_MODE:
            return protected_policy.DEFAULT_MODE
        return mode

    def new_chat_settings(self, options: dict[str, Any]) -> dict[str, Any] | None:
        """Return the settings a new chat in the page starts with, or None when the add-on options set the model.

        A remembered model that is no longer offered gives the add-on default. A remembered level is dropped when the
        model no longer offers it, or when the Reasoning effort option sets the level.
        """
        if self.model_pin(options) or self.configured_model(options) not in {"default", "gpt-5.3-codex"}:
            return None
        stored = self.last_chat_choice()
        settings = self.current_chat_settings({key: stored.get(key) for key in self._default_chat_settings()})
        model, effort = settings["model"], settings["reasoning_effort"]
        if model is not None and self._model_efforts(model) is None:
            return dict(self._default_chat_settings())
        if self.configured_effort(options) or effort not in (self._model_efforts(model or self.default_model(options)) or ()):
            effort = None
        fast = settings["fast"] if isinstance(settings["fast"], bool) else None
        return {"model": model, "reasoning_effort": effort, "fast": fast}

    def parse_permission_mode(self, payload: dict[str, Any], task: dict[str, Any] | None = None, choosing: bool = False) -> str:
        """Return the chat's permission mode: one of the four in protected_policy.MODES, never one a model supplies.

        Full access needs the owner's Full access switch (full_access.py). While it
        is off, choosing Full access in a chat's Permissions (choosing=True) is
        refused; a message or a saved chat that still asks for it runs with
        Default, because the switch was turned off after the choice.
        """
        mode = payload.get('permission_mode', (task or {}).get('permission_mode', protected_policy.DEFAULT_MODE))
        if not isinstance(mode, str) or mode not in protected_policy.MODES:
            raise ValueError('Choose Ask for approval, Approve for me, Read only or Full access. Other modes are not available.')
        if mode == protected_policy.FULL_ACCESS_MODE and not full_access.is_on():
            if choosing:
                raise ValueError('Full access is off. A Home Assistant administrator can turn it on in Settings.')
            return protected_policy.DEFAULT_MODE
        return mode

    def exchange_mode(self, task: dict[str, Any]) -> str:
        """Return the permission mode that the chat's current exchange runs in; call with the lock held.

        A person's exchange runs in the chat's saved mode, which the page shows, also
        in a chat that a schedule opened. An exchange that a schedule started runs in
        the schedule's mode, whatever the person picked for the chat. Full access
        needs the owner's switch to be on now; else it is Default.

        A Read only chat also narrows scheduled work in Default, because a wakeup
        that Codex set there runs with nobody's yes. It does not narrow a run in
        Auto-review or Full access, which only the owner can save.
        """
        chat_mode = task.get('permission_mode') or protected_policy.DEFAULT_MODE
        mode = (self._unattended_mode(task) if self._unattended_run(task) else None) or chat_mode
        if mode == protected_policy.FULL_ACCESS_MODE and not full_access.is_on():
            mode = protected_policy.DEFAULT_MODE
        if chat_mode == 'read-only' and mode == protected_policy.DEFAULT_MODE:
            mode = 'read-only'
        return mode

    def task_options(self, task_id: str) -> dict[str, Any]:
        """Return the app options for the chat's turn, with codex_sandbox narrowed to read-only when the turn is Read only.

        exchange_mode says when it is. These options never widen the sandbox; the
        permission mode, which can widen it, comes from task_mode_settings.
        """
        options = dict(self._read_options())
        with self._lock():
            if self.exchange_mode(self._tasks().get(task_id, {})) == 'read-only':
                options['codex_sandbox'] = 'read-only'
        return options

    def task_mode_settings(self, task_id: str, options: dict[str, Any] | None = None) -> dict[str, str]:
        """Return the Codex settings for the current exchange's permission mode (protected_policy.MODES).

        options are the turn's task_options; their codex_sandbox narrows Default and
        Auto-review to read-only. A scheduled run has its schedule's mode, any of the
        four (exchange_mode). A person's exchange has the chat's saved mode, whoever
        set it: the page, or an API client with the worker's token (the integration
        sends no mode, so its tasks run in Default). Full access needs the owner's
        switch to be on now.
        """
        options = self._task_options_fn(task_id) if options is None else options
        with self._lock():
            mode = self.exchange_mode(self._tasks().get(task_id, {}))
        return protected_policy.mode_settings(mode, str(options.get("codex_sandbox") or "workspace-write"))

    def latest_execution(self, task_id: str, options: dict[str, Any]) -> dict[str, Any]:
        """Return the model and level the task's latest turn runs with, as the app-server turn resolves them."""
        with self._lock():
            task = copy.deepcopy(self._tasks().get(task_id, {}))
        turns = task.get("turns") or []
        execution = turns[-1].get("execution_settings") if turns else None
        if execution:
            return execution
        try:
            return self.resolve_chat_settings(task.get("chat_settings", self._default_chat_settings()), options)
        except ValueError:
            # The chat's saved model is not the pinned one; report it as it is.
            return {"model": self.current_model((task.get("chat_settings") or {}).get("model")) or "default"}
