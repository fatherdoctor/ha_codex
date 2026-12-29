"""Exercise the real config flow with Home Assistant and synthetic worker discovery."""

import asyncio
import importlib
import importlib.util
import json
import logging
import sys
import types
from collections.abc import Generator
from contextlib import ExitStack
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest

ROOT = Path(__file__).resolve().parents[3] / "custom_components" / "codex_cli"

# These tests exercise the real Home Assistant, so the test dependencies must be installed
# (AGENTS.md and ci/verification.yaml name the install). A runner without them gets no Home
# Assistant tests instead of a collection error; the tests that need neither run anywhere: the
# translation-file tests below, and the tests at the end that drive the real config flow and
# discovery behind stand-ins for the few modules a bare runner lacks.
try:
    import homeassistant  # noqa: F401
    import pytest_homeassistant_custom_component  # noqa: F401

    HA_INSTALLED = True
except ImportError:
    HA_INSTALLED = False

WORKER_DATA = {"base_url": "http://worker"}
# Each of the four causes of a failed pair; discovery.py raises each with its own key.
PAIR_FAILURE_CAUSES = [
    "supervisor_no_answer",
    "token_not_provisioned",
    "app_not_installed",
    "worker_no_answer",
]
WORKER_ADDON = SimpleNamespace(
    slug="codex_cli_worker", name="Codex CLI Worker", hostname="worker-host"
)


def _fake_supervisor(addons: list) -> object:
    """Stand-in for the Supervisor client discovery reads through."""

    async def list_addons() -> list:
        return addons

    async def addon_info(slug: str) -> object:
        for addon in addons:
            if addon.slug == slug:
                return addon
        raise LookupError(slug)

    return SimpleNamespace(
        addons=SimpleNamespace(list=list_addons, addon_info=addon_info)
    )


def _enter_pair_failure(
    stack: ExitStack, discovery_mod: types.ModuleType, hass: object, cause: str
) -> str:
    """Arrange one failed pair in discovery and return the text expected in the log line."""
    if cause == "supervisor_no_answer":
        stack.enter_context(
            patch.object(
                discovery_mod,
                "get_supervisor_client",
                side_effect=LookupError("no Supervisor"),
            )
        )
        return "Could not query Supervisor for the Codex worker"
    if cause == "app_not_installed":
        stack.enter_context(
            patch.object(
                discovery_mod,
                "get_supervisor_client",
                return_value=_fake_supervisor([]),
            )
        )
        return "Codex for Home Assistant app is not installed"
    if cause == "token_not_provisioned":
        stack.enter_context(
            patch.object(
                discovery_mod,
                "get_supervisor_client",
                return_value=_fake_supervisor([WORKER_ADDON]),
            )
        )
        stack.enter_context(
            patch.object(
                hass.services,
                "async_call",
                AsyncMock(
                    side_effect=discovery_mod.HomeAssistantError("stdin refused")
                ),
            )
        )
        return "Could not provision the Codex worker API token"
    if cause == "worker_no_answer":
        stack.enter_context(
            patch.object(
                discovery_mod,
                "get_supervisor_client",
                return_value=_fake_supervisor([WORKER_ADDON]),
            )
        )
        stack.enter_context(
            patch.object(
                hass.services, "async_call", AsyncMock(return_value=None)
            )
        )
        stack.enter_context(
            patch.object(
                discovery_mod.CodexCliApiClient,
                "status",
                AsyncMock(
                    side_effect=discovery_mod.CodexCliApiError(
                        "synthetic worker failure"
                    )
                ),
            )
        )
        return "synthetic worker failure"
    raise AssertionError(f"unexpected cause: {cause}")

