"""The guide names each slash command of the page, and the README's links into the guide reach a heading."""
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


if __name__ == "__main__":
    unittest.main()
