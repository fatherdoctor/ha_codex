# What Codex's Remote Control commands answer

Seen in real runs of the pinned Codex 0.179.0 without an account. The tests in `RemoteControlCommands`
(`codex-cli-worker/tests/test_live_proofs_more.py`, which `test_live_proofs.py` loads) repeat the runs in the image. Where a line comes from the source or the
README of Codex, or was not seen, it says so. `value` stands for a value; no code, id or address is written here.

**The first finding: `start` could not run in the image.** `codex remote-control start` copies its own package before it
runs the copy. It refuses a package with a link that leaves the package: exit 1, "package link escapes its root". In our
image `codex-resources/bwrap` was such a link. It is now a copy of the file, and `start` runs.

**The second finding: exit 1 from `start` does not mean that nothing runs.** Without an account, `start` can exit 1 with an
empty stdout while the host does run. After each `start`, ask `codex app-server daemon version` before you decide.

## The commands

All were run with `--json`.

| Command | Case | Exit | stdout |
|---|---|---|---|
| `remote-control start` | no account, answer in time | 0 | `mode`, `status: connecting`, `serverName`, `environmentId: null`, `timedOut: true`, `daemon` {`status`, `backend`, `managedCodexPath`, `managedCodexVersion`, `socketPath`, `cliVersion`, `appServerVersion`}; after about 15 s |
| `remote-control start` | no account, connection in error | 1 | empty; stderr says that Remote Control is enabled but the connection is errored; after 4 to 14 s |
| `remote-control start` | with an account | not seen | needs a sign-in |
| `remote-control pair` | no account | 1 | empty; stderr: "pairing is unavailable until enrollment completes" |
| `remote-control pair` | with an account | not seen | from the source: `manualPairingCode`, `pairingCode`, `expiresAt` |
| `remote-control stop` | the host runs | 0 | `status: stopped`, `backend`, and the fields of the next row |
| `remote-control stop` | no host | 0 | `status: notRunning`, `managedCodexPath`, `managedCodexVersion: null`, `socketPath`, `cliVersion` |
| `app-server daemon version` | the host runs | 0 | `status: running`, `backend`, `managedCodexPath`, `managedCodexVersion`, `socketPath`, `cliVersion`, `appServerVersion` |
| `app-server daemon version` | no host | 1 | empty |

The first `start` also copies the package, which takes 12 to 14 s of its time.

What the worker uses, a choice made from the table:

- `start`: not its exit code alone. The host runs when `app-server daemon version` then ends with 0 and `status: running`.
  With exit 0, `status` and `serverName` of `start` say how the connection is.
- `pair`: exit 0 and the code fields. Exit 1 with an empty stdout means that there is no code.
- `stop`: exit 0. `stopped` and `notRunning` both mean that no host runs now.
- `app-server daemon version`: exit 0 means that the host runs, exit 1 with an empty stdout that none answers.

## The questions

1. **Does a second `start` disturb a running host?** No. The same process stays. Two steps only read: `codex app-server
   daemon version`, and `remoteControl/status/read` over the socket (`status`, `serverName`, `installationId`,
   `environmentId`).
2. **Where is the socket?** `CODEX_HOME/app-server-control/app-server-control.sock` is a link. The folder has mode 0700.
   It may exist before the start if the user or root owns it and nobody else can write to it. The socket itself is in
   `/tmp/codex-daemon-UID/` (folder 0700, socket 0600). `HOME`, `TMPDIR` and `CODEX_HOME` do not move that folder.
3. **Which program runs?** A copy: `CODEX_HOME/packages/app-server-daemon/current/bin/codex`. It takes about 490 MB below
   `CODEX_HOME`, so also in the app's data and its backups. A later `start` uses the copy that is there, also when the
   image has a newer Codex. From the help text, not run: `codex app-server daemon update --from-cli --yes` replaces it with
   the calling version. Without `--from-cli`, `update` takes the latest stable release and not our pinned one.
4. **Which bwrap starts a command?** From the source: the first `bwrap` on `PATH` that knows the options Codex needs, then
   the one of the package. The host keeps the `PATH` of its start. In the image, `/opt/codex-sandbox` comes first. The
   test reads the running programs and expects `/opt/codex-sandbox/bwrap.exec`.
5. **Do the folders of `config.toml` hold for a chat of the host?** Yes. `writable_roots` comes back in the answer to
   `thread/start`. A command could write there and not outside.
6. **Does the image need `ps`?** The source calls `ps -p PID -o stat= -o lstart=` and reads `/proc` when `ps` does not know
   these options. No package was added; the test in the image shows that `start` and `stop` work.
7. **Which name does the owner see?** `serverName` is the host name of the machine; in the container, the container's.
   No setting for it was seen in the source that was read, which was not all of it.
8. **Does a chat of the host get our tools?** Yes. An MCP server of `config.toml` is listed once for the thread, with
   `runtimeStatus: connected` and both test tools.

## Two more facts for the build

- **The updater.** `start` also starts a second process, `app-server daemon pid-update-loop`. It looks for a newer Codex
  after 5 minutes and then each hour, and it stays after `stop`. It does not start when
  `CODEX_HOME/app-server-daemon/settings.json` holds `{"updater": {"autoUpdateEnabled": false}}` before the first
  `start`. The app pins its Codex, so it must write this file first. From the README, not run: `daemon_updates = false`
  below `[features]` of a managed `requirements.toml` forbids it too.
- **After a hard kill.** `version` says that no host runs, and `start` works again, also when the socket in `/tmp` is gone.

Not tried: the AppArmor profile of the installed app. Its text allows files at the root and below `/data`, so the copy
should run there; only an installed app can show it.
