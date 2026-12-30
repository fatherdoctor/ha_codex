"""The optional custom model still accepts names outside the configuration drop-down."""

import re
import unittest
from pathlib import Path

import yaml


CONFIG_PATH = Path(__file__).resolve().parents[1] / "config.yaml"


def server_levels() -> set[str]:
    """The levels the worker knows, read from worker_constants.py's text so this test needs none of its imports."""
    text = (CONFIG_PATH.parent / "worker_constants.py").read_text(encoding="utf-8")
    return set(re.findall(r'"(\w+)"', re.search(r"^REASONING_EFFORTS = \{(.*)\}$", text, re.M).group(1)))


class ModelOptionSchemaTests(unittest.TestCase):
    def setUp(self):
        self.config = yaml.safe_load(CONFIG_PATH.read_text(encoding="utf-8"))

    def test_codex_model_is_free_text_with_default_value(self):
        self.assertEqual(self.config["schema"]["codex_model"], "str?")
        self.assertEqual(self.config["options"]["codex_model"], "default")

    def test_reasoning_effort_is_free_text_with_medium_default(self):
        # The pinned Codex takes any level a model advertises (max and ultra included), so no list here.
        self.assertEqual(self.config["schema"]["model_reasoning_effort"], "str")
        self.assertEqual(self.config["options"]["model_reasoning_effort"], "medium")

    def test_reasoning_effort_drop_down_defaults_to_the_account_and_offers_custom(self):
        self.assertEqual(self.config["options"]["reasoning_effort_choice"], "Account default")
        choices = self.config["schema"]["reasoning_effort_choice"].removeprefix("list(").removesuffix(")").split("|")
        self.assertEqual(choices[0], "Account default")
        self.assertEqual(choices[-1], "custom")
        self.assertTrue(set(choices[1:-1]) <= server_levels())
        self.assertEqual(choices[1], "minimal")

    def test_translation_says_how_to_find_model_names(self):
        translations = yaml.safe_load(
            (CONFIG_PATH.parent / "translations" / "en.yaml").read_text(encoding="utf-8"))
        description = translations["configuration"]["codex_model"]["description"]
        self.assertIn("free text", description)
        self.assertIn("model list", description)


if __name__ == "__main__":
    unittest.main()
