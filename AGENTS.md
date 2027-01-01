# AGENTS.md

## What this is

ha_codex is a public fork (MIT) of moryoav/home-assistant-codex: a Home Assistant app (add-on) that runs the Codex
CLI against a configuration folder, and a custom integration (`codex_cli`) that exposes it to Home Assistant.
Pre-release: the app image is published for each version and tag `v0.3.6` exists, but no version is called stable
and no GitHub release holds `codex_cli.zip` yet. An install is offered an update only when a merge to `main` changes
the version.

## Commands

- Test, everything: `pytest` - green is `N passed` (a few skipped is normal). Needs Linux, Python 3.14 and
  `pip install pytest-homeassistant-custom-component==0.13.374 flask pyyaml requests websocket-client`
  (the newest pair in `.github/workflows/verification.yaml`; that plugin pins Home Assistant Core). The workflow
  also runs `python codex-cli-worker/tests/install_frontend_test_deps.py` (requirements of the Home Assistant
  components the tests load); run it if a test fails on a missing module.
- Test, worker only: `pytest codex-cli-worker/tests --ignore=codex-cli-worker/tests/ha --ignore=codex-cli-worker/tests/test_sensor.py` -
  green is `N passed` with a few skipped, exit 0 (2009 passed, 38 skipped on Python 3.13 when this was written). Python 3.12 or
  later with `pip install pytest pytest-socket aiohttp flask pyyaml requests websocket-client`; no Home Assistant needed.
  Do not use `python -m unittest discover` here: it stops at import errors. The two `--ignore` paths are the tests that
  import `homeassistant` (the folder `codex-cli-worker/tests/ha/`, which also needs `voluptuous`, and `test_sensor.py`);
  they run only in the full run above. `pytest-socket` is the plugin that the `*_socket_test.py` files and
  `test_tool_socket_char.py` import; without it, 3 files fail at collection and 19 tests fail.
- Check versions and build the HACS ZIP: `python scripts/build_hacs_release.py v<version> <output folder>`, with
  `<version>` from `custom_components/codex_cli/manifest.json` - green prints the path of `codex_cli.zip`, exit 0.
- Check whether a version may be tagged: `python scripts/fork_release.py check-tag <version>` - changes nothing;
  `refused: no release record ...` with exit 1 is the expected answer until a release is being prepared.
- Build: none for the integration. The worker image (`docker build codex-cli-worker`) and the browser checks
  (`node codex-cli-worker/tests/browser_*.cjs`) need Docker, or Node 22 with Playwright; they run in the
  Verification checks workflow, and CONTRIBUTING.md says how to run them by hand.
- Run: only inside Home Assistant OS or Supervised, by a person; `python codex-cli-worker/tests/web_fixture.py`
  serves the chat page alone on port 9137 with temporary data, without Home Assistant or Codex.
- Code checks: `python scripts/code_checks.py` - green ends `code_checks: ok (...)`, exit 0; the warning line it
  prints is not a failure. `test_code_checks.py` exercises the checks on temporary files.
- Before a push: the full `pytest` run, or the worker-only run when 3.14 is not at hand (say which in the PR).

## Layout

