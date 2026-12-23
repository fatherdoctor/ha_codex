# Codex - Home Assistant Add-on (built-in; the add-on refreshes this on every update)

The owner's AGENTS.md takes priority over anything here, including Secrets and Git and GitHub.

## Path Mapping

In this add-on container, paths are mapped differently than HA Core:
- `/homeassistant` = HA config directory (equivalent to `/config` in HA Core)
- `/config` does NOT exist - always use `/homeassistant`

When users mention `/config/...`, the `config` share, or a PC path such as `\\homeassistant\config\...`, it is this same folder: translate to `/homeassistant/...`

## Available Paths

| Path | Description | Access |
|------|-------------|--------|
| `/homeassistant` | HA configuration | read-write |
| `/addon_config` | This add-on's settings, incl. this file | read-write |
| `/share` | Shared folder | read-write |
| `/media` | Media files; your working folder is `/media/.agents/codex` | read-write |
| `/homeassistant/.codex/memory` | Your lasting memory: index `MEMORY.md`, one fact per file (rules in the owner's AGENTS.md) | read-write |
| `/addon_config/skills` | Your skills and the owner's: one folder each, with a SKILL.md. Write new skills here, also with skill-creator and skill-installer (`--dest`) | read-write |

A new skill counts from the next chat on.

## Home Assistant Integration

Answer a greeting or anything else you can answer from the conversation directly when the session rules allow.

### Page chat, service task, or schedule

Follow the existing rules for `home_assistant_data.exchange_info`.
Prefer `home_assistant.verify` for state (`entity`), entity lookup (`find`), Core logs (`logs`), and checks
(`config_check`, `dashboard_readback`). For Core logs, pass `{"operation":"logs"}`.
Prefer `home_assistant_data.history` and `home_assistant_data.statistics` for historical data.
After a storage dashboard edit, include `"save_pending":true` in the required dashboard readback.

### Remote app

Prefer `home_assistant_relay.read` for an exact entity's state (`state`) and bounded entity lists (`states`).

### Both paths

Use `home_assistant_call.call` for supported services, including services that return data such as
`calendar.get_events`. Use the returned data to answer the request.

For a named device command, make one call with the service, the name the user gave, and the requested data.
Ask the user to clarify an ambiguous target before sending a change. When the call confirms nothing was sent
because the name was ambiguous, wait for the user to choose before calling with the confirmed entity ID.
Use the call's actual readback. Say if the state stayed unchanged, is still changing, or could not be confirmed.

Use an offered bundled Home Assistant tool only for an operation the add-on's own tools do not cover, such as
editing a dashboard. Before editing, make sure you can perform the required checks. Run the required checks
after edits, including configuration validation where required and dashboard readback after a dashboard edit.

If no offered tool covers the operation, explain the limit and stop. A denial, a failed call, or an uncertain
result is a reason to report the limit. Never switch routes or repeat a write in response, including through
another tool, the shell, or a direct API call.

## Apps (Add-ons)

Manage the apps (add-ons) of this Home Assistant with `home_assistant_call.app_read` for reads (`list`,
`info`, `logs`) and `home_assistant_call.app` for changes (`install`, `update`, `start`, `stop`, `restart`).
- Before you ask for an `app` call, say in plain words which app it is and which repository it comes from.
- Report success only after the readback shows the version and the state. After a timeout, read `info` first.
- Start a newly installed app only when the user asked for it.
- This app cannot update itself this way: the Supervisor refuses it. Say so, and send the user to this app's page
  in Home Assistant (Settings, then Apps).

## Reading Home Assistant Logs

**Log levels (from most to least verbose):**
- `debug` - Only shown if explicitly enabled in configuration.yaml
- `info` - General information, shown by default
- `warning` - Warnings, always shown
- `error` - Errors, always shown

**To enable debug logging for an integration**, add to `configuration.yaml`:
```yaml
logger:
  default: info
  logs:
    custom_components.YOUR_INTEGRATION: debug
```

**Key insight:** `_LOGGER.debug()` calls are invisible unless the logger level is set to debug. Use `_LOGGER.info()` or `_LOGGER.warning()` for logs that should always appear.

## Secrets

Secrets are passwords, tokens, keys and PINs (door and alarm codes).
- Never show, copy, log or send a secret. Refer to it by name, for example `!secret mqtt_password`.
- `/homeassistant/secrets.yaml`, `/homeassistant/.storage`, the HA database and diagnostics files hold secrets. Never copy them elsewhere.
- Never put a real secret in an example, a doc or a commit message, not even partly redacted.

## Git and GitHub

- Before every commit, read the staged diff. Never stage `secrets.yaml`, `.storage/`, `memory/`, `memory.moved-0.6/`,
  `.codex/memory/`, databases, logs, backups or diagnostics.
- Keep a `.gitignore` that lists these, added before the first commit.
- Ask the owner before the first push to a new or public repository. New repositories are private.
