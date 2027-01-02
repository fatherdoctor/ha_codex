# Changelog

### Updating from 0.7 to 0.8

- **Turn on the backup option in the update window.** Restoring that backup is the sure way back, but it also takes your chats and settings back to that moment.
- **A restore does not bring back GitHub or SSH.** The app's backup settings leave out the GitHub sign-in and the SSH folder. After a restore, connect GitHub again and set up the SSH connections that Codex used again.
- **Restart Home Assistant once after the update.** The chat works before that, but the new **Disk space used** sensor comes only with the restart. If you installed the integration from the Marketplace, HACS, or by hand, update it there first.
- **New: Send now.** While Codex answers, this button adds your text to the current answer instead of leaving it in the queue.
- **Coming from 0.7.0?** Read the notes of 0.7.1 too, under **Earlier versions** below. What these notes say about going back is about 0.7.1; from 0.7.0, count on the backup only.
- Stored data: 0.7.1 can read what 0.8 saves, with these exceptions. It drops a waiting message that has only files, and it does not show messages from your phone. It does not show or send a waiting message that **Send now** may already have delivered. The message box starts empty; a draft typed in 0.8 comes back when you update again in the same browser.

## 0.8.0-beta.3 - 2027-01-01

A test build of 0.8 for the maintainer. The changes since 0.8.0-beta.2 are listed here.

### Before you update

- **Turn on the backup option in the update window**, so you can go back if you need to.
- **Restart Home Assistant once after the update.**
- **Coming from an older version?** Please also read the notes of [0.8.0-beta.2](https://github.com/fatherdoctor/ha_codex/releases/tag/v0.8.0-beta.2) and [0.8.0-beta.1](https://github.com/fatherdoctor/ha_codex/releases/tag/v0.8.0-beta.1).
- Stored data: 0.7.1 can read what this version saves, with four exceptions. It drops a waiting message that has only files, and it does not show messages from your phone. It can send a waiting message again that **Send now** may already have delivered, and the message box can show the raw data of a saved draft. The last two are repaired after this beta: 0.7.1 then skips that waiting message, and the message box starts empty. To go back for sure, restore the backup.

### Repaired: long chats with Remote Control on

- **A message or a scheduled task in a long chat starts again.** In beta 1 and beta 2 it could fail with "The shared connection is not ready". The app asked Codex for the whole history of the chat each time it opened it, and read the answer slowly. In a long chat that took longer than the app waits. Now it leaves the history out. We tried it with a made-up chat with 300 MB of history: beta 2 gave up after 45 seconds, and this version opens it in about 1 second. We have not tried it yet with Remote Control signed in.

### Repaired: settings of a new chat

- **If the page can't read your settings back after a change, New chat tries again first.** If that fails too, your draft stays, and the page shows how to try again.
- **Chat settings tell you when a saved choice did not carry over to New chat.** The current chat keeps its choice.

[Earlier versions](https://github.com/fatherdoctor/ha_codex/releases)
