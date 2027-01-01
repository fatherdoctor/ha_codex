# Updates and rollback

How a release reaches your Home Assistant, how it's tested before tagging, and how a bad release is undone without manual steps on your install.

## How an update reaches an install

This repository is a Home Assistant app (add-on) repository: `repository.yaml` sits at the root and the app lives in `codex-cli-worker/`. Once you add `https://github.com/fatherdoctor/ha_codex` under **Settings** > **Apps** > **Install app** > menu > **Repositories**, Supervisor watches `codex-cli-worker/config.yaml` on the default branch. When its `version` is newer than the installed one, Supervisor offers the update.

The app isn't built on your Home Assistant machine. `config.yaml` points to `ghcr.io/fatherdoctor/codex-cli-worker`, and Supervisor pulls the image tag matching the version. Pushing a `v<version>` tag triggers the release workflow, which builds and publishes both the container images and the HACS/Marketplace ZIP (`codex_cli.zip`).

Because of that, releases follow a fixed order: merge the version change to `main`, push the tag, and wait for the workflow to publish the images and release ZIP. Until the image exists, Home Assistant can see the new version number but can't pull it, so push the tag soon after merging. The app image and the GitHub release with `codex_cli.zip` are separate outputs: a version can have a published image without a GitHub release, and the app's built-in integration install only needs the image.

The integration (`custom_components/codex_cli`) uses the same version number and updates through the Marketplace or HACS from the release's `codex_cli.zip` (or automatically from the app image when **Install the integration** is on).

## Versions

A stable version has three numbers, such as `0.4.0`. Four-number versions (`0.1.81.2`) were used on the earliest fork builds and are still accepted by the release script. A beta version has three numbers followed by `-beta.` and a number, such as `0.4.0-beta.1`. Betas never use four numbers, because Home Assistant can't compare `0.1.81.3-beta.1` against `0.1.81.3`. A beta sorts before the stable version with the same numbers (`0.4.0-beta.2` is older than `0.4.0`).

`scripts/fork_release.py` refuses any stable version that isn't newer than every stable tag, and refuses any beta that isn't newer than every tag (stable or beta). That lets you ship a stable fix while a newer beta is out. A rollback is always a stable version.

The release workflow tags every app image with its version. A stable tag also moves the `latest` image tag, and a beta tag moves `beta`. Any other build, including a manual build of a tag, uses `branch-<name>` and never moves `latest` or `beta`, so rebuilding an older beta won't move `beta` backward.

## Beta builds: for the maintainer only

There is no public beta. Beta builds are only for the maintainer to test before a stable release. A stable release doesn't require one. Never point users to the beta repository URL.

Betas are released from the `beta` branch at `https://github.com/fatherdoctor/ha_codex#beta`. Supervisor treats that URL as a separate repository, so the beta is a separate app:

- It has its own store entry (`Codex for Home Assistant (beta)` from `repository.yaml` on `beta`).
- It has its own data folder and starts empty, with no sign-in, chats, or settings.
- Never install it alongside the stable app, or the integration won't know which app to talk to.
- To switch back, uninstall the beta app, remove the `#beta` repository, and install the stable app (which also starts empty).

The integration's beta is a GitHub pre-release. The Marketplace or HACS shows it only when beta versions are turned on for **Codex for Home Assistant**, and only while it's newer than the latest stable release. Always pair the beta app with the matching beta integration.

### How `beta` and `main` relate

- Every code and documentation change merges to `main` first.
- The `beta` branch is `main` plus four differences: the beta version in `codex-cli-worker/config.yaml` and `custom_components/codex_cli/manifest.json`, its changelog heading, the `(beta)` name in `repository.yaml`, and the beta's release record.
- To cut the next beta, merge `main` into `beta`. On conflicts, keep the beta's version lines, changelog entry, `(beta)` name, and records, then set the new beta version.
- A stable fix while a beta is out ships from `main` as usual. Beta installs pick it up in the next beta, since their version is newer.
- The stable release after a beta (`0.4.0` after `0.4.0-beta.2`) ships from `main`, which already has every change. `fork_release.py` refuses a stable version whose commit isn't on `origin/main`.

