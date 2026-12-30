"""The built-in layer of the instructions: the app's own rules, sent with every chat, shown read-only in Settings.

The owner's AGENTS.md is the other layer. It takes priority: the built-in text says so in its first line, and
it is placed last in the developer instructions, directly before the AGENTS.md that Codex loads after them.
"""
import tempfile
import tomllib
import unittest
from pathlib import Path
from unittest.mock import patch

from test_server import server
from ha_data_mcp import STATUS_TOOLS

ROOT = Path(__file__).resolve().parents[1]
BUILTIN = ROOT / "builtin_instructions.md"
class BuiltinText(unittest.TestCase):
    """What the built-in text says."""

    def test_the_app_sends_the_shipped_file(self):
        self.assertEqual(server.BUILTIN_INSTRUCTIONS, BUILTIN.read_text(encoding="utf-8").strip())

    def test_it_names_the_chosen_working_folder(self):
        chosen = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        with patch.dict(server.state.working_folder_choice, {"folder": chosen}):
            text = server.builtin_instructions()
        self.assertIn(f"`{chosen}`", text)
        self.assertNotIn(str(server.paths.codex_workdir), text)
        self.assertNotIn("@@", text)

    def test_the_image_ships_it_beside_the_worker(self):
        dockerfile = (ROOT / "Dockerfile").read_text(encoding="utf-8")
        self.assertRegex(dockerfile, r"(?m)^COPY server\.py (\S+ )*builtin_instructions\.md( \S+)* /$")


class BuiltinReachesEveryChat(unittest.TestCase):
    """Page chats end their developer instructions with the built-in text."""

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.agents = Path(folder.name) / "AGENTS.md"
        self.agents.write_text("Synthetic owner rule: answer in French.\n", encoding="utf-8")
        patcher = patch.object(server.paths, "agents_path", self.agents)
        patcher.start()
        self.addCleanup(patcher.stop)

    def instructions(self):
        return {"page": server.build_page_instructions()}

    def test_each_path_ends_with_the_built_in_text_once(self):
        for path, text in self.instructions().items():
            with self.subTest(path=path):
                self.assertTrue(text.endswith(server.builtin_instructions() + "\n"))
                self.assertEqual(text.count(server.builtin_instructions()), 1)

    def test_the_owner_file_is_not_copied_into_the_developer_instructions(self):
        # Codex loads the owner's file itself, as user instructions after these; a copy here would rank above it.
        for path, text in self.instructions().items():
            with self.subTest(path=path):
                self.assertNotIn("Synthetic owner rule", text)

    # A page thread sends PAGE_INSTRUCTIONS (test_app_thread_store.py), and Codex loads AGENTS_PATH from its
    # home through CODEX_AGENTS_LINK (test_agents_home.py): together they give the placement this class checks.

    def test_rules_sent_through_exchange_info_carry_it_too(self):
        # A thread started outside the page gets the page rules from exchange_info; its size cap leaves room.
        self.assertLess(len(server.build_page_instructions().encode("utf-8")), 24 * 1024)


