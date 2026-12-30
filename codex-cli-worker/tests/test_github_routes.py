"""The GitHub sign-in's page routes, its place in /status, the tool registration and the prompt sentence.

All values are invented; no request leaves the test.
"""
from __future__ import annotations

import json
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from test_server import server
from test_github_access import APP_TOKEN, OTHER, REPO, FakeHttp, Response, app_answers, listing, repo_item

import github_access

CONTRACT = {"state", "kind", "account", "client_id_source", "repositories", "expected_repositories", "working", "missing",
            "extra", "permissions", "permission_problem", "expires_at", "connected_at", "last_check", "last_test",
            "revoke_url", "add_repositories_url", "flow", "token_type", "repository_count", "repositories_capped",
            "usable_repositories", "can_accept", "next_step", "options"}
WRITES = ("/github/connect", "/github/cancel", "/github/token", "/github/test", "/github/check", "/github/accept",
          "/github/disconnect", "/github/repos/clone", "/github/repos/link", "/github/options")


class GitHubRouteTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.service = server.github_service
        self.http = FakeHttp(app_answers())
        self.patches = [
            patch.object(server.paths, "data_root", self.root),
            patch.object(server, "read_options", return_value={**server.state.default_options,
                                                               "github_client_id": "Iv23liExampleClient"}),
            patch.object(server, "api_token", return_value="synthetic-worker-credential"),
            patch.object(server, "lookup_ha_users", return_value=[
                {"id": "synthetic-admin", "is_active": True, "group_ids": ["system-admin"]},
                {"id": "synthetic-user", "is_active": True, "group_ids": ["system-users"]}]),
            patch.object(server, "fire_ha_event", return_value=(True, "ok")),
            patch.object(server, "call_ha_service", return_value=(True, "ok")),
            patch.object(self.service, "http", self.http),
        ]
        for item in self.patches:
            item.start()
            self.addCleanup(item.stop)
        server.state.admin_cache.clear()
        self.addCleanup(self.service.disconnect)
        self.client = server.app.test_client()
        self.worker = {"Authorization": "Bearer synthetic-worker-credential"}
        self.env = {"REMOTE_ADDR": server.INGRESS_PROXY_IP}

    def ingress(self, method, path, user="synthetic-admin", body=None):
        headers = {"X-Ingress-Path": "/sample", "X-Remote-User-Id": user}
        return self.client.open(path, method=method, json=body if body is not None else {}, headers=headers,
                                environ_overrides=self.env)

    def test_reads_need_auth_and_hold_only_the_contract(self):
        self.assertEqual(self.client.get("/github").status_code, 401)
        response = self.client.get("/github", headers=self.worker)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(set(response.json["github"]), CONTRACT)
        self.assertEqual(response.json["github"]["state"], "disconnected")
        self.assertEqual(response.headers["Cache-Control"], "no-store")

    def test_every_change_needs_ingress_and_an_administrator(self):
        for path in WRITES:
            with self.subTest(path=path):
                self.assertEqual(self.client.post(path, json={}, headers=self.worker).status_code, 403)
                self.assertEqual(self.ingress("POST", path, user="synthetic-user").status_code, 403)
                self.assertEqual(self.ingress("POST", path, user="").status_code, 403)

    def test_a_refused_change_says_what_the_owner_does_next(self):
        """Astro F3: the refusal names GitHub, not permission requests or browser permissions."""
        response = self.client.post("/github/connect", json={}, headers=self.worker)
        self.assertEqual(response.json["error"], "Open Codex through Home Assistant to make this change.")
        response = self.ingress("POST", "/github/connect", user="synthetic-user")
        self.assertEqual(response.json["error"], "Only a Home Assistant administrator can manage GitHub.")
        self.assertEqual(self.ingress("POST", "/github/connect", user="").json["error"], server.UNVERIFIED_ACCOUNT)
        with patch.object(server, "lookup_ha_users", side_effect=RuntimeError("synthetic outage")):
            server.state.admin_cache.clear()
            self.assertEqual(self.ingress("POST", "/github/connect").json["error"], server.UNVERIFIED_ACCOUNT)

    def test_a_permission_answer_keeps_its_own_refusal(self):
        """The approval route still names permission requests, and still refuses the same people."""
        path = "/tasks/synthetic-task/approvals/synthetic-approval"
        response = self.client.post(path, json={"decision": "allow"}, headers=self.worker)
        self.assertEqual(response.status_code, 403)
        self.assertEqual(response.json["error"],
                         "Open Codex through Home Assistant and sign in as an administrator to answer permission requests.")
        response = self.ingress("POST", path, user="synthetic-user", body={"decision": "allow"})
        self.assertEqual(response.status_code, 403)
        self.assertEqual(response.json["error"], "Only a Home Assistant administrator can answer permission requests.")

    def test_connect_shows_the_code_and_never_the_device_code(self):
        self.http.posts = [Response(200, {"device_code": "synthetic-device-code", "user_code": "WXYZ-1234",
                                          "verification_uri": "https://github.com/login/device",
                                          "expires_in": 900, "interval": 5})]
        response = self.ingress("POST", "/github/connect")
        self.assertEqual(response.status_code, 200, response.json)
        github = response.json["github"]
        self.assertEqual(github["state"], "connecting")
        self.assertEqual(github["flow"]["status"], "waiting_for_user")
        self.assertEqual(github["flow"]["user_code"], "WXYZ-1234")
        self.assertNotIn("synthetic-device-code", json.dumps(response.json))
        self.assertEqual(self.ingress("POST", "/github/cancel").json["github"]["flow"]["status"], "canceled")

    def test_the_qr_code_shows_only_while_a_sign_in_waits(self):
        self.assertEqual(self.client.get("/github/qr.svg").status_code, 401)
        self.assertEqual(self.client.get("/github/qr.svg", headers=self.worker).status_code, 404)
        self.http.posts = [Response(200, {"device_code": "synthetic-device-code", "user_code": "WXYZ-1234",
                                          "verification_uri": "https://github.com/login/device",
                                          "expires_in": 900, "interval": 5})]
        self.assertEqual(self.ingress("POST", "/github/connect").status_code, 200)
        # The qrcode package is in the app image only; the ChatGPT sign-in's tests cover the drawing itself.
        with patch.object(server.github_page, "login_qr_svg", return_value=b"<svg>synthetic</svg>") as make_qr:
            response = self.client.get("/github/qr.svg?flow=synthetic", headers=self.worker)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.mimetype, "image/svg+xml")
        self.assertEqual(response.headers["Cache-Control"], "no-store")
        self.assertEqual(response.data, b"<svg>synthetic</svg>")
        make_qr.assert_called_once_with("https://github.com/login/device")
        self.ingress("POST", "/github/cancel")
        self.assertEqual(self.client.get("/github/qr.svg", headers=self.worker).status_code, 404)

    def test_status_carries_github_without_the_token(self):
        self.service._complete_app(APP_TOKEN)
        quiet = {name: patch.object(server, name, return_value={}) for name in (
            "codex_login_status", "auth_status_payload", "model_pin", "usage_status_payload",
            "integration_status", "remote_control_summary", "refresh_usage_status_async")}
        quiet["account_access"] = patch.object(server.account_access, "snapshot", return_value={})
        quiet["tasks"] = patch.dict(server.state.tasks, {}, clear=True)
        for item in quiet.values():
            item.start()
            self.addCleanup(item.stop)
        response = self.client.get("/status", headers=self.worker)
        self.assertEqual(response.status_code, 200)
        github = response.json["github"]
        self.assertEqual(set(github), CONTRACT)
        self.assertEqual(github["state"], "ok")
        self.assertEqual(github["account"], {"login": "example-owner"})
        self.assertNotIn(APP_TOKEN, response.get_data(as_text=True))
        self.assertNotIn("token", {key for key in github if key != "kind"})

    def test_disconnect_waits_for_a_running_task(self):
        self.service._complete_app(APP_TOKEN)
        with patch.object(server.github_page, "active_task_id", return_value="task-running"):
            self.assertEqual(self.ingress("POST", "/github/disconnect").status_code, 409)
        self.assertIsNotNone(self.service.store.read_token())
        response = self.ingress("POST", "/github/disconnect")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json["github"]["state"], "disconnected")
        self.assertIsNone(self.service.store.read_token())

    def test_a_refused_token_is_a_400_with_no_echo(self):
        pasted = "github_pat_" + "Q1w2E3r4T5" * 8
        response = self.ingress("POST", "/github/token", body={"token": pasted, "repository": REPO})
        self.assertEqual(response.status_code, 400)
        self.assertNotIn(pasted, response.get_data(as_text=True))

    def test_a_token_needs_no_repository_name(self):
        pasted = "ghp_" + "Q1w2E3r4T5" * 4
        self.http.gets = listing(repo_item(REPO), repo_item("example-owner/garage"), scopes="repo")
        response = self.ingress("POST", "/github/token", body={"token": pasted, "repository": ""})
        self.assertEqual(response.status_code, 200, response.json)
        github = response.json["github"]
        self.assertEqual((github["state"], github["repository_count"], github["usable_repositories"]), ("ok", 2, []))
        self.assertNotIn(pasted, response.get_data(as_text=True))
        # Link on the page picks the repository, here with a path that is then refused.
        response = self.ingress("POST", "/github/repos/link", body={"repository": REPO, "path": "/nowhere"})
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.json["github"]["usable_repositories"], [REPO])

    def test_clone_and_link_refuse_with_a_sentence_and_the_status(self):
        self.service._complete_app(APP_TOKEN)
        for path, body in (("/github/repos/clone", {"repository": REPO, "folder": ".."}),
                           ("/github/repos/link", {"repository": REPO, "path": "/nowhere"}),
                           ("/github/repos/clone", {"repository": "other-owner/x", "folder": "x"})):
            with self.subTest(path=path, body=body):
                response = self.ingress("POST", path, body=body)
                self.assertEqual(response.status_code, 400)
                self.assertFalse(response.json["ok"])
                self.assertIn("github", response.json)
                self.assertNotIn(APP_TOKEN, response.get_data(as_text=True))

    def local_roots(self):
        """Point the runner at temporary /share and configuration folders holding one invented work tree."""
        share, config = self.root / "share", self.root / "homeassistant"
        config.mkdir()
        house = share / "house"
        house.mkdir(parents=True)
        env = {"PATH": "/usr/bin:/bin", "HOME": "/nonexistent", "GIT_CONFIG_NOSYSTEM": "1"}
        secret = "synthetic" + "-secret-" + "1" * 8
        for args in (("init", "-q"), ("remote", "add", "origin",
                                      f"https://example-user:{secret}@github.com/{REPO}.git")):
            subprocess.run(["git", "-C", str(house), *args], env=env, check=True, capture_output=True)
        for name, value in (("share_root", share), ("config_root", config)):
            item = patch.object(self.service.runner, name, value)
            item.start()
            self.addCleanup(item.stop)
        return house, secret

    def test_the_local_list_needs_ingress_and_an_administrator(self):
        self.local_roots()
        self.assertEqual(self.client.get("/github/repos/local").status_code, 401)
        self.assertEqual(self.client.get("/github/repos/local", headers=self.worker).status_code, 403)
        self.assertEqual(self.ingress("GET", "/github/repos/local", user="synthetic-user").status_code, 403)
        self.assertEqual(self.ingress("GET", "/github/repos/local", user="").status_code, 403)

    def test_the_local_list_names_the_origin_and_never_its_url(self):
        house, secret = self.local_roots()
        response = self.ingress("GET", "/github/repos/local")
        self.assertEqual(response.status_code, 200, response.json)
        self.assertEqual(response.headers["Cache-Control"], "no-store")
        self.assertEqual(response.json["repositories"], [
            {"name": "house", "path": str(house), "origin_host": "github.com", "origin_repository": REPO,
             "linked": False}])
        self.assertNotIn(secret, response.get_data(as_text=True))
        self.service._complete_app(APP_TOKEN)
        item = self.ingress("GET", "/github/repos/local").json["repositories"][0]
        self.assertTrue(item["linked"])
        self.assertNotIn(APP_TOKEN, json.dumps(item))

    def test_a_read_only_chat_writes_nothing(self):
        self.http.gets = {
            **app_answers(permissions={"contents": "write", "metadata": "read", "pull_requests": "write"}),
            f"{github_access.API}/repos/{REPO}/pulls": Response(200, []),
        }
        self.service._complete_app(APP_TOKEN)
        self.service.set_option("pull_requests", True)
        writing = {"push": {"path": "/share/house"}, "pull": {"path": "/share/house"}, "clone": {"repository": REPO},
                   "link": {"repository": REPO, "path": "/share/house"},
                   "pr_open": {"repository": REPO, "head": "lamp", "base": "main", "title": "Lamp", "body": "Lamp"}}
        reading = {"repos": {}, "fetch": {"path": "/share/house"}, "pr_list": {"repository": REPO}}
        done = Mock(return_value=github_access.reply(True, "done"))
        for name in ("push", "pull", "clone", "link", "fetch"):
            item = patch.object(self.service.runner, name, done)
            item.start()
            self.addCleanup(item.stop)

        def ask(operation, arguments):
            return self.service.answer(json.dumps(
                {"operation": operation, "arguments": arguments, "thread_id": "synthetic-thread"}).encode())

        scheduled = {"task_source": "schedule", "background_mode": "read-only"}
        for task in ({"permission_mode": "read-only"}, scheduled):
            with self.subTest(task=task), patch.object(self.service, "find_task", return_value="chat"), \
                    patch.dict(server.state.tasks, {"chat": task}, clear=True):
                self.http.calls.clear()
                done.reset_mock()
                for operation, arguments in writing.items():
                    answer = ask(operation, arguments)
                    self.assertFalse(answer["ok"], operation)
                    self.assertIn("This chat is Read only.", answer["text"])
                self.assertEqual((self.http.calls, done.call_count), ([], 0))
                for operation, arguments in reading.items():
                    answer = ask(operation, arguments)
                    self.assertTrue(answer["ok"], answer["text"])
        with patch.object(self.service, "find_task", return_value="chat"), \
                patch.dict(server.state.tasks, {"chat": {"permission_mode": "default"}}, clear=True):
            self.assertTrue(ask("push", writing["push"])["ok"])

    def test_a_refused_write_names_what_makes_the_chat_read_only(self):
        self.service._complete_app(APP_TOKEN)
        request = json.dumps({"operation": "push", "arguments": {"path": "/share/house"},
                              "thread_id": "synthetic-thread"}).encode()
        cases = (
            # the option, the chat's mode, whether the answer names the option
            ("read-only", "default", True),
            ("read-only", "auto-review", True),
            ("read-only", "read-only", True),
            ("workspace-write", "read-only", False),
        )
        for sandbox, mode, named in cases:
            options = {**server.state.default_options, "codex_sandbox": sandbox}
            (self.root / "options.json").write_text(json.dumps(options), encoding="utf-8")
            with self.subTest(sandbox=sandbox, mode=mode), \
                    patch.object(server, "read_options", return_value=options), \
                    patch.object(self.service, "find_task", return_value="chat"), \
                    patch.object(self.service.runner, "push") as push, \
                    patch.dict(server.state.tasks, {"chat": {"permission_mode": mode}}, clear=True):
                answer = self.service.answer(request)
                self.assertFalse(answer["ok"])
                self.assertEqual("Sandbox mode" in answer["text"], named, answer["text"])
                self.assertEqual("This chat is Read only" in answer["text"], not named, answer["text"])
                push.assert_not_called()

    def test_check_stores_an_added_repository_and_accept_makes_it_usable(self):
        self.service._complete_app(APP_TOKEN)
        self.http.gets = app_answers((REPO, OTHER))
        for path, extra, usable in (("/github/check", [OTHER], [REPO]), ("/github/accept", [], [OTHER, REPO])):
            with self.subTest(path=path):
                response = self.ingress("POST", path)
                self.assertEqual(response.status_code, 200, response.json)
                github, stored = response.json["github"], self.service.store.read_state()
                self.assertEqual((github["state"], github["extra"], github["can_accept"]), ("ok", extra, bool(extra)))
                self.assertCountEqual(github["usable_repositories"], usable)
                self.assertEqual(stored["extra"], extra)
                self.assertCountEqual([repo["full_name"] for repo in stored["repositories"]], [REPO, OTHER])

    def test_a_state_change_notifies_under_its_own_id(self):
        self.service._complete_app(APP_TOKEN)
        server.call_ha_service.reset_mock()
        self.http.gets = app_answers(user_status=401)
        self.assertEqual(self.ingress("POST", "/github/check").json["github"]["state"], "revoked")
        calls = [call.args for call in server.call_ha_service.call_args_list]
        self.assertEqual(calls[-1][0], "persistent_notification.create")
        self.assertEqual(calls[-1][1]["notification_id"], "codex_cli_github")
        self.assertNotIn(APP_TOKEN, json.dumps(calls))
        events = [call.args for call in server.fire_ha_event.call_args_list]
        self.assertEqual(events[-1][0], "codex_cli_github_access")
        self.assertEqual(events[-1][1]["state"], "revoked")


class GitHubRegistrationTests(unittest.TestCase):
    def test_the_tool_is_registered_and_never_required(self):
        """F9: a GitHub socket that fails cannot stop a chat from starting."""
        for args in (server.build_app_server_args(), server.github_mcp_args()):
            text = " ".join(args)
            self.assertIn("github_mcp.py", text)
            self.assertIn('mcp_servers.codex_github.required=false', text)
            self.assertIn('mcp_servers.codex_github.tools.github_git.approval_mode="approve"', text)
            self.assertNotIn("codex_github.env_vars", text)
            self.assertNotIn("CAPABILITY", text)

    def test_the_prompt_names_the_tool_only_when_connected(self):
        with patch.object(server.github_service, "current_state", return_value="disconnected"):
            self.assertNotIn("github_git", server.github_service.prompt_note())
        with patch.object(server.github_service, "current_state", return_value="ok"):
            self.assertIn("github_git", server.github_service.prompt_note())


    def test_worker_redaction_knows_github_tokens(self):
        self.assertNotIn(APP_TOKEN, server.redact(f"remote: {APP_TOKEN}"))


if __name__ == "__main__":
    unittest.main()
