"""The starter script in examples/scripts.yaml fits the integration's actions and the worker's answers."""
from __future__ import annotations

import tempfile
import unittest
from contextlib import ExitStack
from pathlib import Path
from unittest.mock import patch

import yaml
from jinja2 import Environment, nodes

from test_server import server

ROOT = Path(__file__).resolve().parents[2]
SCRIPTS = yaml.safe_load((ROOT / "examples" / "scripts.yaml").read_text(encoding="utf-8"))
SERVICES = yaml.safe_load(
    (ROOT / "custom_components" / "codex_cli" / "services.yaml").read_text(encoding="utf-8"))
ACTIONS = {f"codex_cli.{name}": (service or {}).get("fields", {}) for name, service in SERVICES.items()}


def parts(value):
    """Yield a loaded YAML value and everything inside it, in file order."""
    yield value
    children = value.values() if isinstance(value, dict) else value if isinstance(value, list) else ()
    for child in children:
        yield from parts(child)


def steps(script: dict, kind: str) -> list[dict]:
    """Return the steps of one kind ("action" or "stop"), also the ones inside a choose."""
    return [part for part in parts(script["sequence"]) if isinstance(part, dict) and kind in part]


def names_read(script: dict, variable: str) -> set:
    """Return the names that the script's templates read directly from one variable."""
    found = set()
    for text in parts(script["sequence"]):
        if isinstance(text, str):
            for node in Environment().parse(text).find_all((nodes.Getattr, nodes.Getitem)):
                if isinstance(node.node, nodes.Name) and node.node.name == variable:
                    found.add(node.attr if isinstance(node, nodes.Getattr) else node.arg.as_const())
    return found


def start_task_answer() -> dict:
    """Return what the worker's /tasks route answers to codex_cli.start_task; no Codex process starts."""
    value = "x" * 40
    with tempfile.TemporaryDirectory() as temp_dir, ExitStack() as stack:
        root = Path(temp_dir)
        stack.enter_context(patch.object(server.store, "task_dir", side_effect=lambda task_id: root / task_id))
        stack.enter_context(patch.object(server.store, "save_index"))
        stack.enter_context(patch.object(server, "api_token", return_value=value))
        for name in ("start_background_task", "fire_ha_event", "notify", "refresh_usage_status_async"):
            stack.enter_context(patch.object(server, name))
        answer = server.app.test_client().post(
            "/tasks", headers={"Authorization": "Bearer " + value}, json={"prompt": "Which lights are on?"}).get_json()
    if not answer.get("ok"):
        raise AssertionError(f"/tasks refused the request: {answer}")
    with server.state.lock:
        server.state.tasks.pop(answer["task_id"], None)
        server.state.active_task_runners.discard(answer["task_id"])
    return answer


# The worker's answer for each action the script calls; a script that calls another action needs its row here.
ANSWERS = {"codex_cli.start_task": start_task_answer}


class ExampleScriptTests(unittest.TestCase):
    def test_every_action_step_fits_the_action_and_its_answer(self):
        for script_name, script in SCRIPTS.items():
            calls = steps(script, "action")
            self.assertTrue(calls, f"{script_name} calls no action")
            for step in calls:
                action, sent = step["action"], set(step.get("data", {}))
                with self.subTest(script=script_name, action=action):
                    self.assertIn(action, ACTIONS)
                    fields = ACTIONS[action]
                    self.assertLessEqual(sent, set(fields))
                    self.assertLessEqual({name for name, field in fields.items() if field.get("required")}, sent)
                    if "response_variable" in step:
                        self.assertIn(action, ANSWERS)
                        self.assertLessEqual(names_read(script, step["response_variable"]), set(ANSWERS[action]()))

    def test_every_stop_is_an_error_or_gives_an_action_answer_back(self):
        """Home Assistant refuses a script with a stop step that has both an error and a response."""
        for script_name, script in SCRIPTS.items():
            answers = {step["response_variable"] for step in steps(script, "action") if "response_variable" in step}
            for step in steps(script, "stop"):
                with self.subTest(script=script_name, stop=step["stop"]):
                    if step.get("error"):
                        self.assertNotIn("response_variable", step)
                    else:
                        self.assertIn(step.get("response_variable"), answers)


if __name__ == "__main__":
    unittest.main()
