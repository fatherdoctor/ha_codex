# Changelog

## 0.8.0-beta.1 - 2026-12-31

A test build of 0.8 for the maintainer. The changes since 0.7.1 are listed here.

### Before you update

- **Turn on the backup option in the update window**, so you can go back if you need to.
- **Restart Home Assistant once after the update.**
- Stored data: 0.7.1 can read what this version saves, with two exceptions. It drops a waiting message that has only files, and it does not show messages from your phone. To go back for sure, restore the backup.

### New

- **Messages from your phone show up on the Codex page.** With Remote Control on, an open chat shows its messages, steps and replies as they happen, and they are still there after a reload.
- **A new sensor shows how much disk space the add-on uses.**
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
