# Changelog

## 0.7.0 - 2026-12-29

### Before you update

- **Turn on the backup option in the update window**, so you can go back if you need to.
- **Restart Home Assistant once after the update.**
- **Coming from 0.6 or older?** If you wrote your own AGENTS.md and it mentions `verify config_check`, change that to `ha core check`.

### New in 0.7

- **Use Codex from your phone.** Connect the ChatGPT app to your Home Assistant. It's off until an administrator turns it on, but if you had it on before version 0.5.0, it comes back on by itself. Messages you send from the phone don't show up on the Codex page yet.
- **Codex can now control more of Home Assistant itself**, including restarting it, managing apps, and reading logs. It still follows the permission mode you pick for each chat.
- **Fewer "Should I go ahead?" questions.** If you ask for something clearly, Codex just does it.
- **Easier questions.** When Codex needs you to choose, you get buttons to tap.
- **Your unsent message survives a page reload.**
- **You can see what's going on.** The page tells you if the connection drops, if Stop worked, and which chats have a new answer.
- **Faster edits** to a single automation, script, or scene. If something fails, Codex says so.

[Earlier versions](https://github.com/fatherdoctor/ha_codex/releases)
