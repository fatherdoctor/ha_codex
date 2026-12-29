# Powers that Codex has by design

Codex has five built-in powers in this app that can look like bugs at first glance, but are intentional. This page explains what each one lets Codex do, why it's there, what limits it, and where no limit exists. File names below are under `codex-cli-worker/`. The permission modes are explained in [Permission modes](../codex-cli-worker/DOCS.md#permission-modes).

## 1. Home Assistant credentials in the shell

**What it lets Codex do.** Every shell command receives the app's own Home Assistant credentials in `SUPERVISOR_TOKEN` and `HA_TOKEN` (along with `HA_URL` set to `http://supervisor/core`). With network access, a command can use those tokens to call Home Assistant and Supervisor.

**Why it's there.** Some tasks, such as checking configuration, need shell commands instead of Home Assistant MCP tools.

**What limits it.**
- In chats on the page and scheduled runs, the sandbox blocks all network access. A sandboxed command can read the variable, but it can't reach Home Assistant with it (`server.py`, `create_approval_session`). **Full access** removes that network block.
- The app hides the token's value in logs, activity steps, and permission cards (`server.py`, `redact` / `masking.py`). Hiding it keeps it out of sight, though it doesn't stop a command from using it.
- Codex gets the app's own token rather than a smaller, scoped one (`server.py`, `codex_env`).
- The optional **Terminal** (`terminal` option, off by default and limited to administrators) also has these variables, with no sandbox (`terminal_door.py`).

## 2. Approved runs outside the sandbox

**What it lets Codex do.** Codex can ask to run a command outside the sandbox. Once approved, that command can use the network and reach any file the app itself can reach.

**Why it's there.** The sandbox blocks network access and limits writable folders, and some everyday tasks need both.

**What limits it.**
- In **Ask for approval** and **Read only**, a person must answer the card. On the chat page, only an active Home Assistant administrator can approve (`server.py`, `ingress_admin`). In **Approve for me**, Codex's own reviewer decides instead of a person (`policy.py`).
- **Allow once** covers a single action. **Allow for this chat** covers the same command in the same folder, or edits to the same files, until the chat is paused or the app restarts. Switching permission modes doesn't end it (`approvals.py`). When a message runs in its own process instead of a shared warm process, the button reads **Allow for this message** and ends when that message finishes.
- A command that was cut off or has a hidden credential on its card can't be allowed. In a scheduled run, any permission request that reaches the app is refused right away (`approvals.py`).
- Requests from the ChatGPT app (Remote Control) are answered inside that app; the chat page's administrator check doesn't apply there.
- After you approve a command, the app doesn't inspect or restrict what that command does.

## 3. Full access

**What it lets Codex do.** Codex runs commands without a sandbox and without asking first (`policy.py`).

**Why it's there.** It's one of the ChatGPT app's standard modes, for owners who accept the risk.

**What limits it.**
- It's off by default (`full_access.py`), and Codex's managed requirements refuse it while off (`gate/requirements.toml`).
- Only an administrator on the chat page can turn it on, after confirming a warning (`server.py`, `change_full_access`).
- Even when enabled, each chat or schedule must still pick **Full access** (`server.py`, `exchange_mode`). A chat in the ChatGPT app can ask for it.
- Turning the switch off resets page chats back to **Ask for approval**, though it doesn't stop a message that's already running.
- Setting the app's **Sandbox mode** option to `read-only` doesn't restrict a **Full access** chat on the page (`policy.py`).
- There are no per-command limits. Only the container boundaries remain: the folders mapped in `config.yaml` and the AppArmor profile, which still allows files and networking in general (`apparmor.txt`).

## 4. The Supervisor manager role

**What it lets Codex do.** The token from item 1 carries the Supervisor `manager` role. A command with network access can use it to install, update, start, stop, restart, and uninstall apps (add-ons).

**Why it's there.** So you can ask Codex to manage Home Assistant apps for you.

**What limits it.**
- The role is `manager`, not `admin`. The app doesn't ask for Docker access, host networking, or Supervisor's full-access flag (`config.yaml`). Supervisor itself, not this app, decides what `manager` can do.
- The sandbox and approval rules from items 1 and 2 apply to commands that use this role, except in **Full access**.
- The app doesn't limit which apps or actions Codex can touch. Codex is told never to remove or stop this app, which is an instruction rather than a technical block (`builtin_instructions.md`).

## 5. The writable configuration folder

**What it lets Codex do.** In **Ask for approval** and **Approve for me**, Codex can edit files in `/homeassistant` without asking (`server.py`, `TASK_WRITABLE_ROOTS`). It can also read `secrets.yaml` and `.storage` there in every mode.

**Why it's there.** Editing automations, scripts, and other configuration files is the app's main job.

**What limits it.**
- In **Read only**, the sandbox blocks writes, so any edit needs approval. Setting **Sandbox mode** (`codex_sandbox`) to `read-only` does the same for **Ask for approval** and **Approve for me** (`policy.py`).
- Codex's sandbox keeps `.git`, `.codex`, and `.agents` directly inside `/homeassistant` read-only. The app opens one exception for Codex's lasting memory in `/homeassistant/.codex/memory` (`memory_home.py`). **Full access** has no such limit.
- The sandbox doesn't hide any file in `/homeassistant` (`codex-bwrap`). Being careful with secrets is an instruction, not a block.
- Codex is instructed to copy a file before changing it (`server.py`, `backup_instructions`), though the app doesn't enforce this. A full backup before every message (**Full backup before every message**, `full_snapshot`) is off by default (`config.yaml`).
- The app doesn't check changes after Codex finishes, and it doesn't undo a bad edit on its own.
