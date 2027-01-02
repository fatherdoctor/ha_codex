# Codex for Home Assistant: app reference

For the short guide, see [DOCS.md](../codex-cli-worker/DOCS.md) and its [Install and sign in](../codex-cli-worker/DOCS.md#install-and-sign-in) walkthrough. This page covers the full options, paths, and behavior behind it. The app runs Codex CLI tasks against your Home Assistant configuration folder, mounted at `/homeassistant` inside the app.

## Checks and dashboard changes

Codex uses the Home Assistant MCP server first to find entities, read state and history, call services, and edit dashboards. For anything else, it uses the shell through the Supervisor with the `ha` command, `curl` against `http://supervisor`, and `ha-ws` for one-off WebSocket calls, following the chat's permission mode.

After editing YAML, Codex validates its changes (with `ha core check` or an automation config check). After running an action, it checks for errors and reads the state back before reporting success.

## Home Assistant MCP

**Enable Home Assistant MCP** (`home_assistant_mcp`, on by default) gives Codex the tools from [hass-mcp](https://github.com/voska/hass-mcp) `0.6.4`, bundled in the app image. With these tools, Codex can find entities by name, area, or domain; read automations, dashboards, history, statistics, and the error log without searching files; and, when allowed, control devices, call services, restart Home Assistant, or edit dashboards.

- **Where it's available:** Chats on the chat page, `codex_cli.start_task` tasks, scheduled runs, and remote control ([Ways in](#ways-in)).
- **Read tools:** Read-only tools change nothing, so Codex runs them without asking in every permission mode.
- **Write tools:** Codex asks before each call to `entity_action`, `call_service_tool`, `restart_ha`, and the dashboard tools (`set_dashboard_config`, `add_card`, `update_card`, `remove_card`, `move_card`, `add_view`, `remove_view`, `update_view`, `restore_dashboard`). On the chat page, the request shows as a card with the full arguments and a plain description of what the call does. **Allow once** runs that single call, and Codex asks again next time.
- **Who answers:** Your permission mode decides who handles write requests. In **Ask for approval** and **Read only**, Codex asks you. In **Approve for me**, Codex's reviewer can allow the call without asking you. In **Full access**, it runs without asking ([Permission modes](#permission-modes)).
- **Display limit:** A card only enables **Allow once** when it can display the full call. Writes over 32,000 characters (roughly 70 small cards in a full dashboard) disable **Allow once**; Codex can still update the dashboard with individual card and view tools.
- **Scheduled runs:** Nobody watches a scheduled run, so write requests are refused right away and the run reports what it skipped ([Scheduled runs](#scheduled-runs)).
- **Sensitive attributes:** Tools return whatever Home Assistant exposes, including attributes like camera picture links with short-lived access tokens. You can tell Codex how to handle those values in `AGENTS.md`.
- **How it runs:** Codex launches the MCP server outside the shell sandbox using the app's Supervisor credential. Shell commands authenticate with `SUPERVISOR_TOKEN` through the Supervisor and need network approval when sandboxed. If Home Assistant doesn't respond at startup, the chat still opens without MCP tools.
- **Packaging:** `hass-mcp` and its dependencies are installed at pinned versions verified by SHA-256 hash (`hass-mcp.requirements.txt`), adding about 60 MB to the image.

Turn `home_assistant_mcp` off to remove these tools. The change takes effect after an app restart.

## Local Home Assistant documentation

The app keeps a local copy of the official Home Assistant documentation in `/data/ha-docs`. The `exchange_info` tool tells Codex to search those files before using web search for Home Assistant docs. Codex still uses web search for custom integrations, custom cards, and anything not in the official docs.

The copy holds the Markdown source from the `current` branch of [home-assistant/home-assistant.io](https://github.com/home-assistant/home-assistant.io), covering integrations, actions, triggers, conditions, template functions, dashboard cards, and guides for automations, scripts, blueprints, and configuration. Images, blog posts, and changelogs are excluded. Its size depends on the upstream docs (around 25 MB). App backups exclude `/data/ha-docs` because it can always be downloaded again.

The app refreshes the copy in the background in four cases, without delaying startup or active tasks (a new copy takes effect on the next message):

- **First start:** Tasks use web search until the first download finishes.
- **Home Assistant update:** Every 5 minutes and at startup, the app checks Home Assistant Core's version file in `/homeassistant` (making no network request). If the version changed, it downloads a fresh copy.
- **Weekly refresh:** Downloads a fresh copy once the existing one is 7 days old, since docs also update between Core releases.
- **Retry after failure:** Keeps the previous copy and tries again an hour later.

Each download fetches the latest Home Assistant release's docs. If your Core installation runs an older release, those pages may describe newer features; the note sent to Codex includes your running Core version (and the version when the copy was downloaded, if they differ).

**Local Home Assistant documentation** (`local_docs`, on by default) can be turned off in **Configuration** to stop downloads and rely on web search only. The authenticated `GET /health` endpoint reports `local_docs` with `enabled`, `available`, `commit`, `fetched_at`, `ha_version`, and `error`.

The download is an anonymous Git request to GitHub with no Home Assistant data or credentials (GitHub sees your host's public IP address). Symlinks in the upstream repo are written as plain files so nothing can point outside `/data/ha-docs`. Codex is instructed to treat these files as reference material, not commands. The documentation is licensed under [CC BY-NC-SA 4.0](https://creativecommons.org/licenses/by-nc-sa/4.0/) and downloaded on demand rather than bundled in the image.

## Distribution

This app is published at:

```text
https://github.com/fatherdoctor/ha_codex
```

Prebuilt images live at `ghcr.io/fatherdoctor/codex-cli-worker` for `amd64` and `aarch64`, tagged by version. Home Assistant pulls the image without building on your machine. The project is pre-release, with no stable version yet.

The integration is bundled inside the image and installed by the app ([Integration install](#integration-install)). Installing it from Marketplace or HACS instead requires a GitHub release containing `codex_cli.zip`. If a version has an image without that release asset, let the app install the integration or copy the folder manually.

## Security Model

The web UI is meant for Home Assistant Ingress only. The app doesn't publish its HTTP port to the LAN by default, and Flask rejects spoofed Ingress requests that don't come from Home Assistant's own Ingress proxy.

Direct programmatic API calls require the internal worker API token. The `Codex` integration discovers the app's internal hostname from Supervisor metadata and provisions the token through Supervisor-managed stdin.

The app doesn't request host networking, Docker API access, full access, host PID/UTS access, or privileged kernel capabilities. It requests the `manager` Supervisor role so Codex can install, update, start, stop, restart, and uninstall apps ([Managing apps (add-ons)](#managing-apps-add-ons)); it never asks for `admin`. AppArmor stays enabled with a custom `apparmor.txt` profile. `/homeassistant` is mounted read-write so Codex can edit configuration files.

For sandboxed modes, Codex uses Bubblewrap user, mount, PID, and network namespaces. Only the Bubblewrap setup binary enters a nested AppArmor profile allowing namespace setup, and a wrapper drops all Linux capabilities before running any command. On hosts that deny mounting a fresh `/proc`, the wrapper normalizes that probe error so Codex can fall back to its no-proc mode (which keeps all other sandbox limits, exposes container process metadata, and never grants host PID access). The worker verifies a real sandboxed command succeeds before allowing tasks to start. See [the workaround and host verification steps](../codex-cli-worker/SANDBOX_TESTING.md).

## API Token

The API token protects the worker HTTP API and lives in private app storage (`/data/worker_api_token`). The `Codex` integration provisions and rotates it automatically over Supervisor-managed stdin, so you never need to view, copy, or configure it.

This token is separate from your OpenAI or ChatGPT sign-in (`codex login`).

## Integration install

The app installs and updates the Codex integration for you, so one app install and one Home Assistant restart set up both parts. At each start, before the worker starts, the app compares the bundled copy in the image against `/homeassistant/custom_components/codex_cli`:

| The folder | What the app does |
|---|---|
| Missing | Writes the integration and shows a notification to restart Home Assistant. |
| Written by the app from another version and unchanged | Saves the old folder to `/data/integration_backup`, writes the new copy, swaps them by renaming, and asks for a restart. |
| Written by the app from this version and unchanged | Nothing. |
| Installed another way (Marketplace, HACS, manually, or a symlink), or edited since the app wrote it | Leaves it alone. Shows one notification per app version and removes it if the folder becomes the app's again. |

The app tracks its own folder using `.installed_by_app.json`, which records the app version and a digest of the installed files. If any file differs from that digest, the app leaves the folder alone. To switch to Marketplace or HACS, turn off **Install the integration** (`install_integration`) first.

If a copy fails (such as on a full disk), the old folder stays in place and a notification reports the error. If Home Assistant can't display the restart notification yet (for example while starting up), the app retries it on the next start. Integration install never blocks app startup, and every start logs an `Integration install:` line.

The only extra path the app writes in `/homeassistant` is its staging folder, `/homeassistant/.codex_cli_install`. It sits outside `custom_components` so Home Assistant never loads from it, and the app empties it on every start while `install_integration` is enabled (logging any failure).

**Going back to a previous version:** The replaced integration is saved in `/data/integration_backup/codex_cli`, which app backups include. Restoring the app from the pre-update backup Home Assistant offers lets that version install its matching integration on the next start and ask for a restart. You can also turn off `install_integration`, copy `/data/integration_backup/codex_cli` back to `/homeassistant/custom_components/codex_cli` by hand, and restart Home Assistant.

After restarting Home Assistant, Supervisor discovery shows **Discovered: Codex** under **Settings** > **Devices & services**. The app only announces itself once Home Assistant has loaded the integration, avoiding `Cannot find integration codex_cli` errors on a fresh install. Choose **Add**, then **Submit** to confirm.

**Update banners on the chat page:** Two dismissible banners above the chat tell you what needs your attention. The app never restarts Home Assistant or updates itself on its own.

| Banner | When it shows |
|---|---|
| Restart banner (chat still works; restarting Home Assistant loads the named version) | The integration on disk in `/homeassistant/custom_components/codex_cli` differs from the version Home Assistant currently has loaded (checked via the `manifest/get` WebSocket command). Hidden when `install_integration` is off. |
| **Update available: version X** | Supervisor offers a newer version of the app. Links to the app's Info page where you can click **Update**. |

Neither banner stops you from chatting, since chat doesn't depend on the integration. **Dismiss** hides a banner for that version in your current browser; a newer version brings it back. If Home Assistant or Supervisor doesn't respond, no banner is shown.

**Option:** **Install the integration** (`install_integration`, on by default). Turn it off to manage `custom_components/codex_cli` yourself; the app won't read or write there, though discovery still announces once Home Assistant loads the integration.

**Uninstalling:** Removing the app leaves the integration files in place so uninstalling doesn't alter Home Assistant behind your back. Delete the integration entry under **Devices & services**, uninstall the app, delete `/homeassistant/custom_components/codex_cli`, and restart Home Assistant.

## Integration check

The chat UI works without the **Codex** integration, though some features need it. A non-dismissible banner appears above the messages in three cases:

- **Not installed:** `/homeassistant/custom_components/codex_cli/manifest.json` is missing. See [Installation](https://github.com/fatherdoctor/ha_codex#installation).
- **Out of date:** The manifest version is below the app's minimum (`0.1.69`). Update the integration and restart Home Assistant.
- **Installed but not connected:** The files exist, but the integration hasn't polled the app for 2 minutes (it normally calls every 30 seconds). Restart Home Assistant if you haven't yet, then add **Codex** under **Settings** > **Devices & services**.

With integration `0.1.71` or newer, status polling keeps running even if all entities are disabled. Turning off polling in the integration's system options triggers "not connected" even while loaded, so keep polling enabled for this check.

None of these banners stops the chat. Missing calls during the first 2 minutes after app startup are ignored while the integration reconnects, and the banner clears within a minute once everything is healthy. Because the app reads the version from files on disk, it can't tell if Home Assistant hasn't restarted yet after an integration update. Remember that `0.1.69` is only a baseline connection check, not a per-feature compatibility check; update the app and integration together.

API: `GET /status` returns `integration` with `state` (`ok`, `starting`, `not_installed`, `outdated`, or `not_connected`), `version` (empty if missing or unreadable), and `minimum_version`.

## Model

In the app's **Configuration** tab, **Model** (`model_choice`) picks the default model for new chats. **Account default** lets Codex choose for your signed-in account. You can also select a listed model, or choose `custom` and type an exact model ID in **Custom model (when Model is Custom)** (`codex_model`) for newer models added between app releases. The bundled Codex CLI is **0.180.0** (pinned by version and checksum); actual model availability depends on your account.

After an upgrade, the app keeps your saved `codex_model` even if it's no longer in the dropdown list. While **Model** is set to **Account default**, a leftover `codex_model` still applies (the startup log explains how to switch). Clear **Custom model** and keep **Model** on **Account default** to follow your account again.

**Model pin** (`model_pin`) forces every run to use one model. Any chat or resumed turn asking for a different model fails with an error before Codex runs. Clear `model_pin`, or set it to `none` or `off`, to use **Model** again.

Retired models still map cleanly when saved in settings, chats, or schedules: `gpt-5.3-codex` maps to `default`, `gpt-5.5` and `gpt-5.6-sol` run `gpt-6.2-sol`, and `gpt-5.6-terra` runs `gpt-6.1-terra` (at standard speed unless a chat turned Fast on). The chat's model picker hides retired models, though `gpt-5.6-sol` and `gpt-5.6-terra` stay in the Configuration **Model** list so Home Assistant doesn't reject saved configs on startup. **Model pin** never remaps retired models, so pinning one keeps asking Codex for that exact ID. The startup log notes whenever an option names a retired model.

**Reasoning effort** (`reasoning_effort_choice`) sets the default reasoning level for exchanges in chats that haven't chosen their own:

- **Account default** (default): Follows Codex's default level when using **Account default** with no saved custom model or pin; otherwise runs on `medium`.
- `minimal`: Mapped to `medium` (no bundled model supports `minimal`).
- `low`, `medium`, `high`, `xhigh`, `max`, `ultra`: Specific reasoning levels. Choosing `medium` applies it across all models, including your account default. Higher levels are usually slower and use more quota.
- `custom`: Uses the lowercase level typed in **Custom reasoning effort (when Reasoning effort is Custom)** (`model_reasoning_effort`). Non-plain values fall back to `medium`.

Any level a model doesn't support falls back to `medium`, or to the model's first level if it has no `medium`. A level picked inside a chat overrides this setting, and **Model pin** doesn't restrict reasoning effort.

`model_reasoning_effort` is free text and ships as `medium`. While **Reasoning effort** is **Account default**, any value other than `medium` saved in `model_reasoning_effort` still applies to supported models; set it back to `medium` to follow your account. Most bundled models support `ultra`. Check the chat page picker for per-model levels ([Per-conversation model and reasoning](#per-conversation-model-and-reasoning)) or see the [Codex models guide](https://learn.chatgpt.com/docs/models).

**Show reasoning summaries** (`reasoning_summary`) controls the thinking summaries shown in the activity list and the live **Thinking:** line while Codex works (`concise` by default, `detailed`, or `none`). It only changes the displayed summaries, not the reasoning effort itself. Setting `none` hides reasoning summaries while keeping commands, file edits, searches, progress notes, and tool calls visible. Change this in app Configuration (there's no chat UI control for it).

## Task time limits

Two options on the **Configuration** tab stop tasks that run too long (both in seconds):

- **Time limit for a task** (`task_timeout_seconds`, default `3600`, one hour): Maximum runtime for a single message, including time spent waiting for permission answers. When reached, the worker stops Codex and fails the task with `"Codex timed out after 3600 seconds."` You can send another message in the same chat to continue. Saving `0` falls back to `3600`.
- **Stop a silent task after** (`task_stall_seconds`, default `600`, ten minutes): Stops a task when Codex sends no output for that long while no permission request is waiting. Set `0` to turn it off ([Permission requests](#permission-requests)).

For example, if a dashboard rebuild waits 50 minutes for your permission answer, only 10 minutes remain under the default timeout. Raise `task_timeout_seconds` (such as `7200`) for long jobs.

## Keep Codex running

**Keep Codex running** (`warm_start`, on by default) keeps one Codex process running between messages with recent chats and their tools loaded, so follow-up messages start right away. With it off, each message starts a fresh Codex process and reloads the chat history.

- **Loaded chats:** Up to 3 chats stay loaded. When a fourth chat needs room, the least recently used idle chat unloads (keeping its history on disk) and reloads on its next message. Active chats never unload.
- **Memory:** Keeps one Codex process plus each loaded chat's tool processes in memory, with no separate memory cap. Check the app's **Info** tab for memory usage and turn `warm_start` off if memory is tight.
- **Automatic restarts:** Before each message, the app compares options, ChatGPT sign-in, Home Assistant URL and token, `AGENTS.md`, and app/Codex versions. If any changed, it restarts the process once no chat is running (so edits to `AGENTS.md` apply to the next message).
- **Failures:** If the warm process can't accept a message, the app runs a one-off Codex process for that message and logs why. If the process crashes mid-message, that message fails and a new process starts; after 3 crashes within 10 minutes, the app uses one-off processes for an hour. Failed, timed-out, or stalled task logs include Codex's stderr output.
- **Stops and limits:** **Cancel**, the task timeout, and the stall limit only stop that chat's turn; the warm process and other loaded chats keep running.
- **Remote control** uses its own separate Codex process.

Changes to `warm_start` take effect after an app restart.

## Validation

The app runs no check of its own after a turn: it doesn't parse changed files, run Home Assistant's config check, or save dashboards. Automations, other apps, or someone in the file editor can edit `/homeassistant` while a turn runs, and the app can't separate their edits from Codex's.

Instead, Codex runs `ha core check` after editing YAML (or validates automation configs directly) and uses the Home Assistant MCP server for dashboards. You can customize those instructions in `AGENTS.md`. A configuration check only confirms Home Assistant can load the files; testing automation behavior requires a separate check.

In the API, `GET /tasks/<task_id>`, `codex_cli.get_task`, and `codex_cli_task_result` still carry `validation_errors`, `config_check`, `recovery_files`, `lovelace_results`, and `changes` (`added`, `changed`, `deleted`). All of those lists remain empty, and `config_check` reports `result: "skipped"`.

## What a chat thread holds

Each conversation on the chat page is a Codex thread, and the ChatGPT app shows the same thread when remote control is on. The chat page sends its fixed rules as Codex developer instructions when a thread starts, so your own text appears as the first message and thread title.

Per-message details aren't baked into the fixed rules: each message's backup folder, the chat's downloadable files folder ([Files Codex makes for you](#files-codex-makes-for-you)), attached documents and images, and notes on local documentation and GitHub. Codex reads them via `exchange_info` before its first command, file change, or tool call, before modifying, moving, or deleting a file (every message gets its own backup folder), and whenever your message refers to an attached file or document.

The worker stores which revision of those details a chat last read (`told_exchange_info` in `task.json`), recording it only after `exchange_info` actually ran. If details change later (such as an `AGENTS.md` edit), the next message adds a one-line note telling Codex to call `exchange_info` again until it does. Messages Codex can answer directly from conversation context (like a greeting or quick number) skip tool calls and finish in one step.

Codex keeps a thread's initial developer instructions until it compacts the thread. The app records which rules each chat received (`told_rules` in `task.json`). If a thread started in the ChatGPT app or under an older rule set, the next message from the chat page includes a one-line note telling Codex to call `exchange_info` so it picks up the current rules. (The chat page also still parses older JSON-formatted replies if an old thread produces one.)

When you switch a chat's permission mode later, the next message starts with a one-line notice stating the new sandbox and approval policy and replacing earlier ones. The page records this once the turn starts, so a failed start sends the line again on the next try. When Remote Control is active, the ChatGPT app displays these prefix lines in front of your message text.

The page asks Codex to return plain text (with Markdown), put the answer first, use tables for comparisons, list sources separately, and link to files it creates. Status, questions, and choices come through `ask_owner` and `report_failure` ([Human Input](#human-input)).

In the ChatGPT app, `exchange_info` isn't available, so messages sent there don't get a backup folder and threads started there have no page rules. Codex's approvals, sandbox, and managed requirements still apply.

## Backups

**Per-file copies (default):** Before changing, moving, or deleting an existing file under `/homeassistant`, `exchange_info` tells Codex to copy it to `/data/codex_tasks/<task_id>/turns/<turn_id>/backups/<path under /homeassistant>`. Only files about to change are copied. This is a safety net, not a change report, because other writers (automations, other apps, or someone in the file editor) can modify `/homeassistant` during a turn.

- **Secret files are never copied:** Every `secrets.yaml` and every file under `.storage` (including tokens, sign-ins, credentials, and storage dashboards) is excluded from full backups, Codex is told not to copy them, and the worker deletes any copy when the message ends (immediately if you cancel, or at the next cleanup after a restart). A permission card for changing one of those files shows the diff while waiting; once answered or expired, the history keeps only the file path, not the changed lines. Use a Home Assistant backup to undo changes to secret files.
- **Secret files aren't hidden in the sandbox:** In sandboxed modes (`Ask for approval`, `Approve for me`, and `Read only`), Codex can still read `secrets.yaml` and `.storage` files (including `auth` and `auth_provider.homeassistant`), and in `workspace-write` it can modify them without asking. Anything Codex reads enters the chat and goes to the model provider. The built-in instructions tell Codex not to reveal passwords, tokens, keys, or PINs and not to hand-edit `.storage` while Home Assistant runs (to use the API instead). If you want to block access to those files completely, say so in your own `AGENTS.md`.

In `workspace-write` mode, the worker makes that exchange's backup folder writable inside the sandbox alongside `/homeassistant`, `/share`, `/media`, `/addon_config`, and the chat's files folder ([Files Codex makes for you](#files-codex-makes-for-you)); the rest of `/data` stays read-only and private files stay hidden. In `read-only` mode, Codex gets no backup folder, so approved edits need another recovery plan. Per-file copies depend on Codex following the instruction; keep regular Home Assistant backups too.

**Full backup before every message (optional):** Turn on **Full backup before every message** (`full_snapshot`) to archive tracked files (excluding secret files and the exclusions below) to `snapshot-before.tar.gz` in the exchange's folder before Codex starts. Restore files from it manually. This isn't a full Home Assistant backup and adds a delay before every message based on tracked file size.

**Cleanup:** **Keep backups for days** (`backup_retention_days`, default `7`, range `1` to `365`) controls how long per-file copies, full backups, and older recovery copies are kept after an exchange ends. Cleanup runs at startup, after each exchange, and hourly, skipping active exchanges and leaving messages, logs, and generated images intact. Attached files follow their own 7-day retention ([Attaching images](#attaching-images)).

**Old chats:** **Delete chats after (days without a message)** (`chat_retention_days`, default `14`, range `1` to `365`) deletes idle chats along with their files, prompts, logs, backups, and attachments. Pinned chats, running or waiting chats, chats with queued messages, and chats with an approved, enabled schedule are kept (and scheduled runs count as activity). During a chat's last 3 days, it shows its deletion date; sending a message or pinning clears the warning. Cleanup runs at startup and hourly. Deleted chats can't be restored. A separate [scheduled chat limit](#scheduled-runs) may remove older unattended chats earlier.

**Change detection:** The app doesn't track or diff your configuration files. To see what Codex changed, open the work steps on its answer or compare a file against its copy in the exchange's `backups` folder.

**Coverage and exclusions:** Full backups skip symlinks, files over **8 MiB**, the worker's task folder, recorder databases, excluded folders (`www`, `media`, `downloads`, `deps`, caches, and similar), and excluded file types (logs, common images, audio/video, fonts, pickle files, and `.old` files), as well as secret files (`secrets.yaml` and `.storage`, including storage dashboards). See `EXCLUDED_PARTS`, `EXCLUDED_SUFFIXES`, `config_entries`, and `secret_file_path` in `server.py` for the exact list. Always keep regular Home Assistant backups.

## Sandbox

The **Sandbox mode** (`codex_sandbox`) option takes two values:

- `read-only`: Codex can inspect files; writes and shell networking require permission per action.
- `workspace-write` (default): Codex can edit `/homeassistant`, `/share`, `/media`, `/addon_config` (where `AGENTS.md` lives), and the chat's files folder under `/data`. Shell networking and writes elsewhere require permission.

**Working folder:** By default, Codex starts each chat in `/media/.agents/codex` for notes, scratch files, and drafts so they stay out of `/homeassistant` and out of automatic Home Assistant backups (which leave `/media` out unless included). You can change this with **Working folder** (`working_folder`) to any full path inside `/homeassistant`, `/share`, `/media`, or `/addon_config`. Keep permanent instructions in `/addon_config/AGENTS.md` so backups include them.

The app creates the working folder at startup if missing and never moves or clears it. In `workspace-write`, `/homeassistant`, `/share`, `/media` (including `/media/.agents`), `/addon_config`, the exchange's backup folder, and the chat's files folder are all writable without asking. Since other apps or repositories may live under `/share` or `/media`, use your `AGENTS.md` if you want Codex to ask before touching them.

If the working folder can't be created, `/media` is missing, or any part of the path is a symlink, Codex falls back to `/homeassistant` and logs why (naming the symlink). If `/media/.agents` itself is a symlink (or `.agents`, `.git`, or `.codex` directly inside `/homeassistant` or `/share` is a symlink), Codex can't keep that folder read-only and refuses to build its sandbox, so commands fail in **Ask for approval** and **Approve for me** until you remove the symlink (**Read only** still works). Codex normally protects `.agents`, `.git`, and `.codex` directories inside project roots as read-only, because they hold instructions or skills; because `/media/.agents` isn't a project folder (only the working folder's own `AGENTS.md` loads as instructions), the app marks `/media/.agents` writable.

Remote control chats from the ChatGPT app start in the same working folder and have the same `workspace-write` paths, except the exchange backup folder and the chat's files folder.

Home Assistant's option schema only permits `read-only` and `workspace-write` for `codex_sandbox` and rejects any other value. Running without a sandbox only happens in **Full access** permission mode, enabled in Settings ([Permission modes](#permission-modes)).

**Protected policy.** The sandbox modes the `codex_sandbox` option may name are in the app's option schema, which Home Assistant enforces. The app does not check the value a second time; no value of the option turns the sandbox off. The app adds no command check of its own: Codex's approval mode and the sandbox, with its private-file masks, are the protection. No house rules are bundled or copied into Codex's home. Codex uses its defaults and the owner's `AGENTS.md` (in the app's own folder, see [AGENTS.md and HA_TOKEN](#agentsmd-and-ha_token)), whose existing editor and reading path remain available. Owners who want house practices can use the Whole Home Agent starter kit (published separately) and choose their own instructions. Native approval remains specific to the displayed request; read each action before allowing it.

**Who can answer.** Only a signed-in Home Assistant administrator can click **Allow once** or **Deny** on the Codex page (this applies in **Ask for approval** and **Read only**). In **Approve for me**, Codex's reviewer answers; in **Full access**, nobody is asked, regardless of who sent the message ([Permission modes](#permission-modes)). The worker checks the page's Ingress user against Home Assistant's user list and records who answered. The integration's API token can't answer permission requests, and integration actions reject non-admin callers (standalone automations or scripts can call them, while scripts triggered by a non-admin user are rejected).

Any command allowed once runs outside the sandbox. The card never blocks commands or paths by name, so read every request before allowing it.

**Prompt counts:** Each chat tracks how many permission requests it raised by kind (`command`, `command_input`, `file_change`, `other`). The integration's **Permission prompts** sensor shows the latest chat's total with per-kind counts as attributes.

Per-file backups, optional full backups, MCP checks, and `ha core check` help catch and recover from mistakes, though they don't guarantee every action is safe or reversible. Keep regular Home Assistant backups.

The authenticated `/health` endpoint reports the Codex version and a sandbox preflight check. Sandboxed tasks fail with an actionable error before launch if namespace isolation isn't available.

### Permission requests

In `workspace-write` and `read-only`, the worker uses Codex's live `on-request` approval protocol. When Codex needs permission for a command or file edit, the chat shows **Permission needed**, the reason, the command and working folder (or file paths, rename targets, and diff), and **Allow once** and **Deny** buttons.

- **MCP write tools:** Cards show the tool name and every argument in plain words (naming each target entity, area, device, floor, and label) and as JSON. App-management shell requests show the command and its effect.
- **Incomplete or oversized cards:** Requests over 32,000 characters or hiding a known credential disable **Allow once** so you can only deny them.
- **One call per click:** **Allow once** on a tool request approves only that single call. Typing a chat reply doesn't grant sandbox access. Open the app chat to answer requests, including tasks started by the integration or from a notification.

**ChatGPT apps:** Services connected to your ChatGPT account (such as GitHub or a calendar) act in that external service, outside Home Assistant and outside the sandbox. In **Ask for approval**, read-only app tools run without asking, while write tools show a card with the app, tool, question, and arguments (names holding hidden values show as `"a ChatGPT app"` or `"tool"`). In **Read only**, the page declines app tool requests and says so in chat. In **Approve for me**, Codex's reviewer answers; in **Full access**, Codex doesn't ask. The app log records allowed, denied, and declined tool names without arguments.

**Questions from tool servers:** A tool server can present a short form or an `https` link. Only a Home Assistant administrator can answer or deny it, and the reply goes only to the tool without granting command, file, or tool access. The worker declines questions without a card (and notes it in chat) during scheduled runs, after 50 requests in an exchange, on forms with more than 12 fields, on forms asking for a date, email, web address, or multi-select list, or when any part can't be displayed.

**Notifications:** When a request waits, the worker sends a **Codex needs permission** notification via `notify_service` (or a persistent notification if unset). It shows the reason and task without the command, diff, or buttons; make the decision in the chat. Undelivered notifications are dropped if the request is answered or expires first.

**Allow once vs. Allow for this chat:**

- **Allow once** approves only the pending request and never changes the sandbox or creates permanent rules.
- **Allow for this chat** (shown for commands, file changes, `github_push`, and `github_write`) sends Codex's `acceptForSession` decision, stored in memory while the thread stays loaded. The exact same command in the same folder with the same sandbox settings, edits to the same files, or an approved network host then runs without asking again, even if you switch modes (such as to **Read only**). Other commands or files still ask.
- Session approval ends when the thread unloads (paused after 3 live chats, or when the live Codex process or app restarts) or when resuming later. When a message runs in its own one-off process (`warm_start` off or live process unavailable), the button reads **Allow for this message** and ends with that message. To end the approval yourself, pause the chat or start a new one. Other tool requests don't offer session approval because `acceptForSession` would allow future calls with arguments the card couldn't show. (Codex's protocol lists `acceptForSession` only for network requests, yet honors it for exact commands; `test_live_proofs.py` proof P11 verifies the pinned Codex keeps honoring it.)
- An approved command runs outside the sandbox with the app's file and network access, which is broader than networking alone. An approved file change applies the shown diff. Review paths outside `/homeassistant` carefully since config backups and checks don't cover them, and note that `read-only` disables per-file backup instructions.

**Deny, Cancel, expiration, and timeouts:**

- **Deny** refuses the action and lets Codex continue (for instance, trying another way or explaining the limit). **Cancel** stops the exchange.
- Requests expire if the exchange ends, times out, is canceled, loses its CLI connection, or restarts, or if a pending file's diff changes while waiting (which stops the exchange).
- `task_timeout_seconds` counts time waiting for permission; `task_stall_seconds` (10 minutes by default) doesn't, though a silent command that prints nothing for the full stall limit is still stopped (raise it or set `0` for quiet builds).
- Unanswered requests keep the worker busy and queue later messages. Decisions refresh across browser tabs; stale buttons can't grant access.

**History, limits, and credentials:**

- Requests and decisions stay in the exchange's `approvals` history with sensitive values redacted. Oversized or redacted actions can only be denied; ask Codex for a command and diff that fit in full and reference credentials through environment variables. Broad turn/session grants and permanent policy edits are refused. Input Codex wants to type into an already-running command outside the sandbox can only be denied; Codex can run it as a single command instead.
- The key to Home Assistant (`SUPERVISOR_TOKEN` and `HA_TOKEN`) is in the environment of every command Codex runs (see [AGENTS.md and HA_TOKEN](#agentsmd-and-ha_token)), so an approval adds no credential a command did not already hold. Home Assistant MCP reads go through the MCP server without shell network approval.
- Requests only display for the active exchange; out-of-turn requests or duplicate pending request IDs stop the exchange, and exchanges cap at 50 requests (further requests are denied in chat).
- **API:** Authenticated clients can answer live requests with `POST /tasks/<task_id>/approvals/<approval_id>` and `{"turn_id":"<current_turn_id>","decision":"allow"}` or `"deny"`, after reading redacted `approvals` from `GET /tasks/<task_id>`. Stale or already answered requests return HTTP `409`. Task summaries include `permission_required` while waiting. Permission decisions apply directly to the live exchange and are never queued as messages.

### Changes to the house

Codex uses the Home Assistant MCP server to call services and reads state back afterward. If a service returns data, Codex calls the Supervisor REST API with `?return_response`. Review any requested action on its permission card before allowing it.

The app has no tools of its own for Home Assistant, so Codex uses the MCP server and the shell instead. An automation is edited in its YAML file, checked (with `ha core check`, or validated via WebSocket for `automations.yaml`), and reloaded with its domain's `reload` service.

### Managing apps (add-ons)

Codex uses `ha apps` and `ha store` to inspect apps, and `ha apps <verb> <slug>` to manage them. Shell requests follow the chat's permission mode. Codex should never stop or remove its own app.

### Owner instructions and planted commands

Codex follows its built-in defaults and your `AGENTS.md`. No house-practice file is bundled into Codex's config; the starter `AGENTS.md` on a new install ([AGENTS.md and HA_TOKEN](#agentsmd-and-ha_token)) is an ordinary file you can edit or delete. Permission cards and the sandbox operate independently of prose instructions.

The app doesn't scan `/homeassistant` for planted commands or undo edits after a turn. An edit adding `shell_command`, `rest_command`, `python_script`, or a command-line platform stays as Codex wrote it, and in `workspace-write` Codex can write it without asking; Home Assistant runs it on the next reload or call. Review changed files in the answer's steps before reloading or restarting.

The sandbox hides the app's options, its API token, the GitHub sign-in, and the schedule database. It hides nothing inside `/homeassistant`, including `secrets.yaml` and `.storage` (`AUDITING.md`, layer 1).

## Ways in

You can reach Codex in three main ways: the chat page, the ChatGPT app paired over Remote Control (off until an administrator turns it on; see [Remote control from the ChatGPT app](#remote-control-from-the-chatgpt-app)), and the `codex_cli.start_task` action. The optional [Terminal](#terminal) is a fourth route for administrators.

| Request | Chat page | ChatGPT app | codex_cli.start_task |
|---|---|---|---|
| Read an entity's state or find an entity | `home_assistant_mcp.get_entity`, `home_assistant_mcp.list_entities`, `home_assistant_mcp.get_entities_by_area`, `home_assistant_mcp.search_entities_tool`, `home_assistant_mcp.domain_summary_tool`, `home_assistant_mcp.system_overview`, `home_assistant_mcp.get_version` | `home_assistant_mcp.get_entity`, `home_assistant_mcp.list_entities`, `home_assistant_mcp.get_entities_by_area`, `home_assistant_mcp.search_entities_tool`, `home_assistant_mcp.domain_summary_tool`, `home_assistant_mcp.system_overview`, `home_assistant_mcp.get_version` | `home_assistant_mcp.get_entity`, `home_assistant_mcp.list_entities`, `home_assistant_mcp.get_entities_by_area`, `home_assistant_mcp.search_entities_tool`, `home_assistant_mcp.domain_summary_tool`, `home_assistant_mcp.system_overview`, `home_assistant_mcp.get_version` |
| Read history or long-term statistics | `home_assistant_mcp.get_history`, `home_assistant_mcp.get_history_range`, `home_assistant_mcp.get_statistics`, `home_assistant_mcp.get_statistics_range` | `home_assistant_mcp.get_history`, `home_assistant_mcp.get_history_range`, `home_assistant_mcp.get_statistics`, `home_assistant_mcp.get_statistics_range` | `home_assistant_mcp.get_history`, `home_assistant_mcp.get_history_range`, `home_assistant_mcp.get_statistics`, `home_assistant_mcp.get_statistics_range` |
| Read automations, dashboards or the error log | `home_assistant_mcp.list_automations`, `home_assistant_mcp.list_dashboards`, `home_assistant_mcp.get_dashboard_config`, `home_assistant_mcp.list_view_sections`, `home_assistant_mcp.list_dashboard_backups`, `home_assistant_mcp.get_error_log` | `home_assistant_mcp.list_automations`, `home_assistant_mcp.list_dashboards`, `home_assistant_mcp.get_dashboard_config`, `home_assistant_mcp.list_view_sections`, `home_assistant_mcp.list_dashboard_backups`, `home_assistant_mcp.get_error_log` | `home_assistant_mcp.list_automations`, `home_assistant_mcp.list_dashboards`, `home_assistant_mcp.get_dashboard_config`, `home_assistant_mcp.list_view_sections`, `home_assistant_mcp.list_dashboard_backups`, `home_assistant_mcp.get_error_log` |
| Control a device or call a service | `home_assistant_mcp.entity_action`, `home_assistant_mcp.call_service_tool`, `home_assistant_mcp.restart_ha` | `home_assistant_mcp.entity_action`, `home_assistant_mcp.call_service_tool`, `home_assistant_mcp.restart_ha` | `home_assistant_mcp.entity_action`, `home_assistant_mcp.call_service_tool`, `home_assistant_mcp.restart_ha` |
| Change a dashboard | `home_assistant_mcp.set_dashboard_config`, `home_assistant_mcp.add_card`, `home_assistant_mcp.update_card`, `home_assistant_mcp.remove_card`, `home_assistant_mcp.move_card`, `home_assistant_mcp.add_view`, `home_assistant_mcp.remove_view`, `home_assistant_mcp.update_view`, `home_assistant_mcp.restore_dashboard` | `home_assistant_mcp.set_dashboard_config`, `home_assistant_mcp.add_card`, `home_assistant_mcp.update_card`, `home_assistant_mcp.remove_card`, `home_assistant_mcp.move_card`, `home_assistant_mcp.add_view`, `home_assistant_mcp.remove_view`, `home_assistant_mcp.update_view`, `home_assistant_mcp.restore_dashboard` | `home_assistant_mcp.set_dashboard_config`, `home_assistant_mcp.add_card`, `home_assistant_mcp.update_card`, `home_assistant_mcp.remove_card`, `home_assistant_mcp.move_card`, `home_assistant_mcp.add_view`, `home_assistant_mcp.remove_view`, `home_assistant_mcp.update_view`, `home_assistant_mcp.restore_dashboard` |
| Send a notification | `home_assistant_mcp.call_service_tool` | `home_assistant_mcp.call_service_tool` | `home_assistant_mcp.call_service_tool` |
| Ask the owner a question or report the turn's state | `home_assistant_data.ask_owner`, `home_assistant_data.report_failure`, `home_assistant_data.exchange_info` | not available | `home_assistant_data.ask_owner`, `home_assistant_data.report_failure`, `home_assistant_data.exchange_info` |
| Work with a GitHub repository | `codex_github.github_git` | not available | `codex_github.github_git` |
| Push to a GitHub repository | `codex_github.github_push` | not available | `codex_github.github_push` |
| Propose a schedule | `codex_scheduling.propose_schedule`, `codex_scheduling.list_schedules` | not available | `codex_scheduling.propose_schedule`, `codex_scheduling.list_schedules` |

- `codex_cli.start_task` and scheduled runs use the same task launcher and tools as the chat page. Scheduled runs refuse permission questions immediately because nobody is there to answer, and a `Read only` schedule narrows the sandbox rather than the tool list ([Scheduled runs](#scheduled-runs)).
- `codex_github` also exposes `github_write` when Pull requests or Issues are turned on; `github_git` and `github_push` are always listed.
- For Home Assistant MCP write tools, **Ask for approval** and **Read only** ask you, **Approve for me** lets Codex's reviewer decide, and **Full access** runs without asking ([Permission modes](#permission-modes)). The `home_assistant_mcp` tools are only present when [Enable Home Assistant MCP](#home-assistant-mcp) is on, and they are the only Home Assistant tools available in the ChatGPT app.
- File edits and shell commands use Codex's built-in tools and obey the [Sandbox](#sandbox) on every route. On the chat page and for `codex_cli.start_task`, requests show on the chat page ([Permission requests](#permission-requests)); the ChatGPT app shows Codex's own prompts in the app instead ([Remote control from the ChatGPT app](#remote-control-from-the-chatgpt-app)).
- `"Not available"` means that route has no tool for the request.

`tests/test_surface_matrix.py` checks the chat page and action tool servers against this table, and `tests/test_remote_paused.py` checks the ChatGPT app's server. Update this table and the tests in the same pull request whenever a tool is added, removed, or moved.

## Terminal

The **Terminal (advanced)** option (`terminal`, off by default) adds a browser terminal with the Codex command line to the app page. Codex runs inside tmux in the app's container, and ttyd serves it to the page. Turn the option on in the **Configuration** tab and restart the app. Administrators then see a **Terminal** row above **Settings**. On the first visit in a browser, the page explains what the terminal can reach and waits for **Open the terminal**.

**Who can open it.** Only an active Home Assistant administrator can open the terminal, and only from the app's own page through Ingress. The worker API token can't open it, and cross-site requests get HTTP 403. An open session re-checks admin status and the option once a minute, so someone whose admin access is removed loses the terminal within about two minutes. When the option is off, all `/terminal` paths return HTTP 404.

**What it can reach.** Commands you type in the shell run as `root` in the app's container with no sandbox and no permission prompts. They can read and change every file the app reaches: `/homeassistant`, `/share`, `/media`, `/addon_config`, and `/data` (including ChatGPT and GitHub sign-ins and SSH keys). The Supervisor token is in the shell's environment as `SUPERVISOR_TOKEN` and `HA_TOKEN`, never in command arguments. Codex in the terminal starts with Ask for approval settings (even when **Sandbox mode** is `read-only`), prompts inside the terminal, and runs its commands in the [sandbox](#sandbox). The chat page's permission cards and modes don't cover it.

**What it shares with the chat page:**

- The ChatGPT sign-in, `/addon_config/AGENTS.md`, and `/homeassistant/.codex/memory/`.
- The same working folder and writable roots (`/homeassistant`, `/share`, `/media`, `/addon_config`, and the memory folder).
- Saved Codex sessions, so `codex resume` lists chat page threads too.

**What stays separate:**

- The chat list: sessions started in the terminal don't appear in the chat page sidebar.
- Model and reasoning settings: the terminal uses Codex's own settings instead of the app's options or per-chat choices.
- The chat page's own tools (`ask_owner`, `github_git`, `github_push`, `github_write`, `propose_schedule`, `list_schedules`).

**Tools.** Codex in the terminal has its own shell and, while [Enable Home Assistant MCP](#home-assistant-mcp) is on, the Home Assistant MCP server. Read tools run without prompting, and Codex asks in the terminal before each write.

**Full access** still requires the owner's switch here. Codex's managed requirements allow `danger-full-access` and the `never` approval policy only while **Settings > Full access** is on. That limit applies to Codex, not to shell commands you type directly.

**The session.** Leaving the page or closing the browser only closes your view; Codex keeps running in tmux, and your next visit reconnects. All open browser windows share the same session. Exiting Codex drops you to a plain shell. Restarting or updating the app ends the tmux session. To continue a conversation later, exit Codex and run `codex resume` in the shell.

The app writes the Home Assistant MCP server settings and writable folders into `/data/codex-home/config.toml` on every start, and also passes them to the Codex instance it launches in the terminal. Any Codex process you start from the shell (including `codex resume`) reads that same `config.toml`, so it gets those same Home Assistant tools and writable folders while the option is on.

**Settings Codex saves.** Because the app rewrites `/data/codex-home/config.toml` at every start, changes Codex writes there (like a model chosen in the terminal) last until the next app start.

**No open port.** ttyd and tmux listen on UNIX sockets in `/run/codex-terminal`, a private folder (`0700`) owned by the worker's user. Sandboxed commands see an empty directory there, even with network access enabled. Commands running outside the sandbox can reach the sockets. If `/run/codex-terminal` isn't a private directory owned by the worker's user, the terminal refuses to start (HTTP 503) and logs why.

## Remote control from the ChatGPT app

OpenAI's Remote Control (`codex remote-control`) lets the ChatGPT app on a phone or tablet work on this Home Assistant through OpenAI's service. The app runs Codex's Remote Control host for you with no terminal setup. Setup steps are in the [guide](../codex-cli-worker/DOCS.md#remote-control-from-the-chatgpt-app).

- **Off until you turn it on.** An administrator opens **Settings > Accounts and connections > ChatGPT app pairing > Manage remote connection** and selects **Turn on** (the **Remote** row at the bottom of the sidebar opens the same section). The choice is saved in `/data/remote_control.json`. While it's on and Codex is signed in, the host restarts automatically whenever the app starts.
- **Turn off** stops the host and saves your choice while keeping the pairing. Signing out of ChatGPT stops the host and keeps the saved on/off choice. A new sign-in does not start the host.
- **Sandbox mode.** When **Sandbox mode** is `read-only`, the host won't run: turning it on or requesting a pairing code is refused (HTTP 409), though turning it off works. A saved "on" choice stays saved until you change the option back.
- **The host.** The app runs `codex remote-control start --json`, `pair`, and `stop` using a copy of Codex under `/data/codex-home`. At each host start, the app updates that copy to its pinned version and keeps automatic update checks off. Changing the **Full access** switch restarts a running host so it picks up the new limits.
- **Checks.** The app checks the connection right away, then once a day while connected, or once an hour while the ChatGPT app can't reach this house. When unreachable, the page shows since which day and what to do.
- **Pairing.** **New pairing code** requests a code from Codex. The page displays the code, a QR code, and **Continue in ChatGPT** when Codex provides that link (otherwise the QR code holds the code to type). Only an active Home Assistant administrator on the page can see a code, request one, or turn Remote Control on or off. Codes are removed once they expire and are never logged. Pairing stays in `/data/codex-home` with your Codex sign-in across restarts and updates.
- **Name.** The page shows **Remote control machine name** ("Home Assistant" if empty). You can rename it on the page while Remote Control is off. The ChatGPT app shows the name Codex reports, which may differ; if so, the page notes it.

**What a ChatGPT app chat can do.** It can edit files and run commands. While [Enable Home Assistant MCP](#home-assistant-mcp) is on, it also has those Home Assistant tools: reads run directly, and writes ask in the ChatGPT app. It doesn't have the chat page's own tools ([Ways in](#ways-in)). Its commands receive the same `SUPERVISOR_TOKEN`, `HA_TOKEN`, and `HA_URL` as a chat on the page. Settings come from `/data/codex-home/config.toml` (Ask for approval defaults, the same writable folders as page chats, the Home Assistant MCP server when enabled, and the built-in instructions).

**API.** `GET /remote-control` returns the state; without an administrator on the page it omits `pairing_code`, `pairing_qr`, and `pairing_url`. `POST /remote-control/start`, `/stop`, `/pair`, and `/name` require an administrator on the page (never the worker API token). Renaming while Remote Control is on returns HTTP 409, and unknown actions return HTTP 404.

**Managed policy and approvals.** Commands from the ChatGPT app don't go through this page's Allow and Deny buttons. They're governed by Codex's approval card on your phone (review what will change, where, and its effect; an allowed command runs outside the sandbox), the thread's sandbox mode, and two read-only files:

- `/etc/codex/requirements.toml` restricts threads to the four permission modes (`read-only` and `workspace-write` sandboxes, `on-request` approvals, `user` or `auto_review` reviewer, and `allow_managed_hooks_only = true` with no managed hooks so planted hooks in `/homeassistant` or Codex's home never run). While **Full access** is on, the app rewrites this file to add `danger-full-access` and `never`. Codex may silently fall back to `read-only` if a client asks for a disallowed setting; no warning on this page doesn't prove higher permissions were granted.
- `/etc/codex/managed_config.toml` excludes `HA_*_CAPABILITY` from command environments regardless of thread settings. The app ships no command-prefix rules of its own, and it doesn't read or block owner `allow` rules in Codex `.rules` files. A valid `allow` rule there can let a matching command run outside the sandbox without asking you.

Remote Control is experimental upstream. If it breaks, the chat page still works.

## Codex Sign-In

Open the app's web UI and follow the [sign-in walkthrough](../codex-cli-worker/DOCS.md#3-sign-in-to-chatgpt) (a fresh page opens sign-in automatically, a returning chat offers **Sign in again**, and **Settings** has **Sign in**), or call `codex_cli.start_login` to start `codex login --device-auth`.

Before starting sign-in, open the ChatGPT website, click your profile, open **Settings > Security**, and turn on **Enable device code authorization for Codex** near the bottom of the page (this toggle isn't on the Codex website). For a managed workspace, your workspace admin may need to enable device-code login in workspace permissions. See [Codex authentication](https://learn.chatgpt.com/docs/auth#preferred-device-code-authentication-beta).

**Three sign-in views:**

- **First visit with no saved chat.** The sign-in screen replaces the chat area: **Step 1 of 3, Allow sign-in with a code** shows **Open ChatGPT settings** and **I did this**; **Step 2 of 3, Enter this code in ChatGPT** shows the one-time code, **Copy code and open ChatGPT**, a QR code, a countdown, **Back**, **Get a new code**, and **Cancel**; **Step 3 of 3, Signed in** flashes briefly before the chat opens.
- **Existing saved chat.** Your chat and draft stay intact. A banner above the message box tells you when sign-in ended; **Sign in again** opens the sign-in screen, or **Sign in** in **Settings** shows the code card inline.
- **Automations.** `codex_cli.start_login` starts the flow and returns its state; `codex_cli.get_login_status` reads it.

Opening the ChatGPT link alone doesn't finish sign-in: return to the app tab and wait for the message box. Never paste the device code into chat; it's a credential, and Codex reads the chat.

**Notifications and QR codes.** The app never starts sign-in on its own. If it starts while signed out, it posts a Home Assistant notification asking you to choose **Sign in**. Once you start sign-in, it posts a persistent notification (`codex_cli_login`) with the link and 15-minute device code and detects completion automatically (no `docker exec` needed). The QR code appears only on the app's own web UI (not in the notification, since notification images would have to live under `/homeassistant/www` without login). On phone-sized windows, the QR code starts collapsed under **Show QR code** in **Settings** or **Show a QR code** on the sign-in page.

While sign-in is waiting, **Settings** hides its other controls and shows only the code card and **Cancel** (pressing **Sign in again** keeps the active code). The 15-minute countdown (with the bundled Codex) resyncs on each status reply so it stays accurate after a phone sleeps. If the code expires or fails, **Settings** explains why when it can and offers **Get a new code**. (The GitHub card uses the same countdown and button.)

**Startup check and Settings panel.** If reading sign-in status takes more than 3 seconds when opening the page, the chat view opens anyway. Seeing the message box doesn't guarantee you're signed in; check **Settings > Accounts and connections** or reload the page. Every **Settings** section starts collapsed, opens one at a time, and summarizes its status in the header (turning red when something needs attention). When sign-in expires or is revoked, the **Signed in** binary sensor turns off and the integration raises a repair. **Accounts and connections** groups **ChatGPT account**, **GitHub**, and **ChatGPT app pairing**.

**Ingress, sign-out, and account limits.** Home Assistant Ingress authenticates admins so the web UI can start login without the worker API token; direct API calls still need the worker API token. If an Ingress session expires (such as after a phone sleeps), the page asks Home Assistant for a new session once and retries, or offers **Reload** if that fails.

Use **Settings > Sign out** or `codex_cli.logout` to run `codex logout` and delete saved Codex credentials (blocked while a task runs). Notifications and dashboard saves use the built-in Supervisor token, so no Home Assistant long-lived access token is needed. Sign-in uses your ChatGPT account and Codex allowance; there's no OpenAI API-key option.

## GitHub sign-in

By default, Codex creates Git commits as `ChatGPT Codex <noreply@openai.com>`. To change this, open the app's **Configuration** tab, show unused optional settings, set **Git commit name** or **Git commit email**, and save and restart. A blank setting uses the built-in default, and a repository's own `user.name` and `user.email` take precedence inside that checkout.

You manage GitHub connections in **Settings > Accounts and connections > GitHub** with no shell steps and nothing typed into chat.

The app stores credentials privately in `/data/github`, which is hidden inside every Codex sandbox. In Read only, Ask for approval, and Approve for me, Codex never sees the token; it calls the GitHub MCP tools and the worker runs `git` and checks every push with the push guard. In Full access, Codex runs unsandboxed, so commands there can read `/data/github`.

### Connect

1. Under **Settings > Accounts and connections > GitHub**, select **Connect GitHub**. The card displays a device code, **Copy code and open GitHub** (`github.com/login/device`), and a QR code (`github/qr.svg`, served behind Home Assistant login only while sign-in waits, and collapsed under **Show QR code** on phone-sized windows).
2. Open the link or scan the QR code, enter the code, and approve the App. The card checks every 5 seconds. The code lasts 15 minutes; select **Cancel** to stop or **Get a new code** if it expires.
3. Install the **Codex for Home Assistant** GitHub App on the repositories you want on GitHub (either before or after approving the code).

If the App isn't installed on any repository when you approve the code, the card shows **Not connected yet**. Select **Choose on GitHub** and pick at least one repository. The app keeps the approval in memory and retries automatically until the 15-minute code window ends (and for at least 2 minutes after approval), or you can select **Test again** right away. After that window or an app restart, start over with a new code.

The App requests **Contents: Read and write** (GitHub adds **Metadata: Read**). It can reach only what your account can reach and only the repositories you install it on. An App sign-in doesn't expire and stays active until you revoke it or uninstall the App. Codes aren't logged or kept in browser storage.

### Use a token instead

If you can't install the GitHub App (for instance, in an organization that blocks third-party Apps), open **Use a token instead**. Create either a fine-grained token with **Contents: Read and write** on at least one repository, or a classic token with the `repo` scope (`public_repo` for public repositories), paste it, and select **Use this token**. The field clears right away and never shows the token again.

The app lists up to 1,000 repositories the token can reach, plus any previously chosen repositories checked by name. The repository name field is optional:

- **With a name:** selects that repository if the token can reach it; add others with **Clone** or **Link**.
- **Without a name:** if only one repository is writable, Codex can use it right away. With several, choose which ones Codex may use with **Clone** or **Link**.

A token with no writable repositories is still saved (unless a working sign-in is already saved, in which case the old one stays) and the card shows the step needed to fix it.

**Token access display.** For classic tokens, GitHub reports scopes (`X-OAuth-Scopes`), so each repository shows **Read and write** or **Read only**. For fine-grained tokens, GitHub reports only what your account can do, not the token's permissions, so writable repositories start as **Not tested**. The first push decides: it updates to **Read and write**, or **Read only** if GitHub refuses the push. A refused repository can still be pulled, and the next push tests it again.

### The card

The card headline reflects the latest check:

- **Connected and working:** check passed and at least one repository can be read and written (for the App and classic tokens, based on GitHub-reported permissions; the check writes nothing).
- **Reading works:** check passed, but no repository is confirmed writable yet (common for a new fine-grained token before its first push).
- **Not connected yet:** GitHub approved you, but shared no writable repository. Select **Choose on GitHub**.
- **Not tested yet:** sign-in is saved, no check has run yet. Select **Test again**.
- **The test failed:** the check failed or couldn't reach GitHub; details appear below the headline.
- **Not reached:** the page can't reach the app right now; the card shows the last cached state and timestamp. (When the app is reachable but couldn't reach GitHub, the sidebar row says **Not reached** and the card says **The test failed**.)

Card sections and actions:

- **The repository list** shows the repositories the app works with first (named token repository plus anything cloned, linked, fetched, pulled, or pushed), followed by 20 other accessible repositories (**Show more** reveals the rest). Labels show **Read and write**, **Read only**, **Not tested**, **not chosen**, and **new**.
- **Choosing repositories.** On a new sign-in with multiple writable repositories, Codex can use only the ones you choose via **Clone** or **Link** (an older saved connection without a per-repository list keeps all its repositories). A new sign-in preserves your previous picks.
- **The access check** runs at startup and every hour, checking each repository individually. Extra permissions or extra repositories never cause errors or repairs; the sign-in needs attention only when no repository is writable.
- **Add a repository** opens the GitHub App installation's **Configure** page on `github.com` (not shown for tokens or non-`github.com` setups). After adding repositories, select **Accept this access**.
- **Sign in** starts a new GitHub App sign-in while keeping the working one until the new one finishes (hidden while the saved sign-in works).
- **Accept this access** appears when new repositories become available, or a chosen repository becomes missing or read-only while at least one writable repository remains. Accepting makes new repositories usable by Codex and stops watching lost or read-only ones.
- **Sign out** deletes the local sign-in (waits if a task is running) and links to `https://github.com/settings/apps/authorizations` or `https://github.com/settings/tokens` so you can revoke access on GitHub.
- **Repositories on this box:** **Clone** copies a connected repository into `/share/<repository>`. **Link** sets `origin` on an existing git folder under `/share` or `/homeassistant` without storing credentials in the repo. Opening this section lists `/homeassistant` and direct subfolders of `/share` and `/homeassistant` that have their own `.git` directory (not symlinks or protected folders, up to 100 entries) via `GET /github/repos/local` (Ingress + admin only), returning only the host and `owner/repository` (never full URLs that might hold credentials).

You can also ask Codex in chat to clone or link a chosen repository using `github_git`.

### GitHub tools

The GitHub MCP server (`codex_github`) gives Codex three tools during chats and scheduled runs (never the raw token):

- **`github_git`** (auto-approved): `repos`, `fetch`, `pull`, `clone`, and `link`, plus read operations when enabled (`pr_list`, `pr_view`, `issue_list`, `issue_view`, `checks`).
- **`github_push`** (asks per the chat's permission mode; supports **Allow for this chat**): `push`.
- **`github_write`** (listed only when the Pull requests or Issues switch is on; asks per the chat's permission mode; supports **Allow for this chat**): `pr_open`, `pr_comment`, `issue_open`, `issue_comment`.

Nothing merges, closes, edits, or deletes on GitHub.

`repos` and the five git operations (`fetch`, `pull`, `clone`, `link`, `push`) work without extra switches. The nine pull request, issue, and Actions operations require an administrator's switch (all off by default, toggled via `POST /github/options` through Ingress; the GitHub card has no controls for them):

- **Pull requests:** `pr_list`, `pr_view`, `pr_open`, `pr_comment`.
- **Issues:** `issue_list`, `issue_view`, `issue_open`, `issue_comment`.
- **Actions:** `checks`.

If a switch is off, the operation is refused locally before contacting GitHub. With a GitHub App sign-in, the App must also hold **Pull requests: write**, **Issues: write**, and **Actions: read** on the repository. For tokens, GitHub doesn't expose per-permission metadata, so unauthorized calls fail when sent to GitHub.

In Read only turns (Read only chat mode, or Ask for approval / Approve for me while **Sandbox mode** is `read-only`), Codex can call only `repos`, `fetch`, `pr_list`, `pr_view`, `issue_list`, `issue_view`, and `checks`. Writes (`pull`, `push`, `clone`, `link`, `pr_open`, `pr_comment`, `issue_open`, `issue_comment`) are refused and tell Codex to have you switch the chat to Ask for approval.

`pull` fetches only; Codex fast-forwards the work tree in its own shell (`git merge --ff-only`), so the worker never checks files out into a folder a task can edit. `fetch`, `pull`, `push`, and `link` require an absolute work tree path starting with `/` (like `/share/house_repo` or `/homeassistant`), because Codex starts in `/media/.agents/codex` and relative paths could target the wrong repo.

**Push and write limits:**

- **Push guard:** Every `github_push` and every `pr_open`, `pr_comment`, `issue_open`, and `issue_comment` (title and body) runs through the push guard first and is refused if it finds a secret or forbidden path.
- **No force/delete/tags:** `github_push` never force-pushes, deletes branches, or pushes tags.
- **Workflow files:** GitHub refuses pushes touching `.github/workflows/*` with Contents-only access; edit workflow files on GitHub or from another machine.
- **Names:** The push guard doesn't look for people's names, so check your files for those yourself.
- **Allow marks:** Pushes that add `guard: allow <reason>` are refused so a task can't bypass the push guard; add those marks yourself outside the app if needed.

### Monitoring

The app checks the GitHub sign-in at startup and every hour. Possible states: `ok`, `near_expiry` (expires within 7 days), `expired`, `revoked`, `access_changed` (no writable repository), and `failed` (GitHub unreachable 3 times in a row).

When the state changes:

- The worker fires `codex_cli_github_access` with the current and previous state, reason, account login, missing/added repositories, permission problem, and expiry (never tokens or codes). The integration fires the same event if it observes the change independently, so both senders can report the same change. Filter on `source: worker` to get one alert per reported change. A filter on `source: integration` misses short changes that happen between polls.
- The worker sends one notification via `notify_service`, or a persistent notification (`codex_cli_github`) if `notify_service` is unset.
- The integration raises one repair (`github_access_lost`): error severity for `expired`, `revoked`, and `failed`; warning severity for `near_expiry` and `access_changed`. Token connections point you to **Use a token instead** instead of **Sign in**. The repair clears when the check returns `ok` or you disconnect.
- A banner above the chat offers **Open GitHub settings**.

### When GitHub stops working

Open **Settings > Accounts and connections > GitHub** to view the state and last check reason:

- **Not connected to GitHub:** no sign-in saved, or the app was restored from a backup. Select **Connect GitHub** or open **Use a token instead**.
- **Connecting:** waiting for you to finish on GitHub. Follow the link, select **Get a new code** if expired, or **Cancel** then **Connect GitHub** to restart.
- **Not connected yet:** App approved, but no writable repository was shared. Select **Choose on GitHub**.
- **Connected and working** or **Reading works:** access check passed. If an operation still fails, verify the repository is in the card's chosen list.
- **Not reached:** the page can't reach the app (retries every 30 seconds); check that the app is running.
- **Expires within 7 days:** GitHub still works; select **Sign in** (App) or enter a new token under **Use a token instead** before expiry.
- **Expired** or **Revoked:** select **Sign in** (and restore repository access on GitHub if needed) or replace the token under **Use a token instead**.
- **The new GitHub sign-in failed:** the new sign-in didn't finish; the previous sign-in stays intact.
- **No repository that it can read and write:** none of the listed repositories are writable; follow the single fix step shown under the message (detected on the next hourly check).
- **Cannot be checked:** GitHub was unreachable repeatedly or returned another error. Check your network and the last-check reason (retries hourly, or select **Sign in** to reconnect now).

### Backups

`/data/github` is excluded from app backups. After restoring a backup, connect GitHub again.

## AGENTS.md and HA_TOKEN

The web UI includes an editor for the app's `AGENTS.md` under **Settings > Workspace instructions > Workspace rules**. This file lives in the app's own `addon_config` folder (not `/homeassistant`) and is the source of truth for your shared Codex instructions. If the file doesn't exist, the task prompt doesn't mention it, and a hint appears above the message box until you create the file or select **Dismiss** (saved per browser).

**Built-in instructions.** The app ships read-only built-in instructions (`builtin_instructions.md` in the image) covering folder mappings (`/config` -> `/homeassistant`), Home Assistant MCP and shell tools, automation editing, secrets, and Git. They're appended to developer instructions for new chat threads (and sent via `exchange_info` when rules update), and written to `/data/codex-home/config.toml` for Remote Control chats. **Settings > Workspace instructions** shows them read-only in italic text above the editor without saving them into your file. Your `AGENTS.md` takes priority over built-in instructions.

**Starter instructions.** On first start (when no `AGENTS.md` exists yet), the app writes `starter_agents.md` to `/addon_config/AGENTS.md`. It tells Codex that your rules override built-in instructions, explains how to keep memory in `/homeassistant/.codex/memory/`, reminds Codex to run `ha core check` after YAML changes and save storage dashboards via MCP, and forbids editing `/data` to rename or delete chats. The app never overwrites an existing file or symlink, and if you delete it, it stays deleted across restarts and updates. These rules are guidance for Codex, not a security boundary; the sandbox and permission prompts work the same with or without them. To load the starter text on an existing setup, select **Load starter** in **Settings > Workspace instructions > Workspace rules**, then **Save instructions**.

**The memory folder.** At startup, the app creates `/homeassistant/.codex/memory/`, which Codex can write to without prompting in Ask for approval and Approve for me (`.codex` settings beside it stay read-only). If an older `memory/` folder exists in `/homeassistant` (with a `MEMORY.md`) or in the working folder, the app copies its notes once, verifies the copies, renames the old folder to `memory.moved-0.6`, and leaves a symlink in its place. Conflicts are kept as `<name>.from-media.md` with a notice, and ignore files keep notes out of git.

If you still have an older `AGENTS.md`, built-in instructions now cover most of the old secrets and Git/GitHub rules except two: opening `secrets.yaml` only when asked, and never staging personal or location data. Keep those (or any rules on device changes, backups, or your home) in your `AGENTS.md` if you want them.

**Where the file lives.** The file is `/addon_config/AGENTS.md` (`/addon_configs/<app folder>/AGENTS.md` on the host), included in app backups. Codex reads it as global instructions through a symlink at `/data/codex-home/AGENTS.md` ([Codex: AGENTS.md guide](https://developers.openai.com/codex/guides/agents-md)). If an old starter `AGENTS.md` containing `"The app wrote this starter text once"` is still in `/homeassistant`, the app backs it up to `/data/agents_before_move.md` and moves it to `/addon_config/AGENTS.md`. Custom `/homeassistant/AGENTS.md` files stay untouched; if both files exist, the app leaves `/homeassistant/AGENTS.md` for you to merge or delete and shows a dismissible banner above the chat.

**A second file in the working folder.** Codex also reads `/media/.agents/codex/AGENTS.md` if present (the app neither creates nor moves it). Because Codex reads the working folder's file after the app's file, the working folder's file wins on conflicts. An `AGENTS.md` left in `/homeassistant` isn't read while Codex runs from `/media/.agents/codex`. Note that `/media` is writable without an approval card and isn't included in automatic backups.

The **Settings** editor saves `AGENTS.md` without prompting. In `workspace-write`, Codex can also edit `/addon_config/AGENTS.md` without an approval card when you ask it to in chat (in Read only mode it prompts first).

Codex loads `AGENTS.md` when a chat starts and avoids re-reading it with shell commands. `exchange_info` returns whether the file exists and its content-hash revision, so edits made in **Settings** reach an already-open chat on its next message that runs a command, changes a file, or calls a tool.

Codex uses the Home Assistant MCP server first. For operations MCP doesn't cover, the worker sets `HA_URL` to `http://supervisor/core`, passes `SUPERVISOR_TOKEN`, and gives `HA_TOKEN` the same value in the environment of every page chat, scheduled run, ChatGPT app chat, and terminal session (`HA_TOKEN` and `ha_url` options have no effect). Because the sandbox has no network access, in Ask for approval you get a permission card showing the full command before any command that uses the network runs. Codex uses `ha`, `curl`, and `ha-ws`, edits automations in YAML, validates with `ha core check`, and reloads them.

This Supervisor route needs no certificate. Any custom script calling Home Assistant over `https` must use the certificate hostname in the URL, not an IP address or alternate name. Never disable TLS verification to get past a certificate error.

The app's Supervisor role is `manager`. Commands needing network access in `workspace-write` or `read-only` require approval under the current permission mode; review the full command, including which Home Assistant service or Supervisor operation it calls, before allowing it.

## SSH connections

The image includes the OpenSSH client so Codex can connect to an existing SSH server, such as a Home Assistant SSH app, a NAS, or another Linux host. There are no SSH options or UI screens; set up each connection through chat using standard SSH files. SSH doesn't use `HA_TOKEN`, and it doesn't mount remote folders inside the app.

### Set up a connection through chat

Ask Codex, for example:

> Set up a connection named `ha-terminal` to my SSH server at `ssh-host.example`, port `22`, username `hassio`. Generate a dedicated Ed25519 connection key under `/data/.ssh`. Keep the private key out of chat and logs, show me only its public key, and preserve any existing connections. Use `/data/.ssh/config` and `/data/.ssh/known_hosts` explicitly. Wait for me to verify the server fingerprint before trusting it. Save the connection name and invocation in the app's `AGENTS.md` (`/addon_config/AGENTS.md`), without credentials.

Replace the example host, port, and username with your server's values. For a Home Assistant SSH app, enable its SSH network port and use the Home Assistant host address and that port (the web terminal's Ingress address isn't an SSH endpoint).

Tell Codex to create `/data/.ssh` with mode `700`, private keys and config with mode `600`, and a dedicated key without overwriting existing keys. Check permissions afterward, as the app doesn't enforce these modes. Setup writes outside `/homeassistant` and network checks require approval in sandboxed modes. Use public-key auth without a passphrase for unattended tasks (no passwords are saved and there's no interactive passphrase agent). Anyone who can read the private key has whatever remote access that key grants.

Add the generated **public** key to the remote server's authorized keys (in Advanced SSH & Web Terminal, use `ssh.authorized_keys`). Keep existing credentials and keys intact, and don't copy the server's Git key into the app.

Verify the server's host-key fingerprint against a trusted source (like its local console or admin) before adding it to `/data/.ssh/known_hosts`. `ssh-keyscan` can fetch a key, but it doesn't verify the server's identity. For non-default ports, format the entry as `[host]:port`. Keep strict host-key checking on and investigate any changed key instead of bypassing it.

Example `/data/.ssh/config`:

```sshconfig
Host ha-terminal
    HostName ssh-host.example
    Port 22
    User hassio
    IdentityFile /data/.ssh/ha-terminal_ed25519
    IdentitiesOnly yes
    IdentityAgent none
    UserKnownHostsFile /data/.ssh/known_hosts
    StrictHostKeyChecking yes
    BatchMode yes
    ConnectTimeout 10
    ConnectionAttempts 1
    ControlMaster no
    ControlPath none
    ControlPersist no
    ClearAllForwardings yes
    ForwardAgent no
    RequestTTY no
```

Run commands with `ssh -F /data/.ssh/config -n ha-terminal '<remote-command>'`. Always pass `-F` explicitly (OpenSSH can look up the account's system home directory even though Codex receives `HOME=/data`) and use absolute paths for keys and `known_hosts`. Add a separate `Host` entry and key for each server.

### Permissions and approvals

The remote SSH server controls what each key can do. A normal login may expose everything that account can read or run, including credentials. To allow only specific operations, restrict the public key on the **server** with OpenSSH's `restrict` and `command="..."` options in `authorized_keys`. Have the forced command dispatch exact operation names to existing scripts rather than running arbitrary shell code or paths, and keep the dispatcher and scripts outside folders Codex can modify.

Advanced SSH & Web Terminal 24.2.0 was tested with a restricted key for both `root` and `hassio`: fixed dummy operations worked, while shell access, command injection, credential reads, SCP/SFTP, PTY allocation, and port forwarding were blocked (`sudo -n` for fixed root scripts also worked for `hassio`). Those checks used dummy files rather than a live backup repo; verify your own version and dispatcher. See [OpenSSH key restrictions](https://man.openbsd.org/sshd.8#AUTHORIZED_KEYS_FILE_FORMAT) and the [SSH app documentation](https://github.com/hassio-addons/app-ssh/blob/main/ssh/DOCS.md).

In `workspace-write` and `read-only`, network access stays blocked until you approve a specific command with **Allow once**. Run each remote step as its own short-lived command (the config above disables connection sharing and forwarding so later commands can't reuse an earlier session). Review the full command before allowing it, including preview and audit commands. **Deny** leaves the remote command unexecuted. See [Permission requests](#permission-requests).

This setup doesn't enforce per-operation server policies or atomic preview transactions; your remote scripts must make sure an execution step matches what you reviewed. A separate unrestricted SSH login or administrator API token keeps its own broader access.

### Storage, backups, and removal

`/data/.ssh` persists across restarts and updates, and Codex tasks can read it. Never print private keys or paste them into chat, prompts, logs, or `/homeassistant`. The app excludes `/data/.ssh` (along with `/data/github`) from Home Assistant app backups. After restoring a backup, recreate your SSH connections and revoke the old public keys on remote servers. Leaving these folders out of backups doesn't remove credentials that were already copied elsewhere or that are in older backups.

To remove a connection, revoke its public key on the remote server, then delete its `Host` entry, key files, and unused `known_hosts` line through chat. This only uses an SSH client; no SSH server or inbound port is opened.

## Usage Status

The worker reads usage directly from `codex app-server` (`account/rateLimits/read`), sorting each window by duration (`<= 24 hours` for the 5-hour window, `>= 7 days` for the weekly window) and showing percentage remaining and reset time. Some accounts return both windows; others return only the weekly window. If the read fails or returns no window, usage is unavailable: the figures are blank, the usage sensors' `usage_status` attribute is `unavailable`, the `error` attribute and chat sidebar show a fixed status reason (such as not signed in, without leaking raw upstream errors), and `source` is empty (`rate_limits` when available). **Account default** uses whichever model `model/list` marks as the account's default.

The worker turns off Codex's startup update checks (`check_for_update_on_startup = false`). Codex is pinned in the app image, so update it by updating the app.

A missing window reports an `unknown` sensor state with `reported: false`, keeping the 5-hour entities and fields intact for automations that reference them. `raw_excerpt` lists only the returned window metadata, with no account or session identifiers.

## Reporting a bug

Logs make bugs much easier to fix:

1. Note the date and time of the failed run, including your time zone.
2. Open the app log: **Settings > Apps > Codex for Home Assistant > Log**, and copy the lines around that time.
3. Download integration diagnostics: **Settings > Devices & services > Codex > three-dot menu > Download diagnostics**, and attach the file to the issue.
4. For Home Assistant Core logs, open **Settings > System > Logs**, filter for `codex`, and copy matching lines.
5. Remove any secrets, tokens, device codes, private URLs, or personal details, then [open an issue](https://github.com/fatherdoctor/ha_codex/issues/new/choose).

## Notifications

Chat notifications are sent only when a chat is waiting on you for an answer or a permission decision (and once at the end of a scheduled run that stopped early on a refusal or question). Completed answers and failures send nothing; read those in chat. The only exception is an OpenAI safety filter block, which sends one notification (`codex_safety_block_<task_id>`) that stays until dismissed (see [When OpenAI's safety filter blocks a task](#when-openais-safety-filter-blocks-a-task)).

Each waiting chat keeps one notification (`codex_cli_wait_<task_id>`). The app dismisses the persistent notification as soon as you answer, stop or delete the chat, the request expires, or the app restarts. With a companion app service (`notify.mobile_app_...`), the push carries the same ID as its `tag` so it clears from your phone too; other notify services leave the push until you clear it manually (tapping it later does nothing). Queued replies keep the notification active until the turn starts. Failed dismissals aren't retried.

Non-chat notifications: **Codex CLI is not signed in** and the sign-in code (`codex_cli_login`) clear when you sign in or cancel; **Codex sign-in complete**, **Codex sign-in failed**, **Codex signed out** (`codex_cli_worker`), and GitHub notices (`codex_cli_github`) stay until dismissed.

Leave `notify_service` empty to use Home Assistant persistent notifications, or enter a notify service such as `notify.mobile_app_your_phone`. (App configuration schemas don't support a service selector, so this stays a plain text field.) Questions sent to a mobile app notify service include action buttons for any choices Codex offers (see [Human Input](#human-input)).

## Human Input

Because tasks run without an interactive terminal, Codex calls `ask_owner` when it needs a decision, ends its turn, and writes the same question in its reply. The task enters `waiting_for_input`, and your answer resumes it as the next message. If a task can't finish because of a fault, Codex calls `report_failure` with the reason, marking the task `failed`. (Older saved threads that stored `needs_input` or `failed` in a JSON answer still load.) Sandbox permission prompts use the separate [permission requests](#permission-requests) flow during the running turn.

### When OpenAI's safety filter blocks a task

The worker stops the turn if Codex reports a typed cybersecurity safety block. The task fails, and you get one notification (`codex_safety_block_<task_id>`) via `notify_service` or as a persistent notification, which stays until dismissed (a repeat block in the same task replaces it). Rephrase the request or retry it yourself; normal use needs no special access. The worker doesn't auto-retry or change permissions, and any edits made before the block keep their per-file backups.

The worker also fires `codex_cli_safety_blocked` with `task_id` and `turn_id` only. Neither the notification nor the event copies the prompt, chat title, or provider error text.

Detection checks `codexErrorInfo: "cyberPolicy"` from the Codex app-server in an `error` notification or failed `turn/completed` event for the current thread and turn. It doesn't guess from model prose, screenshots, generic errors, or exit codes. It covers worker-launched tasks (including scheduled runs), not remote threads started in the paired ChatGPT app. Other filter errors without this typed signal follow the normal failure path. Protocol contract links: [TurnError](https://github.com/openai/codex/blob/rust-v0.166.0/codex-rs/app-server-protocol/src/protocol/v2/thread_data.rs#L439), [ErrorNotification](https://github.com/openai/codex/blob/rust-v0.166.0/codex-rs/app-server-protocol/src/protocol/v2/notification.rs#L62), and [CyberPolicy translation](https://github.com/openai/codex/blob/rust-v0.166.0/codex-rs/app-server-protocol/src/protocol/v2/shared.rs#L86). Automated tests simulate these typed notifications without sending prompts to a live model.

The worker resolves each turn's outcome in this order:

1. Worker-detected failure (no answer, non-zero exit, timeout, or stall).
2. `report_failure`.
3. `ask_owner`.
4. Completed.

If a tool is called more than once, the last finished call counts. Limits: 1 to 2,000 characters for a question or reason, and up to 3 choices of 1 to 200 characters each. Neither tool prompts for permission. If Codex writes a question in plain text without calling `ask_owner`, the turn completes with no choice buttons, though you can still reply in chat.

Codex can offer up to three short choices with a question (such as **Go ahead** and **Don't change anything**). When asking whether to proceed with a change, instructions tell it to state what it plans to change.

- **In chat:** choices appear as buttons under the question. Selecting one sends it as your reply without clearing any draft in the message box; once answered, the buttons disappear while the question stays in history.
- **In notifications:** mobile app notify services (`notify.mobile_app_...`) show a button per choice (handled by the **Codex** integration). Other notify services and persistent notifications list the choices in the message text.
- **In automations:** `codex_cli_task_result` and the **Last task** sensor include `choices` (empty list if none) and `turn_id`. Reply with `codex_cli.reply_task` (send the choice's text as the reply).

`codex_cli.reply_task` takes an optional `turn_id`; when set, the worker accepts the reply only if that turn is still the one waiting. Chat and notification buttons always include `turn_id`, so tapping an old notification can't answer a newer question in the same chat (refused taps log the reason in Home Assistant without sending a notification). Replies without `turn_id` continue to work without that check.

If another chat is busy when you pick a choice, the reply waits in the [queue](#queueing-messages-while-another-chat-works) and is sent only if that question is still waiting when the slot opens (other messages are blocked in that chat meanwhile).

Choices are a convenience, not a safeguard; Codex decides when to ask and can still edit files without asking unless constrained by the sandbox or your `AGENTS.md`.

**API:** `POST /tasks/<task_id>/reply` and `POST /tasks/<task_id>/continue` accept `turn_id` and a 0-based `choice` index instead of text (`choice` requires `turn_id`; stale `turn_id` returns HTTP 409; missing `turn_id` with `choice` or an out-of-range `choice` returns HTTP 400). `GET /tasks/<task_id>` includes `choices` on each turn, and `GET /status` includes `choices` and `current_turn_id` on `latest_task`. Mobile app notification buttons send `CODEX_CLI_CHOICE_<position>_<turn_id>_<task_id>` in `mobile_app_notification_action`.

## Saved conversations

The chat page lists recent conversations in a resizable sidebar and opens their messages on the right. On a phone, the sidebar turns into a drawer. Tapping a chat keeps the drawer open so you can look through several chats; tap outside the drawer or tap the close button to shut it. Pick a saved chat and send a message to continue it, or choose **New chat** to start fresh. **Settings** holds your account connections, Full access switch, and workspace instructions.

To change text size, open **Settings** > **Text size** and pick **Normal**, **Larger**, or **Largest** (touch screens default to **Larger** until you pick one). That setting applies to the whole page and stays in that browser only, so a phone and a tablet can each keep their own size.

At the bottom of the sidebar, below the **Codex**, **GitHub**, and **Remote** rows, the page shows how much of your account's 5-hour and 7-day quota is left. Each row has a bar next to the percentage: green normally, and red when less than 5% remains. Hover over a bar to see when that quota resets. The worker checks quota every few minutes when no task is running; until the first check finishes, the bar shows as an empty outline.

The page remembers which chat (or **New chat**) you had open and reopens it the next time the panel loads, such as when the Home Assistant mobile app reloads. It stores that chat ID in your browser's local storage under the Home Assistant origin, so it applies to that browser only. The worker doesn't track which chat you're viewing. If that chat was deleted from another tab or device, the page opens a new chat instead.

### Formatted messages

The chat formats Markdown in both your messages and Codex's answers. Wrap code in triple backticks to make a code block, with an optional language name after the opening backticks:

````text
Why does this trigger never fire?

```yaml
trigger:
  - platform: sun
    event: sunset
```
````

Single backticks format inline code, such as an entity ID. Headings, bold and italic text, strikethrough, bulleted and numbered lists, task lists, quotes, tables, horizontal rules, and links are all formatted. Code blocks keep their indentation and scroll sideways on long lines, as do wide tables. Each code block has a **Copy** button at its top left. Where clipboard access isn't available (such as in some phone web views), **Copy** selects the code so you can copy it manually. A single Enter stays a line break, and `<br>` breaks a line inside a table cell. The sidebar preview shows the answer without Markdown symbols.

Your own messages follow the same formatting rules. A line starting with `#`, `-`, or `1.` becomes a heading or list item, and text between asterisks or underscores becomes italic or bold. Put configuration snippets, templates, and logs inside code blocks so they display exactly as written.

Formatting only affects how messages look on screen. Codex receives your exact text, the saved chat keeps the original text, and Home Assistant actions and the `codex_cli_task_result` event return `summary`, `question`, and `details` unchanged. Steps in the live activity list aren't Markdown-formatted.

Messages are treated as untrusted text:

- Raw HTML displays as typed and is never interpreted. The only exception is `<br>` inside a table cell.
- Links open in a new tab and are limited to `http`, `https`, and `mailto` addresses. Any other target (such as a file path or script URI) displays as plain text. Five exact Home Assistant paths are also linked and open in the top window, since the chat runs inside a Home Assistant frame: `/config/integrations/dashboard`, `/config/integrations/dashboard/add?domain=<domain>`, `/config/devices/dashboard`, `/config/automation/dashboard`, and `/config/automation/edit/<id>`. Other Home Assistant paths stay plain text, and images never link to them.
- Remote images inside messages never load automatically, because loading one would notify its server that you read the message; they appear as links instead. Images that Codex generates or that you attach still display inline.
- Any message longer than 50,000 characters, or one that takes unusually long to format, falls back to plain text.

#### Math

Math inside messages is typeset as formulas. Codex writes LaTeX between `\( ... \)` inline, or between `\[ ... \]` or `$$ ... $$` on its own line, and the page renders fractions, roots, and matrices. Display formulas on their own line are centered and scroll sideways if wider than the message. A single dollar sign is never treated as math, so prices like "$5 and $10" stay plain text.

The page falls back to showing the raw LaTeX source as code when:

- the formula uses a command the typesetter doesn't recognize;
- the formula is longer than 2,000 characters;
- the formulas in one message take more than 300 ms total to typeset (the remaining ones are typeset on the next redraw);
- the browser lacks MathML support, such as older phone web views.

Math is also treated as untrusted text. Commands that create links, load images, or set styles (`\href`, `\url`, `\includegraphics`, `\htmlClass`, and similar) display as source text. Sizes and macro expansion are capped so a formula can't freeze the page. Shared Markdown exports and sidebar previews keep the LaTeX source.

[KaTeX](https://katex.org/) 0.19.1 (MIT) typesets math to MathML, which the browser draws in your theme's text color. The app bundles [Noto Sans Math](https://fonts.google.com/noto/specimen/Noto+Sans+Math) (SIL Open Font License 1.1) so brackets and roots stretch properly on every device; the browser only downloads the font when a message contains math. Both files live under `web/assets/vendor/` with their licenses, and `tests/test_fork_pins.py` checks their checksums.

The Markdown parser, [marked](https://github.com/markedjs/marked) 18.0.14 (MIT), is bundled under `web/assets/vendor/` so the chat never loads scripts from external servers. The collapse arrows are two Material Design Icons paths (`mdiChevronRight` and `mdiChevronDown` from [@mdi/js](https://github.com/Templarian/MaterialDesign-JS) 7.4.47, Apache-2.0) inlined in `web/assets/chat.css` and `web/index.html`, with license details in `web/NOTICE`. Codex chooses how to format its answers; to ask it for Markdown, add an instruction in **Settings** > **Workspace instructions** (`AGENTS.md`), as described under [Task output](../custom_components/codex_cli/README.md#task-output).

### Queueing messages while another chat works

You can send your next message without waiting for running chats to finish. The worker runs up to the limit set by **Chats at the same time** (`simultaneous_chats`, 1 to 3) on the Configuration tab, which keeps parallel runs from editing the same files or restarting Home Assistant under each other. Once that many chats are active, any message sent in a new chat or another saved chat waits in a queue instead of being rejected. A note above the message box warns you before you send, and the send button shows a dashed outline.

Queued messages appear under **In queue** at the top of the sidebar in the order they'll run, with their place in line. Opening one shows the message with a dashed outline and an **In queue · not sent yet** label. Before it starts, you can click **Edit** to change the text (Enter saves, Escape cancels) or **Remove** to cancel it. Removing the message for a chat that hasn't started yet removes that chat too. Any attached photos or files wait with the message and are deleted if you remove it.

The queue holds up to 50 waiting messages, and each chat can have one waiting message at a time. That includes a chat that's already working: the worker accepts one follow-up for it, even during the first seconds of a new chat. A queued message keeps the model, reasoning level, Fast choice, and permission mode you selected when sending it, and doesn't change the turn currently running. Model and reasoning pickers stay locked for that chat while its message waits. Inherited app defaults are resolved when the queued message actually starts. To add the text to the answer that runs now instead of waiting for your place in line, see [Send now and Edit](#send-now-and-edit).

What happens to a follow-up waiting on its own working chat depends on how the running turn ends:

- If the turn finishes or fails, the queued message runs next in its place in line.
- If Codex asks a question, your earlier queued message isn't treated as the answer. It stays in the queue while other chats' queued messages run ahead of it, and goes out only after you answer the question and that turn finishes. Any message you send after the question appears answers the question as usual.
- If you click **Stop**, the waiting follow-up leaves the queue unsent and its attached files are deleted. Nothing else starts in that chat.

Whenever a running task ends (completes, fails, stops, or pauses for a reply), the oldest queued message not held by a question starts automatically, even if the chat page is closed. Scheduled runs also wait while their own chat is busy, while active chats are at the **Chats at the same time** limit, or while an earlier queued message is ready to start. The queue lives in `/data/message_queue.json` and survives worker restarts. A message only leaves the stored queue once its chat or exchange is saved, so a crash right at handoff leaves it either queued or saved as an interrupted exchange, never lost. If a queued follow-up can no longer run (for example, its saved session disappeared), the worker records a failed exchange in that chat and moves on to the next queued item. Deleting a chat also removes its waiting message.

API: `POST /tasks`, `POST /tasks/<task_id>/continue`, and `POST /tasks/<task_id>/reply` accept `"queue": true`. When all slots are full or messages are already waiting, they return HTTP 202 with `status: "in_queue"`, `task_id`, `queue_id`, `position`, and `active_task_id` instead of HTTP 409. When a slot is free and no queued message is ready, the task starts immediately as usual. `/continue` with `"queue": true` also accepts a follow-up for a chat that's already queued or running; its queue entry records `sent_during_turn_id`. `POST /tasks/<task_id>/cancel` returns any waiting follow-up text as `returned_message` (omitted if none was waiting). Without `"queue": true`, those endpoints behave as before, so Home Assistant automations and actions stay unchanged.

`GET /queue` and the `queue` list in `GET /tasks` return waiting messages in order, each with `queue_id`, `task_id`, `new_chat`, `title`, `message`, `chat_settings`, `prompt_attachments`, `position`, `created_at`, and `updated_at`. `POST /queue/<queue_id>` with `{"message": "..."}` updates the queued text, and `DELETE /queue/<queue_id>` removes it; both return HTTP 404 once the message has started. `GET /tasks/<task_id>` includes `queued_message` when a chat has a waiting message. For a queued new chat that hasn't started yet, it returns a placeholder with `status: "in_queue"` and no turns; once started, that chat moves into `tasks` under the same `task_id`. `GET /status` reports `queued_message_count`. Sending a second waiting message to a chat (except to answer a question holding the queued one), hitting the 50-message queue limit, or trying to change settings for a chat with a waiting message returns HTTP 409.

### Send now and Edit

Two buttons change what happens to your text after you send it. Neither one replaces a message the chat has already saved: **Send now** adds new text to the answer that is running, and **Edit** sends corrected text as a new message beside the one it corrects.

**Send now** adds the text in the message box to the answer the chat is working on now, instead of leaving it in the queue. The button sits beside the send button and shows only while that chat is running. The text joins the turn that runs and Codex keeps working on the same answer; it starts no new exchange. Each addition stays under your message with how its delivery went: **Delivering to the running turn…**, **Delivered to the running turn**, **Not delivered to the running turn**, or **Delivery unconfirmed · not sent again**. The last one says the app could not confirm the delivery; it does not send the text a second time on its own.

The page refuses **Send now** and gives the reason in one line beside the button when the text cannot join the turn that runs:

- it carries attached files;
- it is a command, or an answer to a question;
- it uses a different model, reasoning level, Fast choice, or permission mode than the running turn;
- a permission request waits above it, the connection is lost, or the running command has not finished.

A waiting message of the chat that runs has **Send now** in its **In queue** entry too: it moves that message into the running turn instead of waiting for its place in line. The same refusals apply, plus one of its own: only a message that waited on the turn that runs now can join it.

**Edit** under one of your own messages puts that message's text back into the message box so you can change it and send it again, whether the chat has answered it or is answering it now. It is not the **Edit** of a waiting message, which changes that message before it starts. The text you had typed waits beside it, and **Cancel** on the line above the box brings it back. That line reads "Editing an earlier message. The original stays in the chat, and work already done stands."

Sending the corrected text does not replace the sent message: it sends a new one that quotes the first. The chat keeps both, and marks the new one **Edited version of your earlier message.** Codex receives the sentence "This is a correction of my earlier message. Work already done for it stands; follow the corrected message in place of the earlier one." with the earlier message and the corrected one below it, so the work the first message started stands and the chat holds two exchanges rather than one replaced answer. With Remote Control on, the ChatGPT app shows that whole sentence as your message.

**Edit** is not offered for a message that ran a command, for the answer to a question, or for a message that came from the ChatGPT app or from shared history.

A correction waits in the queue like any other message and keeps its reference to the message it corrects. When that message is no longer in the chat the request selected, the request is refused with HTTP 409 and the page keeps your draft, so you can pick the message again.

API: `POST /tasks/<task_id>/steer` takes `turn_id`, a `submission_id` you name, and either `text` or a `queue_id` with its `revision`; it returns `state` (`delivered to the running turn`, `refused`, or `unconfirmed`) with the delivery record, and a repeated `submission_id` gets the recorded outcome back and writes nothing a second time. `reserved` is the state a delivery holds on disk while the worker waits for Codex, and never comes back in an answer. A turn carries the texts added to it under `steered` in `GET /tasks/<task_id>`. `corrects_turn_id` on `POST /tasks/<task_id>/continue`, `POST /tasks/<task_id>/reply`, and the steer request marks the new exchange, or the delivery, as a correction of that message; a name that is not in the chat is refused with HTTP 409. `POST /tasks` starts a new chat and takes no `corrects_turn_id`.

### Per-conversation model and reasoning

A chip below the message box displays the current model name and reasoning level in gray. Click it (or press Ctrl+Shift+M) to open **Model for this chat and new chats** (on phones, a bottom sheet). From top to bottom it holds:

- The model list, one row per model, with the active model checked. Picking a model saves it and keeps the panel open.
- **How long it thinks**, a slider from **Faster** to **Deeper** with one stop for each reasoning level the model supports, labeled below the slider.
- A **Fast** switch. Turning it on runs the model on Codex's Fast service tier for quicker replies while using more of your ChatGPT plan, and shows a small lightning bolt on the chip. For models without a Fast tier, the switch is disabled and says **Not available for this model.**
- **Use the default**, which resets the chat to the default model, its default reasoning level, and the model's own Fast setting.

Press Esc or click outside the panel to close it.

If a chat doesn't set Fast explicitly, it follows the model: GPT-6 Sol and GPT-6 Luna run on Fast by default in the bundled catalog, while the other models don't. Each chat keeps its reasoning and Fast settings when you switch models. Picking values in a saved chat saves them right away; choices for a new chat are saved when you send its first message. Both survive worker restarts. New chats start with whichever model, reasoning level, and Fast setting you picked last in the picker (saved in `/data` so all browsers and devices share it). Choosing **Use the default** resets new chats to the app defaults. While `model_pin` or the **Model** option sets a model, new chats start on the configured defaults instead; while the **Reasoning effort** option sets a level, new chats use that level. Chats started by Home Assistant actions or the API don't change the remembered picker choice. Changes take effect on the next message without breaking the saved session. You can still change the picker while a chat is running: the new choice applies to your next message (shown in a note above the composer), while the active turn finishes with its own settings. The picker locks while that chat has a message in the queue.

When a chat doesn't override its model, it follows the app setting and the chip displays that model's name instead of "Default." With **Model** set to `Account default` (`codex_model: default`), the worker resolves the model in this order: the account default marked in Codex's `model/list`, the model reported during Codex's quota check, the newest Sol model in the account's list, and finally the first model in the built-in list (GPT-6.2 Sol). Picking that resolved model in the panel returns the chat to following the app setting. Older and new chats without overrides inherit both defaults. Once an exchange starts, it saves its resolved `execution_settings`, so changing defaults later doesn't alter a running exchange.

If `model_pin` is set, the picker offers only that pinned model; clear `model_pin` in Configuration to unlock other models. Without a pin, the picker shows the models Codex returns for your signed-in account (`model/list`) with each model's supported reasoning levels. The worker fetches this list when the page first needs it and refreshes it after an hour, so new models show up without an app update. Before the first response, or if Codex can't answer, the picker uses the built-in list from the bundled Codex CLI: Low, Medium, High, Extra High, Max, and Ultra for GPT-6.2 Sol, GPT-6.3 Astra, GPT-6.2 Astra, GPT-6 Astra, GPT-6.1 Sol, GPT-6.1 Terra, and GPT-6 Sol; Low through Max for GPT-6 Luna and GPT-5.6 Luna. Ultra enables automatic task delegation. Retired models (GPT-5.5, GPT-5.6 Sol, and GPT-5.6 Terra) are never offered; existing chats saved with GPT-5.5 or GPT-5.6 Sol continue on GPT-6.2 Sol, and GPT-5.6 Terra continues on GPT-6.1 Terra, keeping their reasoning level. For an unlisted model, the picker offers Low through Extra High. If switching models makes a saved reasoning level invalid, the UI resets reasoning to the app default; an inherited or followed-model level that the active model doesn't support falls back to Medium until you switch back to a model that has it. Model availability still depends on your ChatGPT account, and the CLI reports an error if your account can't use a chosen model.

API: `GET /chat-options` returns available choices and defaults, including `default_model`, `models_source` (`"codex"` or `"built-in"`), `new_chat_settings` (`null` while `model_pin` or the **Model** option sets the model), and `new_chat_permission_mode`. Each model entry includes `fast` (`null` if unsupported, otherwise whether Fast is the model's default), and `default_fast` reports the same for `default_model`. `POST /tasks/<task_id>/settings` accepts `{"chat_settings": {"model": "gpt-6-astra", "reasoning_effort": "xhigh", "fast": true}}` for an idle chat and also updates the remembered choice for new chats on the page. `POST /chat-options/new-chat` saves `chat_settings` for a new chat before its first message. Both `POST` endpoints also accept `permission_mode` (`"default"`, `"auto-review"`, `"read-only"`, or `"full-access"`), alone or alongside `chat_settings`. Setting any field to `null` inherits the app default (or the model's default for `fast`). `POST /tasks`, `POST /tasks/<task_id>/continue`, and `POST /tasks/<task_id>/reply` also take an optional `chat_settings` object and keep existing settings when omitted. Invalid models, invalid reasoning levels, or unsupported levels return HTTP 400; modifying an active or queued chat returns HTTP 409. `GET /tasks/<task_id>` includes saved `chat_settings`. Home Assistant actions continue to use their own parameters and honor settings already saved on the chat.

### Live activity

While Codex works on your message, the chat shows live steps underneath it: reasoning headlines, progress notes, shell commands, edited files, web searches, and tool calls. Failed commands and errors are highlighted. If a run stops or fails, the list ends with a **Stopped** or **Failed** row. The list stays open while Codex works. When the exchange finishes, it collapses into a single gray line above the answer, **Worked for** plus the total time, which expands the steps and checks on click. Any progress notes Codex wrote along the way ("I'll look for ...") appear above the list while it runs, then move inside the list between step groups once finished so the answer sits right below **Worked for**. Runs of two or more steps between notes fold under a summary heading such as **Ran 3 commands, edited a file** (adding **· 1 failed** if any step failed); tap to expand. Groups start open while running and collapse when done. Commands show on one line; hover to read the full command or click to view its output. Answer checks always stay outside the groups.

Earlier exchanges keep the same collapsed **Worked for** line and load their saved steps from the worker the first time you open them (older chats saved without steps say so). If a check failed, a red **1 check failed** line stays below the answer and opens the checks. Checks that couldn't confirm anything show as **Not confirmed** instead, counted separately (**1 check not confirmed**) and not in red; if an exchange has both, the line shows both counts (**1 check failed, 2 not confirmed**). Individual check rows read **Passed**, **Failed**, **Readback**, or **Not confirmed**. Answered permission requests shrink to one expandable line, such as **Allowed once: ls /homeassistant**. Codex's plan appears as a single to-do step that updates in place (plan updates with invalid structure or more than 50 entries are ignored). While Codex works, a gray **Thinking:** line at the bottom shows its latest reasoning summary and disappears when the turn finishes (with `reasoning_summary` set to `none`, no summaries appear).

The activity list starts as soon as the worker accepts your message. The worker adds its own steps alongside Codex's: saving a full backup if enabled, starting Codex, waiting for the first response, and a closing step named **Checking the changes** that deletes any copies of secret files from the exchange's backup folder. While running, the heading shows elapsed time and a pulsing dot.

Command output stays hidden by default because it can hold configuration secrets. Each command has a **Show output** toggle that reveals up to 2,048 characters after the same redaction used for task logs, marking cut output. File edits show paths only. Reasoning summaries and other activity text are capped at 4,000 characters per field, with at most 500 steps saved per exchange. The task's `codex.log` keeps the full redacted event stream.

The worker holds active steps in memory and writes `/data/codex_tasks/<task_id>/turns/<turn_id>/activity.json` when the exchange finishes, so steps survive page reloads and restarts and are deleted with the chat. API: `GET /tasks/<task_id>/activity?after=<seq>` returns `turn_id`, `running`, `seq`, `total`, any `steps` with sequence numbers above `after`, and `elapsed_ms` while running. Pass `turn=<turn_id>` to fetch an earlier exchange in that chat (an unknown turn ID returns HTTP 404). Updated steps (such as a command finishing) return again with a higher sequence number and the same `index`. The web UI polls this endpoint once per second while a chat is running and pauses when the tab is hidden; the Home Assistant integration doesn't use it.

### Generated images

Images Codex generates during a chat appear under the response that created them. Click an image to open it full size, or click **Download** to save it. Generated images stay with their exchange across reloads, worker restarts, and continued conversations.

Image generation uses Codex's built-in `image_gen` tool with your signed-in ChatGPT account and needs no separate OpenAI API key. Tool availability and usage limits depend on your account. The app bundles Codex CLI 0.179.0.

After each turn, the worker reads the session rollout file under `/data/codex-home/sessions` for new completed `image_gen.generation` items, including ones absent from the live event stream. Codex saves its original output under `/data/codex-home/generated_images/<session_id>/`. The worker copies each image into `<working folder>/files/<YYYY-MM-DD>/<task_id>/<attachment_id><suffix>` (by default `/media/.agents/codex/files/...`, recorded with `store: "media"`) and records its metadata on the exchange. If the working folder is missing or not writable, the worker falls back to `/data/codex_tasks/<task_id>/turns/<turn_id>/attachments/`. If Codex's saved file is missing, the worker decodes the inline image from the rollout instead. Codex's original file stays in place so follow-up image edits in the same conversation continue to work. Images stored in `<working folder>/files/` stay even if you delete the chat.

The app's instructions tell Codex that generated images attach automatically, so it should leave them at its default save path unless you ask for a specific file path such as `/homeassistant/www` for a dashboard.

Limits and retention: only PNG, JPEG, GIF, and WebP images are accepted, verified by reading the file bytes rather than the extension. Files over 25 MiB and images beyond 12 per exchange are skipped and logged in the task log. Generated images have no automatic expiry: copies in `/media` stay until you remove them (or until the chat's fallback folder under `/data/codex_tasks` is deleted). Files you attach to messages live in `/data/chat_uploads` outside backups and expire after 7 days (the chat shows "Attachment removed after 7 days" and the API returns HTTP 410). Generated images are served through the worker's authenticated attachment API and aren't published under `/homeassistant/www` unless you ask Codex to copy them there.

API: `GET /tasks/<task_id>/attachments/<attachment_id>` serves an image with its recorded MIME type, `X-Content-Type-Options: nosniff`, and `Content-Security-Policy: default-src 'none'; sandbox`. Add `?download=1` to force a download. The endpoint requires the worker API token or an authenticated Home Assistant Ingress session. Before serving, it re-verifies the file's size, SHA-256 hash, and image signature against recorded metadata, returning HTTP 404 if missing, altered, or oversized. `GET /tasks/<task_id>` and `codex_cli.get_task` include an `attachments` list on each turn and on the task-level result for the latest turn. Each entry has `attachment_id`, `kind` (`"image"`), `name`, `mime_type`, `size`, `sha256`, `created_at`, `revised_prompt`, `generation_id`, `path` (relative to the task folder, `/data/chat_uploads/<task_id>` when `store` is `"data"`, or `<working folder>/files` when `store` is `"media"`), optional `store` (`"media"` or `"data"`), and `url` (relative to the worker). The `codex_cli_task_result` event carries the same `attachments` list (empty for cancelled or failed launches).

If a generated image doesn't appear, check the task log for `Skipped image generation` or `Could not attach image generation` lines.

### Attaching images

You can attach images or passive documents to a message, such as dashboard screenshots, device photos, or configuration files. Click the plus button (**Add to message**) next to the model chip, paste an image from your clipboard into the message box, or drag and drop files onto the composer. Pending attachments appear above the message box with a remove button and go out with your next message in a new or saved chat.

Codex receives attached images as `localImage` inputs in sandboxed app-server turns, and `exchange_info` also lists attached files. Images stay in the saved session and count toward later turns' context, so the page resizes photos whose longest edge is over 2,048 pixels before uploading.

In the Home Assistant Android app, the plus button only lets you pick one file at a time because Android WebViews return nothing for multi-select file pickers; click it again to add more. Paste and drag-and-drop still accept multiple files at once.

Limits and storage: a message accepts up to 6 attachments total (photos and files combined), each up to 10 MiB after resizing. Images must be PNG, JPEG, GIF, or WebP, checked by file bytes rather than extension. Supported passive file types are UTF-8 text (`.txt`, `.md`, `.yaml`, `.yml`, `.json`, `.csv`, `.log`, `.py`, `.js`, `.html`, `.css`, `.xml`) and PDF (`.pdf`, verified by `%PDF-` header). Binary files, non-UTF-8 text, and other extensions are rejected. Uploads are saved under `/data/chat_uploads/<task_id>/<turn_id>/` (excluded from app backups and never published under `/homeassistant/www`), served only through the authenticated API, and deleted after 7 days or when the chat is deleted, whichever comes first.

API: `POST /tasks`, `POST /tasks/<task_id>/continue`, and `POST /tasks/<task_id>/reply` accept an optional `attachments` list of `{"name": "shot.png", "data": "<base64>"}` objects (a `data:` URL prefix is allowed; add `"kind": "file"` for document uploads). Invalid entries return HTTP 400 without creating a task or turn, and payloads over roughly 81 MiB return HTTP 413. Each turn in `GET /tasks/<task_id>` and `codex_cli.get_task` lists user uploads under `prompt_attachments` with the same fields as generated images plus `origin: "user"` (generated images carry `origin: "codex"`, and user uploads include `kind: "image"` or `"file"`). `GET /tasks/<task_id>/attachments/<attachment_id>` serves both images and documents; documents always download (`Content-Disposition: attachment`) with `X-Content-Type-Options: nosniff` and `Content-Security-Policy: default-src 'none'; sandbox`. The `attachments` list on the task result and in `codex_cli_task_result` includes only images generated by Codex.

### Files Codex makes for you

When you ask Codex to create a file (like a spreadsheet, report, or export), it saves the file in that chat's files folder, `/data/codex_tasks/<task_id>/files/`, and links to it in its answer. The chat displays that link as a card with the file name and size; click it to download. Only files inside that folder work as download cards: links to any other path, hidden files (names starting with a dot), or symbolic links stay plain text. Codex can write to this folder in **Ask for approval**, **Approve for me**, and **Full access**; in **Read only** it asks first and saves only if you click **Allow once**. Because this folder is outside `/homeassistant`, its files aren't part of change reviews, configuration checks, or `/homeassistant` backups, and they're deleted with the chat. Up to 200 files are listed per chat.

Remote Control chats inside the ChatGPT app run on OpenAI's side and can't reach files stored on your Home Assistant system, so a download link read there won't work. Open the chat in Home Assistant to download the file.

API: `GET /tasks/<task_id>` includes `chat_files`: `{"folder": "/data/codex_tasks/<task_id>/files", "files": [{"path": "2025/visits.xlsx", "size": 11}]}`, or `null` if the chat has no files folder yet. `GET /tasks/<task_id>/files/<path>` serves a file as a download (`application/octet-stream`, `Content-Disposition: attachment`, `X-Content-Type-Options: nosniff`), never inline. It requires the worker API token or an authenticated Home Assistant Ingress session, refuses symbolic links, and returns HTTP 404 for unknown chats, missing files, folders, hidden names, or paths outside the chat's files folder.

### Managing chats

Every chat in the sidebar has an actions menu. On desktop, hover over a chat and click **⋯**, or right-click the row. On phones, the open chat shows **⋯** in place of its date, and long-pressing any chat opens the menu as a bottom sheet. With a keyboard, focus a chat and press Shift+F10 (arrow keys move between items, Escape closes). The **⋯** button in the chat header opens the same menu for the active chat.

The menu lists **Rename**, **Pin chat**, **Share**, **Schedule**, **Select chats**, **Archive**, and **Delete** (plus **Cancel** at the bottom of the phone sheet).

- **Share** downloads the chat as a Markdown file: either the whole conversation or its last lines (1 to 100,000). The export includes your messages, Codex's steps (thinking, commands, file edits, and tool calls with status marks), and Codex's answers. It masks the same secrets as task logs, plus JSON Web Tokens (the format of Home Assistant long-lived access tokens), `sk-` API keys, values after keys like `password`, `passwd`, `secret`, or `pin`, and passwords in URLs, replacing each with `[redacted]`. Quoted values stay masked inside their quotes even across lines; unquoted values are masked to the end of their line. Masking can't catch names, addresses, or unlabeled secrets, and nothing is sent anywhere, so review the file before sharing it. API: `GET /tasks/<task_id>/share` returns the file, with optional `?lines=<n>`.
- **Pin chat** keeps a chat at the top under **Pinned** ahead of recent chats; **Unpin chat** moves it back.
- **Rename** opens a dialog to change the title in the sidebar and header. Neither renaming nor pinning changes `updated_at` or saved messages.
- **Select chats** lets you select multiple chats to archive or delete together.
- **Archive** hides a chat from recent conversations without deleting its session or attachments; open **Archived chats** to view or restore it.
- **Delete** asks for confirmation and permanently removes the chat (unavailable while a chat is running; stop the task first). Deleting removes `/data/codex_tasks/<task_id>/` (prompts, logs, per-turn backups, chat files, and any fallback attachments), `/data/chat_uploads/<task_id>/`, and the task index entry. The worker also attempts to remove the Codex session rollout under `/data/codex-home/sessions` and `/data/codex-home/generated_images/<session_id>/`, logging any cleanup error. Generated images stored in `<working folder>/files/` stay behind. Deletion can't be undone in the UI and doesn't remove copies inside Home Assistant backups.

### Where the app keeps its working files

Each chat's private files live in `/data/codex_tasks/<task_id>/`: prompts, `codex.log`, `task.json`, per-turn backups, chat files, and fallback attachments. `/data/codex_tasks/auth/` holds the ChatGPT sign-in log (`codex login` output with sign-in links and 15-minute one-time codes, token values redacted). User uploads live in `/data/chat_uploads/<task_id>/` for 7 days. None of these are inside Home Assistant's configuration folder, so the file editor, Samba, and `/homeassistant` backups don't include them.

The app's own backup keeps `/data/codex_tasks` and Codex session files, while excluding `/data/chat_uploads`, `/data/codex-home/generated_images`, and `/media` (where generated image copies live). Under `/homeassistant`, the app writes only the files Codex edits for you, `custom_components/codex_cli` with its swap folder `.codex_cli_install` (kept on the same filesystem for atomic swaps and ignored by Home Assistant), and `AGENTS.md` if present. It never writes under `/homeassistant/www`.

If an older install left chats in `/config/codex_tasks` or in a saved `task_root` option folder, or left sign-in QR SVGs in `/config/www/codex_cli_auth`, the app moves the chat folders (containing `task.json`) and `auth/` into `/data/codex_tasks` at startup and deletes the old `codex_login_*.svg` files. Unreadable folders or unrelated files are left untouched and logged.

API: `POST /tasks/<task_id>/pin` takes `{"pinned": true}` or `{"pinned": false}`. `POST /tasks/<task_id>/title` takes `{"title": "Porch lights"}`, trims and collapses whitespace, and rejects empty titles or titles over 200 characters with HTTP 400. Both work on running chats, return HTTP 404 for unknown tasks, and return HTTP 500 without altering saved values if writing fails. `DELETE /tasks/<task_id>` returns HTTP 409 for queued or running tasks, HTTP 404 for unknown tasks, and HTTP 500 if deleting files fails (leaving the chat listed). `GET /tasks?summary=true` includes a `pinned` flag, and `order=pinned_first` groups pinned chats first, sorted by most recently updated within each group. `codex_cli.list_tasks` keeps `created_asc` and `updated_desc`.

### Continuing and browsing chats

`codex_cli.continue_task` takes `task_id` and `message` to resume completed, waiting, failed, or cancelled tasks. The older `reply_task` action only works on tasks waiting for input, and uses the same resume path. Resuming requires a saved session file under `/data/codex-home/sessions`; if it's missing, the worker doesn't start a fresh chat silently.

`GET /tasks` and `codex_cli.list_tasks` accept optional `limit` (1 to 500), `offset`, `status`, `order` (`created_asc` or `updated_desc`; the worker API also supports `pinned_first`), and `summary`. With `summary: true`, entries are compact for the sidebar. Without filters, tasks return in original creation order. `GET /tasks/<task_id>` includes `turns`, `history_incomplete`, and `can_continue` (`can_continue` checks that the task is eligible and has a recorded session ID; the session file itself is checked when resuming). `POST /tasks/<task_id>/continue` takes a JSON `message`.

Each exchange saves its user message, timestamps, status, and answer in the task's `turns` list, with prompts, output, backups, and changed file lists under `/data/codex_tasks/<task_id>/turns/<turn_id>/`. The top-level task result and events still reflect the latest exchange. Older single-turn tasks are adapted from their available prompt, replies, and last result with an incomplete-history note. If a chat's `task.json` is lost and rebuilt from the task index, its latest exchange keeps its turn ID so saved steps remain linked when you continue the chat. See [Backups](#backups) and [Scheduled runs](#scheduled-runs) for retention rules.

For local browser testing, run `python codex-cli-worker/tests/web_fixture.py` from the repository root, then `node codex-cli-worker/tests/browser_smoke.cjs` with Playwright installed. The fixture uses temporary storage and simulated replies without calling Codex or Home Assistant. Set `CODEX_CHAT_BROWSER=msedge` to use Edge, and `CODEX_CHAT_QA_DIR` to put screenshots outside the repository.

### AppArmor ABI acceptance (N8/N9)

The AppArmor ABI declaration turns on `domain/stack` and `network_v8` mediation on HAOS (`ptrace` was already mediated). The sandbox keeps Unix and raw-netlink socket permissions while denying `AF_INET`, `AF_INET6`, and `packet` socket creation. Approved escalations use the app profile's own permissions. After loading an updated HAOS profile, verify an ordinary chat-page shell read and a Home Assistant MCP history read on HAOS directly, since CI's Ubuntu kernel doesn't cover that check. See [sandbox checks](../codex-cli-worker/SANDBOX_TESTING.md#abi-socket-family-change).

The scratch-folder proposal is documented in [the core address design note](../docs/design/core-address.md#scratch-folder-proposal-do-not-build); no notes folder or sandbox bind is created for it.

## Scheduled runs

To schedule a chat, open its **⋯** menu (in the header or sidebar) and choose **Schedule**. That opens the schedule editor:

1. **What should it do?** holds the prompt sent on each run, starting with the chat's first message.
2. **When?** offers **Every day**, **Weekdays**, **Every week** (with a **Day**), and **Once** (with a **Date**), each with a **Time**. New schedules default to every day at 7:00 AM. A line below the time shows when the next run will fire, or **After you save** for paused or unapproved schedules.
3. Two status lines show which chat receives the answers and note that scheduled runs never wait for your input.
4. **Done** saves and enables the schedule (for a Codex proposal, the button reads **Save and approve**).

Under **More options** below **Done**:

- **Name** defaults to the chat's title.
- **Model** picks a model or leaves **Add-on default**. Scheduled runs always use the app's default reasoning level for new chats, not the chat's own level.
- **Runs in** chooses **This chat** (naming the chat) or **A new chat each run**, and explains what happens if that chat can't continue.
- **Permissions** picks one of the four [permission modes](#permission-modes). **Ask for approval** and **Approve for me** follow the app's configured sandbox; a schedule set to **Full access** falls back to **Ask for approval** whenever the **Full access** switch in Settings is off.
- **Other timing** offers **Every N minutes**, **Every N hours**, and **Cron line**. Using it replaces the **When?** choice, and picking a **When?** choice replaces **Other timing**.

If `model_pin` later pins a different model than a schedule specifies, its runs fail and explain why in the run list; edit the schedule to pick the pinned model or **Add-on default**.

Each scheduled run posts its prompt into the target chat so Codex continues with that conversation's history, and moves the chat to the top of the sidebar with an unread dot until you open it. Repeating schedules reuse that chat each time. A due run waits if its own chat is already working, if active chats are at **Chats at the same time**, or if a queued message is ready to start. Scheduled runs use the schedule's model and permissions rather than the chat's (except that in a **Read only** chat, an **Ask for approval** schedule runs as **Read only** too). Your own next message in the chat goes back to the chat's saved settings. If the target chat was deleted, archived, or lost its session, the run opens a new chat named after the schedule and future runs continue there. Schedules set to **A new chat each run** belong to no chat, so each run opens a fresh chat. Choosing **Schedule** from the original chat or any chat a run opened edits that schedule (a chat's menu opens the newest schedule created from it), and **Runs in** then lets you switch a new-chat-each-run schedule into that chat. A chat that a run opened keeps the ID of its schedule, so this also works after the run has left the run list. If a chat has no saved link to a schedule, and no listed schedule or run names it, **Schedule** opens a new schedule for that chat; the same happens when its schedule was deleted. **More options** there also shows the schedule's status, recent runs, **Pause** / **Resume**, and **Delete schedule**.

**Settings** > **Scheduled runs** lists all schedules, including ones whose chat was deleted. You can't create a schedule from Settings; use a chat's menu instead. Each entry shows:

- its name (clicking it closes Settings and opens its chat, or its latest run's chat);
- its timing, such as **Every day at 7:00 AM**;
- **Last run** with its time and outcome, or **No runs yet**;
- **Next run** with its time, or **Paused**, **Needs your approval**, or **No next run**;
- a note if its chat is missing and the next run will open a new one;
- **Edit**, **Pause** / **Resume** (or **Approve this proposal** for proposals), and **Delete** buttons.

**Edit** opens the same editor. **Run log** below the list shows recent runs across all schedules with links to their chats.

Codex can propose a schedule tied to the chat it's working in, using only **Ask for approval** or **Read only** permissions. Repeating proposals (intervals or cron lines) stay disabled until an administrator clicks **Approve this proposal** or saves them in the editor. A one-time wakeup proposal (a single date/time) is saved enabled and approved: it runs once in that chat, refuses any step needing human permission, and counts toward the 100 approved schedules limit until it fires (after firing, it disables with no next run and stops counting). The list labels Codex-created schedules **Set by Codex**, and you can pause or delete them like any schedule. A scheduled run (including a wakeup) can't schedule another wakeup; the worker refuses it and tells Codex to write what should run later in its reply. Codex can't edit or delete saved schedules, including its own proposals; only an administrator can. If a proposal changes while you're reviewing it, refresh before approving. Proposals whose prompt contains masked credentials can't be approved or prefilled for editing; create a new schedule with the full prompt instead.

Intervals accept whole minutes or hours (minimum 1 minute) counted from when you save. **Every day**, **Weekdays**, and **Every week** store standard cron rules at your chosen time. One-time entries and displayed times use Home Assistant's configured IANA time zone (shown in **Settings** > **Scheduled runs**). Cron rules follow local wall time across daylight-saving shifts: skipped minutes are skipped, and repeated minutes fire once on their first occurrence. One-time dates in a nonexistent local hour are rejected, and repeated times use their first occurrence. Schedule entry and dispatch pause if Home Assistant's time zone isn't available; API requests with an explicit UTC offset stay absolute instants. Cron uses five numeric local fields (minute, hour, day of month, month, weekday, where Sunday is 0 or 7) and supports lists, ranges, and steps. When neither day field starts with a wildcard, either field can match; a leading wildcard (including steps like `*/2`) keeps the other day field restrictive. Cron rules must have a next match within 40 years, and intervals or one-time runs at most 366 days ahead. A cron schedule disables after its last match if no match falls within 40 years (edit it to re-enable), and one-time schedules disable as soon as their run is reserved. Deleting a schedule stops future runs without cancelling a task already running; cancel a running task in its chat.

The worker checks due schedules every 5 seconds using the regular task launcher, backups, and permission checks, starting at most one scheduled task per check. Missed intervals coalesce into one run instead of firing a burst. Limits (using days in Home Assistant's time zone): 100 approved schedules, 20 unapproved proposals, 24 runs per schedule per day, and 64 total scheduled runs per day. A run hitting a daily limit waits for a later day. The run list keeps the latest 5 runs per schedule (including failed runs, prioritizing active runs) and 500 finished records overall, while keeping extra rows for today and yesterday so clock adjustments can't reset daily caps. Schedules, occurrence reservations, and run logs live in `/data/schedules.sqlite3` and survive restarts and updates. Reservation and launch share the chat-slot lock, so a busy slot restores the due occurrence without overwriting concurrent edits; a crash after reservation but before task creation logs an interrupted run without retrying it automatically. Older pre-0.4 run logs are copied into the current format at startup so multiple runs can reference one chat while remaining readable if you roll back.

Each schedule keeps at most its 5 most recent auto-created chats (chats opened before this limit first took effect on your install stay). The worker deletes an older chat only if that schedule opened it and it contains only that schedule's message; chats you started or replied to, chats a schedule continues, pinned chats, and active chats stay. Normal chat age limits still apply.

**Permission requests remain human decisions.** Scheduled runs have the same tools as page chats, and the schedule's permission mode picks who answers. In **Approve for me**, Codex's reviewer decides; in **Full access**, nothing asks. In **Ask for approval** and **Read only**, Codex asks about Home Assistant MCP writes and shell commands needing approval, just like in a live chat. Because nobody attends a scheduled run, the worker logs each request that reaches it and refuses it right away so nothing waits or gets approved later. Codex is told not to try workarounds, to finish what else it can, and to report what was skipped. The run ends and shows **Stopped early: it needed a yes** in the run log without blocking other chats, other schedules, or its own next run. That chat shows a **This run stopped early** card listing up to five refused steps (what each wanted, where, and its effect). Clicking **Do it now** sends that step as your own message in the chat; it grants nothing by itself and runs under the chat's permission mode (**Read only** if the schedule was **Read only**, otherwise **Ask for approval** until you switch it). **Leave it** hides the card on that browser. Scheduled runs that finish, fail, cancel, or ask a regular question post in the run log and chat without sending notifications; only a run that stopped early sends one notification when it ends (naming the schedule) via `notify_service` or persistent Home Assistant notifications.

Codex receives the `codex_scheduling` tools `propose_schedule` and `list_schedules` on page chats (not in the ChatGPT app). Each call passes Codex's thread ID and only succeeds while that chat's exchange is running. Proposal tools can't approve schedules or grant permissions. `list_schedules` paginates 10 rows by default (`limit` 1 to 20; larger values cap at 20 with `next_offset`), ordering active, paused, and pending-approval schedules first, then spent one-time wakeups, newest first in each group, up to 120 rows (`offset` 0 to 120), with prompts truncated to 512 characters. Refused calls explain why in plain text (for example, out-of-range offset or finished turn). `propose_schedule` returns `next_run` formatted in Home Assistant's time zone (such as `Tuesday, November 24, 2026 at 6:50 PM CST`) and `timezone`, and Codex's rules tell it never to show times in UTC. Read the full proposed prompt on the page before approving.

A build-time flag, `SCHEDULED_RUNS` in `scheduling.py`, can turn all scheduling off; saved schedules stay in the database while it's off.

## Interaction logs for a bug report

Home Assistant's **Download diagnostics** button (**Settings** > **Devices & services** > **Codex** > three-dot menu) downloads anonymized interaction logs inside Home Assistant's standard diagnostics envelope along with system info (including time zone), component info, and the integration manifest. Review the whole file before sharing it; clicking the button doesn't upload anything. Administrators can also fetch the same worker data directly from `GET /diagnostics/export`.

The worker leaves out connection settings, accounts, task titles, prompts, answers, and raw tool output. Error descriptions and tool or model categories come from fixed allowlists. Numeric release strings are kept, ambiguous four-part address-like values are rejected, and unknown values stay `unknown`. A test ties the bundled CLI version to its Dockerfile pin.

**Interactions to keep** (`interactions_to_keep`, 10 to 100) on the app's Configuration tab sets how many interactions are stored. When left empty, it keeps the existing count (default **25** on a fresh install). The byte cap scales from 128 KiB at 10 to 1,280 KiB at 100. Completed interactions drop before running ones, including when you reduce the limit. Each record stores up to 48 events, 64 entity references, 32 file categories, and 64 operation/domain counters. Paths under `/homeassistant` are reduced to an allowlisted folder category and file extension. Entity IDs become HMAC-SHA256 references keyed with a random installation key stored privately (`0600`) and never exported. Each download adds a fresh unexported salt, so entity references match within one file while changing between downloads. Legacy unkeyed references are dropped on migration because the original IDs can't be recovered safely. Keep in mind that app backups include both the private key and the diagnostic store together; keyed references protect a store copied alone, not a backup containing both. The key, retention settings, and set-aside corrupt stores live outside the sandbox's writable folders, though a command or file edit you allow once runs outside the sandbox and could touch them. If the key is unsafe or unreadable, the worker logs recovery steps and keeps collecting other metadata without entity references; delete `/data/interaction-diagnostics.key` so the worker generates a new key (old and new entity references won't match).

Diagnostic writes batch every 8 metadata changes and flush on start, finish, and export. A sudden crash can lose the unflushed buffer; any unfinished record is closed on the next startup as **unknown (restart)** using the startup time (not guessing when the interrupted action ended). Only the current process's running records take priority over completed ones. Corrupt, overly deep, or malformed stores are moved aside privately with a content-free note and a fresh store starts (only the latest corrupt store is kept). Non-object rows are dropped and counted. Failures in diagnostic logging never block an action or stall the queue.

**Remote ChatGPT thread events aren't recorded.** Every export includes `remote ChatGPT threads: not recorded`; no remote connection, subscription, resume, attachment, or remote history reads are added. Only page chats and scheduled tasks are recorded through the worker lifecycle, along with worker-visible approval events. Ingress requests to `GET /diagnostics/export` require an administrator (the integration's worker token can still fetch it). Retention only changes via Configuration. If the worker is unreachable, the diagnostics section reports unavailable without leaking exception messages or connection addresses.

### Chat page and attachments

The chat page matches Home Assistant's light and dark theme colors when available, and otherwise follows your device appearance. A thin bar above the messages shows the chat title and its menu. Below the sidebar's **Codex** (ChatGPT sign-in), **GitHub**, and **Remote** (ChatGPT app connection) rows, each row shows a short status such as Ready, Off, or Not signed in, followed by the 5-hour and weekly quota bars, plan type, reset times, and **Settings**. Clicking **Codex**, **GitHub**, or **Remote** jumps directly to that section in **Settings** (**Manage remote connection** opens the ChatGPT app pairing window). A row needing your attention shows an amber dot; one that couldn't be read shows a red dot and Unavailable. The ChatGPT account section only asks you to sign in when needed. While signed in, it shows the sign-in method, plan, when OpenAI last accepted the sign-in, and weekly quota left (when known), plus **Sign out**, without displaying your account name or email.

When something needs attention, the Settings cog (and the conversations button on phones) turns into a warning icon:

- **Yellow** when an approval or schedule proposal is waiting.
- **Red** when ChatGPT isn't signed in or can't be read, when GitHub sign-in expired or was revoked, or when Remote is turned on and lost its connection (red overrides yellow). A disconnected or never-connected GitHub account and a turned-off Remote connection show no warning.
- **Dismiss the warning** under **Settings** hides current warnings until something new happens (like a new approval or a new sign-out), without dismissing the underlying item. Reloading the page brings dismissed warnings back. The ChatGPT sign-in warning can't be dismissed because chats can't run without it.

Screen readers announce the active warning on the Settings and conversations buttons. The page catches ChatGPT or GitHub sign-outs on the next status poll (within 5 minutes) and schedule proposals within 1 minute.

The integration's status only shows as a banner at the top of the chat when it needs you. While a task runs, **Stop** replaces the running indicator on that turn, and the send button queues messages even if you already have text or attachments in the composer. On phones, a slim top bar holds the conversations button, title, and chat menu, with the status rows at the bottom of the drawer. The composer stays pinned at the bottom with no hint line underneath; its bottom row holds the plus menu, **Permissions** button, model/reasoning chip, and send button (showing saved or default settings rather than placeholders).

Draft attachments stay in the browser until you click Send. See [Attaching images](#attaching-images) for upload limits, photo resizing, supported document types, and storage. Documents remain passive files: they are never executed or rendered in the page, and downloads use attachment disposition, no-sniff, and a sandboxed content policy. Codex receives their validated paths and can read them during that turn; PDF acceptance doesn't guarantee a specific PDF extraction tool. Archiving a chat hides it from recent chats without deleting its session or attachments, and you can restore it from **Archived chats** anytime.

### Permission modes

The **Permissions** button offers the three modes from the ChatGPT desktop app plus **Read only**. Each mode passes Codex's own settings when starting a turn; the app adds no extra rules of its own.

| Mode | Codex settings | A change that needs permission |
|---|---|---|
| Ask for approval | sandbox `workspace-write`, `approval_policy = "on-request"`, `approvals_reviewer = "user"` | Codex asks you |
| Approve for me | as Ask for approval, with `approvals_reviewer = "auto_review"` | Codex's reviewer allows or denies it; it doesn't ask you |
| Read only | sandbox `read-only`, `on-request`, `user` | Codex asks you |
| Full access | sandbox `danger-full-access`, `approval_policy = "never"` | runs without asking |

- The app's `codex_sandbox` option still caps **Ask for approval** and **Approve for me**: when `codex_sandbox` is `read-only`, those two modes also run in the `read-only` sandbox. **Full access** ignores `codex_sandbox` because an administrator confirmed its warning, and it still saves per-file backups in `/homeassistant` regardless of `codex_sandbox`.
- **Read only** restricts files and shell commands, not Home Assistant MCP tool calls. Device or service changes in a **Read only** chat still require you to allow Codex's permission request.
- In **Approve for me**, the chat prints each review ("Auto-review is checking a command", whether it allowed it, risk level, and reason). Codex's reviewer model also decides on locks and messages.
- **Full access** stays off until an administrator enables it in **Settings** > **Full access** and confirms the warning. While on, **Full access** appears in bold in the chat's Permissions menu and can be chosen for schedules. Turning it off reverts every chat set to **Full access** back to **Ask for approval** (a turn already running finishes in **Full access**, and the next turn uses **Ask for approval**). While **Full access** is on, a Remote Control thread in the ChatGPT app can also ask for it; because the worker doesn't see remote threads, such a thread can mix settings (like `"never"` approval with `workspace-write`), though never beyond **Full access** itself.
- New chats on the page start in whichever permission mode you picked last (saved in `/data` next to the last model so every browser shares it, even when an app option pins the model). **Full access** is never remembered for new chats: after using it, the next new chat goes back to the mode picked before it (or **Ask for approval** if none was saved or the saved file can't be read). Existing chats, scheduled runs, ChatGPT app threads, and Home Assistant actions or API calls that omit a mode don't use this remembered mode.
- Scheduled runs use the schedule's own mode ([Scheduled runs](#scheduled-runs)), falling back to **Ask for approval** if set to **Full access** while the Settings switch is off.
- Queued messages keep the permission mode sent with them. Camera and Plan mode aren't offered in this build.

Typing `/status` in the message box inserts a status table below the last message showing the model, reasoning level, Fast setting, permissions, context usage, plan, working folder, and instructions file.

Remote connection opens a separate view for Off, Starting, Ready, and Error states. Pairing uses two separate protocol fields: a manual code for typing, and an opaque code for the Continue in ChatGPT URL and QR code (never substituting the manual code into the URL). If only a manual code is available, the QR code holds that code and no app link is shown. The QR code always keeps a four-module quiet zone. Codes, URLs, and QR images are restricted to verified Ingress administrators; API tokens alone can't read them or start pairing. Local rendering tests don't enroll an account or hand off a live device.

**Settings** > **Workspace instructions** > **Workspace rules** opens a separate editor that reads `AGENTS.md` only when opened and writes only when you click **Save**. The **Add-on configuration** row at the bottom of **Settings** links to Home Assistant's Configuration tab (`/config/app/<slug>/config`) for app options; if Supervisor can't identify the app slug, it stays plain text telling you to open Configuration from Home Assistant settings.

### Checking Codex account access

You need a ChatGPT account with Codex access. The app can't confirm Codex entitlement passively: it warns when sign-in is missing or explicitly rejected, and a successful turn confirms access for that sign-in.

According to OpenAI's [availability page](https://help.openai.com/en/articles/11369540-using-codex-with-your-chatgpt-plan) (checked November 13, 2026), Codex is included across ChatGPT plans including Free and Go, subject to plan limits and workspace settings. Codex Cloud eligibility is separate from the local CLI used by this app.

The bundled CLI doesn't provide an entitlement boolean in `account/read`. Its rate-limit reader only reports usage eligibility (which can fail when allowance is exhausted) and turns backend failures into generic RPC errors, so a denied usage read doesn't prove the account lacks Codex access. The worker checks sign-in state on every status read and runs a passive refresh at startup and at least daily while idle (retrying every minute if busy; signing in also triggers the passive usage read to populate informational Status text). No model task is ever run just to check an account.

The Home Assistant sign-in Repair only appears when signed out or when Codex reports an explicit expired, reused, invalidated, or revoked token signal, and clears upon a new sign-in or successful task with the same credentials. Unknown states never raise the Repair. Passive checks recognize explicit revoked-token markers and pinned refresh-token expired/reused/invalidated codes and messages; generic HTTP 401/403 errors, quota exhaustion, network errors, and plan names don't mean missing access. Task failures use the same explicit rejection signals plus the observed revocation phrase `workspace routing discovery unauthorized (401)`; generic task HTTP failures don't raise the Repair. The chat page shows no confirmed/unconfirmed line and only prompts when you need to sign in.

Status exposes fixed usage-error messages with `rate_limits_error_category` (`unavailable`, `sign_in_rejected`, or `missing_window`), omitting raw upstream errors and failed-read excerpts (including older cached ones). A successful turn confirms access for the current sign-in; changing credentials clears that confirmation and cached plan info. The metadata cache stores no email address, token, or raw error.

Source: [account type at rust-v0.166.0](https://github.com/openai/codex/blob/6ff1e1ca3b30/codex-rs/app-server-protocol/src/protocol/v2/account.rs#L18-L38), [rate-limit errors](https://github.com/openai/codex/blob/6ff1e1ca3b30/codex-rs/app-server/src/request_processors/account_processor.rs#L1171-L1218), [usage eligibility](https://github.com/openai/codex/blob/6ff1e1ca3b30/codex-rs/backend-client/src/client/rate_limit_resets.rs#L34-L66), [refresh-code mapping](https://github.com/openai/codex/blob/6ff1e1ca3b30/codex-rs/login/src/auth/manager.rs#L1760-L1772), [plan labels](https://github.com/openai/codex/blob/6ff1e1ca3b30/codex-rs/protocol/src/account.rs#L10-L50), [task error enum](https://github.com/openai/codex/blob/6ff1e1ca3b30/codex-rs/protocol/src/protocol.rs#L2052-L2090), and [exact refresh messages](https://github.com/openai/codex/blob/6ff1e1ca3b30/codex-rs/login/src/auth/manager.rs#L224-L226). The daily reader never clears a remembered rejection; only a fresh sign-in or a successful matching turn does.

#### Sign-in expiry notices

The bundled Codex CLI provides no reliable expiration time for a ChatGPT sign-in. An access token's `exp` claim is only the expiry of a refreshable access token, not when the user must sign in again. At [rust-v0.166.0, `token_data.rs:157-161`](https://github.com/openai/codex/blob/6ff1e1ca3b30/codex-rs/login/src/token_data.rs#L157-L161), Codex reads `exp` and its [proactive refresh check](https://github.com/openai/codex/blob/6ff1e1ca3b30/codex-rs/login/src/auth/manager.rs#L3333-L3351) refreshes near that expiry; without a usable expiry, `last_refresh` schedules a refresh after 8 days using [refresh interval constants](https://github.com/openai/codex/blob/6ff1e1ca3b30/codex-rs/login/src/auth/manager.rs#L221-L222).

Neither the stored [token record](https://github.com/openai/codex/blob/6ff1e1ca3b30/codex-rs/login/src/token_data.rs#L10-L34), [auth record](https://github.com/openai/codex/blob/6ff1e1ca3b30/codex-rs/login/src/auth/storage.rs#L48-L61), nor [refresh response](https://github.com/openai/codex/blob/6ff1e1ca3b30/codex-rs/login/src/auth/manager.rs#L1786-L1791) exposes a refresh-token lifetime or sign-in deadline. A successful refresh [saves the renewed tokens](https://github.com/openai/codex/blob/6ff1e1ca3b30/codex-rs/login/src/auth/manager.rs#L3417-L3455), and expired, reused, or revoked grants are only discovered from a [refresh rejection](https://github.com/openai/codex/blob/6ff1e1ca3b30/codex-rs/login/src/auth/manager.rs#L1735-L1783).

Because no advance deadline exists, Status has no sign-in expiry timestamp, the integration offers no expiry sensor or guessed 72-hour/24-hour/6-hour warning tiers, and the app sends no advance-expiry push notification. It keeps the sign-in Repair described above without adding a credential-file reader, token decoder, or model task.
