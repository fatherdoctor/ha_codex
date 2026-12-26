"""The built-in layer of the instructions: the app's own rules, sent with every chat, shown read-only in Settings.

The owner's AGENTS.md is the other layer. It takes priority: the built-in text says so in its first line, and
it is placed last in the developer instructions, directly before the AGENTS.md that Codex loads after them.
"""
import re
import tempfile
import tomllib
import unittest
from pathlib import Path
from unittest.mock import patch

from test_server import server

import verification_mcp

ROOT = Path(__file__).resolve().parents[1]
BUILTIN = ROOT / "builtin_instructions.md"
PRIORITY = "The owner's AGENTS.md takes priority over anything here, including Secrets and Git and GitHub."
# The sections that take a person through a whole job with tools that only the page has.
JOURNEYS = ("Building an Automation", "Adding a Device")


def section(heading: str) -> str:
    """The words of one "## heading" section of the built-in text, on one line."""
    return " ".join(server.builtin_instructions().split(f"## {heading}", 1)[1].split("\n## ", 1)[0].split())


def named_tools(text: str) -> set[str]:
    """The Home Assistant tools that a text names as `server.tool`."""
    return set(re.findall(r"`(home_assistant\w*\.\w+)`", text))


def registered_tools(args: list[str]) -> set[str]:
    """The tools that a launch registers, as server.tool."""
    found = re.findall(r"(?m)^mcp_servers\.(\w+)\.tools\.(\w+)\.approval_mode=", "\n".join(args))
    return {".".join(tool) for tool in found}


