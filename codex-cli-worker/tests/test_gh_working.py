"""The GitHub check asks for one repository that the sign-in can read and write, and nothing more.

A working repository (one git used through the add-on, or the one named with a token) that is lost or read only gets
its own line; the sign-in needs attention only when no writable one is left. More permissions or more repositories
are a note on the page, never a notice, an event or a refusal. Every name and token here is invented.
"""
from __future__ import annotations

import json
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_github_access import (  # noqa: E402  (it puts the worker folder on the path)
    APP_TOKEN, OTHER, PAT, REPO, THREAD, FakeHttp, GitRunnerCase, Response, ServiceCase, app_answers, repo_item, token_answers,
)

import github_access as gh  # noqa: E402

SHED = "example-owner/shed"


def two_installations(narrow):
    """The first installation holds the working repository with the minimum; the second holds OTHER."""
    answers = app_answers()
    answers[gh.API + "/user/installations"] = Response(200, {"installations": [
        {"id": 7, "account": {"login": "example-owner"}, "permissions": {"contents": "write", "metadata": "read"}},
        {"id": 8, "account": {"login": "example-org"}, "permissions": narrow}]})
    answers[gh.API + "/user/installations/8/repositories"] = Response(200, {"repositories": [
        {"full_name": OTHER, "private": True, "permissions": {"push": False, "pull": True}}]})
    return answers


class ExtraAccessIsNotAProblemTests(ServiceCase):
    def check_with(self, answers):
        self.http.gets = answers
        return self.service.check()

    def assert_quiet_ok(self, status):
        self.assertEqual(status["state"], "ok")
        self.assertIsNone(status["permission_problem"])
        self.assertEqual(self.events, [])
        self.assertEqual(self.notices, [])

    def test_repositories_added_raise_nothing(self):
        self.connect_app()
        status = self.check_with(app_answers(repos=(REPO, OTHER, SHED)))
        self.assert_quiet_ok(status)
        self.assertEqual(status["last_check"]["reason"], "")
        self.assertEqual(status["extra"], [OTHER, SHED])  # a note for the page, not a state

    def test_more_permissions_raise_nothing(self):
        self.connect_app()
        wider = {"contents": "write", "metadata": "read", "administration": "write", "issues": "write"}
        self.assert_quiet_ok(self.check_with(app_answers(permissions=wider)))
        self.assert_quiet_ok(self.check_with(app_answers(permissions={"contents": "admin", "metadata": "write"})))

    def test_a_narrower_second_installation_hides_nothing_and_raises_nothing(self):
        self.connect_app()
        self.assert_quiet_ok(self.check_with(two_installations({"contents": "read", "metadata": "read"})))

    def test_a_removed_or_read_only_repository_nobody_works_with_raises_nothing(self):
        self.connect_app()
        self.check_with(app_answers(repos=(REPO, OTHER)))
        self.service.accept()
        self.events.clear()
        self.assert_quiet_ok(self.check_with(app_answers(repos=(REPO,))))
        answers = app_answers(repos=(REPO, OTHER))
        answers[gh.API + "/user/installations/7/repositories"] = Response(200, {"repositories": [
            {"full_name": REPO, "private": True, "permissions": {"push": True}},
            {"full_name": OTHER, "private": True, "permissions": {"push": False}}]})
        self.assert_quiet_ok(self.check_with(answers))

    def test_a_named_repository_does_not_hide_the_token_inventory(self):
        self.http.gets = token_answers()
        self.http.gets[gh.API + "/user/repos"] = Response(200, [repo_item(REPO), repo_item(OTHER)])
        status = self.service.paste_token(PAT, REPO)
        self.assertEqual(status["state"], "ok")
        self.assertEqual(status["working"], [REPO])
        self.assertEqual({repo["full_name"] for repo in status["repositories"]}, {REPO, OTHER})
        self.assertEqual(status["usable_repositories"], [REPO])
        self.assertNotIn(PAT, json.dumps(status))


