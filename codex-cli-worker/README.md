# Codex for Home Assistant

Ask OpenAI's Codex, in a chat inside Home Assistant, to explain your setup or change its configuration. Codex reads
your configuration folder, edits it, checks the YAML it changed and tells you what it did. You stay in control: in
the **Ask for approval** and **Read only** modes, the chat asks you first when a step needs more access.

## Quick Start

1. Install and start this app, from the app repository `https://github.com/fatherdoctor/ha_codex`.
2. Choose **Open Web UI**, and turn on **Show in sidebar** on the app's page when the sidebar has no entry yet.
3. Sign in to ChatGPT in the page that opens.
4. Ask one question in **Read only**, and compare the answer with **Developer Tools** > **States**.

The chat works on its own; the Home Assistant integration is a later step that adds the entities, the `codex_cli.*`
actions and the notifications. The whole route, from the repository link to a first answer, is in the
[Documentation](DOCS.md#install-and-sign-in) tab, one click at a time.

<p><img src="https://raw.githubusercontent.com/fatherdoctor/ha_codex/main/screenshots/info-chats-light-desktop.png" alt="The New chat button and the list of saved conversations" width="200"> <img src="https://raw.githubusercontent.com/fatherdoctor/ha_codex/main/screenshots/info-usage-light-desktop.png" alt="The status rows, the quota bars and Settings at the foot of the sidebar" width="200"></p>

*The sidebar: your saved conversations, and below them the Codex and GitHub status, the quota left and **Settings**.*

![The end of an answer and the message box below it](https://raw.githubusercontent.com/fatherdoctor/ha_codex/main/screenshots/info-reply-light-desktop.png)

*The end of an answer and the message box, where you ask the next question.*

## Requirements

- Home Assistant OS or Supervised, version 2026.5 or later. An app needs one of the two.
- An architecture this app is published for: `amd64` and `aarch64`.
- A Home Assistant administrator account: only an administrator can install an app and answer a permission card.
- A ChatGPT account with Codex access. Your plan and workspace set the usage limits.
- Optional: a GitHub account, if you want Codex to work with a GitHub repository (see **GitHub** below).

## Features

- A chat with saved conversations, image attachments and four permission modes.
- Codex works with Home Assistant as the Claude Code add-on does: the key to Home Assistant (`SUPERVISOR_TOKEN`,
  `HA_TOKEN`) is in the environment of its commands, the Home Assistant MCP server comes first, and for the rest the
  shell with `ha`, `curl` and `ha-ws`. In **Ask for approval** each command that uses the key shows a card.
- Codex edits your configuration folder. In **Ask for approval** and **Read only**, it asks before a step that needs
  more access, and only an administrator can answer. In **Approve for me**, Codex's own reviewer answers instead, and
  **Full access** asks nothing.
- Codex checks changed YAML and saves the earlier copy of a file. Keep your own Home Assistant backups too.
- Codex can install, update, start, stop, restart and uninstall the apps (add-ons) of your Home Assistant. In
  **Ask for approval** and **Read only**, a card asks you before each of these; **Full access** asks nothing.
- The app keeps a local copy of the Home Assistant documentation, and can read state history and statistics.
- Scheduled runs: ask Codex to repeat a chat on a timetable. Codex can propose a schedule, but it stays off until an
  administrator approves it.
- Files that Codex makes for you, such as a report or an export, appear in the chat as a card you can download.
- Your usage of the ChatGPT account is shown in the chat's sidebar, so you can see how much is left.

## GitHub

You can connect a GitHub repository to the app. Codex can then fetch, pull, push and clone it for you, for example to
keep your configuration in version control. You connect it yourself, with a button in the app's **Settings**, and
you choose which repositories Codex may reach. In every permission mode except Full access, Codex cannot read your
GitHub sign-in: it asks the app to run git for it. The steps are in the [Documentation](DOCS.md) tab under
**Connect GitHub**.

## Setup

Put rules for your house in **Settings** > **Workspace instructions** (the app's `AGENTS.md`). Codex uses its defaults and your workspace instructions; the app bundles no house rules. It also sends its built-in instructions (folders, tools, logs, secrets and GitHub; shown above the editor, updated with the app), and your workspace instructions take priority over them. A new install that has no `AGENTS.md` gets a short starter file there once, which is yours to change or delete.
The other options are on the app's **Configuration** tab. More: [Documentation](DOCS.md).

## Using ChatGPT for Home Assistant

Describe what you want in plain words, such as "Turn the porch light on at sunset." Codex shows what it changed. In
**Ask for approval** and **Read only**, a permission card appears when it needs more access: read it, then choose
**Allow once** or **Deny**.

Some other things to try:

- "Why did the hallway light turn on at 3 a.m.?" Codex reads the automations and the history and explains.
- "Add a notification when the garage door stays open for ten minutes." Codex writes the automation, checks it and
  shows you the change.
- Attach a photo of a dashboard you like and ask Codex to build something similar.

## Staying safe

- Keep your own Home Assistant backups. The app's saved copies of changed files are a safety net, not a replacement.
- Read each permission card before you allow it. The card shows the full command or change.
- Full access has no sandbox and no questions, so it is off until an administrator turns it on.

## Get help

Open the app's **Log** tab and [open an issue](https://github.com/fatherdoctor/ha_codex/issues/new/choose); the
[Documentation](DOCS.md) tab says what to include and what to remove first.
