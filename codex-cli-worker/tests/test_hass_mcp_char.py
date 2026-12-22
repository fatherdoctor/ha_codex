"""Record the current configuration contract of the bundled Home Assistant MCP server."""

import json
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import hass_mcp  # noqa: E402
from test_server import server  # noqa: E402


class HassMcpConfigurationTests(unittest.TestCase):
    def test_enabled_defaults_to_on(self):
        self.assertIs(hass_mcp.enabled({}), True)
        self.assertIs(hass_mcp.enabled({"home_assistant_mcp": True}), True)

    def test_only_boolean_false_disables_the_option(self):
        self.assertIs(hass_mcp.enabled({"home_assistant_mcp": False}), False)
        for value in (None, 0, ""):
            with self.subTest(value=value):
                self.assertIs(hass_mcp.enabled({"home_assistant_mcp": value}), True)

    def test_chat_settings_use_an_optional_server_with_fixed_timeouts(self):
        settings = hass_mcp.settings("/sample/bin/python3")
        self.assertEqual(settings["command"], "/sample/bin/python3")
        self.assertEqual(settings["args"], ["/usr/share/ha_codex/hass_mcp_launch.py"])
        self.assertIs(settings["enabled"], True)
        self.assertIs(settings["required"], False)
        self.assertEqual(settings["startup_timeout_sec"], 30)
        self.assertEqual(settings["tool_timeout_sec"], 90)
        self.assertNotIn("env_vars", settings)

    def test_relay_settings_add_only_the_capability_variable_name(self):
        python = "/sample/bin/python3"
        chat = hass_mcp.settings(python)
        relay = hass_mcp.settings(python, relay=True)
        self.assertEqual(relay, {**chat, "env_vars": ["HA_MCP_CAPABILITY"]})

    def test_tool_settings_list_each_tool_with_its_approval_mode(self):
        settings = hass_mcp.settings("/sample/bin/python3")
        expected_modes = {
            **{tool: "approve" for tool in hass_mcp.READ_TOOLS},
            **{tool: "prompt" for tool in hass_mcp.WRITE_TOOLS},
        }
        self.assertEqual(
            settings["enabled_tools"], [*hass_mcp.READ_TOOLS, *hass_mcp.WRITE_TOOLS]
        )
        modes = {
            key.removeprefix("tools.").removesuffix(".approval_mode"): mode
            for key, mode in settings.items()
            if key.startswith("tools.") and key.endswith(".approval_mode")
        }
        self.assertEqual(modes, expected_modes)
        self.assertEqual(modes["get_entity"], "approve")
        self.assertEqual(modes["get_dashboard_config"], "approve")
        self.assertEqual(modes["entity_action"], "prompt")
        self.assertEqual(modes["set_dashboard_config"], "prompt")

    def test_disabled_option_omits_all_config_arguments(self):
        for relay in (False, True):
            with self.subTest(relay=relay):
                args = hass_mcp.mcp_args(
                    {"home_assistant_mcp": False}, "/sample/bin/python3", relay=relay
                )
                self.assertEqual(args, [])

    def test_enabled_option_emits_json_config_pairs_for_chat_and_relay(self):
        python = '/sample with spaces/bin/python="example"'
        prefix = "mcp_servers.home_assistant_mcp."
        for relay in (False, True):
            with self.subTest(relay=relay):
                args = hass_mcp.mcp_args({}, python, relay=relay)
                explicit = hass_mcp.mcp_args(
                    {"home_assistant_mcp": True}, python, relay=relay
                )
                self.assertEqual(args, explicit)
                decoded = {}
                for flag, argument in zip(args[::2], args[1::2], strict=True):
                    key, separator, value = argument.partition("=")
                    self.assertEqual(flag, "--config")
                    self.assertEqual(separator, "=")
                    self.assertTrue(key.startswith(prefix), key)
                    setting = key.removeprefix(prefix)
                    self.assertNotIn(setting, decoded)
                    decoded[setting] = json.loads(value)
                self.assertEqual(decoded, hass_mcp.settings(python, relay=relay))


class ToolStartWaitTests(unittest.TestCase):
    """How long a chat start waits for the app's own tool programs."""

    def test_a_program_that_answers_after_15_seconds_does_not_stop_the_chat(self):
        """Each program gets the one limit, and neither it nor the live process's reply wait ends before 15 s."""
        answers_at = 15  # Seconds on a fake clock that starts with the chat; nothing sleeps.
        with patch.object(server.scheduling, "SCHEDULED_RUNS", True), patch.object(server, "read_options", dict):
            programs = {
                "verification": server.verification_mcp_args(),
                "data": server.data_mcp_args(),
                "call": server.call_mcp_args(),
                "scheduling": server.scheduling_mcp_args(),
                "github": server.github_mcp_args(),
                "relay read": server.relay_read_mcp_args(),
                "Home Assistant MCP": hass_mcp.mcp_args({}, sys.executable),
            }
        for program, args in programs.items():
            with self.subTest(program=program):
                limits = [int(argument.partition("=")[2]) for argument in args
                          if argument.partition("=")[0].endswith(".startup_timeout_sec")]
                self.assertEqual(limits, [hass_mcp.TOOL_START_SECONDS])
                self.assertLess(answers_at, limits[0])
        reply_wait = server.make_live_codex().reply_timeout
        self.assertGreater(reply_wait, hass_mcp.TOOL_START_SECONDS)
