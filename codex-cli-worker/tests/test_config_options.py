"""The add-on Configuration page lists only options that a feature of this build reads and a test covers."""
import re
import unittest
from pathlib import Path

import yaml

WORKER = Path(__file__).resolve().parents[1]

# option -> (feature that reads it, source file that reads it, test file that proves it)
OPTIONS = {
    "model_choice": ("default model drop-down", "model_settings.py", "test_model_list.py"),
    "codex_model": ("default model for a chat", "model_settings.py", "test_server.py"),
    "model_pin": ("the one model a chat may run on", "model_settings.py", "test_sign_in_page.py"),
    "reasoning_effort_choice": ("default reasoning effort drop-down", "model_settings.py", "test_model_list.py"),
    "model_reasoning_effort": ("default reasoning effort", "model_settings.py", "test_conversations.py"),
    "reasoning_summary": ("reasoning headlines in the activity list", "model_settings.py", "test_activity.py"),
    "codex_sandbox": ("sandbox mode for a run", "model_settings.py", "test_approvals_approval_api.py"),
    "working_folder": ("the folder Codex starts in", "start_files.py", "test_codex_workdir.py"),
    "notify_service": ("questions and failures sent to a notify service", "notices.py", "test_choices.py"),
    "git_author_name": ("commit author and committer", "start_files.py", "test_git_author.py"),
    "git_author_email": ("commit author and committer", "start_files.py", "test_git_author.py"),
    "github_client_id": ("GitHub sign-in", "server.py", "test_github_routes.py"),
    "task_timeout_seconds": ("run time limit for a task", "message_run.py", "test_server_more.py"),
    "task_stall_seconds": ("stop a task that goes silent", "message_run.py", "test_sign_in_watchdog.py"),
    "simultaneous_chats": ("how many chats can work at the same time", "model_settings.py", "test_parallel_chats.py"),
    "full_snapshot": ("archive of the config folder before a message", "message_run.py", "test_backups.py"),
    "backup_retention_days": ("how long backups are kept", "model_settings.py", "test_backups.py"),
    "chat_retention_days": ("delete chats after days without a message", "retention.py", "test_retention.py"),
    "local_docs": ("local copy of the Home Assistant documentation", "ha_docs.py", "test_local_docs.py"),
    "warm_start": ("keep Codex running between messages", "message_session.py", "test_live_exchange.py"),
    # No effect since 0.7 (NO_EFFECT below). The names stay, and a token that is still saved is still masked.
    "ha_url": ("none: Codex gets the Supervisor's address", None, "test_ha_url_review.py"),
    "HA_TOKEN": ("only the mask of a value that is still saved", "masking.py", "test_ha_data.py"),
    "remote_control_name": ("machine name in the ChatGPT app", "routes_control.py", "test_remote_name_and_first_reply.py"),
    "interactions_to_keep": ("records kept for Download diagnostics", "routes_worker.py", "test_interaction_diagnostics_fix.py"),
    "install_integration": ("install the integration on each start", "integration_sync.py", "test_integration_sync.py"),
    "home_assistant_mcp": ("tools of the bundled Home Assistant MCP server", "hass_mcp.py", "test_ha_mcp_option.py"),
    "terminal": ("the terminal's door: administrators only, off by default", "terminal_door.py", "test_terminal_door.py"),
}


def read_form(key: str, text: str) -> re.Pattern:
    """The option is read, as .get("key") or ["key"], or through a name set to "key", not only listed in a table of defaults."""
    names = re.findall(r"""^(\w+)\s*=\s*["']%s["']\s*$""" % re.escape(key), text, re.M)
    keys = "|".join([r"""["']%s["']""" % re.escape(key)] + [r"\b%s\b" % re.escape(n) for n in names])
    return re.compile(r"""(\.get\(\s*|\[\s*)(%s)""" % keys)


MAX_DESCRIPTION_WORDS = 25
# One description is longer: it must also say what the choice does to the size of Home Assistant's backup.
LONGER_DESCRIPTIONS = {"working_folder": 33}
NO_EFFECT = ("ha_url", "HA_TOKEN")
CODE_WORDS = ("HA_TOKEN", "HA_URL", "_seconds", "_mib", "_days")


class ConfigurationOptionsTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.config = yaml.safe_load((WORKER / "config.yaml").read_text(encoding="utf-8"))
        cls.translations = yaml.safe_load((WORKER / "translations" / "en.yaml").read_text(encoding="utf-8"))["configuration"]

    def test_every_option_has_a_feature_and_a_test_and_no_option_is_missing(self):
        self.assertEqual(set(self.config["schema"]), set(OPTIONS), "add or remove the row in OPTIONS with the option")

    def test_defaults_and_schema_name_the_same_options(self):
        extra = set(self.config["options"]) - set(self.config["schema"])
        self.assertFalse(extra, f"default for an option the schema does not list: {sorted(extra)}")

    def test_each_option_is_read_by_its_feature(self):
        for key, (_feature, source, _test) in OPTIONS.items():
            with self.subTest(option=key):
                if source is None:
                    self.assertIn(key, NO_EFFECT)
                    for module in WORKER.glob("*.py"):
                        text = module.read_text(encoding="utf-8")
                        self.assertNotRegex(text, read_form(key, text), f"{module.name} reads {key}")
                    continue
                text = (WORKER / source).read_text(encoding="utf-8")
                self.assertRegex(text, read_form(key, text), f"{source} never reads {key} with .get or [ ]")

    def test_each_option_is_covered_by_a_test(self):
        for key, (_feature, _source, test) in OPTIONS.items():
            with self.subTest(option=key):
                text = (WORKER / "tests" / test).read_text(encoding="utf-8")
                self.assertRegex(text, r"\b%s\b" % re.escape(key), f"{test} never names {key}")

    def test_each_option_has_a_plain_label_and_description(self):
        self.assertEqual(set(self.translations), set(self.config["schema"]))
        for key, entry in self.translations.items():
            with self.subTest(option=key):
                self.assertTrue(entry.get("name", "").strip())
                self.assertTrue(entry.get("description", "").strip())

    def test_an_option_without_effect_keeps_its_name_and_says_so(self):
        for key in NO_EFFECT:
            with self.subTest(option=key):
                self.assertIn(key, self.config["schema"])
                self.assertIn("no effect", self.translations[key]["description"])

    def test_labels_are_plain_and_descriptions_stay_short(self):
        for key, entry in self.translations.items():
            with self.subTest(option=key):
                name = entry["name"]
                for word in CODE_WORDS:
                    self.assertNotIn(word, name, f"the name of {key} uses the code word {word}")
                words = len(entry["description"].split())
                limit = LONGER_DESCRIPTIONS.get(key, MAX_DESCRIPTION_WORDS)
                self.assertLessEqual(words, limit, f"the description of {key} has {words} words")

    def test_no_option_belongs_to_a_hidden_feature(self):
        names = " ".join(self.config["schema"]).lower()
        for word in ("schedul", "lead", "pause", "full_access"):
            self.assertNotIn(word, names)


if __name__ == "__main__":
    unittest.main()
