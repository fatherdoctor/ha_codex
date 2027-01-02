"""The guide names each slash command of the page, the README's links into the guide reach a heading, the docs
a user reads say what 0.7 does with Home Assistant access, the setup parts of the guide and of the pages that
repeat it keep the one order: Open Web UI, then the restart, then Discovered:, and the root page's download
note ends its step range at the step that adds the integration."""
import json
import re
import unittest
from pathlib import Path

import pytest
import yaml

WORKER = Path(__file__).resolve().parent.parent


def anchor(heading):
    """The link name that GitHub gives a heading."""
    return re.sub(r"[^\w\- ]", "", heading.lower()).strip().replace(" ", "-")


class GuideTests(unittest.TestCase):
    def setUp(self):
        self.guide = (WORKER / "DOCS.md").read_text(encoding="utf-8")

    def test_the_guide_names_the_commands_of_the_page(self):
        script = (WORKER / "web" / "assets" / "chat-commands.js").read_text(encoding="utf-8")
        commands = set(re.findall(r'^    name: "(\w+)",$', script, re.MULTILINE))
        self.assertTrue(commands)
        section = self.guide.split("\n## Slash commands\n", 1)[1].split("\n## ", 1)[0]
        rows = "\n".join(line.split("|")[1] for line in section.splitlines() if line.startswith("| `/"))
        self.assertEqual(set(re.findall(r"`/(\w+)`", rows)), commands)

    def test_the_readme_links_reach_a_heading_of_the_guide(self):
        readme = (WORKER.parent / "README.md").read_text(encoding="utf-8")
        links = set(re.findall(r"\(codex-cli-worker/DOCS\.md#([^)]+)\)", readme))
        self.assertTrue(links)
        headings = {anchor(text) for text in re.findall(r"^#+ (.+)$", self.guide, re.MULTILINE)}
        self.assertEqual(links - headings, set())

    def test_the_integration_readme_lists_every_entity(self):
        integration = WORKER.parent / "custom_components" / "codex_cli"
        translations = json.loads((integration / "translations" / "en.json").read_text(encoding="utf-8"))
        readme = (integration / "README.md").read_text(encoding="utf-8")
        section = readme.split("\n## Entities\n", 1)[1].split("\n## ", 1)[0]
        documented = set(re.findall(r"^- \*\*(.+?)\*\*", section, re.MULTILINE))
        for platform, entities in translations["entity"].items():
            for entity, translation in entities.items():
                with self.subTest(platform=platform, entity=entity):
                    self.assertIn(translation["name"], documented)


