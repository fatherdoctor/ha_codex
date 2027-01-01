**An automation that waits for a Codex task now also hears when a restart of the app cut the task off.** After the
start, the app sends the `codex_cli_task_result` event with the status `failed` once for each such task. If Home
Assistant does not answer yet, the app tries again for about a minute and then writes the loss in its log. The events of
a cancelled task and of a task that could not start now also have `turn_id` and `choices`, like every other result.
