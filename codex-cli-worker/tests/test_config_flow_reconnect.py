"""Tests for config flow reauth and reconfigure reconnect handling."""

from __future__ import annotations

import asyncio
import importlib.util
import sys
import types
import unittest
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock

REPO_ROOT = Path(__file__).resolve().parents[2]
COMPONENT_DIR = REPO_ROOT / "custom_components" / "codex_cli"


def _load_integration_module(module_name: str, stubs: dict[str, types.ModuleType]) -> types.ModuleType:
    """Load one integration module with temporary stubbed dependencies and clean sys.modules restoration."""
    package_name = f"codex_{module_name}_test_package"
    package = types.ModuleType(package_name)
    package.__path__ = [str(COMPONENT_DIR)]

    const_spec = importlib.util.spec_from_file_location(f"{package_name}.const", COMPONENT_DIR / "const.py")
    assert const_spec is not None and const_spec.loader is not None
    const_module = importlib.util.module_from_spec(const_spec)
    const_spec.loader.exec_module(const_module)

    all_stubs: dict[str, types.ModuleType] = {
        package_name: package,
        f"{package_name}.const": const_module,
        **stubs,
    }
    full_name = f"{package_name}.{module_name}"
    original = {name: sys.modules.get(name) for name in all_stubs}

    spec = importlib.util.spec_from_file_location(full_name, COMPONENT_DIR / f"{module_name}.py")
    assert spec is not None and spec.loader is not None
    loaded = importlib.util.module_from_spec(spec)
    try:
        sys.modules.update(all_stubs)
        sys.modules[full_name] = loaded
        spec.loader.exec_module(loaded)
    finally:
        sys.modules.pop(full_name, None)
        for name, previous in original.items():
            if previous is None:
                sys.modules.pop(name, None)
            else:
                sys.modules[name] = previous
    return loaded


def _load_config_flow_module() -> types.ModuleType:
    """Load custom_components/codex_cli/config_flow.py using minimal Home Assistant stubs."""

    class ConfigFlow:
        def __init_subclass__(cls, **_kwargs: Any) -> None:
            pass

        def __init__(self) -> None:
            self.hass: Any = None
            self.context: dict[str, Any] = {}

        def async_abort(self, *, reason: str) -> dict[str, Any]:
            return {"type": "abort", "reason": reason}

        def async_show_form(self, *, step_id: str, data_schema: Any, errors: dict[str, str]) -> dict[str, Any]:
            return {"type": "form", "step_id": step_id, "data_schema": data_schema, "errors": errors}

        def async_create_entry(self, *, title: str, data: dict[str, Any]) -> dict[str, Any]:
            return {"type": "create_entry", "title": title, "data": data}

        async def async_set_unique_id(self, _uid: str) -> None:
            pass

        def _abort_if_unique_id_configured(self) -> None:
            pass

    class CodexCliApiError(Exception):
        pass

    class CodexCliAuthError(CodexCliApiError):
        pass

    api_stub = types.ModuleType("codex_config_flow_test_package.api")
    api_stub.CodexCliApiError = CodexCliApiError
    api_stub.CodexCliAuthError = CodexCliAuthError

    class WorkerDiscoveryError(CodexCliApiError):
        def __init__(self, error_key: str, message: str = "") -> None:
            super().__init__(message)
            self.error_key = error_key

    discovery_stub = types.ModuleType("codex_config_flow_test_package.discovery")
    discovery_stub.WorkerDiscoveryError = WorkerDiscoveryError
    discovery_stub.async_discover_worker = AsyncMock()

    ha = types.ModuleType("homeassistant")
    config_entries = types.ModuleType("homeassistant.config_entries")
    config_entries.ConfigFlow = ConfigFlow
    ha.config_entries = config_entries

    core = types.ModuleType("homeassistant.core")
    core.HomeAssistant = type("HomeAssistant", (), {})
    helpers = types.ModuleType("homeassistant.helpers")
    aiohttp_client = types.ModuleType("homeassistant.helpers.aiohttp_client")
    aiohttp_client.async_get_clientsession = lambda _hass: None

    vol = types.ModuleType("voluptuous")
    vol.Schema = lambda schema: schema

    return _load_integration_module(
        "config_flow",
        {
            "codex_config_flow_test_package.api": api_stub,
            "codex_config_flow_test_package.discovery": discovery_stub,
            "homeassistant": ha,
            "homeassistant.config_entries": config_entries,
            "homeassistant.core": core,
            "homeassistant.helpers": helpers,
            "homeassistant.helpers.aiohttp_client": aiohttp_client,
            "voluptuous": vol,
        },
    )


config_flow = _load_config_flow_module()


class ConfigFlowTests(unittest.TestCase):
    """Reauth and reconfigure handle missing context entry_id and reload cleanly."""

    def _flow(self, entry: Any = None, entry_id: str | None = None) -> Any:
        flow = config_flow.CodexCliConfigFlow()
        flow.hass = SimpleNamespace(
            config_entries=SimpleNamespace(
                async_get_entry=lambda eid: entry if eid and entry is not None else None,
                async_update_entry=lambda e, *, data, options: setattr(e, "data", data) or setattr(e, "options", options),
                async_reload=AsyncMock(return_value=True),
            )
        )
        flow.context = {} if entry_id is None else {"entry_id": entry_id}
        return flow

    def test_missing_entry_id_in_context_aborts_unknown(self) -> None:
        async def run() -> None:
            for step in ("async_step_reauth_confirm", "async_step_reconfigure"):
                with self.subTest(step=step):
                    result = await getattr(self._flow(), step)({})
                    self.assertEqual(result, {"type": "abort", "reason": "unknown"})

        asyncio.run(run())

    def test_reauth_and_reconfigure_reconnect_successfully(self) -> None:
        async def run() -> None:
            orig_discover = config_flow.async_discover_worker
            config_flow.async_discover_worker = AsyncMock(return_value=SimpleNamespace(base_url="http://new-worker"))
            try:
                for step, reason in (
                    ("async_step_reauth_confirm", "reauth_successful"),
                    ("async_step_reconfigure", "reconfigure_successful"),
                ):
                    with self.subTest(step=step):
                        entry = SimpleNamespace(entry_id="e1", data={"base_url": "http://old"}, options={"x": 1})
                        flow = self._flow(entry=entry, entry_id="e1")
                        result = await getattr(flow, step)({})
                        self.assertEqual(result, {"type": "abort", "reason": reason})
                        self.assertEqual(entry.data, {"base_url": "http://new-worker"})
                        self.assertEqual(entry.options, {})
                        flow.hass.config_entries.async_reload.assert_awaited_once_with("e1")
            finally:
                config_flow.async_discover_worker = orig_discover

        asyncio.run(run())


if __name__ == "__main__":
    unittest.main()
