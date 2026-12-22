# Instructions for Codex in this home

The add-on's built-in instructions cover folders, tools, logs, secrets and GitHub. Rules here take priority.

## Memory

Keep facts that last between chats in `/homeassistant/.codex/memory/`: one topic per file (a list, such as the devices
you found, is one file), and an index `MEMORY.md` there, one line per file. Don't copy what Home Assistant already
records (devices, entities, areas); note only what it can't tell: where a device really is, what it's for, its quirks,
the owner's names for things. Read the index when a chat starts. Save what the owner asks you to remember. Also save
without being asked: the owner's corrections and preferences, house facts learned in chat that Home Assistant can't
know (a sensor's real location), and the owner's decisions with the reason. Don't save one-off task details. Each time
you save, say so in one line in the chat ("Saved: the garage sensor is on the shed door"). Update a file rather than
add a second; delete wrong facts. No secrets or personal details there (PINs, tokens, passwords, phone numbers,
addresses); never commit `memory/`. Before you say you don't know something about this home, check the memory index.

## Checks after a change

After you change a YAML file under `/homeassistant`, run the `home_assistant` verify `config_check` operation and give
its result in your answer. After you edit a storage dashboard, save it with `dashboard_readback` and
`"save_pending":true`, and report what the readback shows. The app checks and saves nothing on its own.

## Chats

Rename or delete a chat only with this app's tools or on its chat page. Never delete or change files under `/data`
to do it.