A beta still needs a release record, though only for green CI. Put it on `beta` at `release/canary-passes/v<beta version>.json`, and tag from a checkout of `beta`:

```json
{
  "version": "0.6.0-beta.1",
  "commit": "<the full 40-character commit on beta with green CI>",
  "kind": "canary",
  "result": "pass",
  "checks": {"ci": "pass"}
}
```

## On the install: auto-update and a backup first

- **Auto-update:** Turn on **Auto update** on the app's page in Home Assistant so Supervisor installs new versions automatically.
- **Backup before updating:** A manual update in Home Assistant offers to back up the app first. Leave that on. Whether an *automatic* update also makes a backup depends on your Supervisor version, so check your version before relying on it. Restoring a backup is the fallback if a roll-forward update can't be used.
- The app backup saves its `/data` folder, including the Codex sign-in (`/data/codex-home`), chats and logs (`/data/codex_tasks`), and schedules (`/data/schedules.sqlite3`). It skips (`backup_exclude` in `config.yaml`) the documentation cache, data cache, `.ssh`, the GitHub sign-in and socket, files attached to messages (`/data/chat_uploads`, kept 7 days), Codex's generated image copies, and `app-server-daemon`. (Releases before 0.4 stored chats under `/config/codex_tasks`, so rolling back to one of those brings chats back only from a pre-update backup.)

## Before a tag: CI and the update test

Before tagging a stable release, two checks must pass on its commit:

- **CI:** Every workflow on the release commit is green. `fork_release.py` queries GitHub for that commit's check runs, so the release commit must be the tip of a push to `main` (GitHub doesn't run workflows on earlier commits in a push).
- **The update test:** `codex-cli-worker/tests/test_upgrades.py` runs the new version's start steps twice on invented data in the format of 0.7.1 (`codex-cli-worker/tests/fixtures/upgrade-071.json`). In that data, every choice is already saved, questions are open, and follow-ups are waiting. The test checks the questions, the order of the follow-ups, the Codex sessions, the last model and mode, and the schedule with its chat, next run, and history. On each start it checks that the Full access switch stays on, a chat and its schedule keep Full access, and the startup rules allow it. It checks that Remote Control stays on and requests one host start. Stand-ins answer the Codex host commands and the local sign-in check, so the app can show as signed in without starting a new login. Older cases start from 0.6.0 data. The test runs in CI; before a new release, make sure its newest fixture matches the last stable version.

Next, add `release/canary-passes/v<version>.json` on `main`:

```json
{
  "version": "0.6.0",
  "commit": "<the full 40-character commit on main to release>",
  "kind": "canary",
  "result": "pass",
  "checks": {"ci": "pass", "update test": "pass"}
}
```

Then check and push the tag:

```bash
python3 scripts/fork_release.py check-tag 0.6.0   # shows what would be tagged and why; changes nothing
python3 scripts/fork_release.py tag 0.6.0 --push
```

The update test isn't a live image update. It runs this repository's Python code on synthetic files: no released image is started or replaced, and no Codex program runs. It doesn't cover Supervisor's own update, a real ChatGPT or GitHub account, or Home Assistant's restart. A green run therefore says only that the new code reads the saved data; the maintainer's update in the next step checks the rest.

## After the release: the maintainer's update

