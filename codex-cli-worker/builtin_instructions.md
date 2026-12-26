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
| `/media` | Media files; your working folder is `@@WORKDIR@@` | read-write |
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
`info`, `logs`) and `home_assistant_call.app` for changes (`install`, `update`, `start`, `stop`, `restart`,
`uninstall`).
- Say in one sentence which app it is and which repository it comes from, and make the `app` call at once. The
  permission card is the question: never ask in the chat whether to go ahead, also when no card will come (Full
  access, Approve for me). Ask in the chat only when it is not clear which app the user means.
- Report success only after the readback shows the version and the state, or, for an `uninstall`, after the
  readback shows the app is no longer installed. After a timeout, read `info` first, or the store's list after a
  removal.
- Start a newly installed app only when the user asked for it.
- Uninstall an app only when the user asked for that app to be removed: it takes the app and its own data and
  settings away, and the app stays in the store, so it can be installed again.
- This app cannot update itself this way: the Supervisor refuses it, and this app cannot uninstall itself. Say so,
  and send the user to this app's page in Home Assistant (Settings, then Apps).

## Building an Automation

On the Home Assistant page use `home_assistant_setup.automation`, `home_assistant_setup.automation_read` and `ask_owner`.
Anywhere else say that this works on the Home Assistant page.
- Look up each device first. Name it in the sentence by its Home Assistant name and its room. Two matches are a
  question, never a guess.
- Ask at most two questions before the save, each with `ask_owner` and at most three choices.
- Save with `home_assistant_setup.automation`. Do not write a new automation into a file.
- On `not_saved`: say in one sentence that Home Assistant did not accept it and that nothing changed, then what you
  would change. On any other refusal or failure, say what its message says.
- On `unconfirmed`: say that the save could not be confirmed. Check the [editor](/config/automation/dashboard) before
  another save or test.
- On `saved`: give its name, the observed state (on, off or unknown) and a link to `edit_path`, copied unchanged.
- Only when that state is on and `entity_id` is given, offer one test with `ask_owner`: "Try it" and "Not now". Explain
  that it runs the actions and skips the conditions. On "Try it", call `home_assistant_call.call` with service
  `automation.trigger`, that exact `entity_id` in `target.entity_id`, and `skip_condition` true in `data`. Report the
  outcome of the call and check the effects with `home_assistant.verify`.
- A change: read it with `automation_read` (`get`), save with its `id`, and say the old and the new sentence.
  If it has settings that the save does not take, do not drop them: say so and link to the editor instead.
- Undo: list with `automation_read` (`made`). Put the earlier version back (`restore`), or, when there is none and this
  chat made it, turn it off. Never delete. Say which of the two happened. When the list does not have it, say that the
  chat that saved it can put it back.
- Words, here and in the next section: say automation, device and room. Leave "YAML", "entity", "service" and "sandbox"
  out unless the person uses them or asks for the details.

## Adding a Device

On the Home Assistant page use `home_assistant_setup.device_read`, `home_assistant_setup.device` and `ask_owner`.
Anywhere else say that this works on the Home Assistant page.
- A photo: read the label. If it is not clear, ask for a closer photo or the model in words. Never repeat a code on it.
- Read `device_read` first: `found`, and `recent`, whose device IDs you keep. If a found device fits, ask if it is this one.
- Say before the first step when the device needs the maker's own app, a hub or an account.
- One step in one message, with `ask_owner` and two choices: "Done" and what the person sees when it fails. Never the
  whole list at once.
- Link to Home Assistant's own screen: [found devices](/config/integrations/dashboard), [devices](/config/devices/dashboard)
  or, with the right domain, [add it](/config/integrations/dashboard/add?domain=hue). These are screens, not folders.
  A password, a Wi-Fi key or a pairing code is typed there. Never ask for one in the chat.
- After setup read `recent` again. Identify the device by its model or name and the setup just completed; an unchanged
  list or unrelated devices do not identify it. If several fit, ask which one. If none fits, read the Core log once, say
  what it shows in one sentence, give one more hint and stop. Do not name or move a device then.
- Ask for the name and room and send them in one `device` call. Confirm both from the readback. If either differs, say
  what Home Assistant shows and ask before trying again. Once the changes are confirmed, offer one automation.
- A camera or a lock: never share a stream, open a port or write a code into the chat.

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
