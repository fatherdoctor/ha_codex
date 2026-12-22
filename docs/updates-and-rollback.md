# Updates and rollback

How a release reaches a Home Assistant install, how it is tested before it is tagged, and how a bad release is
undone with no action on the install.

## How an update reaches an install

This repository is a Home Assistant app (add-on) repository: `repository.yaml` at the root and the app in
`codex-cli-worker/`. An install subscribes to it once (**Settings** > **Apps** > **Install app** > menu >
**Repositories**, add `https://github.com/fatherdoctor/ha_codex`). From then on the Supervisor reads
`codex-cli-worker/config.yaml` on the default branch, and when its `version` is newer than the installed one, offers
the update. The app is not built on the install: `config.yaml` names an image (`ghcr.io/fatherdoctor/codex-cli-worker`)
and the Supervisor pulls the tag equal to the version, which the release workflow builds and publishes when a
`v<version>` tag is pushed.

So the order of a release is fixed: the version change merges to `main`, the tag is pushed, the workflow publishes the
images and the HACS ZIP. Until the images exist, an install that sees the new version cannot pull it; publish the tag
soon after the merge. The app image and the GitHub release with the HACS ZIP are separate results of that workflow:
a version can have its image and no release. The app's own install of the integration needs only the image.

The integration (`custom_components/codex_cli`) carries the same version and updates through HACS from the release's
`codex_cli.zip`.

## Versions

A stable version has three numbers: `0.4.0`. The first two versions had four (`0.1.81.2`), and the release script
still accepts that form. A beta version has three numbers, then `-beta.` and a number: `0.4.0-beta.1`. A beta never
has four numbers, because Home Assistant cannot compare `0.1.81.3-beta.1` with `0.1.81.3`. A beta comes before the
stable version with the same numbers: `0.4.0-beta.2` is older than `0.4.0`.

`fork_release.py` refuses a stable version that is not newer than every stable tag. It refuses a beta that is not
newer than every tag, stable or beta. So a stable fix can be released while a newer beta is out. A rollback is
always a stable version.

The release workflow publishes the app image under the version. A stable tag also moves the `latest` image tag, and
a beta tag moves `beta`. Any other build, also a manual build of a tag, gets `branch-<name>` and never moves
`latest` or `beta`. So a manual rebuild of an older beta cannot move `beta` back.

## Beta builds: for the maintainer only

There is no public beta. A beta build is for the maintainer only, who may try it before a stable release. A stable
release does not need one. Do not point users to the beta address.

A beta is released from the `beta` branch. Its address is `https://github.com/fatherdoctor/ha_codex#beta`. The
Supervisor treats that address as a different repository from the stable one, so the beta is a separate app:

- It has its own entry in the app store. On the `beta` branch, `repository.yaml` names it
  `Codex for Home Assistant (beta)`.
- It has its own data. It starts with no sign-in, no conversations and no settings.
- Never install it next to the stable app. The integration then cannot tell which app to talk to.
- To go back, uninstall the beta app, remove the `#beta` repository, and install the stable app. The stable app
  starts empty too.

The integration's beta is a GitHub pre-release. The Marketplace shows it only when beta versions are turned on for
**Codex**, and only while it is newer than the newest stable release. Use the beta app with the beta integration of
the same version.

### How `beta` and `main` relate

- Every code and text change merges to `main` first.
- The `beta` branch is `main` plus four differences: the beta version in `config.yaml` and `manifest.json`, its
  changelog heading, the `(beta)` name in `repository.yaml`, and the beta's record.
- To make the next beta, merge `main` into `beta`. Where they conflict, keep the beta's version lines, its changelog
  entry, the `(beta)` name and its records. Then set the new beta version.
- A stable fix while a beta is out is released from `main` as usual. A beta install gets it with the next beta,
  because its own version is newer.
- The stable release that follows a beta (`0.4.0` after `0.4.0-beta.2`) is made on `main`, which already has every
  change. `fork_release.py` refuses a stable version whose commit is not on `origin/main`.

A beta needs a record too, but only for green CI. Its record is on `beta`,
`release/canary-passes/v<beta version>.json`, and the tag is made from a checkout of `beta`:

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

- **Auto-update:** on the app's page, turn on **Auto update**. The Supervisor then installs a new version by itself.
- **Backup before updating:** a manual update in Home Assistant offers to back up the app first; leave it on. Whether an
  *automatic* update also takes that backup depends on the Supervisor version in use, so check it for the
  version you run before relying on it. The backup is the second way back (below), not the first.
- The app's backup holds its data folder, including the Codex sign-in (`/data/codex-home`), and leaves out the
  documentation cache, the data cache, `.ssh`, the GitHub sign-in and the files you attached to a message (`/data/chat_uploads`, kept 7 days) (`backup_exclude` in `config.yaml`). Since 0.4 it also holds the
  chats and their logs (`/data/codex_tasks`). A version before 0.4 looks for them in `/config/codex_tasks`: after a
  rollback to one, the chats come back only with the app backup taken before the update.

## Before a tag: CI and the update test

