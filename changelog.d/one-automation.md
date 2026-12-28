**One automation is checked and loaded alone, without the full configuration check.** A change to `automations.yaml`,
`scripts.yaml` or `scenes.yaml` no longer runs `ha core check`, which takes about half a minute on a big
configuration. Codex validates the automation alone, reloads only that one, and reads the change back; if it did not
arrive, Codex reads the log, puts the earlier copy of the file back, reloads and says so. A delete skips the check.
Any other configuration file or a new `!include` still gets the full check before a reload or restart.
