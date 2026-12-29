# Changelog

## 0.7.0 - 2026-12-29

### Before you update

- **Turn on the backup in the update window.** To go back, restore that backup.
- **Codex now gets the app's own access to Home Assistant, as in the Claude Code add-on.**
- **If your own AGENTS.md names `verify config_check`, replace that paragraph with "run `ha core check`".**
- **Restart Home Assistant once after the update.** The integration changed too.

### What is new

- **Remote Control is back.** The ChatGPT app on your phone can work with Codex on this Home Assistant. It is off until an administrator turns it on; if it was on before 0.5.0, it starts again by itself. A message sent from the ChatGPT app does not show on this page yet.
- **A clear request is carried out without a second "Go ahead" question.**
- **A question with choices stands in a card.** A chat that waits for your answer is not deleted by the retention time.
- **Typed text that was not sent stays after a reload.** Enter makes a new line on a touch device and sends everywhere else.
- **The page says more about what is going on.** It says when the connection is lost and whether Stop worked, and a chat shows a dot for an answer you have not seen. Stop also ends the helpers that Codex started.
- **Home Assistant work is faster and clearer.** One automation, script or scene is changed by itself, and a failed action is reported as failed.

[Earlier versions](https://github.com/fatherdoctor/ha_codex/releases)
