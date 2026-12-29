"""Action and discovery boundaries during entry transitions."""
import importlib.util
import logging
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

import pytest
from homeassistant.auth.const import GROUP_ID_READ_ONLY
from homeassistant.config_entries import ConfigEntryState, current_entry
from homeassistant.exceptions import ConfigEntryAuthFailed, ConfigEntryNotReady, ServiceValidationError
from homeassistant.setup import async_setup_component
from pytest_homeassistant_custom_component.common import MockConfigEntry

ROOT = Path(__file__).resolve().parents[3] / "custom_components" / "codex_cli"
spec = importlib.util.spec_from_file_location(
    "quality_ha_test", ROOT / "__init__.py", submodule_search_locations=[str(ROOT)]
)
integration = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = integration
spec.loader.exec_module(integration)
discovery = sys.modules["quality_ha_test.discovery"]

STORE_KEY = "codex_cli.browser_identity"

CALLS = [
    ("start_task", {"prompt": "fixture"}), ("start_login", {}),
    ("get_login_status", {}), ("logout", {}), ("get_task", {"task_id": "fixture"}),
    ("list_tasks", {}), ("cancel_task", {"task_id": "fixture"}),
    ("reply_task", {"task_id": "fixture", "reply": "fixture"}),
    ("continue_task", {"task_id": "fixture", "message": "fixture"}),
]
NOT_LOADED = [state for state in ConfigEntryState if state is not ConfigEntryState.LOADED]


def add_entry(hass, state=ConfigEntryState.SETUP_IN_PROGRESS):
    """Use a synthetic entry without starting real discovery or platforms."""
    entry = MockConfigEntry(domain="codex_cli", data={"base_url": "http://worker"}, state=state)
    entry.add_to_hass(hass)
    return entry


def runtime(client=None, worker_token="fixture-pairing"):
    """Runtime data with a stand-in client and coordinator."""
    return integration.CodexCliRuntimeData(client=client if client is not None else AsyncMock(),
                                           coordinator=AsyncMock(), worker_token=worker_token)


@pytest.mark.parametrize("state", NOT_LOADED)
async def test_every_action_refuses_nonloaded_entry(hass, state):
    """Published runtime data alone must never authorize an action."""
    entry = add_entry(hass, state)
    client = AsyncMock()
    entry.runtime_data = runtime(client)
    integration._async_register_services(hass)
    for service, data in CALLS:
        with pytest.raises(ServiceValidationError):
            await hass.services.async_call("codex_cli", service, data, blocking=True)
    assert not client.mock_calls


@pytest.mark.parametrize("force", [None, False, True])
async def test_loaded_action_passes_default_force(hass, force):
    """A loaded entry still accepts actions and defaults force to false."""
    entry = add_entry(hass, ConfigEntryState.LOADED)
    client = AsyncMock()
    client.start_login.return_value = {"status": "already_logged_in"}
    entry.runtime_data = runtime(client)
    integration._async_register_services(hass)
    result = await hass.services.async_call("codex_cli", "start_login", {} if force is None else {"force": force}, blocking=True, return_response=True)
    assert result == {"status": "already_logged_in"}
    client.start_login.assert_awaited_once_with(False if force is None else force)


@pytest.mark.parametrize("failure", [None, "refresh", "platforms"])
async def test_setup_publishes_after_refresh_and_cleans_failed_setup(hass, failure):
    """Failures leave no runtime or owned listeners, including platform forwarding."""
    entry = add_entry(hass)
    integration._async_register_services(hass)
    remove_poll = Mock()
    remove_choices = Mock()
    coordinator = SimpleNamespace(async_add_listener=Mock(return_value=remove_poll))

    async def refresh():
        assert getattr(entry, "runtime_data", None) is None
        with pytest.raises(ServiceValidationError):
            integration._first_runtime(hass)
        if failure == "refresh":
            raise ConfigEntryNotReady("fixture refresh")

    async def forward(*args):
        assert entry.runtime_data.worker_token == "fixture-pairing"
        with pytest.raises(ServiceValidationError):
            integration._first_runtime(hass)
        if failure == "platforms":
            raise RuntimeError("fixture platforms")

    coordinator.async_config_entry_first_refresh = refresh
    worker = discovery.WorkerConnection("http://worker", "fixture-pairing")
    with (
        patch.object(integration, "async_discover_worker", return_value=worker),
        patch.object(integration, "CodexCliApiClient", return_value=AsyncMock()),
        patch.object(integration, "CodexCliCoordinator", return_value=coordinator),
        patch.object(integration, "async_listen_for_choices", return_value=remove_choices),
        patch.object(hass.config_entries, "async_forward_entry_setups", side_effect=forward),
    ):
        context = current_entry.set(entry)
        try:
            if failure:
                with pytest.raises((ConfigEntryNotReady, RuntimeError)):
                    await integration.async_setup_entry(hass, entry)
                assert getattr(entry, "runtime_data", None) is None
                assert not entry.update_listeners
                if failure == "platforms":
                    remove_poll.assert_called_once()
                    remove_choices.assert_called_once()
            else:
                assert await integration.async_setup_entry(hass, entry)
                await entry._async_process_on_unload(hass)
                remove_poll.assert_called_once()
                remove_choices.assert_called_once()
                assert entry.runtime_data is None
        finally:
            current_entry.reset(context)


