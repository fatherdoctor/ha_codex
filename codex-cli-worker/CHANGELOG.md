# Changelog

## 0.8.0-beta.2 - 2027-01-01

A test build of 0.8 for the maintainer. The changes since 0.8.0-beta.1 are listed here.

### Before you update

- **Turn on the backup option in the update window**, so you can go back if you need to.
- **Restart Home Assistant once after the update.**
- **Coming from 0.7?** Please also read [the notes of 0.8.0-beta.1](https://github.com/fatherdoctor/ha_codex/releases/tag/v0.8.0-beta.1).
- Stored data: 0.7.1 can read what this version saves, with two exceptions. It drops a waiting message that has only files, and it does not show messages from your phone. To go back for sure, restore the backup.

### New

- **The answer appears word by word while Codex writes it.** When you stop an answer, the words that were there stay.
- **You can edit a message you sent.** **Edit** stands under the message. The first version stays in the chat, and work that is already done stands.
- **Send now stands beside Queue** while Codex works.

### Repaired: lost connection

- **With Remote Control on, a message or a scheduled task survives a shared connection that stopped answering.** When the chat can't be opened over that connection, the app connects again and then sends the message once. That can take about a minute. We tried it by stopping the connection on purpose. We do not know yet why it stopped answering in beta 1. If it happens again, the app log shows where it got stuck. A connection that stops in the middle of an answer still ends that answer.
- **A message that the network drops says so in plain words.**
- **Typed text is not lost when something fails.**
- **An automation that waits for a task also hears when a restart cut the task off.**

### Repaired: chats and answers

- **The end of a chat stays in view** when the space around it changes.
- **Recent and archived chats switch at once,** and **Load older chats** shows when there is something to load.
- **A chat that you archive, restore or pin stays right,** also in a long list and with two tabs open. A failed move says so.
- **An answer that is only a JSON example stays whole,** and indented code keeps its indentation.
- **Two files with one name can be told apart.**
- **A queued message says what its chat waits for,** also when that chat is not in the loaded list.
- **The permission notification stays right with two requests waiting.**

### Repaired: phone, sign-in and usage

- **On a phone, no text field makes the page zoom in,** and the list of slash commands fits above the keyboard.
- **A sign-out that fails says so and keeps Remote Control on.** After a sign-out, Remote Control says at once that you are signed out. After you sign in again, turn Remote Control off and on once.
- **The usage bars start empty,** and a line says when the usage could not be read. `/status` names the day of each reset.
- **A screen reader hears whether Copy worked.**
- **The guide has a complete example of an automation that answers a question from Codex.**

### From 0.7 to 0.8, and the way back

- **Check GitHub and SSH after restoring a backup.** Backups made on 0.8 leave out the GitHub sign-in and the SSH folder, so connect GitHub and set up SSH connections again. We do not know whether backups made on 0.7 include them; check the connections after restoring one.
- **The new sensor Disk space used needs the restart.** The chat works before it. If you installed the integration yourself (Marketplace, HACS or by hand), update it there first, then restart Home Assistant.
- **Going back to older code without the backup has two more effects.** A waiting message that you sent with **Send now** and that was not confirmed can be sent a second time. A window that is still open can show a saved draft as raw text until you close it.
- **Coming from 0.7.0?** The line on stored data above is about 0.7.1. We did not check whether 0.7.0 can read what 0.8 saves, so go back to 0.7.0 only with the backup. What 0.7.1 changed is under Earlier versions.

[Earlier versions](https://github.com/fatherdoctor/ha_codex/releases)