if HA_INSTALLED:
    from homeassistant import config_entries
    from homeassistant.core import HomeAssistant
    from homeassistant.data_entry_flow import AbortFlow, FlowResultType
    from pytest_homeassistant_custom_component.common import (
        MockConfigEntry,
        MockModule,
        mock_integration,
        mock_platform,
    )

    spec = importlib.util.spec_from_file_location(
        "config_flow_ha_test", ROOT / "__init__.py", submodule_search_locations=[str(ROOT)]
    )
    integration = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = integration
    spec.loader.exec_module(integration)
    flow = importlib.import_module(f"{spec.name}.config_flow")
    discovery_module = importlib.import_module(f"{spec.name}.discovery")
    MANIFEST = json.loads((ROOT / "manifest.json").read_text())
    DOMAIN = MANIFEST["domain"]

    @pytest.fixture
    def discovery(hass: HomeAssistant) -> Generator[AsyncMock]:
        """Keep config-entry setup and discovery offline; run the actual flow manager."""
        mock_integration(
            hass,
            MockModule(
                DOMAIN,
                async_setup_entry=AsyncMock(return_value=True),
                partial_manifest={
                    "config_flow": MANIFEST["config_flow"],
                    "single_config_entry": MANIFEST["single_config_entry"],
                },
            ),
            top_level_files={"config_flow.py"},
        )
        mock_platform(hass, f"{DOMAIN}.config_flow", flow)
        # Each test module loads its own copy of the integration, and every copy of
        # CodexCliConfigFlow registers itself as the handler for the domain. The flow
        # manager uses whichever copy loaded last, so pin the handler to this module's
        # copy; otherwise the patch below would not reach the flow under test.
        with (
            patch.dict(config_entries.HANDLERS, {DOMAIN: flow.CodexCliConfigFlow}),
            patch.object(
                flow,
                "async_discover_worker",
                return_value=SimpleNamespace(**WORKER_DATA),
            ) as discover,
        ):
            yield discover

    async def _start_flow(hass: HomeAssistant, source: str) -> dict:
        """Start a setup flow; a Supervisor discovery first shows its confirm form."""
        result = await hass.config_entries.flow.async_init(
            DOMAIN, context={"source": source}
        )
        if source == config_entries.SOURCE_HASSIO:
            assert result["type"] is FlowResultType.FORM
            assert result["step_id"] == "hassio_confirm"
            assert result["errors"] == {}
            assert hass.config_entries.async_entries(DOMAIN) == []
            result = await hass.config_entries.flow.async_configure(result["flow_id"], {})
        return result

    @pytest.mark.parametrize(
        "source", [config_entries.SOURCE_USER, config_entries.SOURCE_HASSIO]
    )
    async def test_discovery_creates_one_entry(
        hass: HomeAssistant, discovery: AsyncMock, source: str
    ) -> None:
        """Both setup entry points discover the worker without requesting credentials."""
        result = await _start_flow(hass, source)
        await hass.async_block_till_done()

        assert result["type"] is FlowResultType.CREATE_ENTRY
        assert result["title"] == "Codex"
        assert result["data"] == WORKER_DATA
        assert result["result"].unique_id == DOMAIN
        assert len(hass.config_entries.async_entries(DOMAIN)) == 1
        discovery.assert_awaited_once()

    @pytest.mark.parametrize(
        ("error", "error_key"),
        [
            (flow.CodexCliApiError, "cannot_connect"),
            (flow.CodexCliAuthError, "invalid_auth"),
        ],
    )
    async def test_user_error_then_retry(
        hass: HomeAssistant, discovery: AsyncMock, error: type[Exception], error_key: str
    ) -> None:
        """Failed discovery shows an empty retry form and never stores credentials."""
        discovery.side_effect = error("synthetic discovery failure")
        result = await hass.config_entries.flow.async_init(
            DOMAIN, context={"source": config_entries.SOURCE_USER}
        )
        assert result["type"] is FlowResultType.FORM
        assert result["step_id"] == "user"
        assert result["errors"] == {"base": error_key}
        assert result["data_schema"]({}) == {}
        assert hass.config_entries.async_entries(DOMAIN) == []

        discovery.side_effect = None
        result = await hass.config_entries.flow.async_configure(result["flow_id"], {})
        await hass.async_block_till_done()
        assert result["type"] is FlowResultType.CREATE_ENTRY
        assert result["data"] == WORKER_DATA
        assert result["result"].unique_id == DOMAIN
        assert result["title"] == "Codex"
        assert discovery.await_count == 2

    @pytest.mark.parametrize(
        ("error", "error_key"),
        [
            (flow.CodexCliApiError, "cannot_connect"),
            (flow.CodexCliAuthError, "invalid_auth"),
        ],
    )
    async def test_hassio_discovery_failure_keeps_confirm_form(
        hass: HomeAssistant, discovery: AsyncMock, error: type[Exception], error_key: str
    ) -> None:
        """A failed confirm after Supervisor discovery shows the error and adds no entry.

        Confirming again once the worker answers adds the entry from the same form.
        """
        discovery.side_effect = error("synthetic discovery failure")
        result = await _start_flow(hass, config_entries.SOURCE_HASSIO)
        assert result["type"] is FlowResultType.FORM
        assert result["step_id"] == "hassio_confirm"
        assert result["errors"] == {"base": error_key}
        assert hass.config_entries.async_entries(DOMAIN) == []
        discovery.assert_awaited_once()

        discovery.side_effect = None
        result = await hass.config_entries.flow.async_configure(result["flow_id"], {})
        await hass.async_block_till_done()
        assert result["type"] is FlowResultType.CREATE_ENTRY
        assert result["data"] == WORKER_DATA
        assert result["result"].unique_id == DOMAIN
        assert result["title"] == "Codex"
        assert len(hass.config_entries.async_entries(DOMAIN)) == 1
        assert discovery.await_count == 2

    @pytest.mark.parametrize(
        "source", [config_entries.SOURCE_USER, config_entries.SOURCE_HASSIO]
    )
    async def test_single_entry_aborts_before_discovery(
        hass: HomeAssistant, discovery: AsyncMock, source: str
    ) -> None:
        """An existing entry prevents either setup path from contacting the worker."""
        entry = MockConfigEntry(domain=DOMAIN, data=WORKER_DATA, unique_id=DOMAIN)
        entry.add_to_hass(hass)
        result = await hass.config_entries.flow.async_init(
            DOMAIN, context={"source": source}
        )
        assert result["type"] is FlowResultType.ABORT
        assert result["reason"] == "single_instance_allowed"
        assert hass.config_entries.async_entries(DOMAIN) == [entry]
        discovery.assert_not_awaited()

    @pytest.mark.parametrize(
        "source", [config_entries.SOURCE_USER, config_entries.SOURCE_HASSIO]
    )
    async def test_flow_unique_id_guard_also_refuses_duplicate(
        hass: HomeAssistant, discovery: AsyncMock, source: str
    ) -> None:
        """Exercise the flow's own guard independently of Core's single-entry shortcut."""
        entry = MockConfigEntry(domain=DOMAIN, data=WORKER_DATA, unique_id=DOMAIN)
        entry.add_to_hass(hass)
        handler = flow.CodexCliConfigFlow()
        handler.hass = hass
        handler.handler = DOMAIN
        handler.context = {"source": source}
        with pytest.raises(AbortFlow) as abort:
            if source == config_entries.SOURCE_USER:
                await handler.async_step_user()
            else:
                await handler.async_step_hassio({})
        assert abort.value.reason == "already_configured"
        discovery.assert_not_awaited()
        assert hass.config_entries.async_entries(DOMAIN) == [entry]

    @pytest.mark.parametrize(
        "source", [config_entries.SOURCE_REAUTH, config_entries.SOURCE_RECONFIGURE]
    )
    @pytest.mark.parametrize(
        ("error", "error_key"),
        [
            (flow.CodexCliApiError, "cannot_connect"),
            (flow.CodexCliAuthError, "invalid_auth"),
        ],
    )
    async def test_existing_entry_form_error_and_success(
        hass: HomeAssistant,
        discovery: AsyncMock,
        source: str,
        error: type[Exception],
        error_key: str,
    ) -> None:
        """Confirm explicitly; preserve data on failure, then rediscover and reload once."""
        original = {"base_url": "http://previous-worker"}
        entry = MockConfigEntry(
            domain=DOMAIN, data=original, options={"base_url": "legacy"}, unique_id=DOMAIN
        )
        entry.add_to_hass(hass)
        step = "reauth_confirm" if source == config_entries.SOURCE_REAUTH else "reconfigure"
        with patch.object(
            hass.config_entries, "async_reload", return_value=True
        ) as reload_entry:
            result = await hass.config_entries.flow.async_init(
                DOMAIN,
                context={"source": source, "entry_id": entry.entry_id},
                data=entry.data if source == config_entries.SOURCE_REAUTH else None,
            )
            assert result["type"] is FlowResultType.FORM
            assert result["step_id"] == step
            assert result["errors"] == {}
            assert result["data_schema"]({}) == {}
            discovery.assert_not_awaited()
            reload_entry.assert_not_awaited()

            discovery.side_effect = error("synthetic discovery failure")
            result = await hass.config_entries.flow.async_configure(result["flow_id"], {})
            assert result["type"] is FlowResultType.FORM
            assert result["step_id"] == step
            assert result["errors"] == {"base": error_key}
            assert entry.data == original
            assert entry.options == {"base_url": "legacy"}
            reload_entry.assert_not_awaited()

            discovery.side_effect = None
            result = await hass.config_entries.flow.async_configure(result["flow_id"], {})
            assert result["type"] is FlowResultType.ABORT
            assert result["reason"] == f"{source}_successful"
            assert entry.data == WORKER_DATA
            assert entry.options == {}
            reload_entry.assert_awaited_once_with(entry.entry_id)
            assert discovery.await_count == 2

    @pytest.mark.parametrize(
        "source", [config_entries.SOURCE_REAUTH, config_entries.SOURCE_RECONFIGURE]
    )
    async def test_missing_entry_aborts(
        hass: HomeAssistant, discovery: AsyncMock, source: str
    ) -> None:
        """A removed entry cannot be recreated by an old confirmation flow."""
        result = await hass.config_entries.flow.async_init(
            DOMAIN, context={"source": source, "entry_id": "missing-entry"}, data={}
        )
        assert result["type"] is FlowResultType.ABORT
        assert result["reason"] == "unknown"
        assert hass.config_entries.async_entries(DOMAIN) == []
        discovery.assert_not_awaited()

    @pytest.mark.parametrize("cause", PAIR_FAILURE_CAUSES)
    async def test_each_pair_failure_cause_has_its_own_key_and_sentence(
        hass: HomeAssistant,
        discovery: AsyncMock,
        caplog: pytest.LogCaptureFixture,
        cause: str,
    ) -> None:
        """Each of the four causes of a failed pair shows its own key, logs its exception and has its own sentence.

        An error that carries no known cause keeps cannot_connect; the tests above hold that.
        """
        discovery.side_effect = discovery_module.async_discover_worker
        with (
            ExitStack() as stack,
            caplog.at_level(logging.ERROR, logger=flow._LOGGER.name),
        ):
            expected_log = _enter_pair_failure(stack, discovery_module, hass, cause)
            result = await hass.config_entries.flow.async_init(
                DOMAIN, context={"source": config_entries.SOURCE_USER}
            )
        assert result["type"] is FlowResultType.FORM
        assert result["step_id"] == "user"
        assert result["errors"] == {"base": cause}
        records = [r for r in caplog.records if r.name == flow._LOGGER.name]
        assert len(records) == 1
        assert expected_log in records[0].getMessage()

        errors = json.loads((ROOT / "translations" / "en.json").read_text(encoding="utf-8"))[
            "config"
        ]["error"]
        assert errors[cause]
        assert errors[cause] not in {
            errors[other] for other in PAIR_FAILURE_CAUSES if other != cause
        }

    @pytest.mark.parametrize(
        ("source", "step_id"),
        [
            (config_entries.SOURCE_REAUTH, "reauth_confirm"),
            (config_entries.SOURCE_RECONFIGURE, "reconfigure"),
        ],
        ids=["reload-reauth-refused", "reload-reconfigure-refused"],
    )
    async def test_a_refused_reload_is_not_a_success(
        hass: HomeAssistant, discovery: AsyncMock, source: str, step_id: str
    ) -> None:
        """A reload that the add-on refused keeps the form open with its own error; only True is a success."""
        entry = MockConfigEntry(
            domain=DOMAIN, data={"base_url": "http://previous-worker"}, unique_id=DOMAIN
        )
        entry.add_to_hass(hass)
        with patch.object(
            hass.config_entries, "async_reload", return_value=False
        ) as reload_entry:
            result = await hass.config_entries.flow.async_init(
                DOMAIN,
                context={"source": source, "entry_id": entry.entry_id},
                data=entry.data if source == config_entries.SOURCE_REAUTH else None,
            )
            assert result["type"] is FlowResultType.FORM
            assert result["step_id"] == step_id

            result = await hass.config_entries.flow.async_configure(result["flow_id"], {})
            assert result["type"] is FlowResultType.FORM
            assert result["step_id"] == step_id
            assert result["errors"] == {"base": "reload_failed"}
            reload_entry.assert_awaited_once_with(entry.entry_id)
            assert entry.data == WORKER_DATA

            reload_entry.return_value = True
            result = await hass.config_entries.flow.async_configure(result["flow_id"], {})
            assert result["type"] is FlowResultType.ABORT
            assert result["reason"] == f"{source}_successful"
            assert reload_entry.await_count == 2

        errors = json.loads((ROOT / "translations" / "en.json").read_text(encoding="utf-8"))[
            "config"
        ]["error"]
        assert errors["reload_failed"]


