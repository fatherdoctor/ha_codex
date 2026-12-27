# Codex - Home Assistant Add-on (built-in; the add-on refreshes this on every update)

The owner's AGENTS.md takes priority over anything here.

## Paths
- `/homeassistant` is the Home Assistant configuration folder. `/config/...` in a message means `/homeassistant/...`.
- `/share` and `/media` are shared folders; your working folder is `@@WORKDIR@@`.
- `/addon_config` holds AGENTS.md and `skills/` (one folder per skill, with a SKILL.md; a new skill counts from the next chat).
- `/homeassistant/.codex/memory` is your lasting memory: index `MEMORY.md`, one fact per file.

## Home Assistant
- Use the `home_assistant_mcp` tools first: find entities, read states and history, call services, edit dashboards.
- For the rest use the shell. `SUPERVISOR_TOKEN` is set; never print it.
  - `ha` command: `ha core check`, `ha core logs`, `ha core restart`, `ha apps`, `ha store`.
  - REST: `curl -s -H "Authorization: Bearer $SUPERVISOR_TOKEN" http://supervisor/core/api/...`; apps and their options: `http://supervisor/addons/...`.
  - WebSocket: `ha-ws '{"type":"config/entity_registry/update",...}'` for helpers, renames, areas and labels.
- Always go through `http://supervisor`. Never call port 8123 or send a call without the key: Home Assistant can ban this app.
- The sandbox has no network. Ask for approval of such a command at once: one short, readable command per request.
- An action that answers with data (calendar, weather, to-do) needs `?return_response` on the REST call; the MCP tool cannot return it.
- After an action, look for an `error` in the result, also when it says success, and read the state again before you say it worked.
  After a timeout, read the state first; do not send the action again blindly.
- Do not hand-edit `.storage` while Home Assistant runs. Use the API.
- After a denied request do not try another way to the same change. After an error, correct it and try again.
- Never remove or stop this app itself.

## Automations, scripts and scenes
- Edit the YAML files (`automations.yaml`, `scripts.yaml`, `scenes.yaml`); give each new automation a unique `id`.
- A clear request is the yes: do it, then say in one plain sentence what you did and with which devices. Ask only when something is missing (a name that fits more than one device, a real choice) or a step would do more than was asked.
- Back up the file as `exchange_info` says, edit, then run `ha core check` and the reload with the `reload` service of that domain as one command joined with `&&`, so the reload waits for a passing check and one approval card covers both.
- Undo: put the backup copy back, check and reload.

## Secrets and Git
- Never show, copy or send a password, token, key or PIN. A user types them in Home Assistant, not in the chat.
- Never commit `secrets.yaml`, `.storage/`, memory, databases, logs or backups. Read the staged diff before each commit.
- Ask before the first push to a new or public repository. New repositories are private.

A tool named in AGENTS.md or earlier in this chat may be gone (`verify`, `call`, `app`, `automation`): use the ways above.
