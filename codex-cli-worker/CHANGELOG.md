# Changelog

## 0.8.0-beta.1 - 2026-12-31

This is what changes when you update from 0.7.1 or 0.7.0. If you have 0.7.0, you also get the changes of 0.7.1: clearer guides, unused tools removed, and small repairs to waiting messages, the ChatGPT sign-in and the usage sensors.

### Before you update

- **Turn on the backup option in the update window**, so you can go back if you need to.
- **Do not count on a backup for GitHub and SSH.** Version 0.8 leaves the GitHub sign-in and the SSH folder out of its backups. Older backups may include them. After a restore, check GitHub and SSH; reconnect GitHub and set up the SSH connections that Codex made again if needed.
- **Restart Home Assistant once after the update, when it suits you.** The chat works before that; new sensors and actions come with the restart. If you installed the integration yourself (Marketplace, HACS or a copy by hand), update it there first.
- Stored data: 0.7.1 and 0.7.0 can read what this version saves, with these limits. They drop a waiting message that has only files, and they do not show messages from your phone. They can send a waiting message a second time if you used Send now on it and the delivery was not confirmed. A Codex page that stays open can show an unsent draft as raw text until you close it. To restore the earlier stored data, restore the backup from before the update, subject to the GitHub and SSH limits above.

### New

- **Messages from your phone show up on the Codex page.** With Remote Control on, an open chat shows its messages, steps and replies as they happen, and they are still there after a reload.
- **Send now adds your text to the answer Codex is working on,** so it does not wait in the queue. It works for text without files.
- **A new sensor, Disk space used, shows how much disk space the app's data takes.** It is part of the integration, so it comes after the restart.
- **In Full access, a tool that needs an answer now asks you.** Before, it got a "no" that you never gave.
- **A queued message says when it waits for your answer or your permission.**
- **The app now runs Codex 0.180.0.**

### Repaired: messages and files

- **Text you did not send stays when the app closes.**
- **You can drop a file on the message box, and send files without a text.**
- **A message whose files were removed says so** and asks you to attach them again.
- **Waiting messages are kept** when the saved list can't be read at the start.
- **Your saved chats open even when the disk is full.**
- **A stopped chat says Stopping until its work has really ended.**
- **The chat stays at the end of an answer when more helpers start,** and it says when a picture or a file is left out.
- **An answer that did not arrive is no longer shown as given.** An approval card that you open again shows what you chose.

### Repaired: schedules, sign-in and settings

- **An old schedule window no longer overwrites a newer change,** and it says when a run opens a new chat.
- **A scheduled run that waits for a busy chat survives a change of the time zone.**
- **A sign-in check that did not finish no longer says you are signed out.**
- **Changing the permission mode in an older chat leaves the model for new chats alone.**
- **The page shows the right thinking level for a model without "medium".**
- **Text you type after pressing Save name stays in the field.**
- **The app recognizes a password also in the line of a helper.**
- **If an update of the integration fails, the old one is kept,** and the notice goes away once it works.
- **The starter script in `examples/scripts.yaml` works.**

[Earlier versions](https://github.com/fatherdoctor/ha_codex/releases)
