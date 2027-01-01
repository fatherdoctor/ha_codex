# Codex integration

The Codex integration connects Home Assistant to the local **Codex for Home Assistant** app. It lets automations, scripts, and Assist start Codex tasks on your configuration folder, check running work, reply to questions, and start the Codex sign-in flow.

## Installation

You don't need to install this integration by hand. The **Codex for Home Assistant** app installs and updates it for you.

Before you start, check [what you need](../../codex-cli-worker/DOCS.md#before-you-start) in [the app's guide](../../codex-cli-worker/DOCS.md#install-and-sign-in). The chat itself lives on the app's web page and works on its own. Adding the integration gives you the Codex device and entities, `codex_cli.*` actions for automations, Home Assistant repairs, and mobile notification buttons. Full details are in the [repository README](../../README.md#installation).

1. Add `https://github.com/fatherdoctor/ha_codex` as an app repository under **Settings** > **Apps** > **Install app** > menu > **Repositories**.
2. Install and start **Codex for Home Assistant**. When it starts, it copies this matching version of the integration into `custom_components/codex_cli` inside your configuration folder.
3. Choose **Open Web UI** and sign in to Codex (see [the sign-in steps](../../codex-cli-worker/DOCS.md#install-and-sign-in) and [sign-in prerequisites](../../README.md#sign-in)).
4. Restart Home Assistant when the notification asks you to.
5. Under **Settings** > **Devices & services**, open **Discovered: Codex for Home Assistant** and choose **Add** > **Submit**. The card can take a minute to show after the restart. If it isn't there, choose **Add integration** > **Codex for Home Assistant** on the same page.

If that doesn't work either, check that the app option **Install the integration** is turned on, look at the app's **Log** tab, and check whether **Codex for Home Assistant** is already in your integrations list (its entry and device are named **Codex**).

### Installing it yourself

If you'd rather install the integration through the Marketplace, HACS, or by hand:

1. Turn off the app option **Install the integration** first so the app won't manage the folder.
2. Add `https://github.com/fatherdoctor/ha_codex` as a custom repository (category **Integration**) in **Settings** > **Marketplace** on Home Assistant 2026.11 or later, or in HACS on older releases. Search won't find **Codex for Home Assistant** until you add that repository. Or copy `custom_components/codex_cli` into `/config/custom_components/codex_cli` (`/config` is the folder the app calls `/homeassistant`).
3. Restart Home Assistant, then add **Codex for Home Assistant** under **Settings** > **Devices & services**.

Marketplace and HACS downloads need a GitHub release that includes `codex_cli.zip`. If a download fails, see [If a download is missing](../../README.md#if-a-download-is-missing). A missing app image is separate: the app store shows the version, but installing or updating the app fails until that image is published.

## Configuration

The integration finds your local **Codex for Home Assistant** app automatically through Supervisor. It sets up a fresh private API token for the app, keeps that token in memory, and saves only the app's non-secret local URL.

You don't need to enter a URL or API token.

## Entities

All entities are diagnostic entities on the **Codex** device:

- **Last task**: Latest task status (`Queued`, `Running`, `Waiting for input`, `Completed`, `Failed`, or `Cancelled`), or `unknown` if there are no tasks yet. Attributes: `task_id`, `turn_id`, `question`, `choices`, `updated_at`, `active_task_id`, and `error`.
- **Active tasks**: How many Codex tasks are active right now. Attributes: `active_task_id` and `total_task_count`.
- **Permission prompts**: How many permission requests the latest conversation raised, with `task_id` and counts by kind (`command`, `command_input`, `file_change`, and `other`).
- **Auth status**: Whether Codex is signed in (`Signed in`, `Saved sign-in does not work`, or `Not signed in`). Attributes: `message`, `has_auth_file`, and `auth_flow_status`.
- **5-hour limit**: Percentage left in your 5-hour usage window, or `unknown` with `reported: false` when Codex omits it.
- **5-hour reset**: When the 5-hour window resets, or `unknown` when unavailable.
- **Weekly limit**: Percentage left in your weekly usage window, or `unknown` with `reported: false` when Codex omits it.
- **Weekly reset**: When the weekly window resets, or `unknown` when unavailable.
- **Disk space used** is the disk space used by the app's data folder. It is `unknown` until the first measurement, then measured at most once an hour.
- **Task running** (binary sensor): On while a task is active.
- **Signed in** (binary sensor): On when Codex has a working sign-in (`sign_in_waiting` is true while a sign-in code is waiting).
- **GitHub connected** (binary sensor): On when the app's GitHub connection is OK. Attributes: `state`, `account`, and `repository_count`.

Every Home Assistant user (including guest or child accounts) can read entity states and attributes, and Home Assistant's recorder saves them. Because of that, entities never hold chat titles, summaries, sign-in codes, or status screen text. Check the app page or call `codex_cli.get_login_status` as an administrator for sign-in codes and URLs.

**Last task** does keep a waiting `question` and its `choices` so automations can answer. Use the `codex_cli_task_result` event for full results. Usage sensors keep the original reset text in `reset_text` and a parsed ISO datetime in `reset` when available.

## Actions

- `codex_cli.start_task` starts a Codex task and requires `prompt`. It returns immediately with `ok: true`, `task_id`, and `status: "queued"`. Codex's answer arrives later in `codex_cli_task_result` or can be read with `codex_cli.get_task`.
- `codex_cli.continue_task`: Continue a saved task. Requires `task_id` and `message`. Works on completed, failed, cancelled, and waiting tasks that still have a saved Codex session.
- `codex_cli.start_login`: Start the Codex device-code sign-in flow and return its state. Optional `force` defaults to `false` (returns the current state if you're already signed in; set `true` to start a new flow anyway). If a sign-in flow is already running, either setting reuses it instead of restarting or cancelling it. Follow the returned instructions to finish signing in. Returns an error if the app can't be reached or refuses the request.
- `codex_cli.logout`: Remove saved Codex sign-in credentials from the app.
- `codex_cli.get_login_status`: Return the current sign-in status.
- `codex_cli.list_tasks`: Return all tasks, or filter with `limit` (1 to 500), `offset` (zero-based), `status`, `order` (`created_asc` or `updated_desc`), and `summary` (boolean for compact entries).
- `codex_cli.get_task`: Return one task by `task_id`, including its conversation in `turns`.
- `codex_cli.cancel_task`: Cancel one task by `task_id`.
- `codex_cli.reply_task`: Answer a waiting task. Requires `task_id` and `reply`. Optional `turn_id` (from `codex_cli_task_result` or **Last task**) makes sure the reply is refused if that question is no longer waiting.

Actions that take `task_id` reject IDs that don't match the app's format (letters, digits, `.`, `_`, and `-`, starting with a letter or digit). Every action requires a loaded integration and returns an error while the integration is setting up, retrying, or unloading.

If a user triggers an action, that user must be an active Home Assistant administrator. Calls with no user (such as an automation triggered on its own) are allowed so automations can run while nobody is there. Tasks still ask for permission in the chat, and no action can approve a permission card.

Actions don't queue messages. Calling `start_task`, `continue_task`, or `reply_task` when all active chat slots are full returns an error, and so does `continue_task` when that chat already has a running task or queued message. The answer buttons of a notification do wait: a tapped answer stays in the queue until a slot is free, while a `reply_task` call that was refused must be made again. Use the app's chat page when you want to queue messages.

Example automation action:

```yaml
action: codex_cli.start_task
data:
  prompt: Can you inspect my Home dashboard and report any obvious issues?
response_variable: started_task
```

### Action examples

Start a task, wait up to five minutes for a result with the same `task_id`, and use its `summary` in a notification. The sequence stops if the wait times out.

```yaml
- action: codex_cli.start_task
  data:
    prompt: Report any obvious issues on my Home dashboard.
  response_variable: started_task
- wait_for_trigger:
    - trigger: event
      event_type: codex_cli_task_result
      event_data:
        task_id: "{{ started_task.task_id }}"
  timeout: "00:05:00"
  continue_on_timeout: false
- action: persistent_notification.create
  data:
    message: "{{ wait.trigger.event.data.summary }}"
```

List the 10 most recently active tasks. Without filters, `list_tasks` returns all tasks, oldest first. The response includes `tasks`, `total`, `next_offset`, and `active_task_id`. To read the full conversation, pass a `task_id` to `codex_cli.get_task` and read `task.turns`.

```yaml
action: codex_cli.list_tasks
data:
  limit: 10
  order: updated_desc
  summary: true
response_variable: recent_chats
```

Continue a saved task. The `task_id` stays the same, each message adds an exchange, and the task status and result reflect the latest exchange. If the saved session is missing, `continue_task` returns an error instead of starting a new chat. New tasks never share context from older chats.

```yaml
action: codex_cli.continue_task
data:
  task_id: "YOUR_TASK_ID"
  message: "Apply the first suggestion from your previous answer."
response_variable: continued_chat
```

Answer a waiting question. `reply` is free text, or you can send one of the options from the event's `choices` list. Passing `turn_id` rejects a late reply if a newer question has already replaced it.

The `codex_cli_task_result` event comes for every chat, including chats on the app's page and scheduled runs, so an automation that answers must choose its chats. This example answers only the task it started, and stops if that task ends without a question or the wait times out.

```yaml
- action: codex_cli.start_task
  data:
    prompt: Check my Home dashboard and ask me before you change anything.
  response_variable: started_task
- wait_for_trigger:
    - trigger: event
      event_type: codex_cli_task_result
      event_data:
        task_id: "{{ started_task.task_id }}"
  timeout: "00:05:00"
  continue_on_timeout: false
- condition: template
  value_template: "{{ wait.trigger.event.data.status == 'waiting_for_input' }}"
- action: codex_cli.reply_task
  data:
    task_id: "{{ wait.trigger.event.data.task_id }}"
    turn_id: "{{ wait.trigger.event.data.turn_id }}"
    reply: "Don't change anything"
```

## Events

When a task completes, fails, is cancelled, or needs input, the app fires the `codex_cli_task_result` event (in addition to any notification). In an automation, `trigger.event.data` includes `task_id`, `turn_id`, `status`, `summary`, `question`, `choices`, `details`, `attachments`, and the nested `response` object. A task cut off by a restart of the app is reported as `failed` once the app runs again, but after a start of the whole box that event can be lost, because Home Assistant may not be ready for it yet.

A task that waits on a permission card sends no event for that wait. The event comes only when the task goes on and ends or asks a question after someone answers the card on the app's page, when the task is cancelled, or when its time limit (**Time limit for a task**, one hour by default) ends it as `failed`. Until then, the signs are the app's **Codex needs permission** notification and the **Permission prompts** sensor, which counts every request the latest conversation raised, also the answered ones.

When Codex blocks a turn for safety, the app fires `codex_cli_safety_blocked` with `task_id` and `turn_id`.

When GitHub access changes, the app or integration fires `codex_cli_github_access`. The event includes `state`, `previous_state`, `reason`, `account` (GitHub login), `missing` and `extra` (repository lists), `permission_problem`, `expires_at`, `addon` (`codex_cli_worker`), and `source` (`worker` or `integration`).

Both senders can report the same change. Filter on `source: worker` to get one alert per reported change. A filter on `source: integration` misses short changes that happen between polls. See [GitHub access monitoring](../../docs/app-reference.md#monitoring).

## Task output

The event, and `get_task`, give the task's `status`, `summary`, `question`, `details`, and `choices`. Read these in the event data or under `task` in the `get_task` response. The first four are plain strings, and whichever automation or notification service receives them decides how to format them. `choices` holds up to three short answers when Codex asks a question, and is empty otherwise. The chat page renders Markdown inside them (see [Formatted messages](../../docs/app-reference.md#formatted-messages)).

To ask Codex for a certain style, add an instruction to the app's `AGENTS.md` from the chat page (**Settings** > **Workspace instructions**). Codex treats it as guidance rather than a strict rule. For Markdown-friendly responses, add:

```md
For the final structured response, use concise Markdown in summary, question,
and details when it improves readability. Use only short lists, emphasis, inline
code, and fenced code blocks. Do not use raw HTML, images, or embedded content.
```

## Assist example

[examples/scripts.yaml](../../examples/scripts.yaml) gives you a starter script you can expose to Assist or another LLM integration.

## Data Updates

The integration polls the app every 30 seconds. Actions that start, continue, reply to, or cancel a task, or start or log out of sign-in, request an immediate refresh right after the app responds.

## Troubleshooting

- **Entities are unavailable**: Check that the **Codex for Home Assistant** app is running. The integration finds its internal URL on its own.
- **The chat page says the integration is missing, out of date, or not connected**: Follow what that banner says: install or update the integration, restart Home Assistant, and add it under **Settings** > **Devices & services**.
- **Setup can't connect**: Restart the **Codex for Home Assistant** app, then reload or re-add the integration so it can send a fresh API token.
- **Codex isn't signed in**: Run `codex_cli.start_login`, or choose **Settings** > **Accounts and connections** > **ChatGPT account** > **Sign in** in the app's chat page.
- **A task needs input**: Call `codex_cli.reply_task` with the `task_id` and `reply`. Any options Codex offered are in `choices` on **Last task** and in the `codex_cli_task_result` event.
- **Notification answer buttons**: When `notify_service` is a mobile app service and Codex offers `choices`, the notification includes a button for each option. Tapping one sends that answer to the app (only taps from an active Home Assistant administrator are accepted). If the app rejects the reply, for example because the question was already answered, the integration logs a warning in Home Assistant's log and makes no new notification.

## Removal

1. Under **Settings** > **Devices & services**, open **Codex for Home Assistant** and delete its **Codex** entry.
2. Stop or uninstall the **Codex for Home Assistant** app if you no longer want it. Uninstalling the app doesn't delete `/config/custom_components/codex_cli`, so delete that folder (or uninstall it in the Marketplace or HACS) and restart Home Assistant if you want everything removed.

## Known Limitations

- Controls a single local **Codex for Home Assistant** app.
- Relies on the app for running tasks, Codex sign-in, and sending notifications.
- Usage-limit sensors read Codex's own account figures. If that read fails, usage is unavailable (`error` explains why and `source` is empty; after a good read, `source` is `rate_limits`). Which windows appear depends on your account and plan; omitted windows stay `unknown` with `reported: false`.
