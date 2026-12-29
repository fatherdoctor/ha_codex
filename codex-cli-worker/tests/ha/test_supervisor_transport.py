"""Discovery and the Core log view reach Supervisor through Home Assistant's own connection.

The Core log read runs wherever this file runs: it calls the view with a request of its own and a stand-in for the
one thing the view asks Home Assistant for, so the read bound and the cut it reports are proved on every run. The
discovery tests need the whole Home Assistant test stack, and skip when it is not installed.
"""
import asyncio
import enum
import importlib.util
import json
import sys
from contextlib import asynccontextmanager
from pathlib import Path
from types import ModuleType, SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

import pytest
from aiohttp import ClientError, ClientPayloadError, web
from yarl import URL

# The Core log view names a few Home Assistant modules and nothing else of them. Where the stack is installed, the
# real ones are used and the whole integration loads; where it is not, the stand-ins below take their place before
# the module under test loads, as the Supervisor stand-ins do further down.
HOME_ASSISTANT = importlib.util.find_spec("homeassistant") is not None
HA_TEST_STACK = HOME_ASSISTANT and importlib.util.find_spec("pytest_homeassistant_custom_component") is not None

try:
    from aiohasupervisor.exceptions import SupervisorConnectionError
except ImportError:
    # This environment has no aiohasupervisor. The discovery module under test imports SupervisorError and names
    # the two model types, so stand-ins of the same names go into sys.modules before that module loads; the
    # stand-in connection error stays under the SupervisorError that discovery catches. With the real package
    # installed, this block never runs and the real classes are used.

    class SupervisorError(Exception):
        """Stand-in for aiohasupervisor's SupervisorError, which discovery catches."""

    class SupervisorConnectionError(SupervisorError):
        """Stand-in for the connection failure a Supervisor read can raise."""

    class InstalledAddon:
        """Stand-in for the add-on entry type discovery only names."""

    class InstalledAddonComplete(InstalledAddon):
        """Stand-in for the add-on detail type discovery only names."""

    supervisor_stub = ModuleType("aiohasupervisor")
    supervisor_stub.SupervisorError = SupervisorError
    sys.modules["aiohasupervisor"] = supervisor_stub
    exceptions_stub = ModuleType("aiohasupervisor.exceptions")
    exceptions_stub.SupervisorConnectionError = SupervisorConnectionError
    sys.modules["aiohasupervisor.exceptions"] = exceptions_stub
    models_stub = ModuleType("aiohasupervisor.models")
    models_stub.InstalledAddon = InstalledAddon
    models_stub.InstalledAddonComplete = InstalledAddonComplete
    sys.modules["aiohasupervisor.models"] = models_stub

if not HOME_ASSISTANT:

    def stand_in(name, **attributes):
        """Put a module holding the given names into sys.modules, as the Home Assistant module of that name does."""
        module = ModuleType(name)
        for key, value in attributes.items():
            setattr(module, key, value)
        sys.modules[name] = module

    class ConfigEntryState(enum.Enum):
        """The entry states the view and the tests name."""

        LOADED = "loaded"
        SETUP_IN_PROGRESS = "setup in progress"

    class HomeAssistantView:
        """The base of the view: the address and the name of the answer, as Home Assistant's base holds."""

        url = ""
        name = ""
        requires_auth = True

    stand_in("homeassistant")
    stand_in("homeassistant.components")
    stand_in("homeassistant.components.http", HomeAssistantView=HomeAssistantView)
    stand_in("homeassistant.components.http.const", KEY_HASS_USER="hass_user")
    stand_in("homeassistant.config_entries", ConfigEntryState=ConfigEntryState)
    stand_in("homeassistant.core", HomeAssistant=object)
    stand_in("homeassistant.helpers")
    stand_in("homeassistant.helpers.aiohttp_client", async_get_clientsession=lambda hass: None)

