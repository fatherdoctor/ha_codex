# Codex for Home Assistant

Ask Codex, in a chat inside Home Assistant, to explain your setup or change its configuration. Detail lives in
[the app reference](https://github.com/fatherdoctor/ha_codex/blob/main/docs/app-reference.md).

## Install and sign in

One route, from an empty Home Assistant to a first answer. Every step names the page and the button it uses. The
detail behind a step is in [the app reference](https://github.com/fatherdoctor/ha_codex/blob/main/docs/app-reference.md).

### Before you start

- Home Assistant OS or Supervised, version 2026.5 or later. An app needs one of the two; Home Assistant Core alone
  has no app store.
- An architecture this app is published for: `amd64` and `aarch64`. Another one has no image, so nothing installs.
- A ChatGPT account with Codex access. Your plan and your workspace set the limits.
- A Home Assistant administrator account: only an administrator can install an app and answer a permission card.

### 1. Add the app repository

Open the [add-repository link](https://my.home-assistant.io/redirect/supervisor_add_addon_repository?repository_url=https%3A%2F%2Fgithub.com%2Ffatherdoctor%2Fha_codex)
and choose **Add**. Check two things before you do: that the link opens the Home Assistant you mean, and that the
repository it offers is `https://github.com/fatherdoctor/ha_codex`.

If the link opens nothing, add the repository by hand: **Settings** > **Apps** > **Install app** > menu (top right)
> **Repositories**, and enter `https://github.com/fatherdoctor/ha_codex`. When the repository is already listed
there is nothing to add: look for **Codex for Home Assistant** under **Settings** > **Apps**.

### 2. Install the app and start it

Choose **Codex for Home Assistant**, read its options, then choose **Install** and, when that is done, **Start**.
Wait for **Open Web UI**: it appears when the app has started. On the app's **Info** page you can turn on
**Show in sidebar**; an app cannot put itself in the sidebar, so without that switch the sidebar has no entry.

- **The install fails.** The image of that version may not be published yet: the store shows a version before its
  image can be downloaded. Check that version against the published image, and your machine against `amd64` and
  `aarch64`, then wait and try again.
- **The app starts and stops again.** Open its **Log** tab and read the last lines. Every start writes one line
  that begins `Integration install:`, which says what the app did with the integration folder.

To come back to the chat later, open the app from the sidebar, or from **Settings** > **Apps** > **Codex for Home
Assistant** > **Open Web UI**.

### 3. Sign in to ChatGPT

Choose **Open Web UI**. While you are not signed in and this device has no saved chat, the sign-in page takes the
place of the chat.

1. **Step 1 of 3, Allow sign-in with a code.** Choose **Open ChatGPT settings** and, under **Security**, turn on
   **Enable device code authorization for Codex**. If that option is locked, ask your workspace administrator.
   Come back to this tab and choose **I did this**.
2. **Step 2 of 3, Enter this code in ChatGPT.** Choose **Copy code and open ChatGPT**, or open the ChatGPT sign-in
   page yourself and type the code (on a phone-sized window its QR code starts folded away). Approve it there and
   come back to this tab. Never type the code into the chat. **Back** returns to step 1, and **Get a new code**
   asks for another code when the countdown ends or the sign-in did not finish.
3. **Step 3 of 3, Signed in.** After a moment the page gives the chat back.

Choosing the ChatGPT link on its own signs in nothing: the page then waits for the app's sign-in state, so come
back to this tab and wait for the message box. If the page opens with a greeting and no sign-in page, the first
read of the sign-in state may be slow, and a message box there does not prove that you are signed in: read the
ChatGPT status line in **Settings**, or close the page and open the app again. A session of the app page can expire while a phone sleeps; the page then says so and
offers **Reload**, which is all it takes.

### 4. Ask your first question

**Read only** changes nothing, so it is the quietest first mode; pick it with the **Permissions** button. Copy
this, and replace the bracketed part first:

> What is the current state of [an entity ID from **Developer Tools** > **States**]? Include its unit if
> available. Change nothing.

Wait for the reply in that chat, then compare its value with **Developer Tools** > **States** at the same moment.
A state of `unavailable` or `unknown` is a result too: report it, and never take a value the page does not show.

- A card asks for access you did not expect: choose **Deny**.
- The entity is not found: check its ID under **States** and ask again.
- The task fails: read the error the chat shows, check that you are signed in and that your quota is not used up,
  and try again only once the turn has ended.

For a long message, press the arrow above the **Send** button: the message box becomes tall. The same button makes it
small again, and after you send the message it is small. On a phone, the box and **Send** stay above the open keyboard,
and the list of messages stays where you scrolled it.

More about the modes: [Permission modes](#permission-modes).

### 5. Add the integration, when you want it

The chat works without the integration. The integration adds the entities of the Codex device, the `codex_cli.*`
actions for automations, the repairs and the notification buttons.

At its start the app copies the integration to `custom_components/codex_cli`, and a notification asks you to
restart Home Assistant. Restart once, then choose **Settings** > **Devices & services** > **Discovered: Codex for
Home Assistant** > **Add** > **Submit**. There is no address and no token to enter.

If **Discovered: Codex for Home Assistant** is not there, check that the app option **Install the Codex integration**
is on, read the app's **Log** tab, and look for **Codex for Home Assistant** among the integrations you already have
under **Devices & services**. Its entry and its device are named **Codex**.

Installing the integration from the Marketplace or HACS is a different route. It needs a GitHub release of this
repository that holds `codex_cli.zip`, and a version can have an image and no such release; the app's own copy
needs nothing from GitHub. More: [the integration README](https://github.com/fatherdoctor/ha_codex/blob/main/custom_components/codex_cli/README.md),
[Integration install](https://github.com/fatherdoctor/ha_codex/blob/main/docs/app-reference.md#integration-install)
and [Codex sign-in](https://github.com/fatherdoctor/ha_codex/blob/main/docs/app-reference.md#codex-sign-in).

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
- Codex is offered the git operations. Pull requests, issues and Actions results on GitHub are off, and the page has
  no control for them. Only an administrator's request to the app's route `POST /github/options` turns one on. Codex
  reads the list of operations when its GitHub tool starts, so restart the app after a change.
- The app checks every commit that was not pushed yet. It refuses the push when one of them adds or changes one of
  these files:
  - `secrets.yaml`, or anything in a `.storage/` folder;
  - a key file: `.key`, `.pem`, `.p12`, `.pfx`, `id_rsa`, `id_ed25519` or `id_ecdsa`;
  - a sign-in file: `.env`, `.git-credentials`, `.credentials.json`, or anything in a `.claudecode/` folder;
  - a backup or a database: `.tar`, `.tar.gz`, `.db`, or a file with "emergency kit" in its name;
  - a photo that holds its location, or a binary file that the check cannot read.

  It also refuses text that looks like a password, a token, a key, a door code or a phone number.
- If the app refuses a push, stop and read the reason it gives. Do not look for a way around it. A new commit that
  removes the file or the text does not help, because the earlier commit still holds it. Take it out of the commits
  that were not pushed yet, then push again.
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
| Full access | Codex works without its sandbox and does not ask you first. Off until an administrator turns it on in **Settings**. |

You can change the mode in the middle of a chat. The next message runs in the new mode, and Codex is told of the change.
A new chat starts in the mode you picked last. Full access is not carried over: pick it again in each chat.

A request shows a card with the full command or change and two buttons, **Allow once** and **Deny**. Only a Home
Assistant administrator can answer. Read each card before you allow it.

A command or a file change also has **Allow for this chat**. Codex then runs the same command in the same folder, or
changes the same files, without a new question. A different command or file still asks. The answer lasts until the
chat is paused or the app restarts; Codex then asks again. The app pauses an idle chat when you use three others. If
the app runs a message in its own Codex process (warm start off, or the live process could not take it), the button
reads **Allow for this message** and lasts for that message only. A change of mode does not end the answer: to end
it, pause the chat or start a new one. Of the tool requests, only the two for GitHub below have this button.
More: [Sandbox](https://github.com/fatherdoctor/ha_codex/blob/main/docs/app-reference.md#sandbox).

A question that a tool asks is a card with fields or with a link: only an administrator can answer it, the answer goes
to the tool and stays in the chat, and a form is declined if it asks for a date, an email address,
a web address or more than one choice from a list.

A push to GitHub follows the mode too, and so does a pull request, an issue or a comment that Codex writes there:

- **Ask for approval** shows a card first. It names the repository, the operation, and the branch of a push or a pull
  request. **Allow for this chat** on a push card covers each later push of that chat, to any branch and any connected
  repository. On a card for a pull request, an issue or a comment it covers all of those, and no push.
- **Approve for me** leaves the decision to Codex's own reviewer, and **Full access** does not ask.
- **Read only** refuses it, with no card.

To list repositories, fetch, pull, clone, link or read on GitHub needs no card.

Codex can also install, update, start, stop, restart and uninstall apps (add-ons) for you, with the `ha` command in
the shell. In Ask for approval each of those commands shows a card before it runs, because the sandbox has no
network. An uninstall takes the app and its own data and settings away. For this the app has the Supervisor role
`manager`. More:
[Managing apps](https://github.com/fatherdoctor/ha_codex/blob/main/docs/app-reference.md#managing-apps-add-ons).

## How Codex works with Home Assistant

Codex has the app's own access to Home Assistant, as in the Claude Code add-on. The key to Home Assistant is in the
environment of every command Codex runs, in a chat, in a scheduled run, under remote control and in the terminal:
`SUPERVISOR_TOKEN`, `HA_TOKEN` with the same value, and the address as `HA_URL` (`http://supervisor/core`). The app
hides the key's value in logs, steps and permission cards. The options **Home Assistant access token** and
**Home Assistant API URL** have no effect; a value an earlier version saved can stay.

Codex uses the Home Assistant MCP tools first, while the option **Enable Home Assistant MCP** is on: they find
entities by name, read states, history and the error log, call services and edit dashboards. For the rest it uses
the shell, with the key in its environment:

- `ha`, the Supervisor's command line: `ha core check`, `ha core logs`, `ha core restart`, `ha apps`, `ha store`.
- `curl` to `http://supervisor` with the key as a bearer token: the Core API, the Supervisor API and the apps.
- `ha-ws`, which sends one WebSocket message to Home Assistant, for what neither `ha` nor REST can do.

The sandbox of a chat has no network, so a command that uses the key cannot reach Home Assistant from inside it. In
Ask for approval a user is asked before such a command: each one shows a card with the full command first. The
add-on adds no limit of its own. An allowed command runs outside the sandbox and can do with the key all that the
app may do in Home Assistant and in the Supervisor.

Since 0.7 the add-on has no tools of its own for Home Assistant: the call tool, the app tools and the tools that
saved an automation in Home Assistant's editor are gone, and with them the card that asked before a save. Codex
edits an automation in its YAML file like the rest of your configuration, and manages apps with `ha`.
More: [Home Assistant MCP](https://github.com/fatherdoctor/ha_codex/blob/main/docs/app-reference.md#home-assistant-mcp).

## Build an automation or add a device

You can ask Codex to help with either job in a chat on this page.

**A new automation.** Say what you want, for example "Turn the porch light on at sunset."

1. Codex looks up the devices by their names in your Home Assistant and asks if a name is ambiguous.
2. It writes the automation into `automations.yaml`. In Ask for approval and Approve for me it keeps a copy of the
   file first, and the write needs no card. In Read only a card asks before the write.
3. It checks the automation alone, reloads only that one and reads the change back to be sure it arrived; those
   steps run as one command, so one card covers them. A delete needs no check, and Codex also removes the
   unavailable entry that Home Assistant keeps of a deleted one. In Ask for approval a card shows before the
   command runs. When the change did not arrive, Codex reads the log, puts the earlier copy of the file
   back, reloads and says so.

Codex can also change an existing automation in its YAML file, and checks and reloads it the same way. A change to
any other configuration file or a new `!include` still runs `ha core check` first. To undo a change, ask in the chat that made it:
Codex puts the earlier copy of the file back, then reloads and reads it back.

**A new device.** Ask Codex for help with the device, or attach a photo of its label.

Type a password, a Wi-Fi key or a pairing code only on the Home Assistant screen, never in the chat.

## Chats

- **Two chats at once.** Two chats can work at the same time. **Chats at the same time** on the **Configuration** tab
  sets 1, 2 or 3. More chats use your plan faster and need more memory. Do not let two chats change the same files.
- **The next message.** You can send one message to a chat that is still working. It waits, and goes out after the
  current answer. When no more chats can work, a message to another chat waits too, under **In queue** in the chat list.
  You can edit or remove it there until it starts.
- **Select several chats.** Open a chat's **⋯** menu and choose **Select chats**. Tick the chats, then choose **Archive**
  or **Delete** at the top of the list; under **Archived chats** you can also restore them. A chat that is working or
  waiting cannot be ticked. **Delete** asks you once for all of them, and it cannot be undone.
- **Enter** sends the message on a computer. On a phone or a tablet it makes a new line, and the **Send** button sends.
- **Text you did not send** stays in the message box after a reload of the page, until you close the browser tab.
  Attached files do not stay.

### When the connection is lost

When the page cannot reach the app, or the app takes more than five seconds to send the page its chats, the chat and the
chat list say **Connection lost. Reconnecting…**. This is not about how long Codex works on an answer. The buttons on permission and question cards are off for that time, because a card
may be out of date. When the page reaches the app again, the line goes away and the buttons come back by themselves.

A message that gets no answer from the app within 15 seconds (60 with attached files) stays in the message box, and a
line says that nobody knows whether it arrived. The page never sends it again by itself. Look at the chat first, then
send it again if it is not there. Do the same when the page says that your answer to a card could not be confirmed.

## Slash commands

Type `/` in the message box to see the commands that you can use now. Choose one, or type on to make the list shorter.

| Command | What it does |
|---|---|
| `/status` | Shows the model, the space left in the chat and your plan. |
| `/compact` | Shortens a long chat: Codex goes on with a summary of what came before. |
| `/review` | Codex reviews the changes in its working folder that are not committed to git. Add text to say what to review instead. |
| `/new` | Starts a new chat. |
| `/model` | Opens the choice of model and thinking time. |
| `/fast` | Turns Fast on or off, for a model that has it. |
| `/stop` | Stops the answer. |
| `/rename`, `/export`, `/archive`, `/delete` | Rename, download, archive (or restore) or delete this chat. |

`/compact` and `/review` need a saved chat that is not working, and no attached files. `/review` does not run in a **Read
only** chat. Text with a `/` word that is not a command goes to Codex as a normal message.

## Remote Control from the ChatGPT app

Remote Control lets the ChatGPT app on your phone work with Codex on this Home Assistant. It is off until a Home
Assistant administrator turns it on. Sign in to ChatGPT here first.

1. **Turn it on.** In the chat's **Settings**, open **Accounts and connections** > **ChatGPT app pairing** and choose
   **Manage remote connection**. Choose **Turn on** and wait until the window's title says **Ready**. The choice stays
   on after a restart of the app. The exception is the app option **Sandbox mode** at `read-only`: you then cannot turn
   Remote Control on or get a pairing code, and one that was on stays down. It comes back when you set the option to
   `workspace-write` and restart the app.
2. **Pair.** In the same window, choose **New pairing code**. Scan the QR code with your phone, choose **Continue in
   ChatGPT** if you have this page open on the phone, or type the code in the ChatGPT app.
3. **Get a new code.** A code works for a short time, and the page removes it when it ends. Choose **New pairing code**
   again, or **Get a pairing code** under **ChatGPT app pairing**.

- **What the chat page shows:** a chat that you start in the ChatGPT app is not in this page's chat list. If you continue
  one of this page's chats in the ChatGPT app, the messages from there do not show here. Codex asks for permission in the
  ChatGPT app, not with a card on this page.
- **When Remote Control has a chat:** while the ChatGPT app works in a chat of this page, a message you send here cannot
  load that chat's thread, and the page says **Remote Control has this chat.** beside one button, **Take back**, and the
  price: Remote Control is cut off until the host is back. Only a Home Assistant administrator on the page can press it.
  The button stops the host, keeps your saved choice, sends your kept message and, after the answer, starts the host
  again. This also works when you close the page. The log of the remote connection says how long the cut lasted.
  If the page says that Codex did not stop in time, Remote Control may still be working in the chat: the
  message is kept, and the host starts again.
  A message from Remote Control uses the access that this chat had last.
- **Turn it off:** choose **Turn off** in the same window or under **ChatGPT app pairing**. The ChatGPT app then cannot
  reach this Home Assistant until you turn Remote Control on again. If the page says that it could not be stopped, turn
  it on and off again, or restart the app.
- **End a pairing for good:** this app cannot do that. It has no list of paired phones and no button to remove one, and
  **Turn off** keeps the pairing. If a paired phone must not reach this Home Assistant, leave Remote Control off.

## Terminal (advanced)

The terminal is the Codex command line in a shell, on the app's page. It is off by default, and you do not need it for
the chat. To use it, turn on **Terminal (advanced)** on the **Configuration** tab and restart the app. A **Terminal**
row then shows above **Settings**.

- **Who can open it:** only Home Assistant administrators, through the app's page. The app opens no port for it.
- **What it can reach:** a command that you type is not sandboxed and shows no card. It can read and change every file
  the app can reach: your Home Assistant configuration, `/share`, `/media`, and the app's own files with the ChatGPT and
  GitHub sign-ins. Codex itself starts there in Ask for approval and asks its questions in the terminal.
- **When you leave:** a closed page leaves the session alive, and you find it again on your next visit. A restart or an
  update of the app ends it. To open the conversation again, leave Codex and type `codex resume` in the shell. While
  the Home Assistant MCP option is on, Codex started this way has the same Home Assistant tools as the terminal's
  Codex has.
- **Two windows** share one screen, and both type into the same session.

Turn the option off when you do not use the terminal, and restart the app.
More: [Terminal](https://github.com/fatherdoctor/ha_codex/blob/main/docs/app-reference.md#terminal).

## Your files

- Inside the app your Home Assistant configuration is at `/homeassistant`, as in the Claude add-on (before 0.6 it was
  `/config`; Home Assistant itself still calls it `/config`), and `/share` is shared with other apps.
- Codex starts each chat in its working folder, `/media/.agents/codex`, for its notes and drafts. In Ask for approval
  and Approve for me, it may write in `/homeassistant`, `/share`, `/media` and `/addon_config` (the app's own folder)
  without a request. The automatic backup leaves `/media` out unless you include it.
- To choose another working folder, enter its full path in **Working folder** on the **Configuration** tab and restart
  the app. It must be in one of those four folders; the app makes it when it is missing. A folder in `/share` or
  `/homeassistant` is in the backup, so large drafts make the backup bigger. If the app cannot use the folder, a
  notification says why, and Codex works from the default one.
- Rules for your house go in **Settings** > **Workspace instructions**, the app's `AGENTS.md`. A new install gets a
  short starter file once. It is yours to change or delete. **Load starter** in the editor puts the starter text of
  the installed version there. It asks before it replaces other text, and nothing is written until you save.
- The app also sends built-in instructions with every chat on this page: folders, tools, logs, secrets and GitHub. Settings shows
  them read-only above the editor. An update of the app updates them. Your `AGENTS.md` takes priority over them.
- Chats and the files you attach to a message (PNG, JPEG, GIF or WebP) stay in the app's private storage, not in
  `/homeassistant`. Attachments are removed after 7 days or with the chat.
- Keep your own Home Assistant backups. The app's saved copies of changed files can be missing, and `secrets.yaml`
  and `.storage` are never copied. Codex can read and change both, like the rest of `/homeassistant`; the built-in
  instructions tell it to keep secrets out of chat, other files and commits.

More: [Backups](https://github.com/fatherdoctor/ha_codex/blob/main/docs/app-reference.md#backups).

## Skills

A skill is a set of instructions for one kind of job. Codex uses it when its description fits your request, and you can
also name it in your message.

- **Where:** `/addon_config/skills`, in the app's own folder. It is in the app's backup. Each skill has a folder of its
  own with a `SKILL.md` file.
- **Add one:** ask Codex to write a skill for a job you repeat, or put its folder there yourself. A new skill counts from
  the next chat on.
- **The first one:** the app adds `deep-research` once. It answers a question from the web, with sources. Change or delete
  it as you like; the app does not write it again.

Read a skill from somebody else before you add it: Codex follows what it says.

## Pictures

- **Attach a picture** with the button beside the message box, or paste it: PNG, JPEG, GIF or WebP, up to 6 for each
  message. When the clipboard also holds text, as from a table, the page pastes the text.
- **Change a picture:** Codex can crop it, resize it or convert it to another format. Ask for the result as a file, and
  download it from the chat.
- **Make a picture:** ask for one. It shows in the chat, and above the answer when Codex made it before it wrote the
  answer. It uses your ChatGPT account and its limits.
- **Where they stay:** the pictures that Codex makes are in `/media/.agents/codex/files`, also when you chose another
  working folder. They stay there when you delete the chat. The automatic backup leaves `/media` out unless you include it.

## Scheduled runs

A scheduled run sends a message on a timetable, such as every morning at 7. Press the **⋯** button in the chat's
title row or in the chat list, choose **Schedule**, say what it should do, pick **Every day**, **Weekdays**, **Every
week** or **Once** with a time, and choose **Done**. **Every N minutes**, **Every N hours** and **Cron line** are
under **More options**. Each run is the next message in that chat, so Codex remembers what was said. If the chat was
deleted or archived, or cannot continue, the run starts a new chat. For a new chat every time, set **Runs in** to
**A new chat each run**. Each run uses the schedule's model at the app's reasoning level; the chat keeps its own.

- **Permissions**, under **More options**, is one of the four [permission modes](#permission-modes). A run with **Full
  access** uses Ask for approval while the **Full access** switch in **Settings** is off.
- A schedule runs up to 24 times per day, and all schedules together up to 64 times, in Home Assistant's time zone.
- A run never waits for you. A step that needs your yes is refused at once, and the run finishes what it can. The run
  log then says **Stopped early**, one notification comes, and the chat shows the step with **Do it now** and **Leave
  it**. **Do it now** sends it as your own message, in the chat's permission mode: Ask for approval and Read only ask
  you, Codex's reviewer decides in Approve for me, and Full access does not ask. **Leave it** hides the card.
- A push to GitHub in a run with **Ask for approval** is such a step: it is refused at once, nothing is pushed, and
  the notification says that a push waits for your answer. When you chose **Allow for this chat** for pushes in the
  same chat and that answer still lasts, the run pushes without asking.
- A run that asks you a question ends too, and the next run starts on time. The question stays as text in the chat,
  and one notification comes. Answer with a message in that chat.
- Codex can **propose** a schedule. A repeating proposal stays off until an administrator approves it under
  **Settings** > **Scheduled runs**. A one-time wakeup that Codex proposes is on at once: it runs one time, in the
  same chat. Pause or delete it in the same place.
- If the chat is **Read only**, a scheduled run with **Ask for approval** still uses a read-only sandbox.
  Times follow your Home Assistant time zone. A run waits while its own chat is working, while as many chats
  work as **Chats at the same time** allows, and while a message in the queue is ready to start.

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

The app holds Codex 0.180.0. Codex can fetch decisions from outside that turn its features on or off between versions.
The app keeps that off, so a feature of Codex changes with an update of the app and not by itself.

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

- **Some of the app's own private files are hidden.** These are the container's saved environment (`/run/s6`), the
  folders of the remote control and terminal sockets, and, in `/data`, the app's settings, its API token, the GitHub
  sign-in and the schedule database. Why: they are the app's own state and access, not your files, and a task does not
  need them.
- **The rest of `/data` is not hidden.** It is read-only, except the chat's backup and files folders. Codex can read it,
  also the ChatGPT sign-in and the saved state of remote control. In the folder `/data/codex-home`, where Codex keeps
  its own files, only the subfolder `app-server-control` is hidden.
- **A `.git`, `.codex` or `.agents` folder directly in `/homeassistant`, `/share` or `/media` is read-only.** For example,
  `/homeassistant/.git` needs a card, but `/share/<repository>/.git` does not. Why: this is Codex's own sandbox rule, not
  the app's. In a project, these folders hold history, settings or skills that Codex loads, so a change there could
  change what Codex does next. `/media/.agents` is a writable place of its own, so Codex's working folder is not
  affected.

More: [Sandbox](https://github.com/fatherdoctor/ha_codex/blob/main/docs/app-reference.md#sandbox).

## Get help

Open the app's **Log** tab, download the integration diagnostics (**Devices & services** > **Codex for Home
Assistant** > three-dot menu of the **Codex** entry), remove anything private, and [open an issue](https://github.com/fatherdoctor/ha_codex/issues/new/choose). When a
step of [Install and sign in](#install-and-sign-in) stops, say which one it was and what the page or the log said.
Keep sign-in codes, account details and anything about your household out of the report. Steps:
[Reporting a bug](https://github.com/fatherdoctor/ha_codex/blob/main/docs/app-reference.md#reporting-a-bug).
For every option and feature, see [the app reference](https://github.com/fatherdoctor/ha_codex/blob/main/docs/app-reference.md).