class BuiltinInSettings(unittest.TestCase):
    """Settings > Workspace instructions shows the built-in text read-only; saving never writes it."""

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.agents = Path(folder.name) / "AGENTS.md"
        for name, value in (("agents_path", self.agents),):
            patcher = patch.object(server.paths, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        patcher = patch.object(server, "api_token", return_value="tok")
        patcher.start()
        self.addCleanup(patcher.stop)
        self.client = server.app.test_client()
        self.headers = {"Authorization": "Bearer tok"}

    def test_the_shown_text_is_the_text_every_chat_gets(self):
        shown = self.client.get("/agents", headers=self.headers).get_json()["builtin"]
        self.assertEqual(shown, server.builtin_instructions())
        self.assertTrue(server.build_page_instructions().endswith(shown + "\n"))

    def test_saving_writes_only_the_owner_text(self):
        response = self.client.post("/agents", json={"content": "Synthetic owner rules."}, headers=self.headers)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(self.agents.read_text(encoding="utf-8"), "Synthetic owner rules.\n")
        self.assertEqual(self.client.get("/agents", headers=self.headers).get_json()["content"],
                         "Synthetic owner rules.\n")

    def test_the_page_shows_it_above_the_editor_and_never_sends_it(self):
        page = (ROOT / "web" / "index.html").read_text(encoding="utf-8")
        self.assertLess(page.index('id="builtin-text"'), page.index('id="agents"'))
        self.assertIn("Built in, updated with the app", page)
        script = (ROOT / "web" / "assets" / "studio.js").read_text(encoding="utf-8")
        self.assertIn('$("builtin-text").textContent = data.builtin', script)
        self.assertIn('api("agents", {content: $("agents").value})', script)


class ManagedConfigTests(unittest.TestCase):
    """The shipped managed config keeps the tool keys out of commands and outside feature decisions off, and no more."""

    def setUp(self):
        self.data = tomllib.loads((ROOT / "gate" / "managed_config.toml").read_text(encoding="utf-8"))

    def test_the_shipped_managed_config_excludes_the_tool_keys(self):
        policy = self.data["shell_environment_policy"]
        self.assertIn("HA_*_CAPABILITY", policy["exclude"])
        # With filters in the same table, Codex does not read exclude at all.
        self.assertNotIn("filters", policy)

    def test_the_managed_config_has_no_hooks(self):
        # 0.3.6 removed the command check; allow_managed_hooks_only with no managed hooks keeps every hook off.
        self.assertEqual(set(self.data), {"shell_environment_policy", "features"})

    def test_the_managed_config_only_turns_the_outside_feature_decisions_off(self):
        # That the pinned Codex takes the setting is proved in test_live_proofs_more.py.
        self.assertEqual(self.data["features"], {"statsig_gates": False})

    def test_the_image_installs_it_where_codex_reads_managed_config(self):
        dockerfile = (ROOT / "Dockerfile").read_text(encoding="utf-8")
        self.assertRegex(dockerfile, r"COPY gate/requirements\.toml gate/managed_config\.toml /etc/codex/")


class ClearRequestIsTheYes(unittest.TestCase):
    """The shipped texts treat a clear request as the yes and ask only for a missing thing or a real choice."""

    def ask_owner_description(self):
        return next(tool["description"] for tool in STATUS_TOOLS if tool["name"] == "ask_owner")

    def test_one_table_of_like_cases(self):
        # Each row: the text, every phrase of the new promise it must hold, and the phrases of the old
        # ask-first text it must not. Taking any new phrase out of any text turns its row red.
        table = {
            "page rules": (server.build_page_instructions(),
                           ("A clear request is the yes",
                            "do the work, then say in your answer what you did",
                            "Ask only when something is missing (a name that fits two devices, a real choice) "
                            "or when the step does more than was asked (it would also delete or change something else)",
                            '"Front porch" and "Back porch"'),
                           ("Go ahead", "Don't change anything", "whether to go ahead", "exactly what you would change")),
            "built-in text": (server.builtin_instructions(),
                              ("A clear request is the yes",
                               "do it, then say in one plain sentence what you did and with which devices",
                               "Ask only when something is missing (a name that fits more than one device, a real "
                               "choice) or a step would do more than was asked",
                               "Back up the file as `exchange_info` says and edit it",
                               "These three files take no `ha core check`",
                               "joined with `&&`, so one approval card covers them",
                               """ha-ws '{"type":"validate_config","triggers":[...],"conditions":[...],"actions":[...]}'""",
                               "an automation only and not a delete",
                               """| jq -e '.result, (.result | all(.valid))'`""",
                               "it prints the answer and stops the `&&` chain when a part is not valid",
                               "`automation.reload`",
                               '`{"id": "<its id>"}`',
                               "so the others keep running",
                               "the `reload` service of that domain",
                               "Read back, always",
                               """ha-ws '{"type":"automation/config","entity_id":"..."}'""",
                               "the state is not `unavailable`",
                               "after a delete and the reload the state is gone or `unavailable`",
                               "any other state means the delete did not arrive",
                               "in one command joined with `&&`, so one card covers them",
                               """jq -e '.state=="unavailable"'""",
                               "The removal runs only when the state is `unavailable`, never before",
                               """ha-ws '{"type":"config/entity_registry/remove","entity_id":"..."}'""",
                               "read back that the entity is gone",
                               "The same for a script and a scene",
                               "A reload answers success also when the file cannot be read",
                               "read the log, put the backup back, reload and say so",
                               "a new `!include` or any other file still needs one before a reload or restart"),
                              ("Go ahead", "Don't change anything", "First say in one plain sentence",
                               "run `ha core check` and the reload with the `reload` service of that domain")),
            "ask_owner description": (self.ask_owner_description(),
                                      ("A clear request is the yes",
                                       "Use it only when something is missing (a name that fits two devices, a real "
                                       "choice) or when the step would do more than was asked",
                                       "do the work, then say what you did in your answer"),
                                      ("Go ahead", "Don't change anything", "decision or a fact")),
        }
        for name, (text, kept, gone) in table.items():
            with self.subTest(text=name):
                for phrase in kept:
                    self.assertIn(phrase, text)
                for phrase in gone:
                    self.assertNotIn(phrase, text)


if __name__ == "__main__":
    unittest.main()
