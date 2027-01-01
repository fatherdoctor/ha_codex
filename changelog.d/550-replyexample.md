**The integration guide now has a complete example of an automation that answers a question from Codex.** The example
answers only the task it started, because the `codex_cli_task_result` event comes for every chat. The guide also says
that `codex_cli.reply_task` returns an error when all chat slots are full, while an answer button of a notification
waits. A task that waits on a permission card sends no event for that wait, and the guide names the signs to look for.
