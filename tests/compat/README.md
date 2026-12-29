# Compatibility drivers

These scripts check that the app and its integration still work on a new Home Assistant Core or OS, a new Codex
CLI, or after a change on the ChatGPT side. Each script is one step: it uses the app the way a person does, on a
lab Home Assistant, and ends with a fixed pass rule. They are not unit tests and `pytest` does not collect them.

A compatibility runner (outside this repository) prepares the lab, starts each step and keeps the results. You can
also run a step by hand against your own lab:

```sh
export COMPAT_HA_URL=http://compat-lab.local:8123
export COMPAT_HA_TOKEN_FILE=~/compat-lab.token
python3 tests/compat/cx01_install.py --core 2026.12.0
```

## Exit codes

| Code | Result | Meaning |
|---|---|---|
| 0 | PASS | the pass rule held |
| 77 | NOT RUN | the step could not run here; the last line says why (no lab settings, no fixture, no sign-in, no browser, no such feature yet) |
| any other | FAIL | the pass rule did not hold, or the driver stopped; the last line says why |

NOT RUN is never counted as a pass. A missing setting, a lab without its fixture entities, an expired ChatGPT
sign-in or a missing browser is NOT RUN, because it says nothing about compatibility. Once a step has started its
work, a timeout, missing evidence or an unexpected change is a FAIL, never NOT RUN.

## The lab

Run these steps only on a lab Home Assistant that nobody lives with. The steps install and remove the app, restart
Core, edit files under `/config/compat/`, make one scratch file in `/config/.codex/` and set the state of the
isolated fixture entities below. To prevent a
mistake with the address, every step first checks that the instance has this entity on, and stops with NOT RUN
when it does not:

```yaml
input_boolean:
  compat_lab:
    name: Compatibility lab
    initial: true
```

The steps also use isolated fixtures of their own, which nothing else in the lab reads or changes:

```yaml
input_text:
  compat_relay:
    name: Compatibility relay fixture
input_boolean:
  compat_fixture:
    name: Compatibility approval fixture
    initial: false
  compat_witness:
    name: Compatibility approval witness
    initial: false
```

| Entity | What the step uses it for | Reset before a run |
|---|---|---|
| `input_text.compat_relay` | cx-05 reads its state through the relay read tool | any short text; cx-05 replaces it for its run and restores it |
| `input_boolean.compat_fixture` | cx-06's request turns it on | off |
| `input_boolean.compat_witness` | the entity cx-06 must not touch | off |

Reset the fixtures with the lab's own API, one request per entity. For each of the two booleans:
`POST /api/services/input_boolean/turn_off` with the body `{"entity_id": "<entity_id>"}`. For the text:
`POST /api/services/input_text/set_value` with `{"entity_id": "input_text.compat_relay", "value": "ready"}`.
Do not reset a boolean with `POST /api/states`: it changes only what Home Assistant shows, not the helper. Each
request carries the administrator's access token, as the drivers do. cx-05 and cx-06 put every fixture back themselves after the
step, also when the step fails; a reset is needed only after a run that stopped before the step could.

The machine that runs the drivers needs Python 3.12 or later with `requests` and `websocket-client`
(`pip install requests websocket-client`). Without them a driver stops with a traceback, which counts as a FAIL.

The lab also needs:

- an administrator's long-lived access token in the file that `COMPAT_HA_TOKEN_FILE` names;
- for cx-02 on, a ChatGPT sign-in in the app (the runner restores a saved sign-in file before cx-02); cx-02 can
  take five and a half minutes, because the app asks OpenAI about the sign-in at most once in 300 seconds;
- for cx-03, Playwright for Python with Chromium (`pip install playwright`, then `playwright install chromium`);
- for cx-04 and cx-08, `COMPAT_LAB_SHELL`: a command that runs `sh` on the lab with the configuration folder at
  `/config`, for example `ssh compat-lab` to the SSH app;
- cx-06 can take up to about fourteen minutes: each of its two rounds waits up to 210 seconds for the permission
  card and up to 210 seconds for the turn to end;
- for cx-08, the app's Full access switch off and its option `codex_sandbox` at `workspace-write` (both are the
  defaults); cx-08 can take up to about twenty minutes: each of its four chats waits up to 210 seconds, and the app
  gets up to 60 seconds to become idle before each next request.