async def test_loaded_runtime_data_follows_unload_and_reload(hass):
    """Runtime iteration follows the entry through unload and reload."""
    entry = add_entry(hass)
    client = AsyncMock()
    client.status.return_value = {"codex_login": {"status_ok": True}}
    worker = discovery.WorkerConnection("http://worker", "fixture-first")
    with (
        patch.object(integration, "async_discover_worker", return_value=worker) as find,
        patch.object(integration, "CodexCliApiClient", return_value=client),
        patch.object(hass.config_entries, "async_forward_entry_setups", return_value=None),
        patch.object(hass.config_entries, "async_unload_platforms", return_value=True),
    ):
        context = current_entry.set(entry)
        try:
            assert await integration.async_setup_entry(hass, entry)
            entry._async_set_state(hass, ConfigEntryState.LOADED, None)
            first = entry.runtime_data
            assert list(integration.loaded_runtime_data(hass)) == [first]
            assert await integration.async_unload_entry(hass, entry)
            await entry._async_process_on_unload(hass)
            entry._async_set_state(hass, ConfigEntryState.NOT_LOADED, None)
            assert not list(integration.loaded_runtime_data(hass))
            entry._async_set_state(hass, ConfigEntryState.SETUP_IN_PROGRESS, None)
            find.return_value = discovery.WorkerConnection("http://worker", "fixture-second")
            assert await integration.async_setup_entry(hass, entry)
            entry._async_set_state(hass, ConfigEntryState.LOADED, None)
            assert entry.runtime_data is not first
            assert list(integration.loaded_runtime_data(hass)) == [entry.runtime_data]
            assert await integration.async_unload_entry(hass, entry)
            await entry._async_process_on_unload(hass)
        finally:
            current_entry.reset(context)


@pytest.mark.parametrize("errors,expected", [
    (["auth", "network"], ConfigEntryAuthFailed),
    (["network", "auth"], ConfigEntryAuthFailed),
    (["auth", "auth"], ConfigEntryAuthFailed),
    (["network", "network"], ConfigEntryNotReady),
])
async def test_actual_discovery_to_setup_preserves_auth_failure(hass, errors, expected):
    """A reachable worker's rejection is not erased by another unreachable URL."""
    entry = add_entry(hass)
    failures = [discovery.CodexCliAuthError("fixture auth") if error == "auth"
                else discovery.CodexCliApiError("fixture network") for error in errors]
    client = AsyncMock()
    client.status.side_effect = failures
    with (
        patch.object(discovery, "_async_worker_addons", return_value=[SimpleNamespace(slug="fixture_worker")]),
        patch.object(discovery, "_async_provision_worker_token", new_callable=AsyncMock),
        patch.object(discovery, "_candidate_urls_from_addon", return_value=["http://one", "http://two"]),
        patch.object(discovery, "CodexCliApiClient", return_value=client),
    ):
        with pytest.raises(expected):
            await integration.async_setup_entry(hass, entry)
        assert getattr(entry, "runtime_data", None) is None


async def test_discovery_accepts_later_success_after_auth_rejection(hass):
    """A working alternative still wins over a rejected candidate."""
    client = AsyncMock()
    client.status.side_effect = [discovery.CodexCliAuthError("fixture auth"), {}]
    with (
        patch.object(discovery, "_async_worker_addons", return_value=[SimpleNamespace(slug="fixture_worker")]),
        patch.object(discovery, "_async_provision_worker_token", new_callable=AsyncMock),
        patch.object(discovery, "_candidate_urls_from_addon", return_value=["http://one", "http://two"]),
        patch.object(discovery, "CodexCliApiClient", return_value=client),
    ):
        result = await discovery.async_discover_worker(hass, Mock())
        assert result.base_url == "http://two"


def test_sign_in_force_metadata_matches_action_default():
    """The visible field explains both cases that otherwise look like a no-op."""
    import json
    import yaml
    english = json.loads((ROOT / "translations/en.json").read_text())
    action = english["services"]["start_login"]
    field = action["fields"]["force"]["description"]
    assert "false" in field and "already signed in" in field
    assert "running" in field and "restart" in field
    assert "current" in action["description"]
    services = yaml.safe_load((ROOT / "services.yaml").read_text())
    assert services["start_login"]["fields"]["force"]["default"] is False
    assert integration.START_LOGIN_SCHEMA({}) == {"force": False}


