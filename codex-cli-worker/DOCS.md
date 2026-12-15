# Codex for Home Assistant

Ask Codex, in a chat inside Home Assistant, to explain your setup or change its configuration. Detail lives in
[the app reference](https://github.com/fatherdoctor/ha_codex/blob/main/docs/app-reference.md).

## Install and sign in

1. Add `https://github.com/fatherdoctor/ha_codex` under **Settings** > **Apps** > **Install app** > menu >
   **Repositories**, then install and start this app.
2. Restart Home Assistant when the notification asks, then add **Discovered: Codex** under **Settings** >
   **Devices & services**.
3. Open the chat with **Open Web UI**. In ChatGPT, turn on **Enable device code authorization for Codex**
   (**Settings** > **Security**). In the chat, choose **Settings** > **Sign in**, open the link and enter the
   one-time code.

More: [Codex sign-in](https://github.com/fatherdoctor/ha_codex/blob/main/docs/app-reference.md#codex-sign-in).

## Connect GitHub

This step is optional. Connect GitHub when you want Codex to fetch, pull, push or clone a repository for you, for
example to keep your configuration in version control. Connecting and choosing a repository use buttons in the app.
Never type a token or a code into the chat; ordinary requests, such as "clone my repository", can go in the chat.

Before you start:

- You need a GitHub account and a **private** repository for your configuration. To make them, see GitHub's guides
  [Creating an account on GitHub](https://docs.github.com/en/get-started/start-your-journey/creating-an-account-on-github)
  and [Create a repo](https://docs.github.com/en/repositories/creating-and-managing-repositories/quickstart-for-repositories).
- Sign in to Home Assistant as an administrator. Open the chat with **Open Web UI** on this app's page. The buttons
  below are in the chat's **Settings**, not in Home Assistant's Settings or GitHub's.
- You do not register an App or enter a Client ID. The built-in **Codex for Home Assistant** GitHub App does this.

Connect:

1. Open the [App's page](https://github.com/apps/codex-for-home-assistant) on GitHub and choose **Install**. Choose
   your account, then **Only select repositories**, and pick only the repository you made. Do not choose **All
   repositories**. Come back to the chat afterward. You can change the set later on GitHub. The App asks for
   Contents read and write, and GitHub adds Metadata read.
2. In the chat, choose **Settings** > **Accounts and connections** > **GitHub**, then **Connect GitHub**. The card
   shows a code in large letters and a link to `github.com/login/device`.
3. Open the link, type the code and approve the App. The card checks every few seconds and shows your account and
   the repositories it reaches as soon as GitHub confirms. The code works for 15 minutes. After that, choose
   **Connect GitHub** again for a new one. If the card says to install the App, do step 1 first.
4. Check that the card lists your repository. This shows only that GitHub lets the app see it. It does not copy
   files or test a push, so setup is not complete yet. Continue with **Clone** or **Link** below.

Use a token instead (only if your organization does not allow the App):

1. On github.com, choose **Settings** > **Developer settings** > **Fine-grained tokens** > **Generate new token**.
2. Set **Resource owner** to the account that owns the repository. Under **Repository access**, choose **Only select
   repositories** and pick **one**. Under **Permissions**, set **Contents** to **Read and write**. GitHub adds
   **Metadata: Read** by itself. Set an expiry of 90 days or less. Choose **Generate token** and copy it.
3. In the chat, choose **Use a token instead**. Paste the token. Type the repository as `owner/repository`, for
   example `myname/home-config`. Choose **Use this token**. The page clears the field and never shows the token again.
4. Check that the card lists your repository, then continue as above.

Put the repository on this box, under **Repositories on this box** on the same card:

- **Clone** copies a connected repository to `/share/<repository>`. Select the repository and keep the folder name
  the page suggests. The card shows a message when the copy is done. The copy does not keep your live configuration in sync by itself.
- **Link** is for a folder that is already a git repository under `/share` or `/config`. It changes where that
  folder's `origin` sends its changes, so check the destination first. It does not turn an ordinary folder into a
  repository and does not upload its files. If you only have a normal folder, use **Clone** instead.

What to know:

- The app keeps the sign-in in its own private storage. In every permission mode except Full access, Codex cannot
  read the sign-in: it asks the app to run git for it. Full access runs Codex with no sandbox, so a command there
  can read the app's private storage, the sign-in included.
- GitHub refuses a push that changes `.github/workflows/` with this access. Change workflow files on GitHub or on
  another computer.
- If the app refuses a push, stop and read the reason it gives. Do not look for a way around it.
- **Sign out** (on the GitHub card) only makes this app forget the sign-in. To revoke it, use the link the card shows on GitHub.
- A restore from a Home Assistant backup does not bring the sign-in back. If you used the App, choose **Connect
  GitHub** again; install the App first if GitHub no longer has it. If you used a token, make a new token as above
  and choose **Use a token instead**. Then check that the card lists your repository.

When the sign-in needs attention (expired, revoked, changed access, or cannot be checked), the app sends one
notification, or a persistent notification when no notify service is set, Home Assistant shows a repair, and the
chat shows a banner. A recovery clears them. The card names the next step: **Connect GitHub** for the App, a new token
for a token, or restoring the repository selection on GitHub. If GitHub could not be reached, wait for the hourly
check. Choose **Accept this access** only when you meant to change the repositories; it is
not a way to dismiss a warning. For phone alerts, see the app reference. More:
[GitHub sign-in](https://github.com/fatherdoctor/ha_codex/blob/main/docs/app-reference.md#github-sign-in).

### GitHub connected sensor

The **GitHub connected** binary sensor is on when the worker reports `ok`. It is off when the connection needs
attention or is disconnected. The `state`, `account`, and `repository_count` attributes show the worker's access
state, the account login, and the number of accessible repositories. If an older worker does not report GitHub
status, the sensor is off and its `state` is `unknown`. The sensor is unavailable when the integration cannot poll
the worker.

This example adds a notice in Home Assistant when the sensor changes from on to off. Replace the example entity ID
with the sensor's ID from your Codex device. Dismiss the notice in Home Assistant when you finish.

```yaml
alias: GitHub connection needs attention
triggers:
  - trigger: state
    entity_id: binary_sensor.codex_github_connected
    from: "on"
    to: "off"
actions:
  - action: persistent_notification.create
    data:
      notification_id: codex_github_connection
      title: GitHub connection needs attention
      message: Open the GitHub card in Codex settings to check the sign-in.
mode: single
```

## Permission modes

Each chat uses one of four modes. Pick it with the **Permissions** button.

| Mode | What happens |
|---|---|
| Ask for approval | Codex edits files in your configuration folder. It asks you before anything that needs more access. |
| Approve for me | Like Ask for approval, but Codex's own reviewer answers the requests instead of you. |
| Read only | Codex reads files. Any change asks you first. |
| Full access | No sandbox and no questions. Off until an administrator turns it on in **Settings**. |

You can change the mode in the middle of a chat. The next message runs in the new mode, and Codex is told of the change.

A request shows a card with the full command or change and two buttons, **Allow once** and **Deny**. Only a Home
Assistant administrator can answer. Read each card before you allow it.
More: [Sandbox](https://github.com/fatherdoctor/ha_codex/blob/main/docs/app-reference.md#sandbox).

## Your files

- Your Home Assistant configuration is at `/config`, and `/share` is shared with other apps.
- Codex starts each chat in its working folder, `/media/.agents/codex`, for its notes and drafts. It may write in
  `/config`, `/share`, `/media` and `/addon_config` (the app's own folder) without a request. The automatic backup
  leaves `/media` out unless you include it.
- Rules for your house go in **Settings** > **Workspace instructions**, the app's `AGENTS.md`. A new install gets a
  short starter file once. It is yours to change or delete.
- Chats and the files you attach to a message (PNG, JPEG, GIF or WebP) stay in the app's private storage, not in
  `/config`. Attachments are removed after 7 days or with the chat.
- Keep your own Home Assistant backups. The app's saved copies of changed files can be missing, and `secrets.yaml`
  and `.storage` are never copied. Codex can read and change both, like the rest of `/config`; the starter
  `AGENTS.md` tells it when to leave them alone.

More: [Backups](https://github.com/fatherdoctor/ha_codex/blob/main/docs/app-reference.md#backups).

## Scheduled runs

A scheduled run sends a chat's message again on a timetable, such as every morning at 7. Open a chat's menu and choose
**Schedule**, pick **Hourly**, **Daily**, **Weekly** or **Custom**, and choose **Create schedule**. Each run is the
next message in that chat, so Codex remembers everything said before. If the chat was deleted or archived, or Codex
cannot resume it, the run starts a new chat.

- Codex can **propose** a schedule, but a proposal stays off until an administrator approves it under **Settings** >
  **Scheduled runs**.
- A scheduled run still asks before a step that needs more access. Open its chat to answer with **Allow once** or
  **Deny**. The run waits for your answer only until its **Time limit for a task** (one hour by default) ends. Then
  the run stops, and the step it asked about does not run.
  If the chat is **Read only**, a scheduled run with **Ask for approval** still uses a read-only sandbox.
- Times follow your Home Assistant time zone. A run waits while another chat is working.

More: [Scheduled runs](https://github.com/fatherdoctor/ha_codex/blob/main/docs/app-reference.md#scheduled-runs).

## Backups and old chats

- Before Codex changes, moves or deletes a file under `/config`, it copies the file. These copies are a safety net,
  not a check, and a copy can be missing. Keep your own Home Assistant backups.
- `secrets.yaml` and everything under `.storage` are never copied. To undo a change to one of them, restore a Home
  Assistant backup.
- **Keep backups for days** on the **Configuration** tab sets how long the copies stay (7 by default).
- **Delete chats after (days without a message)** removes a chat nobody has used for that long (14 by default).
  Pinned chats stay. Near the end, the chat shows the day it will go.
- **Full backup before every message** also archives your configuration before each message. It is off by default
  because it makes every message wait.

More: [Backups](https://github.com/fatherdoctor/ha_codex/blob/main/docs/app-reference.md#backups).

## Model and usage

On the **Configuration** tab, **Model** sets the model for new chats. **Account default** lets Codex choose for your
account. A chat can also pick its own model and reasoning level with the model button. Which models you see depends
on your account.

The sidebar of the chat shows how much of your ChatGPT usage is left, for 5 hours and for 7 days, with the time it
resets. Plans differ, so some accounts show only the weekly figure.

More: [Model](https://github.com/fatherdoctor/ha_codex/blob/main/docs/app-reference.md#model).

## Upgrading from a version before 0.4.0

Version 0.4.0 removed the built-in dashboard browser and its screenshots, the **Dashboard verification** Home
Assistant user it signed in as, and the **Enable built-in browser** and **Browser memory limit (MiB)** options. To
change a dashboard, Codex now reads its configuration back. The integration removes the old user on its first
start. Restart Home Assistant after the update.
More: [Upgrading from an earlier version](https://github.com/fatherdoctor/ha_codex/blob/main/codex-cli-worker/VERIFICATION.md#upgrading-from-an-earlier-version).

## What the sandbox still keeps back

In Ask for approval and Approve for me, the sandbox keeps only these limits. Read only keeps them too, and also makes every file
read-only. **Allow once** on a card gets past each of them for that one action.

- **The app's own private files are hidden.** These are `/run/s6` and, in `/data`, the app's settings, its API token,
  the remote control and GitHub sign-ins and the schedule database. The rest of `/data` is read-only, except the
  chat's backup and files folders. Why: these tokens can answer the app's own permission cards or call Home
  Assistant directly, so a task that reads them could get around the cards. They are the app's state, not your files.
- **A `.git`, `.codex` or `.agents` folder directly in `/config`, `/share` or `/media` is read-only.** For example,
  `/config/.git` needs a card, but `/share/<repository>/.git` does not. Why: this is Codex's own sandbox rule, not
  the app's. In a project, these folders hold history, settings or skills that Codex loads, so a change there could
  change what Codex does next. `/media/.agents` is a writable place of its own, so Codex's working folder is not
  affected.

More: [Sandbox](https://github.com/fatherdoctor/ha_codex/blob/main/docs/app-reference.md#sandbox).

## Get help

Open the app's **Log** tab, download the integration diagnostics (**Devices & services** > Codex > three-dot menu),
remove anything private, and [open an issue](https://github.com/fatherdoctor/ha_codex/issues/new/choose). Steps:
[Reporting a bug](https://github.com/fatherdoctor/ha_codex/blob/main/docs/app-reference.md#reporting-a-bug).
For every option and feature, see [the app reference](https://github.com/fatherdoctor/ha_codex/blob/main/docs/app-reference.md).