if HA_TEST_STACK:
    from homeassistant.config_entries import ConfigEntryState  # noqa: E402
    from homeassistant.exceptions import ConfigEntryNotReady  # noqa: E402
    from homeassistant.setup import async_setup_component  # noqa: E402
    from pytest_homeassistant_custom_component.common import MockConfigEntry, async_mock_service  # noqa: E402

ROOT = Path(__file__).resolve().parents[3] / "custom_components" / "codex_cli"
if HA_TEST_STACK:
    # The whole integration, which the discovery tests need beside the Core log view.
    spec = importlib.util.spec_from_file_location(
        "supervisor_transport_ha_test", ROOT / "__init__.py", submodule_search_locations=[str(ROOT)])
    integration = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = integration
    spec.loader.exec_module(integration)
    discovery = sys.modules["supervisor_transport_ha_test.discovery"]
    core_logs = sys.modules["supervisor_transport_ha_test.core_logs"]
else:
    # Only the Core log view: the start of the package needs the whole Home Assistant stack, and the view needs
    # nothing of it beside its own constants module.
    package = ModuleType("supervisor_transport_ha_test")
    package.__path__ = [str(ROOT)]
    sys.modules[package.__name__] = package
    spec = importlib.util.spec_from_file_location("supervisor_transport_ha_test.core_logs", ROOT / "core_logs.py")
    core_logs = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = core_logs
    spec.loader.exec_module(core_logs)
    integration = discovery = None

WORKER = "local_codex_cli_worker"
# The Supervisor token of these tests: its name in a constant and its invented value made at run time, never a real
# one written out.
SUPERVISOR_TOKEN_VARIABLE = "SUPERVISOR_TOKEN"
SUPERVISOR_TOKEN_VALUE = "x" * 40
# Only the tests that read the worker's details need the Home Assistant test stack.
NEEDS_THE_STACK = pytest.mark.skipif(not HA_TEST_STACK, reason="The Home Assistant test stack is not installed")


@pytest.fixture
def addons(monkeypatch):
    """Supervisor's app list, with one other app and the worker, and no Supervisor token in the environment."""
    monkeypatch.delenv(SUPERVISOR_TOKEN_VARIABLE, raising=False)
    fake = SimpleNamespace(
        list=AsyncMock(return_value=[SimpleNamespace(slug="core_other", name="Other app"),
                                     SimpleNamespace(slug=WORKER, name="Codex")]),
        addon_info=AsyncMock(return_value=SimpleNamespace(slug=WORKER, name="Codex", hostname="worker-host")),
    )
    with patch.object(discovery, "get_supervisor_client", return_value=SimpleNamespace(addons=fake)):
        yield fake


@NEEDS_THE_STACK
async def test_discovery_pairs_only_the_worker_and_uses_the_address_that_answers(hass, addons):
    """Only the worker's details are read, it gets the new token, and the second address is used when the first fails."""
    pairings = async_mock_service(hass, "hassio", "app_stdin")
    tried = []

    def client(session, base_url, api_token):
        """A worker client whose first address does not answer."""
        tried.append(base_url)
        error = discovery.CodexCliApiError("no answer") if len(tried) == 1 else None
        return SimpleNamespace(status=AsyncMock(side_effect=error, return_value={}))

    with patch.object(discovery, "CodexCliApiClient", side_effect=client):
        worker = await discovery.async_discover_worker(hass, Mock())

    addons.addon_info.assert_awaited_once_with(WORKER)
    assert tried == ["http://worker-host:9123", "http://local-codex-cli-worker:9123"]
    assert worker.base_url == tried[1]
    assert worker.api_token
    assert [call.data for call in pairings] == [
        {"app": WORKER, "input": {"command": "set_api_token", "token": worker.api_token}}]


@NEEDS_THE_STACK
@pytest.mark.parametrize("method", ["list", "addon_info"])
async def test_setup_is_retried_when_supervisor_does_not_answer(hass, addons, method):
    """A failed Supervisor read makes Home Assistant try the setup again later, and pairs nothing."""
    pairings = async_mock_service(hass, "hassio", "app_stdin")
    getattr(addons, method).side_effect = SupervisorConnectionError("fixture")
    entry = MockConfigEntry(domain="codex_cli", state=ConfigEntryState.SETUP_IN_PROGRESS)
    entry.add_to_hass(hass)
    with pytest.raises(ConfigEntryNotReady):
        await integration.async_setup_entry(hass, entry)
    assert not pairings