class LostMinimumIsAProblemTests(ServiceCase):
    def check_with(self, answers):
        self.http.gets = answers
        return self.service.check()

    def assert_one_warning(self, status, reason):
        self.assertEqual(status["state"], "access_changed")
        self.assertEqual(status["last_check"]["reason"], reason)
        self.assertEqual([event[1]["state"] for event in self.events], ["access_changed"])
        self.assertEqual(len(self.notices), 1)

    def test_the_working_repository_removed(self):
        """Its own line while the sign-in can still write to another repository; one warning when none is left."""
        self.connect_app()
        status = self.check_with(app_answers(repos=(OTHER,)))
        self.assertEqual((status["state"], status["missing"]), ("ok", [REPO]))
        self.assertEqual(status["usable_repositories"], [])  # OTHER is new: it needs Accept
        self.assertEqual((self.events, self.notices), ([], []))
        status = self.check_with(app_answers(repos=()))
        self.assert_one_warning(status, "no repository is reached")
        self.assertEqual(status["missing"], [REPO])

    def test_the_working_repository_read_only(self):
        self.connect_app()
        self.assert_one_warning(self.check_with(app_answers(push=False)), "read only")

    def test_contents_or_metadata_below_the_minimum(self):
        for permissions, reason in (({"contents": "read", "metadata": "read"}, "read only"),
                                    ({"metadata": "read"}, "no Contents access"),
                                    ({"contents": "write"}, "no Metadata read")):
            with self.subTest(reason=reason):
                self.service.store.clear()
                self.http.gets = app_answers()
                self.connect_app()
                self.assert_one_warning(self.check_with(app_answers(permissions=permissions)), reason)

    def test_accept_stops_watching_a_removed_working_repository(self):
        self.connect_app(working=(REPO, OTHER))
        self.check_with(app_answers(repos=(REPO,)))
        status = self.service.accept()
        self.assertEqual(status["state"], "ok")
        self.assertEqual(status["working"], [REPO])
        self.assertEqual(self.service.store.read_state()["working"], [REPO])


class NoAccessIsWidenedTests(ServiceCase):
    def test_an_added_repository_is_usable_only_after_accept(self):
        self.connect_app()
        self.http.gets = app_answers(repos=(REPO, OTHER))
        self.service.check()
        self.assertEqual(self.service.connected_repositories(), [REPO])
        self.assertEqual(self.service.runner.connected(), [REPO])
        self.service.accept()
        self.assertEqual(sorted(self.service.connected_repositories()), [OTHER, REPO])

    def test_an_added_repository_is_refused_with_a_pointer_to_accept(self):
        self.connect_app()
        self.http.gets = app_answers(repos=(REPO, OTHER))
        self.service.check()
        with self.assertRaisesRegex(gh.GitHubError, r"accept it under Settings > Accounts and connections > GitHub first"):
            self.service.runner.connected_name(OTHER)

    def test_accept_needs_a_change(self):
        self.connect_app()
        with self.assertRaises(gh.GitHubError):
            self.service.accept()


class WorkingRepositoriesTests(ServiceCase):
    def test_the_page_lists_only_working_repositories(self):
        self.http.gets = app_answers(repos=(REPO, OTHER, SHED))
        self.connect_app(working=())
        status = self.service.status()
        self.assertEqual(status["working"], [])
        self.assertEqual(len(status["repositories"]), 3)  # still counted, and still offered to clone or link
        self.service.remember_working(OTHER.upper())
        self.service.remember_working(OTHER)
        self.assertEqual(self.service.status()["working"], [OTHER])
        self.assertEqual(self.service.store.read_state()["working"], [OTHER.upper()])

    def test_a_repository_git_uses_while_github_answers_stays_remembered(self):
        self.connect_app(working=())
        service, answers = self.service, app_answers(repos=(REPO, OTHER))

        class GitDuringCheck(FakeHttp):
            def get(self, url, token, params=None):
                service.remember_working(OTHER)
                return super().get(url, token, params)

        self.service.http = GitDuringCheck(gets=answers)
        self.service.check()
        self.assertEqual(self.service.store.read_state()["working"], [OTHER])

    def test_nothing_is_remembered_without_a_sign_in(self):
        self.service.remember_working(REPO)
        self.assertEqual(self.service.store.read_state(), {})

    def test_a_new_sign_in_keeps_the_working_repositories(self):
        self.connect_app()
        self.service._complete_app(APP_TOKEN)
        self.assertEqual(self.service.status()["working"], [REPO])

    def test_with_no_working_repository_extra_or_missing_raise_nothing(self):
        self.connect_app(working=())
        self.http.gets = app_answers(repos=(OTHER,))
        status = self.service.check()
        self.assertEqual(status["state"], "ok")
        self.assertEqual(self.events, [])


