# Sandbox compatibility workaround and verification

This worker includes a temporary workaround for [upstream Codex issue #44329](https://github.com/openai/codex/issues/44329), reported in the project this one started from as [issue #9](https://github.com/moryoav/home-assistant-codex/issues/9).

## Scope

The `codex-bwrap` wrapper recognizes Codex's internal, harmless `/bin/true` or `/usr/bin/true` proc-mount probe by its namespace flags and exact command after `--`. Only that probe uses `codex-bwrap-probe.py`. On failure, the helper changes complete, recognized `Can't mount proc on /proc` diagnostic lines to `Can't mount proc on /newroot/proc`, preserving the original failure status. This lets Codex select its own no-proc fallback.

No Bubblewrap arguments are removed, permissions are not expanded, and normal task commands continue through the original direct `exec` path with `--cap-drop ALL`. That proc-mount workaround does not change the CLI version, model choices, integration or sandbox defaults. There is no automatic downgrade to `danger-full-access`.

The no-proc fallback is not identical to mounting a fresh `/proc`: it retains the other sandbox restrictions but can expose some process metadata from the app container. This workaround does not add host PID access.

## Readiness diagnostics

The worker now verifies a real Codex sandbox execution in addition to the raw Bubblewrap namespace check. It uses the selected `read-only` or `workspace-write` mode, `/homeassistant` working directory, and worker environment. The command is `/bin/true`, not an AI task. Errors and timeouts leave readiness false and block task launch; login and diagnostics remain accessible.

The execution probe has its own 20-second timeout (`CODEX_SANDBOX_PROBE_TIMEOUT_SECONDS`), separate from the 5-second raw Bubblewrap probes. It starts Node, the native CLI, and several Bubblewrap processes, so slow or busy hardware needs more time, and a timeout would otherwise block every task.

In `/health`, `sandbox_readiness.namespace_probe.codex_probe` reports the actual execution result when the raw namespace check succeeded. The standalone `proc_probe` is still included, even when Codex fails. A failed standalone proc mount with successful Codex execution is allowed, but the log no longer promises that a fallback was used merely because a raw namespace test passed.

`danger-full-access` keeps its existing behavior and skips sandbox probes.

## Automated tests

Run the standalone worker tests from the repository root:

```sh
python -m unittest discover -s codex-cli-worker/tests -v
```

For the full suite, including the Home Assistant integration tests, run `pytest`
in a Linux or WSL environment with the dependencies described in
[Testing](../CONTRIBUTING.md#testing).

The fake-Bubblewrap tests cover both true-command paths, recognized error reasons and line endings, unchanged unrelated errors, successful probes, capability dropping, preserved descriptors and signal termination, direct-exec PID identity, help/version calls, and task arguments that must not be mistaken for the internal probe. Readiness tests cover both sandbox modes, real-probe failures despite raw namespace success, timeouts, missing CLI, and unrestricted-mode bypass.

These tests do not prove HAOS/AppArmor compatibility or filesystem isolation on the affected host.

### The worker's sockets and the sandbox (live proof)

`codex-cli-worker/tests/test_sandbox_sockets.py` runs the pinned Codex CLI with a local stand-in model and
asks it to run one probe command. The probe tries to connect to a stream socket at the path of each socket the
worker serves (the `.serve(DATA_ROOT / ...)` lines in `server.py`; a new socket joins the test by itself).

| Mode | What the test expects |
|---|---|
| Read only, Default, Auto-review | the probe gets `EPERM` for every socket, and no socket accepts a connection |
| Full access | the probe reaches every socket (skipped where the managed requirements leave the mode out) |
| Default, an escalated command the person approves | the probe runs outside the sandbox and reaches every socket |
| Auto-review, an escalated command Codex's reviewer allows | the same, and the person is not asked |
| Auto-review, an escalated command the reviewer denies | the probe does not run |
| No Codex (the control) | the probe reaches every socket |

The first row is the protection that lets a tool request be trusted without a key: with no network, Codex's
seccomp filter denies `connect` on a Unix socket too. The two escalated rows are what an approved command
outside the sandbox can reach; the test keeps them visible, so a reader of the permission model finds them
here and not only in the code.

It runs in the Verification checks container job. By hand, with the pinned package unpacked anywhere:

```sh
HA_TEST_CODEX=/path/to/codex-package/bin/codex python -m unittest codex-cli-worker/tests/test_sandbox_sockets.py -v
```

It needs Python 3.12 or later with the worker's test packages, no account and no network. Without the pinned
CLI each test is skipped. The container job sets `HA_TEST_REQUIRE_CODEX=1`, which turns a missing or
wrong-version CLI into a failure, so a move of the Codex pin must also move `PINNED_VERSION` in
`test_live_proofs.py` (`test_fork_pins.py` checks that the two agree). Under `pytest`, the Home Assistant test
plugin blocks sockets; these tests allow only 127.0.0.1 and Unix sockets for themselves.

### HAOS parser and policy ABI

HAOS 16–18.5 pins AppArmor 3.1.7. The profile keeps `abi <abi/3.0>,` so
`network_v8` and `ptrace` mediation participate in compilation. Do not pass a
policy-feature override to the compatibility check.

The 3.1.7 source is the HAOS buildroot release tarball, SHA-256 checked against
[the HAOS buildroot pin](https://github.com/home-assistant/buildroot/blob/5c344b3789e3/package/apparmor/apparmor.hash).
Tests compile the actual shipped source with local and repository-prefixed
Supervisor names. A local offline compile does not prove that the kernel
accepts a load.

The `AppArmor 3.1.7 enforcement` CI job runs `apparmor_317_check.py build` to
build the pinned parser and download the image's SHA-256-verified Codex CLI
bundle, then runs `apparmor_317_check.py enforce` on a disposable Ubuntu runner
using its real kernel features. It installs `/opt/codex-sandbox/bwrap`,
`/opt/codex-sandbox/codex-bwrap-probe.py`, and the native `/usr/bin/bwrap` as
`/opt/codex-sandbox/bwrap.real`, loads both Supervisor profile prefixes
(`local_codex_cli_worker` and `f3c0ffee_codex_cli_worker`), starts the pinned
`codex app-server` over stdin and stdout under each profile, and sends
`command/exec` in `read-only` and `workspace-write`, with both a pipe and a
terminal (PTY).

Each command must carry the `<profile>///opt/codex-sandbox/bwrap.real (enforce)`
label with `NoNewPrivs=1`, fail to read the process files of its parent
(`app-server`) and of a sibling, read the `/homeassistant` marker, and write
that marker only in `workspace-write`. Missing enforcement support fails the
job; it never silently skips. The script refuses to touch an existing
installation and removes only its own profiles and fixture files at the end.

**Install a version update before testing an AppArmor change.** On the test
machine's Supervisor, `ha apps rebuild` does not reload the profile. A
same-version rebuild does not reload it. Use a candidate with a higher version
and an add-on version update, then confirm the os-agent profile-load record. Do
not count a rebuild against a stale loaded profile as a test of this policy.

## HAOS verification before release

For changes to the wrapper or pinned CLI, build and install a candidate worker image in a test environment, keeping the existing protection and AppArmor settings. On the affected HAOS installation, verify both `read-only` and `workspace-write`; a successful `danger-full-access` run does not test the sandbox.

From a shell **inside the worker container**, the basic execution checks are:

```sh
export CODEX_HOME=/data/codex-home HOME=/data
cd /homeassistant
/usr/local/bin/codex sandbox --config 'sandbox_mode="read-only"' -- /bin/true
/usr/local/bin/codex sandbox --config 'sandbox_mode="workspace-write"' -- /bin/true
```

The pinned CLI (0.165.0) takes the command directly after `codex sandbox [options] --`. It has no platform subcommand: `codex sandbox linux ...` tries to run a program named `linux` and fails with `Failed to execvp linux`. Re-check this grammar, and the worker's readiness probe that uses it, whenever `CODEX_VERSION` in the Dockerfile is bumped.

Both should exit successfully. Then run the original issue's read-only inspection task and confirm actual shell execution, not just an assistant reply. In a disposable test setup, use new temporary files to verify that `read-only` denies writes, `workspace-write` allows a test write under `/homeassistant`, under `/media/.agents/codex` (the working folder; a new chat's commands start there, so `pwd` prints `/media/.agents/codex`) under another folder in `/media`, and under a new file in `/media/.agents` outside `codex/` (Codex keeps a folder named `.agents` read-only when it is directly in a root, so `/media/.agents` is a root of its own; the write must succeed with no card), and a line added to `/addon_config/AGENTS.md` (the app's own folder is a root; the write must succeed with no card; put the file back as it was afterwards), and writes outside configured writable roots (for example a new test file under `/data`) are still denied. Do not use existing HA configuration or credential files for write tests. Also check normal task cancellation.

Nothing in `/homeassistant` is hidden or read-only in the sandbox: `secrets.yaml` and all of `/homeassistant/.storage` follow the owner's `AGENTS.md`, as in the Claude add-on. In `workspace-write`, verify that a new test file under `/homeassistant/.storage` is written with no permission card. Then verify that a sandboxed command can read `/homeassistant/secrets.yaml` and `/homeassistant/.storage/auth` (they are not empty), and do not write to either file. Only the app's own files stay hidden: verify that `/data/options.json` reads as empty.

A link at `/media/.agents`: on the test machine only, move `/media/.agents` aside and make `/media/.agents` a link to an empty test folder. Restart the app. The app's log must name the link and say that Codex cannot run commands in Ask for approval or Approve for me until it is removed. In `workspace-write`, send one message that runs a command (for example `pwd`), and record what the chat shows: the command is expected to fail because Codex cannot build its sandbox. Then remove the link, move the folder back, restart the app, and check that `pwd` prints `/media/.agents/codex` again.

After an update from 0.5 to 0.6 (the move of the configuration folder, CX-HA-PATH), also check: `ls /config` in a
chat fails with "No such file"; `pwd` in Read only prints the working folder; a write under `/homeassistant` in
`workspace-write` needs no permission card; a request to change a `/config/...` path in Home Assistant's own YAML
keeps `/config/`; and with a planted `/config/` line in the workspace instructions the first start logs its count and
shows one notification, and the second start shows none. A start whose notification could not be sent writes no
marker, so the next start scans and notifies again.

Repeat the basic checks on a host where fresh `/proc` mounting succeeds. A successful `/bin/true` check alone is not proof that all write restrictions are enforced.

## Removing the workaround

Once the pinned upstream CLI recognizes both proc error formats, remove the wrapper's special-probe path, the helper, and its Docker copy. Retain the real Codex readiness check and fail-closed tests. Verify the affected HAOS setup before removing compatibility code or declaring issue #9 resolved.


### ABI socket-family change

On HAOS's kernel features, ABI 3.0 enables `network_v8` mediation for the tool
label (`bwrap.real`). That label retains Unix sockets and raw netlink only;
AF_INET/AF_INET6/packet socket creation in sandboxed commands is refused.
Approved escalations retain the existing parent profile. The maintainer must
run one ordinary chat-page sandboxed shell read plus the history MCP tool on
HAOS after a profile reload. Runner tests do not substitute for that acceptance.