class HomeAssistantAccessDocsTests(unittest.TestCase):
    """The docs a user reads say what 0.7 does with Home Assistant access: the key in the environment,
    the MCP server first and then the shell with `ha`, `curl` and `ha-ws`, the add-on's own Home
    Assistant tools gone, an automation edited in its YAML file, checked and reloaded, and a card for each command
    with the key in Ask for approval. Every check is scoped to the doc, section or paragraph the change wrote, so
    the test is red with the 0.6 docs and turns red when any one part of the change is taken out."""

    ROOT = WORKER.parent

    # One row per place the change wrote: the doc, ("section", heading) or ("para", opening words) or None for the
    # whole doc, the facts the new text must hold there, and the 0.6 text that must no longer be there.
    CASES = (
        ("codex-cli-worker/DOCS.md", ("section", "## How Codex works with Home Assistant"),
         ("`SUPERVISOR_TOKEN`", "`HA_TOKEN`", "`HA_URL`", "`ha`", "`curl`", "`ha-ws`",
          "you see a card with the full command first", "edits automations directly in their YAML file"),
         ("the card that asked before a save",)),
        ("codex-cli-worker/DOCS.md", ("section", "## Build an automation or add a device"),
         ("automations.yaml", "checks the automation alone", "reloads only that one", "reads the change back",
          "one card covers them", "A delete needs no check", "`ha core check`"),
         ("own editor", "from that editor", "It runs `ha core check` and reloads the automation",
          "before each of those steps")),
        ("codex-cli-worker/DOCS.md", None,
         ("with the `ha` command in", "shows a card before it runs"),
         ("like before a change to a device",)),
        ("README.md", ("section", "## What it does"),
         ("`SUPERVISOR_TOKEN`", "`HA_TOKEN`", "`ha-ws`",
          "codex-cli-worker/DOCS.md#how-codex-works-with-home-assistant"),
         ()),
        ("README.md", ("section", "## An example, step by step"),
         ("automations.yaml", "`ha core check`", "keeps a copy", "checks and reloads"),
         ("asks to save the automation", "own automation editor", "Home Assistant saves the automation")),
        ("codex-cli-worker/README.md", ("section", "## Features"),
         ("`SUPERVISOR_TOKEN`", "`HA_TOKEN`", "`ha-ws`", "shows a card"),
         ()),
        ("docs/app-reference.md", ("section", "## Checks and dashboard changes"),
         ("first", "`ha`", "`curl`", "`ha-ws`"),
         ()),
        ("docs/app-reference.md", ("para", "Codex uses the Home Assistant MCP server first."),
         ("in Ask for approval you get a permission card", "For operations MCP doesn't cover", "`ha-ws`", "`ha core check`"),
         ()),
        ("docs/app-reference.md", ("section", "### Changes to the house"),
         ("has no tools of its own for Home Assistant", "edited in its YAML file", "`ha core check`"),
         ("starts no Home Assistant tool server of its own",)),
        ("docs/app-reference.md", ("para", "**What it can reach.**"),
         ("The Supervisor token is in the shell's environment", "`SUPERVISOR_TOKEN` and `HA_TOKEN`"),
         ("The Supervisor token is not in the shell's environment",)),
        ("docs/app-reference.md", None,
         ("an approval adds no credential a command did not already hold",),
         ("expose the Supervisor token to Codex",)),
        ("codex-cli-worker/VERIFICATION.md", ("para", "**Codex can check its own work in Home Assistant during a task:**"),
         ("the key is in the environment",),
         ("no `HA_TOKEN` setting",)),
        ("codex-cli-worker/VERIFICATION.md", ("section", "## Task tools"),
         ("registers no tool server of its own", "shows a card before it runs"),
         ("registers a trusted `home_assistant` stdio MCP server for each task",
          "registers no tool server of its own for a task")),
        ("codex-cli-worker/VERIFICATION.md", ("section", "## Authentication"),
         ("with the key in its environment",),
         ("for the two tools that manage apps",)),
        ("codex-cli-worker/VERIFICATION.md", ("section", "## Credential and recovery boundaries"),
         ("`SUPERVISOR_TOKEN`", "`HA_TOKEN`", "`HA_URL`", "a user is asked"),
         ("Supervisor credentials are removed from AI subprocess environments", "retains its opt-in behavior")),
    )

    def section(self, text, heading):
        """The part of a document from a heading line up to the next heading of level one or two."""
        self.assertIn(heading, text, heading)
        start = text.index(heading) + len(heading)
        end = re.compile(r"\n#{1,2} ").search(text, start)
        return text[start:end.start() if end else len(text)]

    def paragraph(self, text, opening):
        """The paragraph of a document that starts with the given opening words."""
        self.assertIn(opening, text, opening)
        return next(part for part in text.split("\n\n") if part.startswith(opening))

    def test_each_place_says_the_new_rule_and_not_the_old_one(self):
        for name, locator, required, forbidden in self.CASES:
            text = (self.ROOT / name).read_text(encoding="utf-8")
            if locator is None:
                part = text
            elif locator[0] == "section":
                part = self.section(text, locator[1])
            else:
                part = self.paragraph(text, locator[1])
            for fact in required:
                with self.subTest(doc=name, place=locator, fact=fact):
                    self.assertIn(fact, part)
            for old in forbidden:
                with self.subTest(doc=name, place=locator, old=old):
                    self.assertNotIn(old, part)

    def test_no_document_names_the_other_addon(self):
        """No Markdown document of the repository names the other add-on."""
        pattern = re.compile(r"\bclaude\b", re.IGNORECASE)
        found = []
        for path in sorted(self.ROOT.rglob("*.md")):
            if ".git" in path.parts:
                continue
            text = path.read_text(encoding="utf-8")
            for lineno, line in enumerate(text.splitlines(), 1):
                if pattern.search(line):
                    found.append(f"{path.relative_to(self.ROOT).as_posix()}:{lineno}")
        self.assertEqual(found, [])


