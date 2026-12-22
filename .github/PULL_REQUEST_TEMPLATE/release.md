<!-- Release pull request template. Open a release PR with ?template=release.md and a title of "Release <version>".
     Paste the evidence on each line; do not tick a box without it. -->
## Release

Version: `<version>`
Release branch and head commit: `<branch>` at `<sha>`

## Checklist

Do the items in this order. C1 to C7 run on the release head. Merge, then C8, then the tag.

- [ ] **C1 Tests and CI.** Full `pytest` passes on Python 3.14 and every GitHub check passes on the release head, with no skip added during the release. Evidence: the `pytest` summary line and the commit the checks ran on.
- [ ] **C2 Review.** Every pull request in the release passed its closer (a high-risk one also a second read), and one full review of the whole release diff against the last main is done, each finding fixed or declined in writing. Evidence: the list of closer verdicts and the link to the full review.
- [ ] **C3 Versions and changelog.** `codex-cli-worker/config.yaml` and `custom_components/codex_cli/manifest.json` carry the same new version, and the changelog heading no longer says `(unreleased)` and the README Versions table has a row for this version. From 0.6 the PR text names the part (major, minor or patch) and the one reason from the version rule in AGENTS.md (Release, step 1), and the changelog agrees with it. Evidence: both version lines, and the output of `python scripts/check_version_bump.py` and `python scripts/build_hacs_release.py v<version> <folder>` (both exit 0).
- [ ] **C4 Integration copies match.** `codex-cli-worker/integration/codex_cli` is identical to `custom_components/codex_cli`. Evidence: the passing integration-copy check, or an empty diff of the two folders.
- [ ] **C5 Docs and screenshots.** README, DOCS.md and the other files CONTRIBUTING.md lists say what this release does; screenshots are retaken or listed in `screenshots/NEEDED.md`. Evidence: the list of files checked.
- [ ] **C6 Update test.** `codex-cli-worker/tests/test_upgrades.py` passes on the release head, and its fixture is the data of the last stable version. Evidence: the result line and the version of the fixture.
- [ ] **C7 The way back.** The changelog says what a person does before the update and how to go back to the last version, and a change of the stored data has its `Stored data:` bullet. Evidence: the lines of the changelog.
- [ ] **C8 Release record.** `release/canary-passes/v<version>.json` names the release commit with `ci` and `update test` as `pass`, and only because they passed. It is added after the merge, so the tag comes after this item. Evidence: `python scripts/fork_release.py check-tag <version>` passes.
- [ ] **C9 Merge and tag.** Merge to main the way the plan says (a merge commit or fast-forward of the tested head, so the tagged commit is the tested commit), then tag with `python scripts/fork_release.py tag <version> --push`. Never delete a tag; roll back with `fork_release.py rollback`. Evidence: the merge commit, the tag, and the commit the release record names.
- [ ] **C10 Carry forward.** Every fix made on the release branch after the freeze is also in the next branch before the tag. Evidence: the diff check output, empty or listing only intended differences.
- [ ] **C11 After the release.** The maintainer updates their own Home Assistant with a backup, does the eight checks of `docs/updates-and-rollback.md`, and the result goes into the release record as `after_update`. A check that nobody ran is left out. Evidence: the commit of the record.

## Notes

Anything a reviewer should know, such as a deferred item or an exception to the list above.
