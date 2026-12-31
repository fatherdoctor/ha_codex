"""Every Codex action refuses a user who is not an administrator (CG-3), and tells its caller why it failed."""
import importlib.util
import re
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch
from urllib.parse import parse_qsl

import pytest
from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import Context, SupportsResponse
from homeassistant.exceptions import HomeAssistantError, Unauthorized
from pytest_homeassistant_custom_component.common import MockConfigEntry

ROOT = Path(__file__).resolve().parents[3] / "custom_components" / "codex_cli"
spec = importlib.util.spec_from_file_location(
    "admin_services_ha_test", ROOT / "__init__.py", submodule_search_locations=[str(ROOT)]
)
integration = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = integration
spec.loader.exec_module(integration)

# Each action with data its schema accepts.
CALLS = [
    ("start_task", {"prompt": "Which lights are on?"}),
    ("start_login", {}),
    ("get_login_status", {}),
    ("logout", {}),
    ("get_task", {"task_id": "chat"}),
    ("list_tasks", {}),
    ("cancel_task", {"task_id": "chat"}),
    ("reply_task", {"task_id": "chat", "reply": "Yes"}),
    ("continue_task", {"task_id": "chat", "message": "And the porch?"}),
]

REFUSAL = "Another task is still running."
REPLY = {"task_id": "chat", "reply": "Yes"}
FILTERS = {"limit": 10, "offset": 20, "status": "failed", "order": "updated_desc", "summary": True}
# Each row: the action, its data, what the worker does, and what follows from it. That is the error text the caller
# gets or, when the worker answers, the request it got: method, URL, query and JSON body.
OUTCOMES = [
    *((service, data, "refuses", REFUSAL) for service, data in CALLS),
    ("start_task", {"prompt": "Which lights are on?"}, "no entry", "not loaded"),
    ("reply_task", {**REPLY, "turn_id": "turn-1"}, "answers",
     ("POST", "http://worker/tasks/chat/reply", {}, {"reply": "Yes", "turn_id": "turn-1"})),
    ("reply_task", REPLY, "answers", ("POST", "http://worker/tasks/chat/reply", {}, {"reply": "Yes"})),
    ("list_tasks", FILTERS, "answers",
     ("GET", "http://worker/tasks",
      {"limit": "10", "offset": "20", "status": "failed", "order": "updated_desc", "summary": "true"}, None)),
]


@pytest.fixture
def runtime():
    """Register the actions against a fake worker client."""
    client = AsyncMock()
    for method in ("start_task", "start_login", "login_status", "logout", "get_task", "list_tasks",
                   "cancel_task", "reply_task", "continue_task"):
        getattr(client, method).return_value = {"ok": True}
    data = SimpleNamespace(client=client, coordinator=AsyncMock())
    with patch.object(integration, "_first_runtime", return_value=data):
        yield data


async def _call(hass, service, data, context):
    """Call one Codex action and wait for its answer."""
    return await hass.services.async_call(
        "codex_cli", service, data, blocking=True, context=context, return_response=True)


async def test_non_admin_is_refused_everywhere(hass, hass_read_only_user, runtime):
    """A signed-in ordinary user reaches no action, and nothing reaches the worker."""
    integration._async_register_services(hass)
    for service, data in CALLS:
        with pytest.raises(Unauthorized):
            await _call(hass, service, data, Context(user_id=hass_read_only_user.id))
    assert runtime.client.mock_calls == []


async def test_admin_and_automations_are_served(hass, hass_admin_user, runtime):
    """An administrator, and a call with no user such as an automation, run each action."""
    integration._async_register_services(hass)
    for service, data in CALLS:
        for context in (Context(user_id=hass_admin_user.id), Context()):
            assert await _call(hass, service, data, context) == {"ok": True}


@pytest.mark.parametrize("service,data,worker,expected", OUTCOMES)
async def test_caller_gets_the_error_and_worker_gets_the_data(hass, service, data, worker, expected):
    """Through the real client: a failure reaches the caller with its text, and the action's data reaches the worker."""
    session = MagicMock()
    response = MagicMock(status=409 if worker == "refuses" else 200)
    response.json = AsyncMock(
        return_value={"ok": False, "error": REFUSAL} if worker == "refuses" else {"ok": True})
    session.request.return_value.__aenter__.return_value = response
    session.request.return_value.__aexit__.return_value = False
    if worker != "no entry":
        entry = MockConfigEntry(domain="codex_cli", state=ConfigEntryState.LOADED)
        entry.add_to_hass(hass)
        client = integration.CodexCliApiClient(session, "http://worker", "")
        entry.runtime_data = integration.CodexCliRuntimeData(client, AsyncMock(), "")
    integration._async_register_services(hass)

    if worker != "answers":
        with pytest.raises(HomeAssistantError, match=re.escape(expected)):
            await _call(hass, service, data, Context())
        return
    assert await _call(hass, service, data, Context()) == {"ok": True}
    session.request.assert_called_once()
    method, address = session.request.call_args.args
    url, _, query = address.partition("?")
    assert (method, url, dict(parse_qsl(query)), session.request.call_args.kwargs["json"]) == expected


async def test_every_action_is_in_the_table_and_in_this_check(hass):
    """The table of actions is what gets registered, each can answer, and CALLS above covers each one."""
    integration._async_register_services(hass)
    names = [name for name, _handler, _schema in integration.SERVICES]
    assert sorted(names) == sorted(service for service, _data in CALLS)
    assert sorted(hass.services.async_services_for_domain("codex_cli")) == sorted(names)
    for name in names:
        assert hass.services.supports_response("codex_cli", name) is SupportsResponse.OPTIONAL