class SetupOrderTests(unittest.TestCase):
    """The setup part of the guide, the two setup parts of the root page, and the integration's page all put
    **Open Web UI** before the restart and the restart before **Discovered:** — the chat is signed in and used
    first, and the integration comes only after. One row per place; the check is the order of the three marks in
    the part, never a whole sentence, so the wording around them may change. The two README rows are red on the
    pre-change pages (Quick start held no "Open Web UI" at all, and Installation chose it in step 5 after the
    restart in step 3); the guide and the integration page already held the order, and their rows guard that it
    stays."""

    ROOT = WORKER.parent

    CASES = (
        ("codex-cli-worker/DOCS.md", ("section", "## Install and sign in")),
        ("README.md", ("section", "## Quick start")),
        ("README.md", ("section", "## Installation")),
        ("custom_components/codex_cli/README.md", ("section", "## Installation")),
    )

    MARKS = ("Open Web UI", "restart", "Discovered:")

    def section(self, text, heading):
        """The part of a document from a heading line up to the next heading of level one or two."""
        self.assertIn(heading, text, heading)
        start = text.index(heading) + len(heading)
        end = re.compile(r"\n#{1,2} ").search(text, start)
        return text[start:end.start() if end else len(text)]

    def test_web_ui_before_restart_before_discovered(self):
        for name, locator in self.CASES:
            part = self.section((self.ROOT / name).read_text(encoding="utf-8"), locator[1]).lower()
            positions = {mark: part.find(mark.lower()) for mark in self.MARKS}
            with self.subTest(doc=name, place=locator):
                for mark, position in positions.items():
                    self.assertGreaterEqual(position, 0, f"{mark} is missing")
                self.assertLess(positions["Open Web UI"], positions["restart"])
                self.assertLess(positions["restart"], positions["Discovered:"])


class StepRangeTests(unittest.TestCase):
    """The note under "If a download is missing" names the Installation steps the app's own integration install
    spans. Its last named step must be the step that adds the integration, so a renumbering of the steps turns
    this red until the note names the right ones. The check is the step numbers and where "Discovered:" stands,
    never a whole sentence."""

    README = Path(__file__).resolve().parent.parent.parent / "README.md"

    def test_the_note_names_the_step_that_adds_the_integration(self):
        text = self.README.read_text(encoding="utf-8")
        section = text.split("\n## Installation\n", 1)[1].split("\n## ", 1)[0]
        note = next(line for line in section.splitlines() if "integration install (steps" in line)
        between = note.split("integration install (steps", 1)[1].split(")", 1)[0]
        numbers = [int(number) for number in re.findall(r"\d+", between)]
        steps = {int(number): body for number, body in re.findall(r"^(\d+)\. (.*)$", section, re.MULTILINE)}
        self.assertTrue(numbers)
        for number in numbers:
            with self.subTest(step=number):
                self.assertIn(number, steps)
        self.assertIn("Discovered:", steps[numbers[-1]])


ROOT = WORKER.parent


@pytest.mark.parametrize("action", ["Send now", "Edit"])
def test_queue_reference_links_to_sent_message_actions(action):
    reference = (ROOT / "docs" / "app-reference.md").read_text(encoding="utf-8")
    sections = re.split(r"^### ", reference, flags=re.MULTILINE)
    queue = next(section for section in sections if section.startswith("Queueing messages"))
    targets = re.findall(r"\[[^\]]+\]\(#([^)]+)\)", queue)
    action_sections = {anchor(heading) for heading in re.findall(r"^#{3,4} (.+)$", reference, re.MULTILINE)
                       if heading.startswith(action) and " and " not in heading}
    assert action_sections.intersection(targets), f"The queue reference must link directly to {action}"