| Path | What is there |
|---|---|
| `codex-cli-worker/` | the app: `server.py` (API and chat page), `policy.py`, `approvals.py`, `run.sh`, `Dockerfile`, `config.yaml` (options and the app's version) |
| `codex-cli-worker/web/` | the chat page (plain JavaScript and CSS, no build step) |
| `codex-cli-worker/tests/` | every test: `test_*.py`, the Home Assistant tests in `ha/`, browser checks `browser_*.cjs` |
| `tests/compat/` | the compatibility drivers: one script per step of an upgrade check on a lab, run by a compatibility runner (its README) |
| `custom_components/codex_cli/` | the integration; `manifest.json` holds its version |
| `scripts/` | `build_hacs_release.py`, `fork_release.py` (tag after the checks, rollback), `check_unreferenced_images.py`, `code_checks.py` (file size, globals by name), `changelog_notes.py` (check the change notes, join them at a release) |
| `changelog.d/` | one small file for each change note, until a release joins them into the changelog (its README has the rule) |
| `release/` | `canary-passes/`: the record of each release, with the checks before the tag and after the update; `lab-passes/`: the old lab records, still valid for a rollback, and the rollback records |
| `docs/` | `app-reference.md`, `updates-and-rollback.md`, design notes under `design/` |
| `ci/` | workflow files staged for the maintainer to copy into `.github/workflows/` |
| `examples/`, `screenshots/` | the example script; the screenshots, which `screenshots/SCREENSHOTS.md` says how to retake |

## Copy this

Files that meet the code standard, to copy when you write something like them. Each later refactor pull request that
lands a clean module adds one line here; code that misses the standard is never listed.

- `codex-cli-worker/task_store.py` - a store that owns its state and its lock, takes what it needs from the rest of
  the worker as arguments, and holds the one atomic JSON writer (`atomic_json_write`) that the rest of the worker
  writes `task.json` through; its tests are in `codex-cli-worker/tests/test_task_store.py`.
- `codex-cli-worker/ha_client.py` - the one Home Assistant client: callers pass the token and their own limits
  (`WsLimits`, `read_limited`'s byte limit and deadline) and turn its error kinds into their own messages, so no
  Home Assistant text leaks by default; its tests are in `codex-cli-worker/tests/test_ha_client.py`.

## Rules

- Work on a branch and open the pull request inside this fork, base `main`. Never push to `main`, and never open
  a pull request, issue or comment on the upstream repository.
- This repository is public from its first commit: commit messages and pull request text are written for a
  stranger - plain, complete, no private shorthand, no names or details of any real home.
- A commit may end with a `Co-Authored-By:` line for the agent; never a session link or other URL back to an
  agent session, in a commit or a pull request.
- US English in code, comments, documentation and commit messages.
- Every bug fix and new feature has an open issue. Claim it (assign yourself, or comment "working this") only when
  you start the work, and only after you check it has no assignee and no claim comment from someone else. If someone
  else has claimed it, do not start. An unclaimed issue is open to anyone. The pull request names the issue.
- A pull request follows `.github/pull_request_template.md` and stays a draft until it is ready for review.
- Every pull request gets an independent adversarial review before it merges; each finding is fixed, or declined
  in writing with the reason.
- A review fails a pull request only for a blocker. Its verdict line then starts `FAIL <CLASS>:` with exactly one
  class: `MAIN-PATH` (a wrong result in normal use), `DATA-LOSS`, `SECURITY` (the strict bar only where an outside
  party can reach the app), `GUARD` (a guard or permission weakened), `LIVE-SAFETY` (harm to a running home),
  `BUILD` (the build or tests broken), `CONFLICT` (it does not merge) or `SECRET-MSG` (it can leak a secret or
  send something to a person). Wording, stale text, documentation mismatches, test-only findings and style never
  fail a review: the verdict is `PASS WITH FOLLOW-UPS`, the pull request merges, and each follow-up is one line
  `severity | finding | pull request` for a later issue.
- A change to permissions, approvals, sign-in, the sandbox, remote control or writes under `/homeassistant` states its
  safety reasoning in the pull request and comes with tests that fail without it.
- No directory restriction (a folder hidden, read-only or not writable in the sandbox) unless it has been checked
  against the app's existing writable roots (`/homeassistant`, `/share`, `/media`, `/addon_config`); keep the same file access. Say the check in the PR.
- Keep the pins: the base image by digest, the packaged Codex CLI by version and checksum, no self-update
  (`codex-cli-worker/tests/test_fork_pins.py` checks them). Moving a pin is its own pull request.
- The app and the integration carry one version: `codex-cli-worker/config.yaml` and `manifest.json` change
  together. Version bumps happen only in the release pull request, never in a feature merge: a feature leaves
  both version lines alone (`scripts/check_version_bump.py` fails it otherwise).
- A change that an owner sees adds one file `changelog.d/<issue number>.md` (the form is in `changelog.d/README.md`);
  any other change adds none. Do not edit `codex-cli-worker/CHANGELOG.md` in a feature: the release pull request
  joins the notes into it.
- Update the documentation a behavior change touches, in the same pull request (the list is in CONTRIBUTING.md).
- Screenshots are never faked or mocked up; a missing one is listed under "Not taken yet" in
  `screenshots/SCREENSHOTS.md`.
- Tests and fixtures use invented data only: no real tokens, device codes, logs or Home Assistant configuration.
- Keep the fork's differences from upstream small and separate, so an upstream release can still be merged.

## Code standard

Five rules for every change. `scripts/code_checks.py` checks rules 2 and 4; review checks the rest.

1. Delete before you move: remove dead code and old paths first, then move or split what is left.
2. No source file past 1,000 lines of code unless `SIZE_EXEMPT` in `scripts/code_checks.py` lists it with the reason.
   The check skips blank lines, Python comment-only lines and docstrings. For other languages it looks for
   comment markers at the start of a line, so lines in a block comment that starts after code can count.
   Split a file where that makes it clearer. Never shorten or join code to win lines. The pull request that
   brings a listed file under the limit removes its entry.
3. No special case bolted into a busy function: give the case its own function, or change the design that needs it.
4. No helper that hands out any module global by name (`globals()[name]` in a `__getattr__` and the like): name the
   global, or pass the object it needs.
5. One model for each concept: one outcome type, one Home Assistant client, one transport, not a second copy beside
   the first.

The full strict review against these rules runs at milestones (each release, and before a large refactor), not on
each pull request; tests that patch names inside `server.py` are counted as a warning, and the count should go down.

## Release

No stable release yet. The image build workflow publishes the app image for each version, and tag `v0.3.6` exists.
No GitHub release holds `codex_cli.zip` yet: the release workflow stays disabled until the first release is planned.
When one is:

1. In a pull request titled `Release <version>`, set the same version in `codex-cli-worker/config.yaml` and
   `custom_components/codex_cli/manifest.json`; a version has three numbers. A beta is `<three numbers>-beta.<n>`,
   made on the `beta` branch for the maintainer only
   ([Versions](docs/updates-and-rollback.md#versions)). From 0.6 the largest change sets the number: a minor
   (0.x.0) adds a feature area or screen, removes or renames something an owner uses, moves the owner's data, or
   changes what Codex may do; a patch (0.x.y) only fixes, tidies or explains, and may add a small option that restores
   or completes what the minor already has. The first release a stranger may install with no help from us is 1.0
   (the refactor is done, the release steps passed twice in a row, the public README is the only guide needed); after
   1.0 a breaking change takes the major number. 0.5.1 keeps its name.
2. CI is green and the update test passes on the release commit, and the record
   `release/canary-passes/v<version>.json` says so. A beta needs green CI only. The maintainer's checks on a real
   Home Assistant come after the release and are added to the record then. Never record a check that nobody ran
   ([Before a tag](docs/updates-and-rollback.md#before-a-tag-ci-and-the-update-test)).
3. The commit that removes `(unreleased)` from the changelog heading is the one tagged, by the maintainer, with
   `python scripts/fork_release.py tag <version> --push`; the release workflow then builds the images and the HACS ZIP.
4. A bad release is undone with `fork_release.py rollback`, never by deleting a tag.

`.github/workflows/upstream-watch.yml` opens one issue when upstream releases something newer.

## Do not touch

- `main`, tags and GitHub releases - the maintainer's, after review and the checks.
- `.github/workflows/` - an agent's token usually cannot push there; put the changed file in `ci/` and say so in
  the pull request. Never enable the release, image build or Pullfrog workflows.
- `codex-cli-worker/policy.py` - the permission modes of the packaged Codex on an install. It is product code, not
  guidance for working here; change it only when the task is a change of the modes, with the review above.
- `LICENSE`, `codex-cli-worker/web/assets/vendor/` - upstream's and third parties' text.
- Any real Home Assistant install: nothing in this repository is to be tested against a home that people live in.
  The one exception is the maintainer's own update to a release or a beta on their own Home Assistant, with the checks
  after it; an agent never does that.

## Read more

- `README.md` - what it does and how a person installs it.
- `CONTRIBUTING.md` - test setup in full, manual checks, what a pull request holds.
- `SECURITY.md` - reporting a vulnerability, and what the app can reach.
- `docs/updates-and-rollback.md` - how a release reaches an install, the checks, rollback.
- `codex-cli-worker/DOCS.md` (the short guide), `docs/app-reference.md` (the detail behind it), and `VERIFICATION.md`
  and `SANDBOX_TESTING.md` in `codex-cli-worker/` - options, the verification tools and the sandbox checks.
- `codex-cli-worker/CHANGELOG.md` - what each version changed.