class FakeSession:
    """An HTTP session with one log answer: it can fail before the answer or in the middle of the body."""

    def __init__(self, status=200, body=b"", connect_error=None, read_error=None):
        """Keep the answer to give."""
        self.status, self.body = status, body
        self.connect_error, self.read_error = connect_error, read_error
        self.requests = []

    @asynccontextmanager
    async def get(self, url, **options):
        """Record the request, then answer or fail."""
        self.requests.append((str(url), options))
        if self.connect_error:
            raise self.connect_error
        yield SimpleNamespace(status=self.status, content=SimpleNamespace(iter_chunked=self.chunks))

    async def chunks(self, size):
        """Yield the body in pieces, then the read error if there is one."""
        for start in range(0, len(self.body), size):
            yield self.body[start:start + size]
        if self.read_error:
            raise self.read_error


class FakeHass:
    """The stand-in for the Home Assistant instance the view is given.

    It holds the loaded Codex entry that carries the worker token. On an older Core the view asks the same instance
    for the client session as well, which the test patches separately in use_a_session.
    """

    def __init__(self, worker_token):
        """One loaded entry holding that token, and nothing else."""
        entry = SimpleNamespace(state=core_logs.ConfigEntryState.LOADED,
                                runtime_data=SimpleNamespace(worker_token=worker_token))
        self.config_entries = SimpleNamespace(async_entries=lambda domain: [entry])


class FakeRequest:
    """The two things the view asks a request for: its JSON body and the user Home Assistant signed in."""

    def __init__(self, body, user, user_key):
        """A request carrying that body, with the signed-in user under Home Assistant's own key."""
        self.body = body
        self.content_length = len(body)
        self.content = SimpleNamespace(iter_chunked=self.chunks)
        self.state = {user_key: user}

    async def chunks(self, size):
        """Yield the body in pieces, as a chunked request body arrives."""
        for start in range(0, len(self.body), size):
            yield self.body[start:start + size]

    def __getitem__(self, key):
        """The value Home Assistant put under that key."""
        return self.state[key]


async def post_to_the_view(body, worker_token="paired-worker"):
    """Call the view with a JSON body from an administrator; return its status, its headers and its JSON answer.

    The view refuses a caller by raising, as it does inside Home Assistant's HTTP layer, which turns the raise into
    the answer's status; the status is read here the same way.
    """
    request = FakeRequest(json.dumps(body).encode(), SimpleNamespace(is_admin=True), core_logs.KEY_HASS_USER)
    try:
        answer = await core_logs.DiagnosticView(FakeHass(worker_token)).post(request)
    except web.HTTPException as error:
        return error.status, {}, None
    return answer.status, answer.headers, json.loads(answer.text)


FAILED = {"error": "Could not read Core logs from Supervisor"}

# A Core log whose first and last lines differ and whose last lines run past the 32768 bytes the view keeps:
# 3000 lines of 11 bytes each, so the read must drop the first 232 bytes and keep the rest.
DISTINCT_LOG = b"".join(b"line %05d\n" % number for number in range(3000))


def use_a_session(monkeypatch, session, own_connection):
    """Point the view at the fake session; return the address it must ask and the headers it must carry.

    With Core's own connection the address comes from that connection and the headers are its own. On an older Core
    the view builds the address itself and sends the Supervisor token of the environment; that is not the paired
    worker's token, which this repository reserves for the token in the request body.
    """
    if own_connection:
        monkeypatch.delenv(SUPERVISOR_TOKEN_VARIABLE, raising=False)
        connection = SimpleNamespace(session=session, base_url=URL("http://localhost"), auth_headers={})
        monkeypatch.setattr(core_logs, "get_supervisor_connection", lambda hass: connection)
        return "http://localhost/core/logs", {}
    monkeypatch.setenv(SUPERVISOR_TOKEN_VARIABLE, SUPERVISOR_TOKEN_VALUE)
    monkeypatch.setattr(core_logs, "get_supervisor_connection", None)
    monkeypatch.setattr(core_logs, "async_get_clientsession", lambda hass: session)
    return "http://supervisor/core/logs", {"Authorization": f"Bearer {SUPERVISOR_TOKEN_VALUE}"}