@pytest.mark.parametrize(
    "service",
    ["start_task", "get_login_status", "logout", "get_task", "cancel_task"],
)
def test_each_action_has_a_name_and_a_description(service: str) -> None:
    """The action picker of Home Assistant shows a name and a description for every one of the five actions."""
    services = json.loads((ROOT / "translations" / "en.json").read_text(encoding="utf-8"))[
        "services"
    ]
    assert services[service]["name"]
    assert services[service]["description"]


if not HA_INSTALLED:
    # A bare runner has no Home Assistant, so the guarded tests above cannot load the integration.
    # These tests import the real config_flow and discovery behind stand-ins for the few modules a
    # bare runner lacks, and drive the real functions, so the same promises stay proved there.

    _loaded: dict[str, object] = {}

    def _load_real_flow_and_discovery() -> tuple[types.ModuleType, types.ModuleType]:
        """Import the real config_flow and discovery, with stand-ins for the modules a bare runner lacks."""
        if "config_flow" in _loaded:
            return _loaded["config_flow"], _loaded["discovery"]

        created: list[str] = []

        def stub(
            name: str, parent: types.ModuleType | None = None, **attributes: object
        ) -> types.ModuleType:
            """Return the real module when it imports and holds what the code needs, else a stand-in.

            A name can import yet hold nothing (a namespace package, for one), so every attribute
            the integration reads must be present before the real module is trusted.
            """
            module = None
            try:
                module = importlib.import_module(name)
            except ImportError:
                pass
            if module is not None and all(hasattr(module, key) for key in attributes):
                return module
            module = types.ModuleType(name)
            module.__dict__.update(attributes)
            sys.modules[name] = module
            created.append(name)
            if parent is not None:
                _, _, child = name.rpartition(".")
                setattr(parent, child, module)
            return module

        class ConfigFlow:
            """Stand-in for the Home Assistant config flow base class.

            The real async_show_form and async_abort are plain methods; the flow code returns
            their result without awaiting, so the stand-in returns the result directly too.
            """

            def __init_subclass__(cls, *, domain: str | None = None, **kwargs: object) -> None:
                super().__init_subclass__(**kwargs)

            def async_abort(self, *, reason: str, **kwargs: object) -> dict:
                """Hand back the abort the flow returns."""
                return {"type": "abort", "reason": reason}

            def async_show_form(
                self, *, step_id: str, data_schema: object = None, errors: dict | None = None, **kwargs: object
            ) -> dict:
                """Hand back the form the flow returns."""
                return {"type": "form", "step_id": step_id, "errors": dict(errors or {})}

        class Schema:
            """Stand-in for the voluptuous schema the form hands to Home Assistant."""

            def __init__(self, schema: object) -> None:
                self.schema = schema

        home_assistant = stub("homeassistant")
        stub("homeassistant.config_entries", home_assistant, ConfigFlow=ConfigFlow)
        stub("homeassistant.core", home_assistant, HomeAssistant=type("HomeAssistant", (), {}))
        stub(
            "homeassistant.exceptions",
            home_assistant,
            HomeAssistantError=type("HomeAssistantError", (Exception,), {}),
        )
        components = stub("homeassistant.components", home_assistant)
        stub("homeassistant.components.hassio", components, get_supervisor_client=lambda hass: None)
        helpers = stub("homeassistant.helpers", home_assistant)
        stub("homeassistant.helpers.aiohttp_client", helpers, async_get_clientsession=lambda hass: None)
        supervisor = stub(
            "aiohasupervisor", SupervisorError=type("SupervisorError", (Exception,), {})
        )
        stub(
            "aiohasupervisor.models",
            supervisor,
            InstalledAddon=type("InstalledAddon", (), {}),
            InstalledAddonComplete=type("InstalledAddonComplete", (), {}),
        )
        stub("voluptuous", Schema=Schema)

        package = types.ModuleType("codex_cli_without_home_assistant")
        package.__path__ = [str(ROOT)]
        sys.modules[package.__name__] = package
        config_flow = importlib.import_module(f"{package.__name__}.config_flow")
        discovery = importlib.import_module(f"{package.__name__}.discovery")

        # The stand-ins served their purpose; leave no trace that could confuse another test.
        for name in created:
            sys.modules.pop(name, None)
        _loaded.update(config_flow=config_flow, discovery=discovery)
        return config_flow, discovery

    @pytest.mark.parametrize("cause", PAIR_FAILURE_CAUSES)
    def test_each_pair_failure_cause_without_home_assistant(
        caplog: pytest.LogCaptureFixture, cause: str
    ) -> None:
        """Each cause of a failed pair keeps its own key, logs its exception and has its own sentence."""
        config_flow, discovery = _load_real_flow_and_discovery()
        hass = SimpleNamespace(services=SimpleNamespace(async_call=AsyncMock()))
        with (
            ExitStack() as stack,
            caplog.at_level(logging.ERROR, logger=config_flow._LOGGER.name),
        ):
            expected_log = _enter_pair_failure(stack, discovery, hass, cause)
            with pytest.raises(discovery.CodexCliDiscoveryError) as raised:
                asyncio.run(discovery.async_discover_worker(hass, None))
            assert raised.value.cause == cause
            assert config_flow._error_for_exception(raised.value) == cause
        records = [r for r in caplog.records if r.name == config_flow._LOGGER.name]
        assert len(records) == 1
        assert expected_log in records[0].getMessage()

        errors = json.loads((ROOT / "translations" / "en.json").read_text(encoding="utf-8"))[
            "config"
        ]["error"]
        assert errors[cause]
        assert errors[cause] not in {
            errors[other] for other in PAIR_FAILURE_CAUSES if other != cause
        }

    def test_unknown_causes_and_happy_path_without_home_assistant(
        caplog: pytest.LogCaptureFixture,
    ) -> None:
        """Errors with no known cause keep the old keys and log their text; discovery's happy path still works."""
        config_flow, discovery = _load_real_flow_and_discovery()
        with caplog.at_level(logging.ERROR, logger=config_flow._LOGGER.name):
            plain = discovery.CodexCliApiError("synthetic failure without a cause")
            assert config_flow._error_for_exception(plain) == "cannot_connect"
            rejected = discovery.CodexCliAuthError("synthetic rejection")
            assert config_flow._error_for_exception(rejected) == "invalid_auth"
        assert "synthetic failure without a cause" in caplog.text
        assert "synthetic rejection" in caplog.text

        hass = SimpleNamespace(
            services=SimpleNamespace(async_call=AsyncMock(return_value=None))
        )
        with (
            patch.object(
                discovery,
                "get_supervisor_client",
                return_value=_fake_supervisor([WORKER_ADDON]),
            ),
            patch.object(
                discovery.CodexCliApiClient, "status", AsyncMock(return_value={})
            ),
        ):
            connection = asyncio.run(discovery.async_discover_worker(hass, None))
        assert connection.base_url == "http://worker-host:9123"
        assert connection.api_token

    class FakeConfigEntries:
        """Stand-in for the Core config entries object the flow calls."""

        def __init__(self, reload_result: bool) -> None:
            self.entry = SimpleNamespace(
                entry_id="entry-1",
                data={"base_url": "http://previous-worker"},
                options={"legacy": True},
            )
            self.reload_result = reload_result
            self.reloaded: list[str] = []

        def async_get_entry(self, entry_id: str) -> object:
            return self.entry if entry_id == self.entry.entry_id else None

        def async_get_known_entry(self, entry_id: str) -> object:
            if entry_id != self.entry.entry_id:
                raise LookupError(entry_id)
            return self.entry

        def async_update_entry(self, entry: object, *, data: dict, options: dict) -> None:
            entry.data = data
            entry.options = options

        async def async_reload(self, entry_id: str) -> bool:
            self.reloaded.append(entry_id)
            return self.reload_result

    @pytest.mark.parametrize(
        ("source", "method", "reload_result", "expected"),
        [
            (
                "reauth",
                "async_step_reauth_confirm",
                False,
                {"type": "form", "step_id": "reauth_confirm", "errors": {"base": "reload_failed"}},
            ),
            (
                "reconfigure",
                "async_step_reconfigure",
                False,
                {"type": "form", "step_id": "reconfigure", "errors": {"base": "reload_failed"}},
            ),
            (
                "reauth",
                "async_step_reauth_confirm",
                True,
                {"type": "abort", "reason": "reauth_successful"},
            ),
            (
                "reconfigure",
                "async_step_reconfigure",
                True,
                {"type": "abort", "reason": "reconfigure_successful"},
            ),
        ],
        ids=[
            "reload-reauth-refused",
            "reload-reconfigure-refused",
            "reload-reauth-accepted",
            "reload-reconfigure-accepted",
        ],
    )
    def test_reload_result_without_home_assistant(
        source: str, method: str, reload_result: bool, expected: dict
    ) -> None:
        """A reload that the add-on refused keeps the form open with its own error; only True is a success."""
        config_flow, _ = _load_real_flow_and_discovery()
        entries = FakeConfigEntries(reload_result)
        handler = config_flow.CodexCliConfigFlow()
        handler.hass = SimpleNamespace(config_entries=entries)
        handler.context = {"source": source, "entry_id": "entry-1"}
        with patch.object(
            config_flow,
            "async_discover_worker",
            AsyncMock(return_value=SimpleNamespace(base_url="http://worker")),
        ):
            outcome = asyncio.run(getattr(handler, method)({}))
        assert outcome == expected
        assert entries.reloaded == ["entry-1"]