A stable release is tagged when two things passed on its commit:

- **CI:** every workflow of the release commit is green. The script asks GitHub for the results of that commit, so the
  commit must be the last one of a push to `main`; GitHub runs nothing for the commits before it.
- **The update test:** `codex-cli-worker/tests/test_upgrades.py` starts the new version on the data folder of the last
  release, and the chats, schedules, options and sign-in file are still there. It is part of CI. For a new release,
  check that its fixture is from the last stable version.

Then add the record on `main`, `release/canary-passes/v<version>.json`:

```json
{
  "version": "0.6.0",
  "commit": "<the full 40-character commit on main to release>",
  "kind": "canary",
  "result": "pass",
  "checks": {"ci": "pass", "update test": "pass"}
}
```

Then tag:

```bash
python3 scripts/fork_release.py check-tag 0.6.0   # what would be tagged, and why; changes nothing
python3 scripts/fork_release.py tag 0.6.0 --push
```

The update test uses invented data. It does not cover the Supervisor's own update, a real ChatGPT or GitHub account,
or Home Assistant's restart. The next step does.

## After the release: the maintainer's update

The maintainer backs up the app, updates it from the app store on their own Home Assistant, restarts Home Assistant
and checks each of these once. There is no waiting time.

- sign in;
- change the model;
- change the mode;
- open and continue a chat from before the update;
- a schedule runs;
- GitHub works;
- the sandbox starts (Codex reads a file with no question);
- turn one light on and off.

Then add the result to the same record:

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

Write down only what a person did and saw. A check that failed is recorded as `fail`, and one that nobody ran is left
out. If a check fails, release a fix or [roll back](#rollback-roll-forward-to-the-last-good-code). A later rollback can
go back to this version only when all eight passed.

Versions up to 0.5.1 were tested on a separate test machine instead. Their lab records in `release/lab-passes/` stay
valid as the target of a rollback, but a lab record is not enough for a new release. One version has one record: the
script refuses a version that has a record in both folders.

## What the script refuses

The script refuses a tag when there is no release record or it does not say `pass`; when a check is missing or is not
`pass`; when the record already holds `after_update`, because nobody can have updated to a version that is not released;
when GitHub shows a red, running or
missing check for the commit of a stable release, or does not answer; when the commit is not on the checked-out
branch, or a stable version's commit is not on `origin/main`; when the app, the integration and the changelog do not
all say that version at that commit; when the tag already exists; or when the version is not newer than the tags
named in [Versions](#versions) (the Supervisor only offers a newer version). The tag goes on the
recorded commit, not on the later commit that added the record.

## Rollback: roll forward to the last good code

The Supervisor never offers an older version, so a rollback is a new release whose code is the last good one:

```bash
git checkout -b rollback-0.3.8 origin/main
python3 scripts/fork_release.py rollback 0.3.6 --to 0.3.8   # the version to go back to, and the new version
git commit -m "Roll back to 0.3.6 as 0.3.8"
# open a pull request titled "Release 0.3.8: roll back to 0.3.6", merge it, then on main:
python3 scripts/fork_release.py tag 0.3.8 --push
```

`rollback` puts `codex-cli-worker/` and `custom_components/` back exactly as they were at `v0.3.6` (files added
since are removed), sets the new version (without `--to`, the next four-number build: `next_version('0.3.7')` is `0.3.7.1`; `--to` sets a three-number version such as `0.3.8`), adds a changelog entry above the
existing history, and writes a rollback record. The install takes it as an ordinary update, with no action there.

A rollback needs no new checks, because its code already ran well: `tag` checks that the version it restores has
its own record with every check after its update passed (or an old lab record) and its tag, and that the rollback differs from that tag only in the version
fields and the changelog. Any other change, however small, is refused; that would be a new release and needs its own
checks. The rollback's own record, which the script writes, stays in `release/lab-passes/`.

The image is rebuilt from the restored files. The base image and the Codex CLI are pinned by digest and checksum, so
they are the same; Alpine packages installed in the image are not pinned and can be newer than in the original build.

### Stored data

A rollback runs the old code on the data the newer release left behind. A release that changes how the app stores
anything (conversations, queue, settings, sign-in) must say so in its changelog with a bullet that starts
`Stored data:`, and say whether older builds still read it. `rollback` stops when a release newer than the target has
such a bullet; check by hand that the older build copes, then run it again with `--accept-stored-data`. If it does
not, use the second way.

From 0.6 the app maps Home Assistant's configuration folder at `/homeassistant` instead of `/config`. A rollback to
0.5 maps `/config` again and works: the chats, backups and the change review keep paths relative to the folder, and
0.5 ignores the marker of the one-time path scan (`/data/config-path-scan.json`). Text that the owner changed to
`/homeassistant/...` (workspace instructions, the working folder's notes, scheduled prompts) does not work in 0.5;
change it back to `/config/...` after the rollback.

### The second way: restore the backup

If the roll-forward cannot be used (the stored data changed, or the install cannot reach the update), restore the
app's pre-update backup from **Settings** > **System** > **Backups**. That needs someone with access to the install.