@pytest.mark.parametrize("own_connection", [True, False], ids=["core-connection", "before-2026.12"])
def test_the_core_log_read_asks_for_the_last_hundred_lines(monkeypatch, own_connection):
    """The read asks the Core log address for the last 100 lines, with the headers of the connection it uses, its
    own timeout, and no redirect away from Supervisor: the bound of the card, and the guard that keeps the read on
    Supervisor's own address. Every part of the request is compared at once, so a part that goes missing or changes
    is a failure of this test."""
    session = FakeSession(body=b"log line")
    url, headers = use_a_session(monkeypatch, session, own_connection)

    code, _, _ = asyncio.run(post_to_the_view({"worker_token": "paired-worker", "target": "core"}))
    assert code == 200
    [(asked, options)] = session.requests
    assert asked == url
    assert options == {"params": {"lines": 100}, "headers": headers, "timeout": 15, "allow_redirects": False}


@pytest.mark.parametrize("own_connection", [True, False], ids=["core-connection", "before-2026.12"])
@pytest.mark.parametrize("answer,status,result", [
    ({"body": b"log line"}, 200, {"text": "log line", "truncated": False}),
    ({"body": b"x" * 32768}, 200, {"text": "x" * 32768, "truncated": False}),
    ({"body": b"x" * 50000}, 200, {"text": "x" * 32768, "truncated": True}),
    ({"body": b"first line\nmiddle line\nlast line\n"}, 200,
     {"text": "first line\nmiddle line\nlast line\n", "truncated": False}),
    ({"body": DISTINCT_LOG}, 200, {"text": DISTINCT_LOG[-core_logs.KEEP_BYTES:].decode(), "truncated": True}),
    ({"status": 500}, 502, {"error": "Log read returned HTTP 500"}),
    ({"connect_error": ClientError("fixture")}, 502, FAILED),
    ({"connect_error": TimeoutError()}, 502, FAILED),
    ({"body": b"part", "read_error": ClientPayloadError("fixture")}, 502, FAILED),
], ids=["short", "at-limit", "over-limit", "distinct-short", "distinct-over-limit", "http-500", "client-error",
        "timeout", "broken-body"])
def test_core_log_read(monkeypatch, own_connection, answer, status, result):
    """The newest 32768 bytes of the log are kept and the cut is reported, and every failure is a 502, with Core's
    connection and on an older Core."""
    session = FakeSession(**answer)
    use_a_session(monkeypatch, session, own_connection)

    refused, _, _ = asyncio.run(post_to_the_view({"worker_token": "wrong", "target": "core"}))
    assert refused == 403
    assert not session.requests

    code, sent, body = asyncio.run(post_to_the_view({"worker_token": "paired-worker", "target": "core"}))
    assert code == status
    assert body == result
    if status == 200:
        assert sent["Cache-Control"] == "no-store"
    assert len(session.requests) == 1


def no_supervisor(hass):
    """Fail as Core's own connection does without the SUPERVISOR variable."""
    raise KeyError("SUPERVISOR")


@pytest.mark.parametrize("connection", [no_supervisor, None], ids=["core-connection", "before-2026.12"])
def test_core_log_read_without_supervisor_is_unavailable(monkeypatch, connection):
    """Home Assistant without a Supervisor answers 503."""
    monkeypatch.delenv(SUPERVISOR_TOKEN_VARIABLE, raising=False)
    monkeypatch.setattr(core_logs, "get_supervisor_connection", connection)
    code, _, _ = asyncio.run(post_to_the_view({"worker_token": "paired-worker", "target": "core"}))
    assert code == 503
