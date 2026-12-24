# Codex for Home Assistant

Ask Codex, in a chat inside Home Assistant, to explain your setup or change its configuration. Detail lives in
[the app reference](https://github.com/fatherdoctor/ha_codex/blob/main/docs/app-reference.md).

## Install and sign in

This route takes you from the install to a first answer that you can check. You need:

- Home Assistant OS or Supervised, version 2026.5 or later, and an administrator account.
- A 64-bit machine: `amd64` (most PCs) or `aarch64` (64-bit ARM, such as a Raspberry Pi 4 with the 64-bit system).
- A ChatGPT account with access to Codex. Your plan and workspace set the limits.

**From the Marketplace or HACS?** The integration alone gives you no chat. Install the app with the steps below.

### Install the app

1. [Add the repository to my Home Assistant](https://my.home-assistant.io/redirect/supervisor_add_addon_repository/?repository_url=https%3A%2F%2Fgithub.com%2Ffatherdoctor%2Fha_codex).
   Before you confirm, check that the page opens your own Home Assistant and that the repository is
   `https://github.com/fatherdoctor/ha_codex`.
   - If the link fails, open **Settings** > **Apps** > **Install app** > menu > **Repositories** and add that address.
   - If the repository is already there, find **Codex for Home Assistant** under **Settings** > **Apps** >
     **Install app**. If the app is already installed, it is under **Settings** > **Apps**.
2. Choose **Codex for Home Assistant**, then **Install**.
3. Choose **Start** and wait until **Open Web UI** shows. Turn on **Show in sidebar** if you want a shortcut.

| Problem | What to do |
|---|---|
| The app does not install or update | Its image may be missing. Compare the version on the app's page with the [published images](https://github.com/fatherdoctor/ha_codex/pkgs/container/codex-cli-worker), and your machine with the two types above. If the version is not there yet, wait and try again. |
| The app installs but does not start | Read the app's **Log** tab. |
| The Marketplace or HACS cannot download Codex | That is the integration, not the app. The app brings its own copy, so you do not need this download. |

### Open the chat and sign in

Choose **Open Web UI**. To come back later, use the sidebar or **Settings** > **Apps** > **Codex for Home Assistant** >
**Open Web UI**. If the page says that your Home Assistant session expired, choose **Reload**.

The chat works now, without a restart. If a banner asks for one, you can do it [later](#add-the-integration-later).

On a new install, the page shows the sign-in:

1. Choose **Open ChatGPT settings**. In ChatGPT, under **Security**, turn on device code authorization for Codex. If
   you cannot change it, ask the administrator of your ChatGPT workspace.
2. Return to the Codex page and choose **I did this**.
3. Choose **Copy code and open ChatGPT**. Enter the code on the ChatGPT page that opens, by paste or by hand, and
   approve. Never put the code in a chat.
4. Return to the Codex page and wait for the message box. Opening the link is not enough: the page goes on only after
   ChatGPT confirms the approval.

**Back** on the code step returns to the ChatGPT setting. **Get a new code** replaces a code that ran out or does not
work; use only the newest one.

If you see only a greeting and no sign-in, the status was slow to load. Choose the **Codex** row at the foot of the
chat's sidebar to see the account status, or close the page and open it again. If chats are already saved, choose
**Sign in again** above the message box.

### Check a first answer

1. In Home Assistant, open **Settings** > **Developer tools** (**Tools** from version 2026.8) > **States**. Pick a sensor and copy
   its entity ID.
2. In the Codex chat, choose **New chat**. Press the button in the message box that names the permission mode (at first
   **Ask for approval**) and choose **Read only**.
3. Send this, with your entity ID in place of the bracketed part:

   > What is the current state of [an entity ID from Developer Tools > States]? Include its unit if available. Change
   > nothing.

4. Wait for the reply in that chat, and compare it with **States** at the same moment. A sensor can change between the
   two. `unavailable` or `unknown` is a correct result if **States** shows it too; Codex must not guess a value.

- **Codex asks for access you did not expect:** choose **Deny**. This question needs no change.
- **Codex cannot find the entity:** check the entity ID for a typing error.
- **The task fails:** read the error in the chat, then check the sign-in and the quota at the foot of the sidebar. Send
  the question again only after the task has ended.

You are done. GitHub, app pairing and the advanced settings can wait.

### Add the integration later

The integration is optional for the chat. It adds entities, actions for automations, and repairs. The app has already
put its files in place.

1. Restart Home Assistant at a time that suits you: **Settings** > **System** > restart.
2. Open **Settings** > **Devices & services**. At **Discovered: Codex**, choose **Add**, then **Submit**.

If it is not there, look for a **Codex** entry that already exists, check that **Install the Codex integration** is on
in the app's **Configuration** tab, and read the `Integration install:` line in the app's **Log** tab.

More: [Codex sign-in](https://github.com/fatherdoctor/ha_codex/blob/main/docs/app-reference.md#codex-sign-in) and
[Integration install](https://github.com/fatherdoctor/ha_codex/blob/main/docs/app-reference.md#integration-install).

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

Connect in **Settings** > **Accounts and connections** > **GitHub**. Choose **Connect GitHub**. The card has three
steps:

1. **Enter this code at GitHub**: choose **Copy code and open GitHub**, or scan the QR code with a phone. Enter the
   code and approve the App. The code works for 15 minutes. After that, choose **Get a new code**.
2. **Choose what Codex may open**: on the [App's page](https://github.com/apps/codex-for-home-assistant), install
   the App on your account with **Only select repositories**, and pick only the repository you made, not **All
   repositories**. The App asks for Contents read and write, and GitHub adds Metadata read.
3. **We test it**: check that the card lists your repository. No push is tested; continue with **Clone** or **Link**.

You can do step 2 first or after the code. After the code, **Not connected yet** means that GitHub approved you but
has shared no repository that Codex can use. Choose **Choose on GitHub** and pick it; the sign-in then completes by
itself. **Test again** checks at once. If the card says **Sign-in did not finish**, choose **Get a new code**.

Use a token instead (only if your organization does not allow the App):

1. On github.com, choose **Settings** > **Developer settings** > **Fine-grained tokens** > **Generate new token**.
2. Set **Resource owner** to the account that owns the repository. Under **Repository access**, pick your repository.
   Under **Permissions**, set **Contents** to **Read and write**. Choose **Generate token** and copy it. One
   repository, nothing more than Contents and an expiry of 90 days or less is the safest choice. It is advice, not a
   condition: a token that opens more works too, and so does a classic token with the `repo` scope.
3. In the chat, choose **Use a token instead**. Paste the token. To choose a repository now, type it as
   `owner/repository`, for example `myname/home-config`; or leave that field empty. Choose **Use this token**. The page
   clears the field and never shows the token again.
4. The card lists all repositories the token opens, up to the inventory limit of 1,000. When the sign-in opens several repositories,
   Codex may use one only after you choose it with **Clone** or **Link**. **Not tested** beside a repository of a
   fine-grained token means that GitHub does not say whether the token may push; the first push shows it.

Put the repository on this box, under **Repositories on this box** on the same card:

- **Clone** copies a connected repository to `/share/<repository>`. Select the repository and keep the folder name
  the page suggests. The card shows a message when the copy is done. The copy does not keep your live configuration in sync by itself.
- **Link** is for a folder that is already a git repository under `/share` or `/homeassistant`. It changes where that
  folder's `origin` sends its changes, so check the destination first. Its path field suggests the git folders it finds there. It does not turn an ordinary folder into a
  repository and does not upload its files. If you only have a normal folder, use **Clone** instead.

What to know:

- The app keeps the sign-in in its own private storage. In every permission mode except Full access, Codex cannot
  read the sign-in: it asks the app to run git for it. Full access runs Codex with no sandbox, so a command there
  can read the app's private storage, the sign-in included.
- GitHub refuses a push that changes `.github/workflows/` with this access. Change workflow files on GitHub or on
  another computer.
- If the app refuses a push, stop and read the reason it gives. Do not look for a way around it.
- **Sign out** (on the GitHub card) only makes this app forget the sign-in. To revoke it, use the link the card shows on GitHub.
- A restore from a Home Assistant backup does not bring the sign-in back. Choose **Connect GitHub** again, or make a
  new token and choose **Use a token instead**. Then check that the card lists your repository.

When the sign-in needs attention (expired, revoked, no writable repository, or cannot be checked), the app sends one
notification, or a persistent notification when no notify service is set, Home Assistant shows a repair, and the
chat shows a banner. A recovery clears them. The card names the next step: **Sign in** for the App, a new token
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

Each chat uses one of the three modes of the ChatGPT desktop app, and Read only. Pick it with the **Permissions** button.

| Mode | What happens |
|---|---|
| Ask for approval | Codex edits Home Assistant's files. It asks you before anything that needs more access. |
| Approve for me | Like Ask for approval, but Codex's own reviewer decides the requests. It does not ask you. |
| Read only | Codex looks at your files. It asks you before every change. |
| Full access | No sandbox and no questions. Off until an administrator turns it on in **Settings**. |

You can change the mode in the middle of a chat. The next message runs in the new mode, and Codex is told of the change.
A new chat starts in the mode you picked last. Full access is not carried over: pick it again in each chat.

A request shows a card with the full command or change and two buttons, **Allow once** and **Deny**. Only a Home
Assistant administrator can answer. Read each card before you allow it.

A command or a file change also has **Allow for this chat**. Codex then runs the same command in the same folder, or
changes the same files, without a new question. A different command or file still asks. The answer lasts until the
chat is paused or the app restarts; Codex then asks again. The app pauses an idle chat when you use three others. If
the app runs a message in its own Codex process (warm start off, or the live process could not take it), the button
reads **Allow for this message** and lasts for that message only. A change of mode does not end the answer: to end
it, pause the chat or start a new one. A tool request has no such button.
More: [Sandbox](https://github.com/fatherdoctor/ha_codex/blob/main/docs/app-reference.md#sandbox).

Codex can also install, update, start, stop and restart apps (add-ons) for you. It asks before each of these, like
before a change to a device, and it tells you the app's version and state afterwards. For this the app has the
Supervisor role `manager`. More:
[Managing apps](https://github.com/fatherdoctor/ha_codex/blob/main/docs/app-reference.md#managing-apps-add-ons).

## Terminal (advanced)

The terminal is the Codex command line in a shell, on the app's page. It is off by default, and you do not need it for
the chat. To use it, turn on **Terminal (advanced)** on the **Configuration** tab and restart the app. A **Terminal**
row then shows above **Settings**.

- **Who can open it:** only Home Assistant administrators, through the app's page. The app opens no port for it.
- **What it can reach:** a command that you type is not sandboxed and shows no card. It can read and change every file
  the app can reach: your Home Assistant configuration, `/share`, `/media`, and the app's own files with the ChatGPT and
  GitHub sign-ins. Codex itself starts there in Ask for approval and asks its questions in the terminal.
- **When you leave:** a closed page leaves the session alive, and you find it again on your next visit. A restart or an
  update of the app ends it. To open the conversation again, leave Codex and type `codex resume` in the shell. Codex
  started this way has no Home Assistant tools.
- **Two windows** share one screen, and both type into the same session.

Turn the option off when you do not use the terminal, and restart the app.
More: [Terminal](https://github.com/fatherdoctor/ha_codex/blob/main/docs/app-reference.md#terminal).

## Your files

- Inside the app your Home Assistant configuration is at `/homeassistant`, as in the Claude add-on (before 0.6 it was
  `/config`; Home Assistant itself still calls it `/config`), and `/share` is shared with other apps.
- Codex starts each chat in its working folder, `/media/.agents/codex`, for its notes and drafts. It may write in
  `/homeassistant`, `/share`, `/media` and `/addon_config` (the app's own folder) without a request. The automatic
  backup leaves `/media` out unless you include it.
- Rules for your house go in **Settings** > **Workspace instructions**, the app's `AGENTS.md`. A new install gets a
  short starter file once. It is yours to change or delete.
- The app also sends built-in instructions with every chat: folders, tools, logs, secrets and GitHub. Settings shows
  them read-only above the editor. An update of the app updates them. Your `AGENTS.md` takes priority over them.
- Chats and the files you attach to a message (PNG, JPEG, GIF or WebP) stay in the app's private storage, not in
  `/homeassistant`. Attachments are removed after 7 days or with the chat.
- Keep your own Home Assistant backups. The app's saved copies of changed files can be missing, and `secrets.yaml`
  and `.storage` are never copied. Codex can read and change both, like the rest of `/homeassistant`; the built-in
  instructions tell it to keep secrets out of chat, other files and commits.

More: [Backups](https://github.com/fatherdoctor/ha_codex/blob/main/docs/app-reference.md#backups).

## Scheduled runs

A scheduled run sends a message on a timetable, such as every morning at 7. Press the **⋯** button in the chat's
title row or in the chat list, choose **Schedule**, say what it should do, pick **Every day**, **Weekdays**, **Every
week** or **Once** with a time, and choose **Done**. **Every N minutes**, **Every N hours** and **Cron line** are
under **More options**. Each run is the next message in that chat, so Codex remembers what was said. If the chat was
deleted or archived, or cannot continue, the run starts a new chat. For a new chat every time, set **Runs in** to
**A new chat each run**. Each run uses the schedule's model at the app's reasoning level; the chat keeps its own.

- A run never waits for you. A step that needs a yes is refused at once, and the run finishes what it can. The run
  log then says **Stopped early**, one notification comes, and the chat shows the step with **Do it now** and **Leave
  it**. **Do it now** sends it as your own message, in the chat's permission mode: Ask for approval and Read only ask
  you, Codex's reviewer decides in Approve for me, and Full access does not ask. **Leave it** hides the card.
- Codex can **propose** a schedule. A repeating proposal stays off until an administrator approves it under
  **Settings** > **Scheduled runs**. A one-time wakeup that Codex proposes is on at once: it runs one time, in the
  same chat. Pause or delete it in the same place.
- If the chat is **Read only**, a scheduled run with **Ask for approval** still uses a read-only sandbox.
  Times follow your Home Assistant time zone. A run waits while another chat is working.

More: [Scheduled runs](https://github.com/fatherdoctor/ha_codex/blob/main/docs/app-reference.md#scheduled-runs).

## Local Home Assistant documentation

The app keeps a copy of the Home Assistant documentation in its private storage, and Codex searches it before it
uses web search. The app downloads a new copy when Home Assistant Core updates and when the copy is a week old. The
note that points Codex at the copy also says which Core version your house runs, so Codex knows when the pages can
describe a newer release. Turn the copy off with **Local Home Assistant documentation** in the app's **Configuration**
tab.

More: [Local Home Assistant documentation](https://github.com/fatherdoctor/ha_codex/blob/main/docs/app-reference.md).

## Math in answers

When Codex writes an equation in LaTeX (between `\( \)`, `\[ \]` or `$$ $$`), the chat shows it as typeset math.
A formula the page cannot typeset shows as code, as before.
More: [Math](https://github.com/fatherdoctor/ha_codex/blob/main/docs/app-reference.md#math).

## Backups and old chats

- Before Codex changes, moves or deletes a file under `/homeassistant`, it copies the file. These copies are a safety net,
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

On the **Configuration** tab, **Model** sets the model for new chats, and **Reasoning effort** sets how much it thinks.
**Account default** lets Codex choose either one for your account. A chat can also pick its own model and reasoning
level with the model button. A new chat starts on the model and level you chose last, unless an option above sets
them; **Use the default** in that panel returns new chats to the defaults. A new chat also
starts in the [permission mode](#permission-modes) you picked last, whatever these options say. Which models you see
depends on your account. The **minimal** level is listed, but no bundled model supports it yet, so it runs as medium.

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
The shell of the optional [terminal](#terminal-advanced) has no sandbox, so none of these limits hold for a command you type there.

- **The app's own private files are hidden.** These are `/run/s6` and, in `/data`, the app's settings, its API token,
  the remote control and GitHub sign-ins and the schedule database. The rest of `/data` is read-only, except the
  chat's backup and files folders. Why: these tokens can answer the app's own permission cards or call Home
  Assistant directly, so a task that reads them could get around the cards. They are the app's state, not your files.
- **A `.git`, `.codex` or `.agents` folder directly in `/homeassistant`, `/share` or `/media` is read-only.** For example,
  `/homeassistant/.git` needs a card, but `/share/<repository>/.git` does not. Why: this is Codex's own sandbox rule, not
  the app's. In a project, these folders hold history, settings or skills that Codex loads, so a change there could
  change what Codex does next. `/media/.agents` is a writable place of its own, so Codex's working folder is not
  affected.

More: [Sandbox](https://github.com/fatherdoctor/ha_codex/blob/main/docs/app-reference.md#sandbox).

## Get help

Open the app's **Log** tab, download the integration diagnostics (**Devices & services** > Codex > three-dot menu),
remove anything private, and [open an issue](https://github.com/fatherdoctor/ha_codex/issues/new/choose). Steps:
[Reporting a bug](https://github.com/fatherdoctor/ha_codex/blob/main/docs/app-reference.md#reporting-a-bug).
For every option and feature, see [the app reference](https://github.com/fatherdoctor/ha_codex/blob/main/docs/app-reference.md).
