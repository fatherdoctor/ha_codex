# Changelog notes waiting for a release

Each pull request that changes what owners see adds one Markdown file here, instead of editing
`codex-cli-worker/CHANGELOG.md`. Open pull requests then never edit the same lines, so they do not conflict.

- Name the file after the change, in lowercase words with hyphens: `copy-code-block.md`. The release joins the
  files in name order.
- Write the note for an owner, as it should read in the changelog: one Markdown bullet, or a few. For example:

  ```markdown
  - **Copy a code block.** Each code block in a chat message has a **Copy** button at its top left.
  ```

- A pull request that changes the app, the integration or a release script with nothing for owners to see (a
  refactor, a test) adds no file and gets the `no changelog` label instead.

`python scripts/changelog_d.py check` fails a pull request that changes the app, the integration or a script under
`scripts/` without a file here or the label. An edit to `codex-cli-worker/CHANGELOG.md` counts only for a branch that
starts before this folder existed. The release pull request runs `python scripts/changelog_d.py join <version>`: it adds every note to
the `## <version> (unreleased)` entry of the changelog and deletes the files. Details: CONTRIBUTING.md, "Releases".
