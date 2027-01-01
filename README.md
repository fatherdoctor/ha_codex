<p align="center"><img src="brand/courtyard/logo.svg" alt="Codex for Home Assistant" width="320"></p>

# Codex for Home Assistant

[![License][license-badge]][license-url]

Ask OpenAI's Codex in plain English to explain your Home Assistant setup or change its files. You talk to it in a chat page right inside Home Assistant. By default, Codex can edit your configuration files on its own. For anything bigger, like restarting Home Assistant or installing an app, it asks you first. It's for whoever looks after Home Assistant at your place and would rather not write every automation by hand.

**Status: pre-release.** No version is marked stable yet, so try it on a test Home Assistant before putting it on the one that runs your home.

## What it does

- A chat page inside Home Assistant with saved conversations, running in a sandbox. Two chats can run at once, and extra messages wait in a queue.
- Help to [build an automation or add a device](codex-cli-worker/DOCS.md#build-an-automation-or-add-a-device).
- [Slash commands](codex-cli-worker/DOCS.md#slash-commands) in the message box, like `/compact` to shorten a long chat, and [your own skills](codex-cli-worker/DOCS.md#skills) stored in a backed-up folder.
- [Pictures](codex-cli-worker/DOCS.md#pictures): attach an image, ask Codex to make one, or have it crop, resize, or convert one.
- Your choice of [working folder](codex-cli-worker/DOCS.md#your-files), plus an optional admin-only [terminal](codex-cli-worker/DOCS.md#terminal-advanced) with the Codex command line (off by default).
- In **Ask for approval** (the default), Codex can edit files in `/homeassistant`, `/share`, `/media`, and the app's `/addon_config` folder (`AGENTS.md`). It asks an administrator before using the network, changing a device or dashboard, or writing anywhere else. Other [permission modes](#permission-modes) let you allow less or more.
- Home Assistant access through the app's own keys (`SUPERVISOR_TOKEN` and `HA_TOKEN`), using Home Assistant tools and shell commands (`ha`, `curl`, `ha-ws`). In Ask for approval, any Home Assistant write or shell command using those keys asks you first ([How Codex works with Home Assistant](codex-cli-worker/DOCS.md#how-codex-works-with-home-assistant)).
- Codex is asked to save a copy of each file before editing it and list those copies in the chat. A copy can be missed, and `secrets.yaml` and `.storage` (dashboards included) are never copied, so keep your own Home Assistant backups ([Backups](docs/app-reference.md#backups)).
- Codex checks its YAML edits, though bigger changes need Home Assistant's full configuration check; the app doesn't run an extra check on its own ([Validation](docs/app-reference.md#validation)).
- Codex only updates when you update this app, and its new features don't switch on by themselves.

## Quick start

1. Add `https://github.com/fatherdoctor/ha_codex` under **Settings** > **Apps** > **Install app** > menu > **Repositories**.
2. Install and start **Codex for Home Assistant**.
3. Turn on **Show in sidebar** on the app page if you want it in your sidebar, then choose **Open Web UI** and [sign in](#sign-in).
4. Switch to **Read only** and ask one question.
5. Only then, if you want entities and actions: restart Home Assistant once when the notification asks, and add **Discovered: Codex for Home Assistant** under **Settings** > **Devices & services**. The chat works without the integration.

Start with the app in step 1. The Marketplace and HACS only have the integration, which does nothing without the app. See [Installation](#installation) for details, or [If a download is missing](#if-a-download-is-missing) if something won't download.

## Contents

- [Installation](#installation)
- [Updating](#updating)
- [Uninstalling](#uninstalling)
- [An example, step by step](#an-example-step-by-step)
- [Permission modes](#permission-modes)
- [Safety](#safety)
- [Sign-in](#sign-in)
- [Scheduled runs](#scheduled-runs)
- [Using it from Assist and automations](#using-it-from-assist-and-automations)
- [Troubleshooting](#troubleshooting)
- [Versions](#versions)
- [Auditing](#auditing)
- [Reporting a problem and testing](#reporting-a-problem-and-testing)
- [Credit](#credit)
- [Contributing](#contributing)
- [License](#license)

## Installation

You need Home Assistant OS or Supervised (version 2026.5 or later) and a ChatGPT account with Codex access. As of November 13, 2026, OpenAI includes Codex on ChatGPT plans, including Free and Go, with varying limits and workspace rules; see [OpenAI's availability page](https://help.openai.com/en/articles/11369540-using-codex-with-your-chatgpt-plan).

1. **Add the app repository:** Open **Settings** > **Apps** > **Install app** > menu (top right) > **Repositories** and add `https://github.com/fatherdoctor/ha_codex`.
2. **Install and start the app:** Install **Codex for Home Assistant**, check its options, and start it. On startup, it copies the matching integration into `/homeassistant/custom_components/codex_cli`.
3. **Sign in:** Choose **Open Web UI** on the app page (turn on **Show in sidebar** there too if you want it in your sidebar), follow [Sign-in](#sign-in), and ask one question in **Read only**.
4. **Restart Home Assistant:** When a notification asks, go to **Settings** > **System** and restart once.
5. **Add the integration:** Go to **Settings** > **Devices & services**, find **Discovered: Codex for Home Assistant**, and choose **Add**. It finds the app automatically, with no address or token to type. If you don't see it, choose **Add integration** > **Codex for Home Assistant**.

The chat works even without the integration. Adding the integration gives you entities, `codex_cli.*` actions, repairs, and notification buttons. The web page only opens through Home Assistant Ingress, so the app opens no port on your network.

**Installing the integration yourself:** Turn off the app option **Install the integration** (`install_integration`) first, then pick one of these and restart Home Assistant:

- Home Assistant 2026.11 or later: add `https://github.com/fatherdoctor/ha_codex` in the **Marketplace** as a custom repository (category **Integration**) and install **Codex for Home Assistant**. The Marketplace doesn't list apps, so still install the app from **Settings** > **Apps**.
- Older releases: add the same custom repository in HACS under **Integration**.
- Manual copy: copy `custom_components/codex_cli` to `/config/custom_components/codex_cli` (`/config` is the folder the app calls `/homeassistant`).

The app never overwrites an integration folder it didn't install or that was edited after install, and notifies you once if it leaves yours alone.

### If a download is missing

App images (`amd64` and `aarch64`) live at `ghcr.io/fatherdoctor/codex-cli-worker`. The app's own integration install (steps 2, 4 and 5) needs nothing else.

- If the app won't install or update, that version's image isn't published yet. Wait and try again, or [report it](#reporting-a-problem-and-testing).
- If Marketplace or HACS can't download the integration, that version may have an app image without a GitHub release holding `codex_cli.zip`. Let the app install the integration for you, or copy the folder manually.

Every app option is listed in [docs/app-reference.md](docs/app-reference.md).

Put rules for your home in the app's `AGENTS.md`, stored in `/addon_config` (not `/homeassistant`) and editable in the chat under **Settings** > **Workspace instructions** > **Workspace rules**. Codex uses its defaults and your workspace instructions; the app bundles no house rules. It also sends built-in instructions for folders, tools, logs, secrets, and GitHub (shown above the editor and updated with the app), and your workspace instructions take priority. A new install that has no `AGENTS.md` gets a short starter file there once, which you can edit or delete.

## Updating

The app and integration share the same version number. Update the app under **Settings** > **Apps**. Next time it starts, it updates the integration it installed and asks you to restart Home Assistant. If you installed the integration yourself, update it the same way so the versions match. Let Home Assistant back up the app before updating.

For how releases are tested and how to roll back, see [docs/updates-and-rollback.md](docs/updates-and-rollback.md).

## Uninstalling

1. Under **Settings** > **Devices & services** > **Codex for Home Assistant**, delete the **Codex** entry.
2. Uninstall **Codex for Home Assistant** under **Settings** > **Apps**.
3. Remove the integration by deleting `/config/custom_components/codex_cli` (or removing **Codex for Home Assistant** from Marketplace or HACS), then restart Home Assistant.

Uninstalling the app also removes its chats and logs in `/data/codex_tasks`.

## An example, step by step

You ask: "Turn the porch light on at sunset and off at 11 pm."

```mermaid
flowchart LR
    A[You write in the chat] --> B[Codex looks up the porch light]
    B --> C[Codex edits automations.yaml]
    C --> D[Card to check and reload]
    D -- Allow once --> E[Check runs and automation reloads]
    D -- Deny --> F[Step is skipped and Codex tells you]
    E --> G[Codex reports the result]
```

Here's what happens in **Ask for approval** (the default mode):

1. Codex looks up the porch light in Home Assistant and asks you if more than one entity matches.
2. Codex keeps a copy of `automations.yaml` and writes the new automation there. Editing files in your configuration folder needs no permission card.
3. Codex asks before running a command to check the automation, reload it, and read it back. Choose **Allow once** to run it, or **Deny** to skip it.
4. If you don't like the result, ask Codex to undo it. It puts the earlier copy back, then checks and reloads.

Before changing any file, Codex is asked to save a copy first and list it in the chat. For a new `!include` or a YAML file other than `automations.yaml`, `scripts.yaml`, and `scenes.yaml`, Codex is told to run `ha core check`. The app doesn't run a check on its own afterward.

You can see screenshots of these screens in [screenshots/SCREENSHOTS.md](screenshots/SCREENSHOTS.md).

## Permission modes

Each chat uses one of four permission modes:

| Mode | What Codex can do without asking |
|---|---|
| Ask for approval | Edit files in your configuration folder, `/share`, `/media`, and the app's `/addon_config` folder. Asks before network commands, Home Assistant tool writes, or writing anywhere else. |
| Approve for me | Same as Ask for approval, except Codex's own reviewer answers requests instead of you. |
| Read only | Read files. Asks before any edit, Home Assistant write, or network command. |
| Full access | Everything, with no sandbox and no questions. Off until an administrator turns it on in Settings. |

When Codex asks permission, you see a **Permission needed** card showing the full command or file edit with **Allow once** and **Deny** buttons (only a Home Assistant administrator can answer). Commands and file edits also show **Allow for this chat**, which lets Codex repeat that exact command or edit those same files without asking again until the chat pauses or the app restarts.

When a tool asks a question, you see a card with fields or a link. Only an administrator can answer, and your answer stays in the chat. Forms that ask for a date, email address, web address, or more than one choice from a list are declined automatically.

## Safety

Codex's permission modes and sandbox are what protect your setup. The app adds no command filter of its own.

- **The sandbox:** Commands run in isolation that hides the app's private settings and tokens. It hides nothing in `/homeassistant`, so use `AGENTS.md` to tell Codex what to do with `secrets.yaml` and `.storage`.
- **Complete cards:** If a command or edit is too big, incomplete, or has hidden text, **Allow once** is disabled, so you can only deny it.
- **Separate terminal:** Off by default, admin-only, no sandbox, and no permission cards.
- **Locked policy:** The allowed modes come from inside the app image, so options and chats can't loosen them.

What those safeguards don't cover:

- **Read every permission card before you allow it.** Nothing guarantees an action is safe or reversible.
- An allowed command runs outside the sandbox with the app's file and network access, so it can read private files or change app settings.
- The app doesn't inspect what Codex writes in `/homeassistant`. An edit can add a shell command that Home Assistant runs later, so review changes before reloading or restarting.
- Saved file copies depend on Codex following instructions, and `secrets.yaml` and `.storage` are never copied. Keep your own Home Assistant backups.

The app uses no host networking and no Docker access, and keeps AppArmor on. Your `/homeassistant` folder is writable so Codex can edit your config, and when you allow it, Codex can also install, update, start, stop, restart, and uninstall Home Assistant apps ([Managing apps](docs/app-reference.md#managing-apps-add-ons)). More details: [Security Model](docs/app-reference.md#security-model), [Sandbox](docs/app-reference.md#sandbox), and [Backups](docs/app-reference.md#backups).

## Sign-in

Codex uses your ChatGPT account.

1. In ChatGPT, open **Settings** > **Security** and turn on **Enable device code authorization for Codex**. In a managed workspace, an administrator may need to allow device-code sign-in; see [Codex Sign-In](docs/app-reference.md#codex-sign-in).
2. On a first install, the sign-in steps show by themselves after **Open Web UI**. Later, open **Settings**, go to **Accounts and connections** > **ChatGPT account**, and choose **Sign in**.
3. Open the link or scan the QR code (on a phone, tap **Show a QR code**), and enter the one-time code. A timer shows how long the code stays valid; if it expires, choose **Get a new code**.

If your sign-in is missing, expired, or rejected, a banner appears above the chat, Home Assistant shows a repair, and the **Signed in** sensor turns off. Signing back in clears all three. Codex doesn't report when a sign-in will expire, so there's no countdown. You can sign out anytime under **Settings** > **Sign out**.

## Scheduled runs

Open a chat's menu (**⋯**) and choose **Schedule**. Enter what it should do and pick **Every day**, **Weekdays**, **Every week**, or **Once** with a time in your Home Assistant time zone. Under **More options**, you can also set a custom name, model, **Every N minutes**, **Every N hours**, or a **Cron line**. Each run continues that chat (or opens a new one each time if you choose **A new chat each run**). **Settings** > **Scheduled runs** lists every schedule.

- Schedules you save are approved right away. Repeating schedules that Codex proposes stay off until an administrator reads the full prompt and approves them. A one-time wakeup that Codex proposes runs once without approval in that same chat.
- Nobody is watching a scheduled run, so any step needing permission is refused right away. The run finishes what it can and shows the refused step with **Do it now**. For jobs that make changes unattended, see [Unattended jobs](docs/unattended-jobs.md).
- Limits: 100 approved schedules, 24 runs per schedule per day, and 64 scheduled runs total per day (in Home Assistant's time zone).

Details: [Scheduled runs](docs/app-reference.md#scheduled-runs).

## Using it from Assist and automations

The integration adds actions for scripts, automations, and Assist:

| Action | What it does |
|---|---|
| `codex_cli.start_task` | Start a Codex task with a prompt. |
| `codex_cli.reply_task` | Answer a task waiting for input. |
| `codex_cli.continue_task` | Continue a saved conversation. |
| `codex_cli.get_task`, `codex_cli.list_tasks` | Read one task or list tasks. |
| `codex_cli.cancel_task` | Stop a task. |
| `codex_cli.start_login`, `codex_cli.logout`, `codex_cli.get_login_status` | Manage ChatGPT sign-in. |

Only an administrator can call these actions directly, and automations or scripts started by a non-admin are refused. Automations triggered on their own have no user, so they can run while nobody is home. Tasks started this way still use normal permission cards, which the integration can't answer. A notification only shows while a chat waits for your answer and clears once you reply; finished or failed runs don't notify, except an OpenAI safety filter block, which stays until you dismiss it. On the app's **Configuration** tab, turn on **Show unused optional configuration options** and set **Notification service** (`notify_service`) for phone pushes, or leave it blank for persistent notifications.

The `codex_cli_task_result` event carries task results for automations. See the [integration README](custom_components/codex_cli/README.md) for all entities, actions, output fields, and an Assist example, or [examples/scripts.yaml](examples/scripts.yaml) for a starter Assist script.

## Troubleshooting

| What you see | What to do |
|---|---|
| Top banner says the integration is missing, old, or not connected | Restart Home Assistant if a notification asks, then add **Codex for Home Assistant** under **Devices & services**. If you installed it manually, update it to match the app's version. |
| A banner offers **Sign in** | Your sign-in is missing, expired, or rejected. Sign in again. |
| A request waits and nothing happens | A permission card is waiting. Open the chat and answer it. |
| **Connection lost. Reconnecting…** | The page can't reach the app. Card buttons stay disabled until it reconnects, then the banner clears. See [When the connection is lost](codex-cli-worker/DOCS.md#when-the-connection-is-lost). |
| A task stops after 10 minutes with no output | The stall limit (`task_stall_seconds`) stopped a quiet command. Raise the limit in app options. |
| A task fails immediately with a sandbox error | Your host may not allow the sandbox. See [the sandbox test steps](codex-cli-worker/SANDBOX_TESTING.md). |
| An answer is wrong or an edit broke something | Restore the saved file copy listed in the chat, or restore a Home Assistant backup. |

## Versions

Versions have three numbers, like `0.3.6`. The first two (`0.1.81.1` and `0.1.81.2`) had four: the number from the
original project ([Credit](#credit)), plus one more.

| Version | Changes |
|---|---|
| 0.8.0-beta.2 | A test build of 0.8: the answer appears word by word, you can edit a sent message, Codex connects again when the shared connection stops answering, and many repairs. |
| 0.8.0-beta.1 | A test build of 0.8: messages from your phone show up on the Codex page, a sensor for the disk space, questions in Full access, Codex 0.180.0, and many repairs. |
| 0.7.0 | Remote Control is back (off until an administrator turns it on, with **Take back** when your phone holds a chat); Codex can restart Home Assistant, manage apps, and read logs, with permission cards for Home Assistant commands; two chats at once, slash commands, your own skills, choosing a working folder, picture editing, and an optional terminal; question cards with buttons; fewer "Go ahead" questions; drafts stay after a reload; connection-lost notice, unread dots, and Stop ends helper tasks; faster edits to a single automation, script, or scene. Turn on the backup option in the update window, and restart Home Assistant once after updating. |
| 0.6.0 | Codex 0.179.0 with GPT-6.3 Astra and GPT-6.2 Astra; one panel for the model and Fast mode; **Allow for this chat** on permission cards; typeset math and a **Copy** button on code blocks; larger text on phones and tablets; simpler three-step scheduling, and scheduled runs don't stop to wait for permission; GitHub setup in three steps. Turn on the backup option in the update window, and restart Home Assistant once after updating. |
| 0.5.1 | Codex starts in `/media/.agents/codex` instead of `/config`; calendar and weather data come from Home Assistant actions; Codex goes through the app instead of calling Home Assistant's address directly (except when using the Home Assistant access token option); settings updates. |
| 0.5.0 | Four permission modes named like the ChatGPT desktop app; your account's default model and a model picker; downloadable files; schedules that continue their chat; Home Assistant MCP tools on by default; chats saved in the app's private folder and cleaned up after a set time; answers start with the result, with work steps tucked away. Remote Control is paused. |
| 0.3.6 | Protection comes from Codex's own permission modes and sandbox instead of extra app command checks; four permission modes, with Full access off until an administrator turns it on; notifications show only while a chat waits for you. |
| 0.3.0 (unreleased) | GitHub sign-in on the page (device sign-in, clone and link under `/share` or `/config`, push checks, and a repair notice when access changes); the app installs and updates its own integration (one install and one restart); setting up the discovered integration asks you to confirm. |
| 0.1.81.2 (unreleased) | Protected permission policy built into the image (no full-access mode until 0.3.6); no bundled house rules, using your own workspace instructions instead; only Home Assistant administrators can answer permission cards or run integration actions; a permission-prompt sensor. |
| 0.1.81.1 (unreleased) | First release of this fork, with Codex CLI 0.166.0 verified and locked against self-updates, a locked base image, and repository links and maintainer info. |

See the latest notes in the [changelog](codex-cli-worker/CHANGELOG.md), or view earlier versions on the [releases page](https://github.com/fatherdoctor/ha_codex/releases).

## Auditing

[AUDITING.md](AUDITING.md) maps each protection to the code that enforces it and the tests that verify it.

## Reporting a problem and testing

This is a pre-release. Install it on a test Home Assistant first, not on the one running your home.

To report a problem, use the [bug report form](https://github.com/fatherdoctor/ha_codex/issues/new?template=bug_report.yml). Include the app, integration, and Home Assistant versions, steps to reproduce, app log lines around that time, and integration diagnostics. Strip tokens, device codes, private URLs, and personal config before posting; see [Reporting a bug](docs/app-reference.md#reporting-a-bug).

There is no public beta. Each version is tested on a Home Assistant OS test machine before release. To report a security issue, use **Report a vulnerability** on the Security tab (see [SECURITY.md](SECURITY.md)).

## Credit

This project is a fork of [moryoav/home-assistant-codex](https://github.com/moryoav/home-assistant-codex) by Yoav Mor (MIT). It started from release 0.1.81 and has its own versions and code since then.

It isn't affiliated with OpenAI or Home Assistant.

## Contributing

Issues and pull requests are welcome. See [CONTRIBUTING.md](CONTRIBUTING.md).

## License

MIT: [LICENSE](LICENSE). Copyright Yoav Mor and The Backshop.

[license-badge]: https://img.shields.io/github/license/fatherdoctor/ha_codex
[license-url]: LICENSE