Back up the app, update it from the app store on your own Home Assistant, restart Home Assistant, and check all eight items once (there's no waiting period):

- sign in;
- change the model;
- change the mode;
- open and continue a chat from before the update;
- a schedule runs;
- GitHub works;
- the sandbox starts (Codex reads a file without asking);
- turn one light on and off.

Add the result to the same release record:

```json
  "after_update": {
    "on": "2026-12-01",
    "checks": {
      "sign in": "pass",
      "change the model": "pass",
      "change the mode": "pass",
      "a chat from before the update": "pass",
      "a schedule runs": "pass",
      "GitHub": "pass",
      "the sandbox starts": "pass",
      "one light on and off": "pass"
    }
  }
```

Record only what a person actually ran and observed. Mark any failed check as `fail`, and leave out any check nobody ran. If a check fails, release a fix or [roll back](#rollback-roll-forward-to-the-last-good-code). A future rollback can only target a version where all eight checks passed.

Lab records in `release/lab-passes/` (used up through `0.5.1`) remain valid rollback targets, though they aren't enough for a new release. Each version can have only one record: `fork_release.py` refuses a version present in both folders.

## What the script refuses

`fork_release.py` refuses to tag a version if any of these are true:

- There is no release record, or `result` isn't `"pass"`.
- A required check is missing or isn't `"pass"`.
- The record already contains `after_update` (nobody can have updated to a version before it's released).
- GitHub shows a red, running, or missing required check for a stable commit, or GitHub doesn't answer.
- The recorded commit isn't on the checked-out branch, or a stable commit isn't on `origin/main`.
- The app (`config.yaml`), integration (`manifest.json`), and changelog (`CHANGELOG.md`) don't all match that version at that commit, or the changelog still says `(unreleased)` or holds more than one version.
- The tag already exists.
- The version isn't newer than the existing tags (see [Versions](#versions)), because Supervisor only offers newer versions.

The tag is placed on the recorded commit, not on the later commit that added the release record.

## Rollback: roll forward to the last good code

Supervisor never offers an older version, so a rollback is a new release whose code is the last known-good version:

```bash
git checkout -b rollback-0.3.8 origin/main
python3 scripts/fork_release.py rollback 0.3.6 --to 0.3.8   # version to restore, and the new version
git commit -m "Roll back to 0.3.6 as 0.3.8"
# open a pull request titled "Release 0.3.8: roll back to 0.3.6", merge it, then on main:
python3 scripts/fork_release.py tag 0.3.8 --push
```

`rollback` restores `codex-cli-worker/` and `custom_components/` to how they were at `v0.3.6` (removing files added since then), sets the new version (without `--to`, it picks the next four-number build, e.g. `0.3.7` becomes `0.3.7.1`; `--to` sets a three-number version like `0.3.8`), puts a single rollback entry in the changelog, and writes a rollback record in `release/lab-passes/`. Home Assistant installs it like any normal update, with no steps needed on the device.

A rollback needs no new tests because its code already ran well on a real Home Assistant. `tag` checks that the target version has its tag and either all eight `after_update` checks or a lab record, and that the rollback differs from that tag only in the version fields and changelog. Any other change is refused as a new release that needs its own checks.

The container image is rebuilt from the restored files. The base image and Codex CLI are pinned by digest and checksum so they stay identical; Alpine packages installed during the build aren't pinned and can be newer than in the original build.

### Stored data

A rollback runs older code against data left behind by the newer release. Any release that changes how the app stores data (conversations, queue, settings, or sign-in) must note it in the changelog with a bullet starting with `Stored data:` and say whether older builds can still read it. `rollback` stops if any release newer than the target has that bullet; check by hand that the older build handles the data, then re-run with `--accept-stored-data`. If it doesn't, use the backup method below.

From `0.6` onward, the app mounts Home Assistant's configuration folder at `/homeassistant` instead of `/config`. Rolling back to `0.5` mounts `/config` again and works: chats, backups, and the change review use paths relative to that folder, and `0.5` ignores `/data/config-path-scan.json`. However, any text you manually changed to `/homeassistant/...` (in workspace instructions, working folder notes, or scheduled prompts) won't work in `0.5`; change those paths back to `/config/...` after rolling back.

### The second way: restore the backup

If rolling forward isn't possible (because stored data changed incompatibly, or the install can't reach the update), restore the app's pre-update backup under **Settings** > **System** > **Backups**. Someone with access to that Home Assistant install must do this step.