async def test_setup_omits_retired_routes(hass):
    """Integration setup leaves the retired routes absent."""
    assert await async_setup_component(hass, "http", {})
    assert await integration.async_setup(hass, {})
    paths = {resource.canonical for resource in hass.http.app.router.resources()}
    assert paths.isdisjoint({
        "/api/codex_cli/diagnostic_logs",
        "/api/codex_cli/browser_session",
        "/api/codex_cli/kiosk_screenshots",
    })


async def test_old_browser_user_and_its_file_are_removed(hass, hass_storage):
    """The system user that the stored ID names, with the old name, is removed, and so is the file."""
    user = await hass.auth.async_create_system_user(
        "Dashboard verification", group_ids=[GROUP_ID_READ_ONLY], local_only=True)
    other = await hass.auth.async_create_system_user("Another app", group_ids=[GROUP_ID_READ_ONLY])
    hass_storage[STORE_KEY] = {"version": 1, "data": {"user_id": user.id}}
    await integration._async_remove_browser_user(hass)
    assert await hass.auth.async_get_user(user.id) is None
    assert await hass.auth.async_get_user(other.id) is not None
    assert STORE_KEY not in hass_storage


@pytest.mark.parametrize("kind", ["person", "renamed system user"])
async def test_a_person_or_renamed_user_is_never_removed(hass, hass_storage, caplog, kind):
    """A stored ID that names a person's account, or a system user with another name, keeps its user."""
    if kind == "person":
        user = await hass.auth.async_create_user("Dashboard verification")
    else:
        user = await hass.auth.async_create_system_user("Renamed", group_ids=[GROUP_ID_READ_ONLY])
    hass_storage[STORE_KEY] = {"version": 1, "data": {"user_id": user.id}}
    caplog.set_level(logging.INFO)
    await integration._async_remove_browser_user(hass)
    assert await hass.auth.async_get_user(user.id) is not None
    assert STORE_KEY not in hass_storage
    kept = [record.getMessage() for record in caplog.records if record.getMessage().startswith("Kept user")]
    assert kept == [f"Kept user {user.id}, which the dashboard screenshot file of an earlier version names: it is "
                    "not a system user named Dashboard verification"]


async def test_stored_id_naming_no_user_removes_nobody_and_deletes_the_file(hass, hass_storage, caplog):
    """A stored ID that names no user removes nobody, logs no "Kept user" line and still deletes the file."""
    other = await hass.auth.async_create_system_user("Another app", group_ids=[GROUP_ID_READ_ONLY])
    hass_storage[STORE_KEY] = {"version": 1, "data": {"user_id": "no-such-user-id"}}
    caplog.set_level(logging.INFO)
    with patch.object(hass.auth, "async_remove_user") as remove:
        await integration._async_remove_browser_user(hass)
    remove.assert_not_called()
    assert await hass.auth.async_get_user(other.id) is not None
    assert not [r for r in caplog.records if r.getMessage().startswith("Kept user")]
    assert STORE_KEY not in hass_storage


async def test_nothing_to_remove_on_a_new_install(hass, hass_storage):
    """Without the file, no user is looked up or removed."""
    with patch.object(hass.auth, "async_remove_user") as remove:
        await integration._async_remove_browser_user(hass)
    remove.assert_not_called()


async def test_uninstall_removes_the_old_browser_user(hass, hass_storage):
    """Removing the entry also removes a browser user that an earlier version left."""
    user = await hass.auth.async_create_system_user("Dashboard verification", group_ids=[GROUP_ID_READ_ONLY])
    hass_storage[STORE_KEY] = {"version": 1, "data": {"user_id": user.id}}
    entry = MockConfigEntry(domain="codex_cli")
    await integration.async_remove_entry(hass, entry)
    assert await hass.auth.async_get_user(user.id) is None
    assert STORE_KEY not in hass_storage


async def test_setup_removes_the_old_browser_user(hass, hass_storage):
    """Setting up the entry, as after an update, removes the browser user that an earlier version left."""
    user = await hass.auth.async_create_system_user("Dashboard verification", group_ids=[GROUP_ID_READ_ONLY])
    hass_storage[STORE_KEY] = {"version": 1, "data": {"user_id": user.id}}
    entry = MockConfigEntry(domain="codex_cli", data={"base_url": "http://worker"},
                            state=ConfigEntryState.SETUP_IN_PROGRESS)
    entry.add_to_hass(hass)
    client = AsyncMock()
    client.status.return_value = {"codex_login": {"status_ok": True}}
    worker = discovery.WorkerConnection("http://worker", "x" * 40)
    with (
        patch.object(integration, "async_discover_worker", return_value=worker),
        patch.object(integration, "CodexCliApiClient", return_value=client),
        patch.object(hass.config_entries, "async_forward_entry_setups", return_value=None),
    ):
        context = current_entry.set(entry)
        try:
            assert await integration.async_setup_entry(hass, entry)
        finally:
            current_entry.reset(context)
    assert await hass.auth.async_get_user(user.id) is None
    assert STORE_KEY not in hass_storage
    await entry.runtime_data.coordinator.async_shutdown()
