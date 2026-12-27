"""The image holds every worker module that the modules it copies to / import, and the commands ha and ha-ws.

The worker runs from the image's root folder, so a module that the source tree has and the
Dockerfile does not copy is found by the tests and missing at startup.
"""
import ast
import contextlib
import io
import json
import os
import re
import sys
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

WORKER = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(WORKER))

import ha_ws  # noqa: E402


def root_copies(dockerfile):
    """Return the file names that the Dockerfile's COPY lines put in the image's root folder."""
    names = set()
    for line in dockerfile.splitlines():
        words = line.split()
        if len(words) >= 3 and words[0] == "COPY" and words[-1] == "/":
            names.update(words[1:-1])
    return names


def local_imports(path):
    """Return the names of the worker's own top-level modules that the file at path imports."""
    tree = ast.parse(path.read_text(encoding="utf-8"))
    names = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names.update(alias.name.split(".")[0] for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module and not node.level:
            names.add(node.module.split(".")[0])
    return {name for name in names if (WORKER / f"{name}.py").is_file()}


class ImageModulesTests(unittest.TestCase):
    def test_every_imported_worker_module_is_copied_to_the_root(self):
        copied = root_copies((WORKER / "Dockerfile").read_text(encoding="utf-8"))
        self.assertIn("server.py", copied)
        missing = {}
        for name in sorted(item for item in copied if item.endswith(".py")):
            needed = {f"{module}.py" for module in local_imports(WORKER / name)} - copied
            if needed:
                missing[name] = sorted(needed)
        self.assertEqual(missing, {}, "modules imported in the image but not copied to /")

    def test_the_call_tool_takes_its_name_matcher_into_the_image(self):
        self.assertIn("name_match", local_imports(WORKER / "ha_call.py"))
        self.assertIn("name_match.py", root_copies((WORKER / "Dockerfile").read_text(encoding="utf-8")))


class HomeAssistantCommandTests(unittest.TestCase):
    """The commands ha and ha-ws. The image build itself starts both, on each architecture."""

    def test_the_image_has_the_pinned_ha_and_ha_ws(self):
        dockerfile = (WORKER / "Dockerfile").read_text(encoding="utf-8")
        pins = dict(re.findall(r"^ARG (HA_CLI_\w+)=(\S+)$", dockerfile, re.MULTILINE))
        self.assertEqual(pins["HA_CLI_VERSION"], "5.2.0")
        sums = {pins["HA_CLI_SHA256_AMD64"], pins["HA_CLI_SHA256_AARCH64"]}
        self.assertEqual([len(value) for value in sums], [64, 64])
        step = next(part for part in dockerfile.split("\n\n") if "ARG HA_CLI_VERSION=" in part)
        self.assertIn("/cli/releases/download/${HA_CLI_VERSION}/ha_${BUILD_ARCH}", step)
        self.assertLess(step.index("sha256sum -c -"), step.index("/usr/local/bin/ha --help"))
        self.assertIn("\nCOPY ha_ws.py /usr/local/bin/ha-ws\n", dockerfile)

    def run_ha_ws(self, arguments, replies):
        """Run ha-ws on a stand-in connection; return the exit code, what it printed and what it sent."""
        value = "x" * 40
        connection = Mock()
        connection.recv.side_effect = [json.dumps(reply) for reply in replies] + [OSError("closed")]
        printed, errors = io.StringIO(), io.StringIO()
        with patch.object(ha_ws, "websocket", Mock(create_connection=Mock(return_value=connection))), \
                patch.dict(os.environ, {"SUPERVISOR_TOKEN": value}), \
                contextlib.redirect_stdout(printed), contextlib.redirect_stderr(errors):
            code = ha_ws.main(arguments)
        self.assertNotIn(value, printed.getvalue() + errors.getvalue())
        sent = [json.loads(call.args[0]) for call in connection.send.call_args_list]
        if sent:
            self.assertEqual(sent[0], {"type": "auth", "access_token": value})
            connection.close.assert_called_once()
        return code, printed.getvalue(), sent[1:]

    def test_ha_ws_sends_one_message_and_prints_the_answer(self):
        message = {"type": "config/area_registry/create", "name": "Office"}
        login = [{"type": "auth_required"}, {"type": "auth_ok"}]
        made = {"id": 1, "type": "result", "success": True, "result": {"area_id": "office"}}
        refused = {"id": 1, "type": "result", "success": False, "error": {"code": "invalid_info"}}
        cases = (  # name, replies, exit code, the answer printed, whether the message was sent
            ("done", [*login, made], 0, made, True),
            ("another frame first", [*login, {"type": "event"}, made], 0, made, True),
            ("no success field", [*login, {"id": 1, "type": "pong"}], 0, {"id": 1, "type": "pong"}, True),
            ("refused", [*login, refused], 1, refused, True),
            ("sign-in refused", [login[0], {"type": "auth_invalid"}], 1, {"type": "auth_invalid", "success": False}, False),
            ("closed", login, 1, None, True),
        )
        for name, replies, expected, answer, sends in cases:
            with self.subTest(name):
                code, printed, sent = self.run_ha_ws([json.dumps(message)], replies)
                self.assertEqual(code, expected)
                self.assertEqual(json.loads(printed) if printed else None, answer)
                self.assertEqual(sent, [{**message, "id": 1}] if sends else [])

    def test_ha_ws_refuses_anything_but_one_json_object(self):
        for arguments in ([], ["{}", "{}"], ["not JSON"], ["[1]"]):
            with self.subTest(arguments=arguments):
                self.assertEqual(self.run_ha_ws(arguments, []), (1, "", []))


if __name__ == "__main__":
    unittest.main()