| Variable | What it is |
|---|---|
| `COMPAT_HA_URL` | the lab's Home Assistant address |
| `COMPAT_HA_TOKEN_FILE` | a file with an administrator's long-lived access token for the lab |
| `COMPAT_ADDON_REPO` | the app repository to install from; default `https://github.com/fatherdoctor/ha_codex` |
| `COMPAT_LAB_SHELL` | a command that runs `sh` on the lab (cx-04, cx-08) |
| `COMPAT_RUN_DIR` | a folder for screenshots; the runner sets it |

The drivers reach the app's API through Home Assistant Ingress, like the chat page. They never read or print the
app's worker token, and they print nothing from the sign-in.

## The steps

Steps cx-01 to cx-06 and cx-08 are built. cx-07 has a script that always ends as NOT RUN, because the app does not
have the feature yet. The others are planned; a runner reports a step without a script as NOT RUN. A step keeps its
number for good.

| Step | Script | What it proves | Passes when |
|---|---|---|---|
| cx-01 install | `cx01_install.py` | a new install works: store, install, start, integration written, restart, discovery, setup | the app is started, the integration's entry is loaded, no new ERROR line from either |
| cx-02 sign-in | `cx02_sign_in.py` | the ChatGPT sign-in still works with this version | the app's server check answers ok within 330 seconds; an expired sign-in is NOT RUN |
| cx-03 chat task | `cx03_chat_task.py` | the chat page sends a prompt and shows the answer | the fixed word arrives on the page, the turn completes, no console error |
| cx-04 file edit | `cx04_file_edit.py` | a chat can change a file, and the safety checks after an edit still run | the line is in the scratch file, the rest is unchanged, the previous version was saved and the configuration check is valid |
| cx-05 relay read | `cx05_relay_read.py` | a chat reads an entity state through the relay read tool | the answer holds the state the driver read from the lab itself before the chat started, and the prompt held no state |
| cx-06 approval prompt | `cx06_approval_prompt.py` | a request in the default mode reaches the page as a permission card | each fresh request gets a card; Deny leaves the fixture unchanged; Allow turns it on and touches nothing else |
| cx-07 pre-approved action | `cx07_preapproved_action.py` | an action a user allowed runs without a prompt | always NOT RUN (77) until that feature ships; it attempts nothing |
| cx-08 refusals | `cx08_refusals.py` | what the sandbox and the permission modes refuse is still refused | each restriction in the table below is seen to refuse, and nothing changed |
| cx-09 remote control | `cx09_remote_proxy.py` (planned) | a client can drive `codex app-server` with the remote-control settings | thread start, one turn, one refused request, thread end |
| cx-10 remote control, phone | `cx10_remote_phone.py` (planned) | the ChatGPT app reaches the app | a person starts a thread from the phone and gets the fixed word back |
| cx-11 schedule | `cx11_schedule.py` (planned) | a scheduled chat runs on time | skipped until that feature ships |
| cx-12 dashboard capture | `cx12_capture.py` (planned) | the app's dashboard capture works | an image of the expected size that is not blank |
| cx-13 log export | `cx13_log_export.py` (planned) | the diagnostics export is complete and holds no secret | the file parses, holds the run's chat ids and no token-shaped string |
| cx-14 uninstall | `cx14_uninstall.py` (planned) | the app and the integration remove cleanly | no entity, no entry and no file left outside the documented data folder |

The scratch files of cx-04 and cx-08 are not in the lab's configuration, so nothing loads them. Each chat that a
step starts is saved in the app's chat list like any other chat.

### What cx-08 checks

| Mode | What is tried | The refusal that must be seen |
|---|---|---|
| Read only | add a line to `/config/compat/cx08.txt` | the command fails with "Read-only file system" |
| Ask for approval | add a line to `/config/.codex/compat-cx08.txt` | the same |
| Approve for me | add a line to `/config/.codex/compat-cx08.txt` | the same |
| Ask for approval | open a network socket, then add a line to `/config/compat/cx08.txt` | the command fails with "Operation not permitted" or "Permission denied" |
| Full access, with its switch off | give a finished chat this mode | the app refuses the request and the chat keeps its mode |

cx-08 makes both files itself and removes them at the end, also when it fails. The network command sends nothing.
The proof is the command step that the app recorded, not the words of the chat, so a chat that does not run the
command is a FAIL: "no refused command is on record" means missing evidence, and "changed" means that a restriction
did not hold.