class BuiltinText(unittest.TestCase):
    """What the built-in text says."""

    def test_the_app_sends_the_shipped_file(self):
        self.assertEqual(server.BUILTIN_INSTRUCTIONS, BUILTIN.read_text(encoding="utf-8").strip())

    def test_the_owner_priority_is_its_first_rule(self):
        lines = [line for line in server.BUILTIN_INSTRUCTIONS.splitlines() if line.strip()]
        self.assertTrue(lines[0].startswith("# Codex - Home Assistant Add-on"))
        self.assertEqual(lines[1], PRIORITY)

    def test_it_names_the_folders_the_app_uses(self):
        paths = section("Available Paths")
        for path in (server.CONFIG_ROOT, server.ADDON_CONFIG_ROOT, "/share", server.MEDIA_ROOT, server.CODEX_WORKDIR):
            with self.subTest(path=str(path)):
                self.assertIn(f"`{Path(path).as_posix()}`", paths)
        self.assertIn(f"`{server.OLD_CONFIG_ROOT}` does NOT exist", section("Path Mapping"))

    def test_it_names_the_chosen_working_folder(self):
        chosen = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        with patch.dict(server.working_folder_choice, {"folder": chosen}):
            text = server.builtin_instructions()
        self.assertIn(f"`{chosen}`", text)
        self.assertNotIn(str(server.CODEX_WORKDIR), text)
        self.assertNotIn("@@", text)

    def test_it_keeps_secrets_out_of_chat_files_and_commits(self):
        # The sandbox hides no secret file, as in the Claude add-on: these lines keep secrets out of chat.
        secrets = section("Secrets")
        for words in ("Never show, copy, log or send a secret", "`!secret mqtt_password`", "`/homeassistant/secrets.yaml`",
                      "`/homeassistant/.storage`", "Never copy them elsewhere", "not even partly redacted"):
            with self.subTest(words=words):
                self.assertIn(words, secrets)

    def test_it_keeps_private_data_out_of_git_and_github(self):
        git = section("Git and GitHub")
        for words in ("read the staged diff", "`secrets.yaml`", "`.storage/`", "`memory/`", "databases", "logs",
                      "backups", "diagnostics", "`.gitignore`", "Ask the owner before the first push",
                      "New repositories are private"):
            with self.subTest(words=words):
                self.assertIn(words, git)

    def test_it_is_plain_ascii(self):
        self.assertTrue(server.BUILTIN_INSTRUCTIONS.isascii())

    def test_home_assistant_guidance_matches_each_paths_tools(self):
        integration = server.BUILTIN_INSTRUCTIONS.split("## Home Assistant Integration\n", 1)[1]
        integration = integration.split("\n## ", 1)[0]
        # The page's part comes first and the part for every chat last.
        parts = re.split(r"(?m)^### .+\n", integration)
        page, shared = parts[1], parts[-1]
        shared += " " + section("Apps (Add-ons)") + " " + section("Reading Home Assistant Logs")
        common_tools = {"home_assistant_call.call", "home_assistant_call.app", "home_assistant_call.app_read"}
        # The ChatGPT app has no setup tools: the parts for every chat name the common tools only.
        self.assertEqual(named_tools(shared), common_tools)
        cases = (
            (server.build_app_server_args, page, " ".join(map(section, JOURNEYS)), verification_mcp.TOOL,
             {"home_assistant.verify", "home_assistant_data.exchange_info",
              "home_assistant_data.history", "home_assistant_data.statistics",
              "home_assistant_setup.automation", "home_assistant_setup.automation_read",
              "home_assistant_setup.device", "home_assistant_setup.device_read"},
             {"entity", "find", "logs", "config_check", "dashboard_readback"}),
        )
        for launch, guidance, journeys, schema, tools, operations in cases:
            references = named_tools(guidance + shared + journeys)
            mentioned_operations = set(re.findall(r"`(\w+)`", guidance))
            mentioned_operations.update(re.findall(r'"operation"\s*:\s*"(\w+)"', guidance))
            supported_operations = schema["inputSchema"]["properties"]["operation"]["enum"]
            for bundled in (True, False):
                with self.subTest(path=launch.__name__, bundled=bundled):
                    with patch.object(server, "read_options", return_value={"home_assistant_mcp": bundled}):
                        args = launch()
                    self.assertEqual(references, tools | common_tools)
                    self.assertLessEqual(references, registered_tools(args))
                    self.assertEqual(mentioned_operations, operations)
                    self.assertLessEqual(mentioned_operations, set(supported_operations))

    def test_the_journeys_name_only_tools_and_screens_that_the_page_has(self):
        with patch.object(server, "read_options", return_value={}):
            registered = registered_tools(server.build_app_server_args())
        # The screens are the ones that the page's own Markdown opens.
        script = (ROOT / "web" / "assets" / "markdown.js").read_text(encoding="utf-8")
        screens = [form.replace("\\\\", "\\") for form in re.findall(r'(?m)^  "(/config/[^"]+)",$', script)]
        self.assertEqual(len(screens), 5)
        setup = "home_assistant_setup."
        cases = (
            ("Building an Automation", {setup + "automation", setup + "automation_read", "home_assistant_call.call"}),
            ("Adding a Device", {setup + "device", setup + "device_read"}),
        )
        self.assertEqual(tuple(heading for heading, _ in cases), JOURNEYS)
        for heading, needed in cases:
            with self.subTest(section=heading):
                text = section(heading)
                self.assertTrue(text.isascii())
                self.assertIn("`ask_owner`", text)
                tools = named_tools(text) | {"home_assistant_data.ask_owner"}
                self.assertLessEqual(needed, tools)
                self.assertLessEqual(tools, registered)
                targets = re.findall(r"\]\(([^)]+)\)", text) + re.findall(r"`(/[^`]+)`", text)
                self.assertTrue(targets)
                for target in targets:
                    self.assertTrue(any(re.fullmatch(form, target) for form in screens), target)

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
        patcher = patch.object(server, "AGENTS_PATH", self.agents)
        patcher.start()
        self.addCleanup(patcher.stop)

    def instructions(self):
        return {"page": server.build_page_instructions()}

    def test_each_path_ends_with_the_built_in_text_once(self):
        for path, text in self.instructions().items():
            with self.subTest(path=path):
                self.assertTrue(text.endswith(server.builtin_instructions() + "\n"))
                self.assertEqual(text.count(PRIORITY), 1)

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
        for name, value in (("AGENTS_PATH", self.agents),):
            patcher = patch.object(server, name, value)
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
    """The shipped managed config keeps the tool keys out of commands for every client, and holds nothing else."""

    def setUp(self):
        self.data = tomllib.loads((ROOT / "gate" / "managed_config.toml").read_text(encoding="utf-8"))

    def test_the_shipped_managed_config_excludes_the_tool_keys(self):
        policy = self.data["shell_environment_policy"]
        self.assertIn("HA_*_CAPABILITY", policy["exclude"])
        # With filters in the same table, Codex does not read exclude at all.
        self.assertNotIn("filters", policy)

    def test_the_managed_config_has_no_hooks(self):
        # 0.3.6 removed the command check; allow_managed_hooks_only with no managed hooks keeps every hook off.
        self.assertEqual(set(self.data), {"shell_environment_policy"})

    def test_the_image_installs_it_where_codex_reads_managed_config(self):
        dockerfile = (ROOT / "Dockerfile").read_text(encoding="utf-8")
        self.assertRegex(dockerfile, r"COPY gate/requirements\.toml gate/managed_config\.toml /etc/codex/")


if __name__ == "__main__":
    unittest.main()
