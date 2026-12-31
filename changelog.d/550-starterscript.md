**The starter script in `examples/scripts.yaml` now works.** It checks the prompt, starts the Codex task and returns
the task ID without waiting for the answer. The old script had a stop step that Home Assistant refuses, and it looked for
the task list in the wrong place. When all chat places are taken, the script now stops with the error of the
`codex_cli.start_task` action. If you copied the old script, copy it again.
