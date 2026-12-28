"""Worker discovery helpers for the Codex integration."""

from __future__ import annotations

from dataclasses import dataclass
import secrets

from aiohasupervisor import SupervisorError
from aiohasupervisor.models import InstalledAddon, InstalledAddonComplete
from aiohttp import ClientSession
from homeassistant.components.hassio import get_supervisor_client
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError

from .api import CodexCliApiClient, CodexCliApiError, CodexCliAuthError
from .const import WORKER_ADDON_NAME, WORKER_ADDON_SLUG

# The setup form shows one error text per cause of a failed pair. These four are the causes discovery knows; an
# error with no cause keeps the form's generic "cannot_connect" text.
ERROR_SUPERVISOR_QUERY = "supervisor_query_failed"
ERROR_CREDENTIALS = "credentials_not_shared"
ERROR_NO_APP = "app_not_installed"
ERROR_WORKER_SILENT = "worker_unreachable"
DISCOVERY_CAUSES = frozenset(
    {ERROR_SUPERVISOR_QUERY, ERROR_CREDENTIALS, ERROR_NO_APP, ERROR_WORKER_SILENT}
)


class CodexCliDiscoveryError(CodexCliApiError):
    """A discovery failure that names its cause, so the setup form can show the right text."""

    def __init__(self, message: str, cause: str) -> None:
        """Keep the message and the cause, which is the setup form's error key for it."""
        super().__init__(message)
        self.cause = cause


@dataclass(slots=True, frozen=True)
class WorkerConnection:
    """Discovered worker connection details."""

    base_url: str
    api_token: str


def _add_candidate(candidates: list[str], base_url: str) -> None:
    """Append a URL to the candidates without its trailing slash, skipping empty and duplicate URLs."""
    base_url = base_url.rstrip("/")
    if base_url and base_url not in candidates:
        candidates.append(base_url)


# _addon_matches, _candidate_urls_from_addon and _async_worker_addons are adapted from
# https://github.com/moryoav/home-assistant-codex (custom_components/codex_cli/discovery.py),
# commit 2baae5b68b95, MIT License.
def _addon_matches(addon: InstalledAddon) -> bool:
    """Return true if an installed Supervisor add-on/app is the Codex worker."""
    return (
        addon.slug == WORKER_ADDON_SLUG
        or addon.slug.endswith(f"_{WORKER_ADDON_SLUG}")
        or addon.name.casefold() == WORKER_ADDON_NAME.casefold()
    )


def _candidate_urls_from_addon(addon: InstalledAddonComplete) -> list[str]:
    """Return URL candidates for one Supervisor app entry."""
    candidates: list[str] = []
    if addon.hostname:
        _add_candidate(candidates, f"http://{addon.hostname}:9123")
    if addon.slug:
        _add_candidate(candidates, f"http://{addon.slug.replace('_', '-')}:9123")
    return candidates


async def _async_worker_addons(hass: HomeAssistant) -> list[InstalledAddonComplete]:
    """Return the details of each installed Codex worker app, read through Home Assistant's own Supervisor client."""
    try:
        addons = get_supervisor_client(hass).addons
        return [
            await addons.addon_info(addon.slug)
            for addon in await addons.list()
            if addon.slug and _addon_matches(addon)
        ]
    except (SupervisorError, LookupError, ValueError):
        # LookupError: Home Assistant has no Supervisor. LookupError and ValueError: an answer the client cannot read.
        raise CodexCliDiscoveryError(
            "Could not query Supervisor for the Codex worker", ERROR_SUPERVISOR_QUERY
        ) from None


async def _async_provision_worker_token(hass: HomeAssistant, addon_slug: str, api_token: str) -> None:
    """Provision the worker API token through Supervisor-managed app stdin."""
    try:
        await hass.services.async_call(
            "hassio",
            "app_stdin",
            {
                "app": addon_slug,
                "input": {
                    "command": "set_api_token",
                    "token": api_token,
                },
            },
            blocking=True,
        )
    except HomeAssistantError as exc:
        raise CodexCliDiscoveryError(
            "Could not provision the Codex worker API token", ERROR_CREDENTIALS
        ) from exc


async def async_discover_worker(hass: HomeAssistant, session: ClientSession) -> WorkerConnection:
    """Find the reachable worker app and give it a new API token."""
    workers = await _async_worker_addons(hass)
    if not workers:
        raise CodexCliDiscoveryError("Codex for Home Assistant app is not installed", ERROR_NO_APP)

    last_error: CodexCliApiError | None = None
    auth_error: CodexCliAuthError | None = None
    for addon in workers:
        # _async_worker_addons keeps only apps with a slug, so each one can be given a new token.
        api_token = secrets.token_urlsafe(32)
        try:
            await _async_provision_worker_token(hass, addon.slug, api_token)
        except CodexCliApiError as exc:
            last_error = exc
            continue

        for base_url in _candidate_urls_from_addon(addon):
            client = CodexCliApiClient(session, base_url, api_token)
            try:
                await client.status()
            except CodexCliAuthError as exc:
                auth_error = exc
                last_error = exc
                continue
            except CodexCliApiError as exc:
                last_error = exc
                continue
            return WorkerConnection(base_url=base_url, api_token=api_token)

    # A reachable worker's rejection must survive failures at alternate URLs.
    # A successful candidate above still takes precedence over any rejection.
    if auth_error is not None:
        raise CodexCliAuthError("Worker authentication failed") from auth_error
    if last_error is not None:
        # A cause discovery already named keeps its own text; only an answer the worker never gave is new here.
        if isinstance(last_error, CodexCliDiscoveryError):
            raise last_error
        raise CodexCliDiscoveryError(
            f"Could not connect to the Codex worker: {last_error}", ERROR_WORKER_SILENT
        ) from last_error
    raise CodexCliApiError("Could not discover the Codex worker app")