class FollowUpTests(ServiceCase):
    """Accept, a new sign-in and the github_git list keep to the repositories the add-on can really use."""

    def check_with(self, answers):
        self.http.gets = answers
        return self.service.check()

    def test_accept_drops_a_working_repository_that_became_read_only(self):
        self.connect_app(working=(REPO, OTHER))
        answers = app_answers(repos=(REPO, OTHER))
        answers[gh.API + "/user/installations/7/repositories"] = Response(200, {"repositories": [
            {"full_name": REPO, "private": True, "permissions": {"push": True}},
            {"full_name": OTHER, "private": True, "permissions": {"push": False}}]})
        self.assertEqual(self.check_with(answers)["last_check"]["reason"], "read only")
        status = self.service.accept()
        self.assertEqual(status["state"], "ok")
        self.assertEqual(self.service.store.read_state()["working"], [REPO])
        self.assertEqual(self.service.connected_repositories(), [REPO])

    def test_accept_still_refuses_an_app_below_the_minimum(self):
        self.connect_app()
        self.check_with(app_answers(permissions={"contents": "read", "metadata": "read"}))
        with self.assertRaisesRegex(gh.GitHubError, "less than Contents read and write"):
            self.service.accept()
        self.assertEqual(self.service.store.read_state()["working"], [REPO])

    def test_accept_still_refuses_a_read_only_pasted_token(self):
        self.http.gets = token_answers()
        self.service.paste_token(PAT, REPO)
        self.assertEqual(self.check_with(token_answers(push=False))["state"], "access_changed")
        with self.assertRaisesRegex(gh.GitHubError, "less than Contents read and write"):
            self.service.accept()

    def test_a_new_sign_in_keeps_only_the_working_repositories_it_reaches(self):
        self.connect_app(working=(REPO, OTHER))
        self.http.gets = app_answers(repos=(REPO,))
        self.service._complete_app(APP_TOKEN)
        status = self.service.status()
        self.assertEqual(status["state"], "ok")
        self.assertEqual(status["missing"], [])
        self.assertEqual(self.service.store.read_state()["working"], [REPO])
        self.assertEqual(self.notices, [])

    def test_a_working_repository_is_judged_by_its_own_installation(self):
        answers = two_installations({"contents": "read", "metadata": "read"})
        answers[gh.API + "/user/installations/8/repositories"] = Response(200, {"repositories": [
            {"full_name": OTHER, "private": True, "permissions": {"push": True, "pull": True}}]})
        self.http.gets = answers
        self.service._complete_app(APP_TOKEN)
        self.service.remember_working(OTHER)
        status = self.check_with(answers)
        self.assertEqual(status["state"], "ok")
        self.assertEqual(self.service.connected_repositories(), [REPO])
        self.assertEqual(self.notices, [])

    def test_the_repos_operation_lists_only_accepted_repositories(self):
        self.connect_app()
        self.check_with(app_answers(repos=(REPO, OTHER)))
        answer = self.service.dispatch({"operation": "repos", "arguments": {}, "thread_id": THREAD})
        self.assertTrue(answer["ok"], answer)
        listed = json.loads(answer["text"])["repositories"]
        self.assertEqual([repo["full_name"] for repo in listed], [REPO])


class RunnerReportsUseTests(GitRunnerCase):
    def test_fetch_and_link_report_the_repository(self):
        used = []
        self.runner.used = used.append
        self.runner.prepare(str(self.repo))
        self.assertEqual(used, [REPO])
        real = gh.GitRunner(lambda: APP_TOKEN, lambda: [REPO], config_root=self.config, share_root=self.share,
                            used=used.append)
        self.assertTrue(real.link(REPO, str(self.repo))["ok"])
        self.assertEqual(used, [REPO, REPO])

    def test_a_refused_repository_is_not_reported(self):
        used = []
        real = gh.GitRunner(lambda: APP_TOKEN, lambda: [], config_root=self.config, share_root=self.share,
                            used=used.append)
        with self.assertRaises(gh.GitHubError):
            real.prepare(str(self.repo))
        self.assertEqual(used, [])


if __name__ == "__main__":
    unittest.main()