GUIDE = WORKER / "DOCS.md"
APP_PAGE = WORKER / "README.md"
PROJECT_LINK = re.compile(
    r'https?://(?:(?:www\.)?github\.com/fatherdoctor/ha_codex/(?P<view>blob|tree|raw|edit|blame)/'
    r'|raw\.githubusercontent\.com/fatherdoctor/ha_codex/)'
    r'(?P<ref>[^/\s)"<>#]+)(?:/(?P<path>[^\s)"<>#?]+))?(?:#(?P<fragment>[^\s)"<>]+))?'
)


def expected_documentation_release(root):
    config = root / "codex-cli-worker" / "config.yaml"
    version = yaml.safe_load(config.read_text(encoding="utf-8"))["version"]
    record = root / "release" / "lab-passes" / f"v{version}.json"
    if record.is_file():
        data = json.loads(record.read_text(encoding="utf-8"))
        if data.get("kind") == "rollback":
            return data["rollback_of"], False
    return version, True


def project_link_rows():
    note = GUIDE.read_text(encoding="utf-8").split("\n\n", 3)[2]
    note_link = PROJECT_LINK.search(note)
    assert note_link and note_link["path"] == "codex-cli-worker/DOCS.md", (
        "The paragraph below the introduction must link to the versioned guide"
    )
    for page, minimum in ((GUIDE, 19), (APP_PAGE, 3)):
        links = list(PROJECT_LINK.finditer(page.read_text(encoding="utf-8")))
        assert len(links) >= minimum, f"{page.name} has only {len(links)} project links"
        for index, link in enumerate(links, start=1):
            yield pytest.param(page, link, id=f"{page.name}-{index}")


@pytest.mark.parametrize("page, link", list(project_link_rows()))
def test_project_link_names_the_documentation_release(page, link):
    version, check_tree = expected_documentation_release(ROOT)
    url = link.group()
    assert link["view"] in (None, "blob"), url
    assert link["ref"] == f"v{version}", f"{page.name}: {url} must use v{version}"
    if page == GUIDE and link["path"] == "codex-cli-worker/DOCS.md":
        note = GUIDE.read_text(encoding="utf-8").split("\n\n", 3)[2]
        assert url in note, "The guide must link to its version below the introduction"
        prose = note.replace(url, "")
        assert re.findall(r"\b\d+(?:\.\d+)+(?:-beta\.\d+)?\b", prose) == [version]
    if check_tree:
        assert link["path"], url
        target = ROOT / link["path"]
        assert target.is_file(), f"{url} points to a file missing from this tree"
        if link["fragment"]:
            headings = re.findall(r"^#{1,6} (.+)$", target.read_text(encoding="utf-8"), re.MULTILINE)
            assert link["fragment"] in {anchor(heading) for heading in headings}, url


@pytest.mark.parametrize(
    "version, record, expected",
    [
        ("0.9.0", {"kind": "rollback", "rollback_of": "0.8.1"}, ("0.8.1", False)),
        ("0.9.0", {"kind": "lab-pass", "rollback_of": "0.8.1"}, ("0.9.0", True)),
        ("0.9.0-beta.1", None, ("0.9.0-beta.1", True)),
    ],
    ids=["rollback", "old-lab-record", "beta"],
)
def test_documentation_release_uses_the_rollback_record(tmp_path, version, record, expected):
    worker = tmp_path / "codex-cli-worker"
    worker.mkdir()
    (worker / "config.yaml").write_text(f'version: "{version}"\n', encoding="utf-8")
    if record:
        lab = tmp_path / "release" / "lab-passes"
        lab.mkdir(parents=True)
        (lab / f"v{version}.json").write_text(json.dumps(record), encoding="utf-8")
    assert expected_documentation_release(tmp_path) == expected


if __name__ == "__main__":
    unittest.main()
