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
- Back up the file as `exchange_info` says and edit it. These three files take no `ha core check` for edits limited to their existing configuration; a new `!include` or any other file still needs one before a reload or restart.
- After the edit, check it, reload it and read it back in as few commands as is readable, joined with `&&`, so one approval card covers them:
  - Check, an automation only and not a delete: `ha-ws '{"type":"validate_config","triggers":[...],"conditions":[...],"actions":[...]}' | jq -e '.result, (.result | all(.valid))'`; it prints the answer and stops the `&&` chain when a part is not valid.
  - Reload: an automation with the service `automation.reload` and `{"id": "<its id>"}`, so the others keep running; a script or a scene with the `reload` service of that domain.
  - Read back, always: the new content shows and the state is not `unavailable` — an automation with `ha-ws '{"type":"automation/config","entity_id":"..."}'` — and after a delete and the reload the state is gone or `unavailable`; any other state means the delete did not arrive. A reload answers success also when the file cannot be read: Home Assistant then keeps the old automations and only writes a line in its log. If it does not match: read the log, put the backup back, reload and say so.
  - A deleted one that is still there as `unavailable` is a good delete with its entry left over. For a delete run the reload, the look at the state (`curl -s -H "Authorization: Bearer $SUPERVISOR_TOKEN" http://supervisor/core/api/states/<entity_id> | jq -e '.state=="unavailable"'`), the removal and the last look in one command joined with `&&`, so one card covers them. The removal runs only when the state is `unavailable`, never before: remove that entry as Home Assistant's own editor does: `ha-ws '{"type":"config/entity_registry/remove","entity_id":"..."}'`, and read back that the entity is gone. The same for a script and a scene.
- Undo: put the backup copy back, reload and read it back.

## Secrets and Git
- Never show, copy or send a password, token, key or PIN. A user types them in Home Assistant, not in the chat.
- Never commit `secrets.yaml`, `.storage/`, memory, databases, logs or backups. Read the staged diff before each commit.
- Ask before the first push to a new or public repository. New repositories are private.

A tool named in AGENTS.md or earlier in this chat may be gone (`verify`, `call`, `app`, `automation`): use the ways above.
