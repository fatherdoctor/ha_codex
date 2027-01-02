# Codex for Home Assistant

Ask Codex in a Home Assistant chat to explain your setup or change its configuration. Full details live in
[the app reference](https://github.com/fatherdoctor/ha_codex/blob/v0.8.0-beta.3/docs/app-reference.md).

This guide belongs to version 0.8.0-beta.3. The app's **Info** tab shows the version you have. If yours is older, open
[the guide of your version](https://github.com/fatherdoctor/ha_codex/blob/v0.8.0-beta.3/codex-cli-worker/DOCS.md) and put
your version in place of the number after `/v`.

## Install and sign in

### Before you start

- Home Assistant OS or Supervised, version 2026.5 or later (Home Assistant Core alone has no app store).
- An `amd64` or `aarch64` machine.
- A ChatGPT account with Codex access (your plan and workspace set your usage limits).
- A Home Assistant administrator account (only admins can install apps and approve actions).

### 1. Add the app repository

Open the [add-repository link](https://my.home-assistant.io/redirect/supervisor_add_addon_repository?repository_url=https%3A%2F%2Fgithub.com%2Ffatherdoctor%2Fha_codex)
and choose **Add**. Check that it opens the Home Assistant you want and offers
`https://github.com/fatherdoctor/ha_codex`.

If the link doesn't open, add it yourself: go to **Settings** > **Apps** > **Install app** > menu (top right) >
**Repositories** and enter `https://github.com/fatherdoctor/ha_codex`. **Settings** > **Apps** lists the apps you
installed, so if the repository is already listed, choose **Install app** there and look for **Codex for Home
Assistant**.

### 2. Install the app and start it

Open **Codex for Home Assistant**, choose **Install**, wait for it to finish, then choose **Start**. No option must be
changed first; the **Configuration** tab comes with the installation. On the app's **Info** page, turn on
**Show in sidebar** if you want quick access, and once **Open Web UI** appears, choose it.

- If the install fails, the image for that version may not be published yet, or your machine isn't `amd64` or
  `aarch64`. Wait a bit and try again.
- If the app starts and stops right away, check the **Log** tab (every start logs an `Integration install:` line).

You can open the chat anytime from the sidebar or **Settings** > **Apps** > **Codex for Home Assistant** > **Open Web UI**.

### 3. Sign in to ChatGPT

Choose **Open Web UI**. If you haven't signed in yet, you'll see the sign-in steps:

1. **Allow sign-in with a code:** Choose **Open ChatGPT settings** and turn on
   **Enable device code authorization for Codex** under **Security** (ask your workspace admin if it's locked). Come
   back to this tab and choose **I did this**.
2. **Enter this code in ChatGPT:** Choose **Copy code and open ChatGPT**, or open ChatGPT yourself and type the code
   (on phones, the QR code starts collapsed). Approve it there and come back. Never paste the code into chat. Use
   **Back** to return to step 1, or **Get a new code** if it expires.
3. **Signed in:** Wait a moment and the chat opens.

Opening the ChatGPT link alone won't sign you in; always return to this tab. If the page opens straight to a greeting
before checking your sign-in, check your ChatGPT status in **Settings** (or close and reopen the app) to be sure
you're signed in. If your phone sleeps and the page expires, tap **Reload**.

### 4. Ask your first question

Pick **Read only** on the mode button — it reads **Ask for approval** until you pick another mode — so Codex won't
change anything yet. Try these questions, easiest first; each one works as you can copy it into the empty chat:

> List my lights and switches and show which ones are on. Change nothing.

Then ask about one entity that is there today:

> What is the current state of [an entity ID]? Include its unit if available. Change nothing.

Compare the reply with **Tools** > **States** right then. The page stands under **Settings**, and its name is
**Tools** since Home Assistant 2026.8 (before that, **Developer Tools**); this app needs 2026.5 or later.
(`unavailable` or `unknown` is still a real state, so Codex should report it.)

Then, when the first answers look right:

> Explain what my automations do. Change nothing.

- If a card asks for something you didn't expect, choose **Deny**.
- If it can't find the entity, check the ID under **States** and try again.
- If a task fails, check the error, make sure you're signed in with quota left, and retry once it finishes.

For a longer message, tap the arrow above **Send** to make the box taller (it shrinks back after you send). On a phone,
the box and **Send** stay above your keyboard, and the message list stays where you scrolled.

More on modes: [Permission modes](#permission-modes).

#### If the answer says the sandbox is not available

Before each message, the app checks that Codex's sandbox works on your system. If the check fails, the message is not
started and the answer begins with **Codex needs support**.

1. Send the message again. A busy system can fail the check once.
2. If it fails again, read the reason in the details under the answer.
3. Restart the app and open its **Log** tab. The line that starts with `Codex sandbox preflight:` shows the result of a
   new check. If it passed, send your message once more.
4. If it still fails, fill in the [bug report form](https://github.com/fatherdoctor/ha_codex/issues/new?template=bug_report.yml)
   with the details, that log line, and your installation method and machine type. Remove anything private first.

### 5. Add the integration, when you want it

The chat works without the integration. Install it if you want Codex device entities, `codex_cli.*` automation actions,
repairs, and notification buttons.

On startup, the app copies the integration to `custom_components/codex_cli` and notifies you to restart Home Assistant.
Restart once, then go to **Settings** > **Devices & services** > **Discovered: Codex for Home Assistant** > **Add** >
**Submit** (no address or token needed).

The **Discovered** card can take a minute to show after the restart. If it isn't there, choose **Add integration** >
**Codex for Home Assistant** on the same page.

If that doesn't work either, check that **Install the integration** is on in app options, read the **Log** tab, and
look for **Codex for Home Assistant** among your existing integrations under **Devices & services** (its entry and
device are named **Codex**).

The **Codex** device also has a **Disk space used** sensor: the space the app's data folder takes. It shows `unknown`
until the first measurement. If you updated from a version without this sensor, it comes after you
[restart Home Assistant](#updates-and-going-back).

Installing from the Marketplace or HACS requires a GitHub release that includes `codex_cli.zip`; the app's bundled
copy doesn't need GitHub. More:
[the integration README](https://github.com/fatherdoctor/ha_codex/blob/v0.8.0-beta.3/custom_components/codex_cli/README.md),
[Integration install](https://github.com/fatherdoctor/ha_codex/blob/v0.8.0-beta.3/docs/app-reference.md#integration-install),
and [Codex sign-in](https://github.com/fatherdoctor/ha_codex/blob/v0.8.0-beta.3/docs/app-reference.md#codex-sign-in).

### Release verification

Have an authorized tester follow only this guide on a test installation from a clean iPad session.
Compare the first answer with **States** as described above, then reopen the app and confirm the reply is
still in the same chat. Record the first step where the guide leaves the tester unsure how to proceed, if
any. Keep account details, codes, and household data out of the report.

## Connect GitHub

This is optional. Connect GitHub if you want Codex to clone, pull, or push a repository, such as keeping your config in
version control. Use the buttons in the chat's **Settings**; never type a token or code into chat.

Before you start:

- You need a GitHub account and a **private** repository ([create an account](https://docs.github.com/en/get-started/start-your-journey/creating-an-account-on-github),
  [create a repo](https://docs.github.com/en/repositories/creating-and-managing-repositories/quickstart-for-repositories)).
- Sign in to Home Assistant as an administrator and open **Open Web UI** on this app's page. The settings below are
  inside the chat's **Settings**, not Home Assistant's or GitHub's.
- You don't need to register a GitHub App or enter a Client ID; the built-in **Codex for Home Assistant** app handles it.

Go to **Settings** > **Accounts and connections** > **GitHub** and choose **Connect GitHub**:

1. **Enter this code at GitHub:** Choose **Copy code and open GitHub** (or scan the QR code) and approve the App within
   15 minutes. If it expires, choose **Get a new code**.
2. **Choose what Codex may open:** On the [App's page](https://github.com/apps/codex-for-home-assistant), pick
   **Only select repositories** and choose only the repo you made, not **All repositories**. It asks for Contents read
   and write (GitHub adds Metadata read).
3. **We test it:** Check that your repo shows up on the card, then use **Clone** or **Link** (pushes aren't tested here).

You can pick your repository before or after entering the code. **Not connected yet** means GitHub approved you but
hasn't shared a repo yet; choose **Choose on GitHub**, pick it, and sign-in finishes on its own (or tap **Test again**).
If it says **Sign-in did not finish**, choose **Get a new code**.

Use a token instead (only if your organization blocks the GitHub App):

1. On github.com, go to **Settings** > **Developer settings** > **Fine-grained tokens** > **Generate new token**.
2. Pick your **Resource owner**, select your repo under **Repository access**, and set **Contents** to **Read and write**
   under **Permissions**. Generate and copy the token. One repo, Contents only, and 90 days or less is safest, though
   broader tokens and classic `repo` tokens work too.
3. In the chat, open **Use a token instead**, paste the token, optionally type `owner/repository` (like
   `myname/home-config`), and choose **Use this token**. The token clears and won't be shown again.
4. The card lists up to 1,000 repos the token can reach; pick one with **Clone** or **Link**. **Not tested** next to a
   fine-grained token repo means GitHub doesn't report push rights until your first push.

Put the repository on this box under **Repositories on this box**:

- **Clone** copies a connected repo to `/share/<repository>`. Keep the suggested folder name. Cloning doesn't sync with
  your live config folder automatically.
- **Link** connects an existing git folder under `/share` or `/homeassistant` and updates where its `origin` points, so
  check the target first. It won't turn a plain folder into a git repo or upload its files; use **Clone** for a plain folder.

What to know:

- Except in **Full access** (which runs without a sandbox and can read the app's private storage), Codex never sees
  your GitHub sign-in and asks the app to run git for it.
- GitHub blocks pushes that change `.github/workflows/`; edit workflow files on GitHub or another computer.
- Pull requests, issues, and Actions results are off and have no button in Settings (admins can enable them via
  `POST /github/options`, then restart the app).
- Before pushing, the app checks every unpushed commit and blocks the push if any commit adds or changes:
  - `secrets.yaml` or anything in `.storage/`
  - Key files: `.key`, `.pem`, `.p12`, `.pfx`, `id_rsa`, `id_ed25519`, or `id_ecdsa`
  - Sign-in files: `.env`, `.git-credentials`, `.credentials.json`, or anything in `.claudecode/`
  - Backups or databases: `.tar`, `.tar.gz`, `.db`, or files with "emergency kit" in the name
  - Photos with location data, unreadable binary files, or text that looks like a password, token, key, door code, or phone number
- If a push is blocked, read the reason and don't try to work around it. A new commit removing the file won't work
  because the earlier unpushed commit still has it; drop or rewrite it out of your unpushed commits first, then push again.
- **Sign out** on the GitHub card only makes this app forget the sign-in; use the link on the card to revoke it on GitHub.
- Home Assistant backups don't restore your GitHub sign-in ([or your SSH connections](#updates-and-going-back)). Run **Connect GitHub** or **Use a token instead** again after a restore.

If your sign-in needs attention (expired, revoked, no writable repo, or unreachable), the app sends a notification
(or persistent notification if no notify service is set), raises a Home Assistant repair, and shows a chat banner until
fixed. Follow the card's next step (**Sign in**, a new token, or fixing repo access on GitHub; wait for the hourly retry
if GitHub was unreachable). Only choose **Accept this access** if you meant to change repositories. More:
[GitHub sign-in](https://github.com/fatherdoctor/ha_codex/blob/v0.8.0-beta.3/docs/app-reference.md#github-sign-in).

### GitHub connected sensor

The **GitHub connected** binary sensor shows:

- `on` when GitHub access is OK, also in the last 7 days before the sign-in expires.
- `off` when GitHub is disconnected or connecting, the sign-in is expired or revoked, or repository access has changed.
  Access can change when there is no repository to write to, or while a previously selected repository remains usable.
- `unknown` while the app cannot check GitHub, for example after three failed tries in a row to reach it. After a failed
  check, fetch, pull, and push are blocked until a check works again. An older app that does not report GitHub also gives
  `unknown`.
- `unavailable` when the app does not answer.

The `state`, `account`, and `repository_count` attributes show details.

This automation alerts you right away when the connection is lost, also when the loss is confirmed after a failed check.
It sends a different alert when the sensor goes from `on` to `unknown` and stays there for an hour. Replace the entity ID
in both triggers with yours and dismiss the notification when done:

```yaml
alias: GitHub connection needs attention
triggers:
  - trigger: state
    id: lost
    entity_id: binary_sensor.codex_github_connected
    from:
      - "on"
      - "unknown"
    to: "off"
  - trigger: state
    id: not_checked
    entity_id: binary_sensor.codex_github_connected
    from: "on"
    to: "unknown"
    for:
      hours: 1
actions:
  - action: persistent_notification.create
    data:
      notification_id: codex_github_connection
      title: >-
        {{ "GitHub cannot be checked" if trigger.id == "not_checked"
           else "GitHub connection needs attention" }}
      message: >-
        {{ "GitHub status has been unknown for an hour. Open the GitHub card in Codex settings to check the connection."
           if trigger.id == "not_checked"
           else "Open the GitHub card in Codex settings to check the sign-in." }}
mode: single
```

## Permission modes

Pick how much Codex can do on its own on the mode button beside the message box; it reads the mode the chat uses:

| Mode | What happens |
|---|---|
| Ask for approval | Codex edits your Home Assistant files on its own. For anything bigger, like restarting Home Assistant or reaching the network, it asks you first. |
| Approve for me | Same rules, except Codex's own reviewer decides instead of asking you. |
| Read only | Codex reads your files and asks before every change. |
| Full access | Codex works without its sandbox and never asks first. Off until an admin turns it on in **Settings**. |

Changing the mode mid-chat applies to your next message. New chats start in the mode you picked last, except **Full access**
(you have to pick it again each chat).

When Codex asks for permission, a card shows the exact command or edit with **Allow once** and **Deny**. Only a Home
Assistant administrator can answer. Always read the card before allowing it.

Commands and file edits also show **Allow for this chat**, which lets Codex repeat that same command in the same folder
(or edit those same files) without asking again until the chat is paused (after 3 other active chats when warm start is
on), the app restarts, or you start a new chat. Switching modes doesn't clear it. If a message runs in its own single-use
process, the button says **Allow for this message** instead. Of tool requests, only the GitHub ones below offer
**Allow for this chat**.
More: [Sandbox](https://github.com/fatherdoctor/ha_codex/blob/v0.8.0-beta.3/docs/app-reference.md#sandbox).

Question cards with fields or links are also admin-only; forms asking for a date, email, web address, or multiple
choices from a list are declined automatically.

GitHub actions follow the mode too:

- **Ask for approval** shows a card naming the repo, action, and branch (for pushes and pull requests). **Allow for this
  chat** on a push covers later pushes in that chat to any connected repo and branch; on a pull request, issue, or comment
  it covers those, not pushes.
- **Approve for me** lets Codex's reviewer decide, **Full access** doesn't ask, and **Read only** blocks them with no card.
- Listing repos, fetching, pulling, cloning, linking, and reading need no card.

Codex can also install, update, start, stop, restart, and uninstall apps (add-ons) for you with the `ha` command in the
shell. In **Ask for approval**, each of those commands shows a card before it runs because the sandbox has no network.
Uninstalling an app also deletes its data and settings. More:
[Managing apps](https://github.com/fatherdoctor/ha_codex/blob/v0.8.0-beta.3/docs/app-reference.md#managing-apps-add-ons).

## How Codex works with Home Assistant

Codex uses the app's own access to Home Assistant. Every command Codex runs (in a chat, scheduled run, Remote Control,
or the terminal) gets `SUPERVISOR_TOKEN`, `HA_TOKEN` (same key), and `HA_URL` (`http://supervisor/core`), with the key
hidden in logs, steps, and cards. (The old **Home Assistant access token** and **Home Assistant API URL** options have no effect.)

While **Enable Home Assistant MCP** is on, Codex uses Home Assistant's MCP tools first to look up entities, read states,
history, and error logs, call services, and edit dashboards. For everything else, it uses shell commands:

- `ha` for Supervisor actions (`ha core check`, `ha core logs`, `ha core restart`, `ha apps`, `ha store`)
- `curl` to `http://supervisor` for the Core, Supervisor, and app APIs
- `ha-ws` for single WebSocket messages when `ha` or REST won't do

The chat sandbox has no network, so commands using that key can't reach Home Assistant from inside it. In
**Ask for approval**, you see a card with the full command first. If you allow it, the command runs outside the sandbox
with all the Home Assistant and Supervisor access this app has.

Codex edits automations directly in their YAML file and manages apps with `ha`. More:
[Home Assistant MCP](https://github.com/fatherdoctor/ha_codex/blob/v0.8.0-beta.3/docs/app-reference.md#home-assistant-mcp).

## Build an automation or add a device

**A new automation:** Say what you want, like "Turn the porch light on at sunset."

1. Codex looks up your devices by name and asks if a name matches more than one.
2. It writes the automation into `automations.yaml`. In **Ask for approval** and **Approve for me**, it saves a backup
   copy first and writes without asking; **Read only** asks before writing.
3. It checks the automation alone, reloads only that one, and reads the change back to make sure it arrived. In
   **Ask for approval**, those steps run together, so one card covers them. A delete needs no check, and Codex cleans up
   the `unavailable` entry Home Assistant keeps afterward. If the change didn't stick, Codex reads the log, restores the
   backup copy, reloads, and tells you.

Editing an existing automation in YAML works the same way. Changes to any other config file or a new `!include` still run
`ha core check` first. To undo a change, ask in the same chat and Codex restores the backup copy and reloads.

**A new device:** Ask Codex for help, or attach a photo of its label. Only type passwords, Wi-Fi keys, or pairing codes
on Home Assistant's own screens, never in the chat.

## Chats

- **Two chats at once:** By default, 2 chats can run together (**Chats at the same time** on the **Configuration** tab
  sets 1, 2, or 3, but shows only after you turn on **Show unused optional configuration options** on that tab).
  More parallel chats use your quota faster and need more memory. Don't let two chats edit the same files.
- **Queueing messages:** You can send one follow-up message while a chat is working, or start a message in another chat
  when all slots are busy. Waiting chats show under **In queue** in the chat list, where you can edit or remove them before they start.
- **Send now:** While Codex answers, **Send now** adds the text in the message box, or your waiting message, to the
  current answer. Messages with attached files, commands, and answers to questions can't be added this way. If Codex
  doesn't confirm a waiting message, it shows **Delivery unconfirmed** and isn't sent by itself; choose **Move to box**
  or **Remove**.
- **Editing a sent message:** **Edit** under a message you sent puts its text back in the message box. Change it and send
  it: the correction goes out as a new message, marked **Edited version of your earlier message.** The first message, its
  answer, and the work Codex already did for it stay; nothing is undone. While Codex answers, the correction waits in the
  queue, or **Send now** adds it to the current answer. **Cancel** above the box stops the edit and brings back the text
  you had typed before. Commands, answers to questions, text added with **Send now**, and messages from the ChatGPT app
  have no **Edit**.
- **Archive or delete several chats:** Open a chat's **⋯** menu — the button in the chat's title row, or a long press
  on the chat in the list, because the list hides that button on a phone — then choose **Select chats**, check idle
  chats, and pick **Archive** or **Delete** (restore archived ones under **Archived chats**; **Delete** asks once and
  can't be undone).
- **Sending and drafts:** Press **Enter** to send on a computer. On a phone or tablet, **Enter** makes a new line and
  **Send** sends. Unsent text survives a page reload until you close the browser tab, though attached files don't.

### When the connection is lost

If the page can't reach the app for over 5 seconds, it shows **Connection lost. Reconnecting…** and pauses card buttons
so you don't answer stale cards. This doesn't mean Codex stopped working; buttons return once the connection comes back.

If sending a message or answering a card gets no reply within 15 seconds (60 with attached files), your text stays in
the box and the page warns you. It never auto-resends; check the chat first, then resend if it isn't there.

## Slash commands

Type `/` in the message box to see available commands:

| Command | What it does |
|---|---|
| `/status` | Shows the model, the space left in the chat, and your plan. |
| `/compact` | Shortens a long chat: Codex goes on with a summary of what came before. |
| `/review` | Codex reviews uncommitted changes in its working folder (add text to say what to review instead). |
| `/new` | Starts a new chat. |
| `/model` | Opens the choice of model and thinking time. |
| `/fast` | Turns Fast on or off, for a model that has it. |
| `/stop` | Stops the answer. |
| `/rename`, `/export`, `/archive`, `/delete` | Rename, download, archive (or restore), or delete this chat. |

`/compact` and `/review` need an idle saved chat with no attached files, and `/review` won't run in **Read only**. Any
other `/` word goes through as normal text.

## Remote Control from the ChatGPT app

Remote Control lets the ChatGPT app on your phone work with Codex here. It's off until an admin turns it on (sign in to
ChatGPT here first):

1. **Turn it on:** In chat **Settings** > **Accounts and connections** > **ChatGPT app pairing**, choose
   **Manage remote connection** and tap **Turn on** until the title says **Ready**. This stays on across restarts while
   Codex is signed in, unless **Sandbox mode** is `read-only` (set it back to `workspace-write` and restart to use
   Remote Control again).
2. **Pair:** Choose **New pairing code** and scan the QR code, tap **Continue in ChatGPT** on your phone, or type the
   code into the ChatGPT app.
3. **Get a new code:** Codes expire quickly; choose **New pairing code** or **Get a pairing code** anytime.

- **Sign-out:** Signing out of ChatGPT here stops Remote Control. After you sign in again, turn it off and on.
- **What shows here:** Chats started in the ChatGPT app don't appear in this page's list. Messages sent from the
  ChatGPT app in one of this page's chats show here, marked **Remote Control**. Permission requests go to the ChatGPT app and use the chat's
  last access mode.
- **Take back:** If the ChatGPT app is actively working in one of this page's chats, you'll see
  **Remote Control has this chat.** and a **Take back** button (admins only). Pressing it pauses Remote Control, sends
  your message, and restarts Remote Control afterward (even if you close the page). The remote connection log shows how
  long it was paused (if Codex didn't stop in time, Remote Control may still be working in that chat while your message
  is held).
- **Turn off:** Choose **Turn off** in the same window or under **ChatGPT app pairing** to block remote access until you
  turn it back on (if stopping fails, toggle it on and off again or restart the app). There's no per-phone unpair button;
  leave Remote Control off if a paired phone shouldn't connect.

## Terminal (advanced)

The terminal gives admins a Codex command line inside the app. It's off by default, and you don't need it for normal
chat. To enable it, turn on **Terminal (advanced)** on the **Configuration** tab and restart the app; a **Terminal** row
appears above **Settings**.

- Only Home Assistant admins can open it (no network port is opened).
- Commands you type run with no sandbox and no permission cards, so they can read and change `/homeassistant`, `/share`,
  `/media`, and the app's own ChatGPT and GitHub sign-ins. (Running `codex` inside it starts in **Ask for approval**.)
- Closing the page leaves the session running until the app restarts or updates. To reopen an earlier terminal chat, exit
  Codex and run `codex resume` (if Home Assistant MCP is on, it gets the same HA tools).
- Two open windows share the same session. Turn the option off and restart when you're done. More:
  [Terminal](https://github.com/fatherdoctor/ha_codex/blob/v0.8.0-beta.3/docs/app-reference.md#terminal).

## Your files

- Inside this app, Home Assistant's config folder is `/homeassistant` (Home Assistant still calls it `/config` in places),
  and `/share` is shared with other apps.
- Codex starts each chat in `/media/.agents/codex` for notes and drafts. In **Ask for approval** and **Approve for me**,
  it can write in `/homeassistant`, `/share`, `/media`, and `/addon_config` without asking. Automatic Home Assistant
  backups skip `/media` unless you include it.
- To change where Codex starts, set **Working folder** on the **Configuration** tab (it shows only after you turn on
  **Show unused optional configuration options** there; within those four folders; created if missing) and restart.
  Folders inside `/share` or `/homeassistant` are included in backups, so big drafts make backups larger. If a
  path can't be used, a notification explains why and Codex uses the default.
- Put your own rules in `AGENTS.md` under **Settings** > **Workspace instructions** > **Workspace rules**. New installs
  get a starter file you can edit or delete (**Load starter** puts the current starter back after asking before
  overwriting). Built-in rules (shown read-only above the editor) update with the app; your `AGENTS.md` overrides them.
- Chats and uploaded files stay in the app's private storage, not `/homeassistant`. Attachments are removed after 7 days
  or when you delete the chat.
- Keep your own Home Assistant backups. File copies made before edits can be missing, and `secrets.yaml` and `.storage`
  are never copied. Codex can read and edit both like anything else in `/homeassistant` (its built-in rules tell it to
  keep secrets out of chats, other files, and commits). More:
  [Backups](https://github.com/fatherdoctor/ha_codex/blob/v0.8.0-beta.3/docs/app-reference.md#backups).

## Skills

A skill is a folder of instructions for a task you repeat, stored at `/addon_config/skills/<name>/SKILL.md` (included in
app backups). Codex uses a skill automatically when it fits, or when you name it in chat.

Ask Codex to write a skill or create the folder yourself; new skills show up in your next chat. A new install includes
`deep-research` for sourced web answers (change or delete it as you like; it won't be re-added). Always read skills from
other people before adding them, because Codex follows what they say.

## Pictures

- Use the **+** button beside the message box (or paste) to attach up to 6 pictures (`PNG`, `JPEG`, `GIF`, or `WebP`) per
  message. If your clipboard also holds text, like from a table, the page pastes the text. (You can also upload text,
  config, or PDF files from **+**.)
- Ask Codex to crop, resize, or convert a picture as a downloadable file, or ask it to generate a new picture (uses your
  ChatGPT account quota).
- Generated pictures stay in `/media/.agents/codex/files` even if you change your working folder or delete the chat.
  Automatic backups skip `/media` unless you include it.

## Scheduled runs

Open a chat's **⋯** menu — the button in the chat's title row, or a long press on the chat in the list, because the
list hides that button on a phone — then choose **Schedule**. In a chat that already has a schedule, **Schedule**
opens that one, so you change it instead of making a second one. Describe what it should do, choose **Every day**,
**Weekdays**, **Every week**, or **Once** with a time, and tap **Done**. **More options** adds **Every N minutes**,
**Every N hours**, **Cron line**, and **Runs in** > **A new chat each run**. Every saved schedule is listed under
**Settings** > **Scheduled runs**.

Each run continues in that chat (or starts a new one if deleted, archived, or set to **A new chat each run**), using the
schedule's model at the app's reasoning level.

- **Permissions** under **More options** uses any of the four modes. If **Full access** is off in **Settings**, a
  schedule set to **Full access** runs in **Ask for approval**.
- Schedules run up to 24 times a day each, and 64 times total per day, in Home Assistant's time zone. A run waits if its
  chat is busy, all parallel chat slots are full, or a queued message is ahead.
- Scheduled runs never wait for you. Any step needing your approval (including a GitHub push in **Ask for approval**,
  unless **Allow for this chat** was already granted there and is still active) is refused, logs **Stopped early**, sends
  one notification, and adds **Do it now** and **Leave it** buttons in chat (**Do it now** runs as your own message in
  the chat's current mode). If Codex asks a question, the run ends, notifies you, and leaves the question in chat so the
  next run stays on time.
- Codex can propose schedules: repeating proposals stay off until an admin approves them under **Settings** >
  **Scheduled runs**, while one-time wakeups run once in the same chat automatically unless paused or deleted there.
- If a chat is **Read only**, a schedule set to **Ask for approval** still runs read-only. More:
  [Scheduled runs](https://github.com/fatherdoctor/ha_codex/blob/v0.8.0-beta.3/docs/app-reference.md#scheduled-runs).

## Local Home Assistant documentation

The app keeps an offline copy of the Home Assistant docs (about 25 MB) and searches it before checking the web. It updates
when Home Assistant Core updates or every 7 days, and tells Codex which Core version you run. Turn off
**Local Home Assistant documentation** on the **Configuration** tab to disable it. More:
[Local Home Assistant documentation](https://github.com/fatherdoctor/ha_codex/blob/v0.8.0-beta.3/docs/app-reference.md).

## Math in answers

LaTeX equations (`\( \)`, `\[ \]`, or `$$ $$`) render as typeset math; anything the page can't render shows as code.
More: [Math](https://github.com/fatherdoctor/ha_codex/blob/v0.8.0-beta.3/docs/app-reference.md#math).

## Backups and old chats

- Before changing, moving, or deleting a file in `/homeassistant`, Codex saves a copy (except `secrets.yaml` and
  `.storage/`, which are never copied; keep your own Home Assistant backups).
- **Keep backups for days** on the **Configuration** tab sets how long file copies stay (default `7`).
- **Delete chats after (days without a message)** removes idle chats after that many days (default `14`; pinned chats
  and chats with approved, active schedules stay, and chats show a warning near the cutoff).
- **Full backup before every message** archives all of `/homeassistant` before each message (off by default because it's
  slow). More: [Backups](https://github.com/fatherdoctor/ha_codex/blob/v0.8.0-beta.3/docs/app-reference.md#backups).

## Updates and going back

- **Before an update:** Turn on the backup option in the update window.
- **After an update:** Restart Home Assistant once. The chat works before that, but new sensors and actions of the
  integration come only with the restart. If you installed the integration from the Marketplace, HACS, or by hand, the
  app leaves it as it is: update it there first, then restart.
- **Restoring a backup:** This takes the app's chats and settings back to the moment of the backup. The GitHub sign-in
  and the SSH folder are left out of app backups, and so are files attached to messages. After a restore,
  [connect GitHub](#connect-github) again and ask Codex to set up your SSH connections again.
- **Going back to 0.7.1 without a restore:** 0.7.1 reads the chats that 0.8 saved, but it drops a waiting message that
  has only files, and it doesn't show messages from your phone. It doesn't show or send a waiting message that
  **Send now** may already have delivered. The message box starts empty; a draft typed in 0.8 comes back when you update
  again in the same browser.

## Model and usage

On the **Configuration** tab, **Model** and **Reasoning effort** set defaults for new chats (**Account default** lets
Codex pick). You can also switch per chat with the model button; new chats remember your last pick unless you choose
**Use the default** (new chats always start in your last [permission mode](#permission-modes)). Available models depend on
your account, and **minimal** runs as **medium** on bundled models.

The app includes Codex 0.180.0. New Codex features come with an app update and don't switch on by themselves.

The sidebar shows your remaining 5-hour and 7-day ChatGPT usage with reset times (some plans show weekly only). More:
[Model](https://github.com/fatherdoctor/ha_codex/blob/v0.8.0-beta.3/docs/app-reference.md#model).

## What the sandbox still keeps back

In **Ask for approval** and **Approve for me**, the sandbox keeps these limits (**Read only** keeps them too and makes
every file read-only; **Allow once** lets one action through, and the [terminal](#terminal-advanced) has no sandbox):

- **Hidden app files:** The container's saved environment (`/run/s6`), remote control and terminal sockets, and the app's
  settings, API token, GitHub sign-in, and schedule database in `/data` are hidden so tasks can't touch the app's own state.
- **What is not hidden in `/data`:** The rest of `/data` is read-only (except chat backup and upload folders), so Codex
  can read the ChatGPT sign-in and saved state of remote control. In `/data/codex-home`, only `app-server-control` is hidden.
- **Protected folders in `/homeassistant`, `/share`, and `/media`:** Any `.git`, `.codex`, or `.agents` folder directly
  inside those roots is read-only (so `/homeassistant/.git` asks first, while `/share/<repository>/.git` is writable).
  `/media/.agents` is writable on its own.

More: [Sandbox](https://github.com/fatherdoctor/ha_codex/blob/v0.8.0-beta.3/docs/app-reference.md#sandbox).

## Get help

Open the app's **Log** tab, download integration diagnostics (**Settings** > **Devices & services** > **Codex for
Home Assistant** > three-dot menu of the **Codex** entry > **Download diagnostics**), remove anything private (sign-in
codes, account details, personal info), and
[open an issue](https://github.com/fatherdoctor/ha_codex/issues/new/choose). If [Install and sign in](#install-and-sign-in)
failed, say which step stopped and what the log or screen showed. More:
[Reporting a bug](https://github.com/fatherdoctor/ha_codex/blob/v0.8.0-beta.3/docs/app-reference.md#reporting-a-bug) and
[the app reference](https://github.com/fatherdoctor/ha_codex/blob/v0.8.0-beta.3/docs/app-reference.md).
