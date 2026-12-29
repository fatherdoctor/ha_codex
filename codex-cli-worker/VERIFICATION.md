# Home Assistant verification

**Codex can check its own work in Home Assistant during a task:** find an entity by name, read fresh entity state,
run the configuration check, read Core logs and read a dashboard's configuration back. From 0.7 these checks run
with the app's own access to Home Assistant, as in the Claude Code add-on: the key is in the environment of the
commands Codex runs, so they need no Home Assistant password and no long-lived token, and the `HA_TOKEN` option has
no effect (see [Credential and recovery boundaries](#credential-and-recovery-boundaries)).

To change a dashboard, Codex makes the change, reads the configuration back and reports what changed, as the
Codex CLI does. No tool renders or screenshots a dashboard. Before version 0.4.0 the app opened dashboards in a
built-in browser with its own Home Assistant user; version 0.4.0 removed that browser, the
**Dashboard verification** user and the two browser options (see [Upgrading from an earlier
version](#upgrading-from-an-earlier-version)).

## Checks and results

- The configuration check runs Home Assistant's own check, the same as **Developer tools**. Codex runs it after it
  changes a YAML file; the app runs no check of its own after the turn.
- A matching state does not prove that an automation's triggers, conditions or actions work.
- From 0.7 no tool of the app runs these checks, so the old tool's bounds do not apply. Log text that a command
  prints reaches the model as it is, other apps' logs included, and can hold personal information or secrets.
- The app saves no dashboard on its own.

The `verification` field stays in the task API, `codex_cli.get_task` and task-result events, and is empty.

## Task tools

From 0.7 the worker registers no tool server of its own that checks Home Assistant: the `home_assistant` server and
its `verify` tool are gone, like the add-on's call and app tools and the automation editor tools. Codex finds
entities, reads states and reads a dashboard back with the Home Assistant MCP server, whose reads need no card, and
runs `ha core check` and `ha core logs` in the shell, with the key in its environment. In Ask for approval each
command that uses the key shows a card before it runs. An accepted command is not a verified outcome: read the
state again.

## Authentication

From 0.7 Codex reads entities, runs the configuration check and reads dashboards with the key in its environment,
as in the Claude Code add-on, not with a role of its own. The app does have the Supervisor role `manager` from 0.6,
and from 0.7 a command of Codex can use it with the key in its environment, for example with `ha` to manage apps
(add-ons); see "Managing apps (add-ons)" in the app reference. The app creates no Home Assistant user.

## Upgrading from an earlier version

Versions before 0.4.0 created a read-only, local-only Home Assistant system user named **Dashboard
verification** for their browser. The first start of the 0.4.0 integration removes it: it reads the user's ID
from the integration's file `codex_cli.browser_identity` in `.storage`, removes that user only if Home Assistant
marks it as a system user with that exact name, deletes the file and writes one line to the Home Assistant log.
A person's account is never removed, even if the file names it. Removing the integration does the same.

The **Enable built-in browser** and **Browser memory limit (MiB)** options are no longer on the Configuration tab.
A value saved by an earlier version is ignored. Screenshots that earlier versions saved in a chat are deleted on
their old schedule, seven days after they were taken, and the chat no longer shows them.

## Credential and recovery boundaries

From 0.7 the key to Home Assistant **is** in the environment of every command Codex runs, as in the Claude Code
add-on: `SUPERVISOR_TOKEN`, `HA_TOKEN` with the same value, and `HA_URL` (`http://supervisor/core`). The app hides
the key's value in logs, steps and permission cards; the options `HA_TOKEN` and `ha_url` have no effect, and a
value an earlier version saved can stay. The sandbox has no network, so in Ask for approval a user is asked before
a command that uses the key. Secret files, which are every
`secrets.yaml` and every file under `.storage` (dashboards kept in storage included),
are excluded from per-file backups and full snapshots. Snapshots made before
0.1.58 are not rewritten; like all backups they are deleted after the retention
period. Those files need Home Assistant backups for recovery. Other files can contain inline
secrets, so this is targeted protection, not complete secret detection.

Run commands from the repository root. The full `pytest` suite needs Linux
(or WSL on Windows), Python 3.14, and the Home Assistant test dependencies; see
[Testing](../CONTRIBUTING.md#testing). Tests under `codex-cli-worker/tests/ha`
use real Home Assistant authentication.
`python codex-cli-worker/tests/codex_verification_smoke.py` uses the pinned CLI and a local mock model
endpoint to check tool discovery and one real `exchange_info` call in both sandbox modes,
while confirming that shell socket connections remain denied. Set `HA_TEST_CODEX`
to the pinned CLI binary when it is not at `/usr/local/bin/codex`. No model account
or paid request is involved.
`codex-cli-worker/tests/test_live_proofs.py` runs the pinned CLI's `app-server` with the worker's own launch
arguments and tool programs, and a local stand-in model, to check what one long-lived process with several
chats would rely on: tool programs start with each thread and report ready, `thread/unsubscribe` unloads a
thread and stops its tools, a resumed thread keeps its history, a turn may change the permission mode without
starting the tools again, `turn/interrupt` ends one turn and leaves the thread usable, two threads run turns at
the same time, and every tool call carries the thread id in `_meta.threadId` (a sub-agent's call carries its own
thread's id). It also prints three start-up times and what Codex does when a second process resumes a thread
that is live. Each tool program runs behind a small relay that logs what Codex sends it; the tool sockets do not
exist in the test, so tool calls fail after Codex has sent them. Set `HA_TEST_CODEX` as above; without the pinned
CLI the tests are skipped, unless `HA_TEST_REQUIRE_CODEX=1` (set in the container job) makes that a failure. The
socket check of the same kind is in
[SANDBOX_TESTING.md](SANDBOX_TESTING.md#the-workers-sockets-and-the-sandbox-live-proof).
CI also builds both container architectures and checks that the image holds no browser. Fixture tests are not a
deployment test of a user's HAOS kernel or AppArmor policy.

Reference: [app authentication](https://contributors.home-assistant.io/apps/guides/communication/).
