"""Worker status, diagnostics, workspace instructions, auth, and update routes.

This module never imports server: WorkerRoutes receives small reader functions that read the worker's names at
the moment of the call, so a test that replaces a name on server reaches this code too. Flask app, locks, state,
and constants stay in server.py.
"""
from __future__ import annotations

import copy
import json
import re
from pathlib import Path
from typing import Any, Callable

import requests
from flask import Response, jsonify, request

import scheduling
import update_status


class WorkerRoutes:
    """Worker-level views and helpers, registered on server.app via register(app)."""

    def __init__(
        self,
        *,
        require_auth: Callable[[], Callable[..., Any]],
        web_root: Callable[[], Path],
        scheduling_markup: Callable[[], Any],
        integration_manifest_path: Callable[[], Path],
        min_integration_version: Callable[[], str],
        integration_contact_seconds: Callable[[], int],
        integration_state: Callable[[], dict[str, float | None]],
        mailbox_gone: Callable[[], dict[str, Any]],
        agents_path: Callable[[], Path],
        starter_agents_path: Callable[[], Path],
        supervisor_self_url: Callable[[], str],
        addon_slug_re: Callable[[], Any],
        get_addon_slug: Callable[[], str | None],
        set_addon_slug: Callable[[str | None], None],
        tasks: Callable[[], dict[str, Any]],
        lock: Callable[[], Any],
        message_queue: Callable[[], list[dict[str, Any]]],
        auth_state: Callable[[], dict[str, Any]],
        auth_lock: Callable[[], Any],
        account_access: Callable[[], Any],
        ha_docs: Callable[[], Any],
        github_service: Callable[[], Any],
        interaction_logs: Callable[[], Any],
        time_module: Callable[[], Any],
        requests_module: Callable[[], Any],
        api_token: Callable[[], str],
        ha_token: Callable[[], str],
        read_options: Callable[[], dict[str, Any]],
        is_ingress_request: Callable[[], bool],
        ingress_admin: Callable[..., tuple[dict[str, str] | None, str]],
        record_diagnostic: Callable[..., Any],
        codex_version_status: Callable[[], dict[str, str]],
        sandbox_readiness: Callable[[], dict[str, Any]],
        codex_binary_path: Callable[[], str | None],
        codex_login_status: Callable[[], dict[str, Any]],
        auth_status_payload: Callable[[], dict[str, Any]],
        task_root: Callable[[], Path],
        refresh_usage_status_async: Callable[..., None],
        public_check: Callable[[Any], Any],
        working_chats_locked: Callable[[], dict[str, Any]],
        model_pin: Callable[[dict[str, Any]], str | None],
        usage_status_payload: Callable[[], dict[str, Any]],
        remote_control_summary: Callable[[], dict[str, Any]],
        full_access_payload: Callable[[], dict[str, Any]],
        read_agents_file: Callable[[], str],
        builtin_instructions: Callable[[], str],
        legacy_agents_notice: Callable[[], str],
        write_agents_file: Callable[[str], int],
        active_task_id: Callable[[], str | None],
        start_codex_login_flow: Callable[[bool], dict[str, Any]],
        cancel_codex_login: Callable[[], dict[str, Any]],
        login_qr_svg: Callable[[str], bytes],
        logout_codex: Callable[[], dict[str, Any]],
        version_tuple_fn: Callable[[Any], tuple[int, ...] | None],
        installed_integration_version_fn: Callable[[], str | None],
        integration_status_fn: Callable[[], dict[str, str]],
        render_index_fn: Callable[[], str],
        addon_slug_fn: Callable[[], str | None],
    ) -> None:
        """Keep the readers; each reads the name in server.py at the moment of the call."""
        self._require_auth = require_auth
        self._web_root = web_root
        self._scheduling_markup = scheduling_markup
        self._integration_manifest_path = integration_manifest_path
        self._min_integration_version = min_integration_version
        self._integration_contact_seconds = integration_contact_seconds
        self._integration_state = integration_state
        self._mailbox_gone = mailbox_gone
        self._agents_path = agents_path
        self._starter_agents_path = starter_agents_path
        self._supervisor_self_url = supervisor_self_url
        self._addon_slug_re = addon_slug_re
        self._get_addon_slug = get_addon_slug
        self._set_addon_slug = set_addon_slug
        self._tasks = tasks
        self._lock = lock
        self._message_queue = message_queue
        self._auth_state = auth_state
        self._auth_lock = auth_lock
        self._account_access = account_access
        self._ha_docs = ha_docs
        self._github_service = github_service
        self._interaction_logs = interaction_logs
        self._time = time_module
        self._requests = requests_module
        self._api_token = api_token
        self._ha_token = ha_token
        self._read_options = read_options
        self._is_ingress_request = is_ingress_request
        self._ingress_admin = ingress_admin
        self._record_diagnostic = record_diagnostic
        self._codex_version_status = codex_version_status
        self._sandbox_readiness = sandbox_readiness
        self._codex_binary_path = codex_binary_path
        self._codex_login_status = codex_login_status
        self._auth_status_payload = auth_status_payload
        self._task_root = task_root
        self._refresh_usage_status_async = refresh_usage_status_async
        self._public_check = public_check
        self._working_chats_locked = working_chats_locked
        self._model_pin = model_pin
        self._usage_status_payload = usage_status_payload
        self._remote_control_summary = remote_control_summary
        self._full_access_payload = full_access_payload
        self._read_agents_file = read_agents_file
        self._builtin_instructions = builtin_instructions
        self._legacy_agents_notice = legacy_agents_notice
        self._write_agents_file = write_agents_file
        self._active_task_id = active_task_id
        self._start_codex_login_flow = start_codex_login_flow
        self._cancel_codex_login = cancel_codex_login
        self._login_qr_svg = login_qr_svg
        self._logout_codex = logout_codex
        self._version_tuple = version_tuple_fn
        self._installed_integration_version = installed_integration_version_fn
        self._integration_status = integration_status_fn
        self._render_index = render_index_fn
        self._addon_slug = addon_slug_fn

    def register(self, app: Any) -> None:
        """Register the worker status, diagnostics, agents, auth, and update routes on app."""
        auth = self._require_auth()
        routes = (
            ("/", "index", self.index, ["GET"], False),
            ("/health", "health", self.health, ["GET"], True),
            ("/status", "status", self.status, ["GET"], True),
            ("/diagnostics/settings", "get_diagnostic_settings", self.get_diagnostic_settings, ["GET"], True),
            ("/diagnostics/export", "export_interaction_logs", self.export_interaction_logs, ["GET"], True),
            ("/agents", "get_agents", self.get_agents, ["GET"], True),
            ("/agents/starter", "get_starter_agents", self.get_starter_agents, ["GET"], True),
            ("/agents", "save_agents", self.save_agents, ["POST"], True),
            ("/auth/start", "start_auth", self.start_auth, ["POST"], True),
            ("/auth/status", "get_auth_status", self.get_auth_status, ["GET"], True),
            ("/auth/cancel", "cancel_auth", self.cancel_auth, ["POST"], True),
            ("/auth/qr.svg", "auth_qr", self.auth_qr, ["GET"], True),
            ("/auth/logout", "logout_auth", self.logout_auth, ["POST"], True),
            ("/addon-configuration", "addon_configuration", self.addon_configuration, ["GET"], True),
            ("/update-status", "get_update_status", self.get_update_status, ["GET"], True),
        )
        for rule, endpoint, view, methods, needs_auth in routes:
            app.add_url_rule(rule, endpoint, auth(view) if needs_auth else view, methods=methods)

    def version_tuple(self, value: Any) -> tuple[int, ...] | None:
        """Return a dotted version such as 0.1.69 as a tuple of numbers, or None for anything else."""
        text = value.strip() if isinstance(value, str) else ""
        if not re.fullmatch(r"\d+(?:\.\d+)*", text, re.ASCII):
            return None
        return tuple(int(part) for part in text.split("."))

    def installed_integration_version(self) -> str | None:
        """Return the version in the Codex integration's manifest under CONFIG_ROOT, or None when it is not installed.

        A manifest that cannot be read, or that names no version, gives an empty string.
        """
        try:
            manifest = json.loads(self._integration_manifest_path().read_text(encoding="utf-8"))
        except (FileNotFoundError, NotADirectoryError):
            return None
        except (OSError, ValueError):
            return ""
        version = manifest.get("version") if isinstance(manifest, dict) else None
        return version if isinstance(version, str) else ""

    def integration_status(self) -> dict[str, str]:
        """Report whether the Codex integration is installed, recent enough, and in touch with this worker.

        The state is "not_installed" without the integration's files in CONFIG_ROOT, "outdated" when their
        version is below MIN_INTEGRATION_VERSION, "not_connected" when the integration has not called
        within INTEGRATION_CONTACT_SECONDS, and "ok" otherwise. A worker that has only just started
        reports "starting" in place of "not_connected", because the integration may still be finding it.
        A version that cannot be read is not counted as outdated.
        """
        version = self._installed_integration_version()
        if version is None:
            state = "not_installed"
        else:
            installed = self._version_tuple(version)
            now = self._time().monotonic()
            seen = self._integration_state()["seen"]
            if installed is not None and installed < self._version_tuple(self._min_integration_version()):
                state = "outdated"
            elif seen is not None and now - seen < self._integration_contact_seconds():
                state = "ok"
            elif now - self._integration_state()["started"] < self._integration_contact_seconds():
                state = "starting"
            else:
                state = "not_connected"
        return {"state": state, "version": version or "", "minimum_version": self._min_integration_version()}

    def render_index(self) -> str:
        """Render the chat page."""
        page = (self._web_root() / "index.html").read_text(encoding="utf-8")
        if scheduling.SCHEDULED_RUNS:
            return page.replace("<!-- scheduling:begin -->", "").replace("<!-- scheduling:end -->", "")
        return self._scheduling_markup().sub("", page)

    def index(self) -> Response:
        """Serve the page of the chat web UI."""
        return Response(self._render_index(), mimetype="text/html")

    def health(self) -> Response:
        """Report whether the worker can run Codex: binary, version, login, sign-in flow, and sandbox readiness."""
        version = self._codex_version_status()
        sandbox = self._sandbox_readiness()
        return jsonify(
            {
                "ok": True,
                "api_token_configured": bool(self._api_token()),
                "codex_binary": self._codex_binary_path() or "",
                "codex_version": version["version"],
                "codex_version_error": version["error"],
                "codex_login": self._codex_login_status(),
                "auth_flow": self._auth_status_payload(),
                "task_root": str(self._task_root()),
                "sandbox_readiness": sandbox,
                "local_docs": self._ha_docs().status(),
            }
        )

    def status(self) -> Response:
        """Return the active and latest task, the login state, the Codex usage, and the state of the Codex integration.

        Also starts a usage refresh if one is due.
        """
        self._refresh_usage_status_async(force=False)
        login = self._codex_login_status()
        with self._lock():
            task_values = sorted(self._tasks().values(), key=lambda task: task.get("updated_at") or task.get("created_at", ""))
            latest = {key: copy.deepcopy(value) for key, value in task_values[-1].items()
                      if key not in ("turns", "token_usage")} if task_values else None
            if latest is not None and not self._is_ingress_request() and isinstance(latest.get("verification"), list):
                latest["verification"] = [self._public_check(check) for check in latest["verification"]]
            queued = len(self._message_queue())
            working = self._working_chats_locked()
            active_count = len(working["active_task_ids"])
        return jsonify(
            {
                "ok": True,
                **working,
                "active_task_count": active_count,
                "queued_message_count": queued,
                "mailbox": copy.deepcopy(self._mailbox_gone()),
                "task_count": active_count,
                "total_task_count": len(task_values),
                "latest_task": latest,
                "codex_login": login,
                "account_access": self._account_access().snapshot(login),
                "auth_flow": self._auth_status_payload(),
                "model_pin": self._model_pin(self._read_options()),
                "codex_usage": self._usage_status_payload(),
                "integration": self._integration_status(),
                "remote_control": self._remote_control_summary(),
                "github": self._github_service().status(),
                "full_access": self._full_access_payload(),
            }
        )

    def apply_interaction_limit(self, options: dict[str, Any]) -> None:
        """Keep as many interactions as the interactions_to_keep option says.

        The option has no default in config.yaml, so an install that never set it keeps the number it has: the one
        saved from the page before 0.3.5, or 25. A value out of range leaves that number and is reported in the log.
        """
        limit = options.get("interactions_to_keep")
        if limit is None:
            return
        try:
            self._interaction_logs().configure(limit, persist=False)
        except ValueError as exc:
            print(f"Ignoring interactions_to_keep: {exc}", flush=True)

    def get_diagnostic_settings(self):
        if self._is_ingress_request():
            admin, refusal = self._ingress_admin()
            if admin is None:
                return jsonify({"ok": False, "error": refusal}), 403
        return jsonify({"ok": True, "capacity": self._interaction_logs().capacity})

    def export_interaction_logs(self) -> Response:
        """Download metadata only; no task histories, accounts or configuration are exported."""
        if self._is_ingress_request():
            admin, refusal = self._ingress_admin()
            if admin is None:
                return jsonify({"ok": False, "error": refusal}), 403
        self._record_diagnostic("flush")
        response = jsonify(self._interaction_logs().export())
        response.headers["Content-Disposition"] = 'attachment; filename="codex-interactions.json"'
        response.headers["Cache-Control"] = "no-store"
        return response

    def get_agents(self) -> Response:
        """Return the content of the workspace instructions file."""
        try:
            content = self._read_agents_file()
        except Exception as exc:
            return jsonify({"ok": False, "error": str(exc), "path": str(self._agents_path())}), 500
        return jsonify(
            {
                "ok": True,
                "path": str(self._agents_path()),
                "exists": self._agents_path().exists(),
                "content": content,
                # Shown read-only above the editor; the editor never saves it into AGENTS.md.
                "builtin": self._builtin_instructions(),
                "notice": self._legacy_agents_notice(),
            }
        )

    def get_starter_agents(self) -> Response:
        """Return the shipped starter text for the editor; this writes nothing."""
        try:
            content = self._starter_agents_path().read_text(encoding="utf-8")
        except (OSError, ValueError) as exc:
            return jsonify({"ok": False, "error": f"The starter text could not be read: {exc}"}), 500
        return jsonify({"ok": True, "content": content})

    def save_agents(self) -> Response:
        """Replace the content of the workspace instructions file."""
        payload = request.get_json(silent=True)
        if not isinstance(payload, dict) or "content" not in payload:
            return jsonify({"ok": False, "error": "content is required"}), 400
        try:
            size = self._write_agents_file(str(payload.get("content") or ""))
        except ValueError as exc:
            return jsonify({"ok": False, "error": str(exc), "path": str(self._agents_path())}), 400
        except Exception as exc:
            return jsonify({"ok": False, "error": str(exc), "path": str(self._agents_path())}), 500
        return jsonify({"ok": True, "path": str(self._agents_path()), "bytes": size})

    def start_auth(self) -> Response:
        """Start the Codex sign-in flow and return its state; with "force" also when Codex is already logged in."""
        raw_payload = request.get_json(silent=True)
        payload = raw_payload if isinstance(raw_payload, dict) else {}
        if self._active_task_id():
            return jsonify({"ok": False, "error": "Wait for the working chats to finish before signing in."}), 409
        return jsonify({"ok": True, "auth": self._start_codex_login_flow(bool(payload.get("force")))})

    def get_auth_status(self) -> Response:
        """Return the state of the Codex sign-in flow."""
        return jsonify({"ok": True, "auth": self._auth_status_payload()})

    def cancel_auth(self) -> Response:
        """Stop a running sign-in and clear its code."""
        return jsonify({"ok": True, "auth": self._cancel_codex_login()})

    def auth_qr(self) -> Response:
        """Return the QR code of the current sign-in link, or 404 when no sign-in is waiting."""
        with self._auth_lock():
            url = str(self._auth_state().get("verification_url") or "")
        if not url.startswith("https://"):
            return jsonify({"ok": False, "error": "no sign-in is waiting"}), 404
        response = Response(self._login_qr_svg(url), mimetype="image/svg+xml")
        response.headers["Cache-Control"] = "no-store"
        return response

    def logout_auth(self) -> Response:
        """Sign Codex out; refused with 409 while a task is active."""
        result = self._logout_codex()
        status_code = 200 if result.get("ok") else 409 if self._active_task_id() else 500
        return jsonify(result), status_code

    def addon_slug(self) -> str | None:
        """Return this app's slug as Supervisor knows it, with its repository prefix, or None when Supervisor cannot say.

        The page links to the app's Configuration tab at /config/app/<slug>/config, and the prefix differs from one
        install to the next. Only a successful answer is kept, so a later call tries Supervisor again.
        """
        if self._get_addon_slug() is None:
            try:
                info = self._requests().get(
                    f"{self._supervisor_self_url()}/info",
                    headers={"Authorization": f"Bearer {self._ha_token()}"},
                    timeout=15,
                )
                info.raise_for_status()
                slug = info.json()["data"]["slug"]
            except (requests.RequestException, ValueError, KeyError, TypeError):
                return None
            if isinstance(slug, str) and self._addon_slug_re().fullmatch(slug):
                self._set_addon_slug(slug)
        return self._get_addon_slug()

    def addon_configuration(self) -> Response:
        """Return the Home Assistant path of this app's Configuration tab, or null when Supervisor cannot say."""
        # The worker token is enough here on purpose: unlike the routes that change
        # settings, this one changes nothing and its reply holds only the slug path,
        # which is no secret, so it needs no Ingress administrator.
        slug = self._addon_slug()
        # Home Assistant 2026.2 moved an app's pages to /config/app/<slug>/, and 2026.5 removed the old
        # /hassio/addon/<slug>/ panel, so that path opens a page that does not exist.
        return jsonify({"ok": True, "url": f"/config/app/{slug}/config" if slug else None})

    def get_update_status(self) -> Response:
        """Return the versions the page's update banners name: a restart to finish, an app update; null for none.

        It changes nothing and holds only version numbers and the slug path, so the worker token is enough.
        """
        status = update_status.read(self._ha_token())
        slug = self._addon_slug() if status.update_version else None
        return jsonify({"ok": True, **status.as_json(), "info_url": f"/config/app/{slug}/info" if slug else None})
