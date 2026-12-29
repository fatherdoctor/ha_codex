# Change notes

A change that an owner sees adds one file here, in the same pull request:

- `changelog.d/<issue number>.md`, for example `changelog.d/365.md`;
- `changelog.d/<issue number>-<word>.md` for a second note on the same issue, for example `365-editor.md`. The word
  has only letters and digits.

A change that an owner does not see (a refactor, a test, a check) adds nothing. Nobody edits
`codex-cli-worker/CHANGELOG.md` in a feature change: the release pull request moves the notes there.

## The text

A bold sentence that says what changed, then one to five plain sentences. **Only the bold sentence goes into the
changelog**, as one list line, because the add-on page shows the changelog and it must stay short. So the bold sentence
must make sense alone. The plain sentences are for release notes and for readers of the repository.

The note starts with the bold sentence, and its `.`, `!` or `?` stands inside the bold text; the check refuses a note
without it. No heading, no list mark in front, no line that starts with `#`, at most 1,200 characters, UTF-8. For
example:

```markdown
**The schedule editor says where the runs go.** A new **Runs in** choice shows the chat a schedule continues, by
name, or **A new chat each run**. A schedule that starts a new chat for each run can be moved to another chat.
```

## The changelog holds one version

Home Assistant shows `codex-cli-worker/CHANGELOG.md` whole in its update window. So the file holds only the version
that is being released, then one line: the link **Earlier versions** to the releases on GitHub. It has at most 60
lines. The text of an older version stays in Git, at its tag, and in its published release.

- **A beta says only what is new since the beta before.** It does not repeat the "Before you update" lines of that
  beta. A beta with nothing new to do before the update has no such part.
- **A full release after betas has one entry for the whole release**, with everything a person does before the update.
  Its betas are not in the file. If a beta changed the stored data, the full release has that `Stored data:` line too.

## The commands

- `python scripts/changelog_notes.py check` prints one line for each problem and changes nothing.
- `python scripts/changelog_notes.py join <version>` is for the release pull request. It puts the bold sentence of
  each note at the end of the entry `## <version> (unreleased)`, in the order of the issue numbers, and deletes the
  files. Write that heading above the old entry first; the command takes the old entry out and keeps the link line. Run
  it also when there are no notes. Their full text stays in the Git history; take it from there for release notes. This README stays. If the
  command was stopped in the middle, run it again: no sentence is written twice.
