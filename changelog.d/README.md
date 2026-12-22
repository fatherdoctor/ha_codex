# Change notes

A change that an owner sees adds one file here, in the same pull request:

- `changelog.d/<issue number>.md`, for example `changelog.d/365.md`;
- `changelog.d/<issue number>-<word>.md` for a second note on the same issue, for example `365-editor.md`. The word
  has only letters and digits.

A change that an owner does not see (a refactor, a test, a check) adds nothing. Nobody edits
`codex-cli-worker/CHANGELOG.md` in a feature change: the release pull request moves the notes there.

## The text

A bold sentence that says what changed, then one to five plain sentences. No heading, no list mark in front, no line
that starts with `#`, at most 1,200 characters, UTF-8. For example:

```markdown
**The schedule editor says where the runs go.** A new **Runs in** choice shows the chat a schedule continues, by
name, or **A new chat each run**. A schedule that starts a new chat for each run can be moved to another chat.
```

## The commands

- `python scripts/changelog_notes.py check` prints one line for each problem and changes nothing.
- `python scripts/changelog_notes.py join <version>` is for the release pull request. It puts the notes at the end of
  the entry `## <version> (unreleased)`, in the order of the issue numbers, and deletes the files. This README stays.
  If the command was stopped in the middle, run it again: no note is written twice.
