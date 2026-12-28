# Powers that Codex has by design

Codex has five powers in this add-on that can look like a fault. They are intended. This page says what each one does,
why it is there and what limits it, also where a limit does not exist. File names are under `codex-cli-worker/`. The
modes are explained in [Permission modes](../codex-cli-worker/DOCS.md#permission-modes).

## 1. Home Assistant credentials in the shell

**What it lets Codex do.** Each command has the add-on's own Home Assistant credential, as `SUPERVISOR_TOKEN` and
`HA_TOKEN`. With network access, a command can use it to call Home Assistant and the Supervisor.

**Why the add-on has it.** Some work, such as a configuration check, needs the shell and not a Home Assistant tool.

**What limits it.**
- For chats on the page and scheduled runs, the sandbox has no network. A sandboxed command can read the credential
  but cannot call Home Assistant with it (`server.py`, `create_approval_session`). Full access has no such limit.
- The app hides the value in logs, steps and permission cards (`server.py`, `redact`). This does not limit its use.
- Codex gets no smaller credential. It is the same one that the add-on uses (`server.py`, `codex_env`).
- The optional terminal has it too, with no sandbox. It is off by default and for administrators (`terminal_door.py`).

## 2. Approved runs outside the sandbox

**What it lets Codex do.** Codex can ask to run a command outside the sandbox. An approved command can use the network
and the files that the add-on can reach.

**Why the add-on has it.** The sandbox has no network and few writable folders. Some normal work needs more.

**What limits it.**
- In Ask for approval and Read only, a person must answer. On the page, only an active Home Assistant administrator
  can (`server.py`, `ingress_admin`). In Approve for me, Codex's own reviewer decides, not a person (`policy.py`).
- **Allow once** covers one action. **Allow for this chat** covers the same command in the same folder, or changes to
  the same files. It ends when the chat is paused or the app restarts, not when the mode changes (`approvals.py`).
- A command that is cut or has a hidden credential on its card cannot be allowed. In a scheduled run, a request that
  reaches the app is refused at once (`approvals.py`).
- Requests from the ChatGPT app are answered in that app. The page's administrator check does not apply there.
- After approval, the add-on does not check or limit what the command does.

## 3. Full access

**What it lets Codex do.** Codex runs commands with no sandbox and does not ask first (`policy.py`).

**Why the add-on has it.** It is one of the ChatGPT app's own modes, for owners who accept the risk.

**What limits it.**
- It is off by default (`full_access.py`), and Codex's managed requirements then refuse it (`gate/requirements.toml`).
- Only an administrator on the page can turn it on, after a warning (`server.py`, `change_full_access`).
- A chat or a schedule must still choose it (`server.py`, `exchange_mode`). A chat in the ChatGPT app can ask for it.
- Turning it off sets the page's chats back to Ask for approval. It does not stop a page message that already runs.
- The option **Sandbox mode** set to read-only does not narrow a Full access chat on the page (`policy.py`).
- There is no limit per command. What remains is the container: the folders that `config.yaml` maps, and an AppArmor
  profile that allows files and network in general (`apparmor.txt`).

## 4. The Supervisor manager role

**What it lets Codex do.** The credential of row 1 has the Supervisor role `manager`. A command with network access can
use it to install, update, start, stop, restart and uninstall apps (add-ons).

**Why the add-on has it.** So that you can ask Codex to manage apps for you.

**What limits it.**
- The role is `manager`, not `admin`. The add-on does not ask for Docker access, the host network or the Supervisor's
  full access option (`config.yaml`). The Supervisor, not this add-on, decides what the role may do.
- The sandbox and the approvals of rows 1 and 2 apply to commands that use the role, but not in Full access.
- The add-on does not narrow the role by app or by action. Codex is told never to remove or stop this add-on. That is
  an instruction, not a block (`builtin_instructions.md`).

## 5. The writable configuration folder

**What it lets Codex do.** In Ask for approval and Approve for me, Codex can change files in `/homeassistant` without a
question (`server.py`, `TASK_WRITABLE_ROOTS`). It can also read `secrets.yaml` and `.storage` there, in every mode.

**Why the add-on has it.** Editing automations, scripts and other configuration is a main job of the add-on.

**What limits it.**
- In Read only, the sandbox allows no write, so a change needs an approval. The option **Sandbox mode** set to
  read-only does the same for Ask for approval and Approve for me (`policy.py`).
- Codex's own sandbox keeps `.git`, `.codex` and `.agents` directly in the folder read-only. The add-on opens one
  exception, Codex's memory in `.codex/memory` (`memory_home.py`). Full access has no such limit.
- The sandbox hides no file in this folder (`codex-bwrap`). Care with secrets is an instruction, not a block.
- Codex is told to copy a file before it changes it (`server.py`, `backup_instructions`). The add-on does not enforce
  this. A full snapshot before the work is an option, off by default (`config.yaml`).
- The add-on does not check a change after Codex finishes, and it does not undo a bad one.
