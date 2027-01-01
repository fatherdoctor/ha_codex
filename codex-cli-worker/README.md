# Codex for Home Assistant

Ask OpenAI's Codex, in a chat right inside Home Assistant, to explain your setup or change its configuration. Codex reads your files, makes edits, checks the YAML it changed, and tells you what it did. You stay in control: in **Ask for approval** and **Read only**, the chat asks you before any step that needs extra access.

## Quick Start

1. Add `https://github.com/fatherdoctor/ha_codex` to your Home Assistant app repositories, then install and start this app.
2. Turn on **Show in sidebar** if you want it in your sidebar — **Open Web UI** leaves this page — then choose **Open Web UI**.
3. Sign in to ChatGPT on the page that opens.
4. Switch to **Read only** and ask: "List my lights and switches and show which ones are on. Change nothing."

The chat works on its own; the Home Assistant integration is optional and adds entities, `codex_cli.*` actions, and notifications. You can walk through every click in the [Documentation](DOCS.md#install-and-sign-in) tab.

<p><img src="https://raw.githubusercontent.com/fatherdoctor/ha_codex/v0.8.0-beta.3/screenshots/info-chats-light-desktop.png" alt="The New chat button and the list of saved conversations" width="200"> <img src="https://raw.githubusercontent.com/fatherdoctor/ha_codex/v0.8.0-beta.3/screenshots/info-usage-light-desktop.png" alt="The status rows, the quota bars and Settings at the foot of the sidebar" width="200"></p>

*The sidebar: saved conversations, plus Codex and GitHub status, remaining quota, and **Settings** at the bottom.*

![The end of an answer and the message box below it](https://raw.githubusercontent.com/fatherdoctor/ha_codex/v0.8.0-beta.3/screenshots/info-reply-light-desktop.png)

*The end of an answer and the message box where you ask your next question.*

## Requirements

- Home Assistant OS or Supervised, version 2026.5 or later.
- `amd64` or `aarch64` hardware.
- A Home Assistant administrator account (needed to install apps and answer permission cards).
- A ChatGPT account with Codex access (your plan and workspace set usage limits).
- Optional: a GitHub account if you want Codex to work with a GitHub repository (see **GitHub** below).

## Features

- A chat page with saved conversations, pictures and files, and four permission modes.
- Home Assistant access through the app's own keys (`SUPERVISOR_TOKEN` and `HA_TOKEN`), using Home Assistant tools and shell commands (`ha`, `curl`, `ha-ws`). In **Ask for approval**, any Home Assistant write or shell command using those keys shows a card first.
- Edits files in your configuration folder. In **Ask for approval** and **Read only**, it asks an administrator before any step that needs more access. In **Approve for me**, Codex's own reviewer decides; **Full access** asks nothing.
- Checks YAML changes and keeps a copy of files before editing them (still keep your own Home Assistant backups).
- Can install, update, start, stop, restart, and uninstall Home Assistant apps. In **Ask for approval** and **Read only**, a card asks you first; **Full access** asks nothing.
- Keeps a local copy of the Home Assistant documentation, and can read state history and statistics.
- Scheduled runs: repeat a chat on a timetable. Codex can propose a schedule, which stays off until an administrator approves it.
- Downloadable files: reports or exports Codex creates appear in the chat as a download card.
- Usage tracker: see your remaining ChatGPT quota in the chat sidebar.

## GitHub

You can connect a GitHub repository in the app's **Settings** so Codex can fetch, pull, push, and clone it (for example, to keep your configuration in version control). You choose which repositories Codex can reach. Except in **Full access**, Codex never sees your GitHub sign-in; it asks the app to run git for it. See **Connect GitHub** on the [Documentation](DOCS.md) tab.

## Setup

Put rules for your home in **Settings** > **Workspace instructions** (the app's `AGENTS.md`). Codex uses its defaults and your workspace instructions; the app bundles no house rules. It also sends built-in instructions for folders, tools, logs, secrets, and GitHub (shown above the editor and updated with the app), and your workspace instructions take priority. A new install that has no `AGENTS.md` gets a short starter file there once, which you can edit or delete.

Other options live on the app's **Configuration** tab. See [Documentation](DOCS.md) for details.

## Using ChatGPT for Home Assistant

Describe what you want in plain words, like "Turn the porch light on at sunset." Codex shows what it changed. In **Ask for approval** and **Read only**, a permission card pops up when it needs more access: read it, then choose **Allow once** or **Deny**.

Other things to try:

- "Why did the hallway light turn on at 3 a.m.?" Codex checks your automations and history and explains.
- "Add a notification when the garage door stays open for ten minutes." Codex writes the automation, checks it, and shows you the edit.
- Attach a photo of a dashboard you like and ask Codex to build something similar.

## Staying safe

- Keep your own Home Assistant backups. The app's saved file copies are a safety net, not a replacement.
- Read every permission card before you allow it; the card shows the full command or edit.
- **Full access** has no sandbox and asks no questions, so it stays off until an administrator turns it on.

## Get help

Open the app's **Log** tab and [open an issue](https://github.com/fatherdoctor/ha_codex/issues/new/choose); see [Documentation](DOCS.md) for what to include and what to remove first.
