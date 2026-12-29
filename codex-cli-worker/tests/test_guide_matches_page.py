"""The guide names each slash command of the page, the README's links into the guide reach a heading, and the docs
a user reads say what 0.7 does with Home Assistant access."""
import re
import unittest
from pathlib import Path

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


if __name__ == "__main__":
    unittest.main()
