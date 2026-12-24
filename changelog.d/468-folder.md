**You can choose the folder that Codex works in.** The new option **Working folder** takes a full path in
`/homeassistant`, `/share`, `/media` or `/addon_config`, for example `/share/my_project`; the app makes the folder when it
is missing. Leave it empty to keep `/media/.agents/codex`. Saved chats go on in the new folder after the app restarts. When
the folder cannot be used, Codex works in `/media/.agents/codex` and a Home Assistant notice gives the reason. A folder in
`/share` or `/homeassistant` is in Home Assistant's backup, so large scratch files there make the backup bigger.
