# estate-steward / runner

The four small programs around the steward, none with AI in them (design
ESTATE-REWORK-DESIGN-2026-11-26 §3.1/3.3/3.5/3.6/3.7; card t_d674f83d).
Build contract v2 (ruling t_b0a81554): state root is `$HERMES_KANBAN_HOME/steward/`
— always the estate home; `$HERMES_HOME` is never used to find it.

| Program | Job |
|---|---|
| `launcher.py tick` | Start one steward run when events wait or at the top of the hour; flock = one run at a time; at 15 min the run is stopped (the client and the steward home's own gateway daemon, see "At the limit" below), and so is the daemon of any run that ends earlier in any way but `ok`; writes `control/heartbeat-steward` after every run, failed ones included, and nothing else under `control/`; its lock, state and run records are in its own folder (see "Account and files of the launcher" below). Refuses (exit 2, nothing started) if `control/mode.json` is unreadable, if the guard is not loaded (see "No guard, no run" below), or if a gateway daemon of the steward home is up that the launcher cannot vouch for. A launch that fails is recorded `failed-to-launch` and exits 1. Only a run that ends `ok` marks the events and the hour as swept; after any other ending the trigger stays due and is retried (45 s, then doubling up to 15 min). |
| `sender.py sweep` / `send` | The only path to the steward bot. Veto notices batch into one message per sweep (split only at Telegram's 4096-character limit). `control/sender.jsonl` records each attempt: `{"id": <attempt>, "kind", "ids": [<notice ids>], "accepted_at"}` the moment Telegram's server accepted it (the veto clock starts there; `ids` is the key the collector's clock reader looks in), or `error` (no clock; the notice stays queued). A notice accepted once is never sent again. A notice the server refuses as such (HTTP 400) is set aside with a record (`set_aside`) and does not hold up the others; only a refusal of a message that carried that notice alone sets it aside (a refused batch is recorded `batch_refused` and its items are sent one by one). Any other failure stops the sweep until the next one. The accept record lists the veto-able notices in `veto_ids` and a digest of each notice text in `digests`; a queued notice that reuses an accepted id with another text is not sent, gets a `duplicate_id` record and moves to `rejected/`. 23:00–07:00 Eastern holds non-urgent notices for the 07:00 batch; `repair`/`unstick`/urgent pass through the night in their own message. Every message shows the notice id. |
| `listener.py` | Accepts only `STEWARD_OPERATOR_CHAT_ID`. Text shaped like a key or token is checked first, on the whole message, and dropped unsaved with a reply that it was not stored and the key should be changed. `no <id>`, `steward hold/pause/resume/promote`, `overturn <id>` (case, extra spaces, a leading slash and trailing punctuation do not matter) write `control/veto.jsonl`, `control/mode.json`, `control/overturns.jsonl` within seconds. The reply says what took effect and no more: `no <id>` is a veto only for a notice that was sent as veto-able. Any other text is a note (`control/notes.jsonl`) acknowledged in one line. A message that cannot be handled is answered as such and skipped; it never holds up the messages behind it. |
| `steward-ctl` | `pause`, `resume`, `status` from a shell; writes the same `control/mode.json`, so pause works with Telegram down. |

## Run mode (spike t_9b395c29 + ruling t_b0a81554 — do not "improve" this)

`HERMES_HOME=<steward home> HERMES_KANBAN_HOME=<estate home> hermes -z "<prompt>"`
with `kanban.dispatch_in_gateway: false` in the steward home, no chat platforms, no
scheduled jobs there. **Never** `hermes -p estate-steward -z` (attaches to / starts
the estate main gateway) and **never** `gateway.standalone: true` (deprecated shim).
A headless run that exits 3 (approval prompt reached) is recorded as
`failed-approval-prompt`.

**At the limit (orchestrator ruling on review item 1, option A).** In this run mode
the turn runs in the steward home's own gateway daemon; the `hermes -z` client only
watches it, and a killed client just detaches. So at the limit the launcher kills
the client's process group and then stops every gateway process of the steward's
own Hermes home, with what those started: TERM, then KILL after `kill_grace_s`
(5 s). The lock is held until none is left, and the next run starts a fresh daemon.
A process counts as such a gateway only when its environment has `HERMES_HOME`
equal to the steward home (the whole value, same directory) **and** its command
line is a Hermes gateway; nothing else is ever signalled (not the estate's main
gateway, not another home's daemon, not a home whose path merely starts the same).
The run record gets `daemon_stopped` and `daemon_left` (pids). If something could
not be stopped within `stop_settle_s` (30 s), the tick exits 1, `stop_pending` is
set, and every later tick tries again and refuses to start a run until none is
left. The launcher must run as the account that owns the daemon: it cannot read
another account's processes. Gateway processes it could not inspect are listed in
the run record as `daemon_unreadable` (never signalled, never counted as gone), and
the tick then exits 1: "none left" is only known for the launcher's own account.
A run that ends `ok` leaves its daemon alone (later runs attach to it; it exits
after 600 s idle).

**A run that does not end ok (orchestrator ruling of 2026-11-27 on review round 2
item D, option A).** When the client ends before the limit with anything but
exit 0 (`failed`; `failed-approval-prompt`, exit 3; killed from outside), the turn
may still be running in the daemon. The launcher stops every gateway process of the
steward's own home exactly as at the limit: same identification by `HERMES_HOME`,
TERM then KILL, the lock held until none is left, `stop_pending` if something
survives. The same is done, at the next tick, for a run whose launcher ended
without recording it (the launcher marks a run `in_flight` in its state when it
starts the client; a mark found with the lock free means that launcher died): the
client, if it is still that process, then the home's gateways; the record reads
`abandoned`. Nothing outside the steward's own home is ever signalled.

## Account and files of the launcher (orchestrator ruling of 2026-11-27)

The launcher runs under the steward's own account: it can only inspect and stop a
daemon of its own account. The sender, the listener and `steward-ctl` write
`control/` and run under the estate (collector) account.

- Under `control/` the launcher writes one file, `heartbeat-steward`. It is
  written in place (same file, owner and bits kept), so the account needs write
  permission on that file only, not on the folder. The install creates it once,
  owned by the estate account, group the shared group, mode 0664; `control/`
  stays 0750. If the file is missing and the launcher may not create it, the tick
  says so and exits 1. `mode.json` and `events.jsonl` are only read.
- Its own files are in `<steward home>/launcher/` (`launcher_dir` in
  `runner.json`, `STEWARD_LAUNCHER_DIR`): `launcher.lock`, `launcher-state.json`,
  `launcher-runs.jsonl` (every run and every refusal), `runs/<stamp>.log`.
  `launcher.py status` and `steward-ctl status` read them without writing; from
  another account they need read access (the steward home is group-readable in
  the profile layout) and the same `STEWARD_HERMES_HOME`.
- The heartbeat means "the launcher is alive", not "runs succeed". Every run that
  does not end `ok` (`failed`, `failed-approval-prompt`, `killed-at-limit`,
  `failed-to-launch`, `abandoned`) also leaves
  `<launcher dir>/jobs/steward-launcher/<stamp>/exit` (text `<exit code> <outcome>`,
  beside it `record.json`), the long-job shape the collector's `job-failed` check
  reads: one event per failed run. For that the collector must look there: its
  `hjobs_dir` is one folder, so the install links
  `<estate home>/hjobs/steward-launcher` to `<launcher dir>/jobs/steward-launcher`
  (or sets `job_records_dir` / `STEWARD_JOB_RECORDS_DIR` to a folder the collector
  already reads and the steward's account may write). Records older than three
  days are removed (`job_keep_s`). A refusal is not a run: it is in
  `launcher-runs.jsonl` only, and the heartbeat goes stale.

**No guard, no run (review round 2, item A).** Before every run, in this order:
1. the plugin's files are in the steward home;
2. the home's `config.yaml` lists it under `plugins.enabled` and not under
   `plugins.disabled`;
3. the plugin imports and registers its `pre_tool_call` hook in a child interpreter;
4. Hermes itself is asked, in a child process with the run's own environment and
   working directory (`hermes_cli.plugins`: discovery, then the plugin's row): the
   plugin must be found, enabled, without error, with the `pre_tool_call` hook.
   Whatever makes Hermes skip the plugin shows here, because the same code decides.
   The interpreter is `preflight_python` (`STEWARD_PREFLIGHT_PYTHON`), else the
   command itself when it is a Python, else the one named on the first line of the
   `hermes` script; if none is known, or Hermes cannot be asked, the launcher refuses;
5. the daemon that would execute the turn: a run attaches to the home's gateway
   daemon when one is up, and that daemon keeps what it loaded at its start. The
   launcher vouches only for a daemon it saw start during one of its own runs (so
   right after checks 1 to 4 passed), and only while the plugin's files and the
   `plugins` lists are what they were then (`vouched` in the launcher's
   `launcher-state.json`: pid, start time, fingerprint). Any other gateway
   daemon of the steward home means refusal; the launcher does not stop it (it
   exits by itself after its idle time). After a change to the plugin or the
   `plugins` lists the launcher therefore refuses until the old daemon has gone.

## mode.json rules (shared file; collector, listener and steward-ctl write it)

- One lock for all writers: `control/mode.json.lock` (the collector's path), held
  across read-modify-write.
- No command invents a permissive state. `pause` always lands: on a missing or
  not-strict file it writes a fail-safe (invalid fields become `read-only`,
  `shadow: true`, a `demoted` record; valid fields are kept). `resume` and
  `promote` on such a file refuse and say why.
- `promote` restores the demotion record's `prior_mode` (as the collector does when
  it lifts its own demotion) and leaves `paused` alone.
- `paused_at` (extra field) is when the newest pause command was given. A `resume`
  sent before it, or a `promote` sent before the demotion's `at`, is not applied
  (Telegram's `date` on the message; a message with no `date` counts as old).

## Notice queue (`out/notify/`)

One JSON file per notice: `{"id", "kind": "veto|repair|unstick|digest|alert|other",
"text", "at", "urgent": bool, "veto": bool}`. Accepted files move to
`out/notify/sent/`, refused ones to `out/notify/rejected/`; independent of the move,
an id with an accepted record in `control/sender.jsonl` is never sent again, so a
notice id must not be reused. Other parts send by piping stdin to `sender.py send`
or importing `Sender.send_text` — the listener's acks take this path.

## Environment

`HERMES_KANBAN_HOME` (required, all parts) · `STEWARD_BOT_TOKEN` (sender/listener;
from the environment only, never logged) · `STEWARD_OPERATOR_CHAT_ID` (sender/
listener) · `STEWARD_TG_API` (default `https://api.telegram.org`; twin:
`http://fake-telegram:8081`) · launcher: `STEWARD_HERMES_HOME` (steward home),
`STEWARD_HERMES_CMD`, `STEWARD_RUN_LIMIT_S`, `STEWARD_PROMPT`,
`STEWARD_RETRY_FIRST_S`, `STEWARD_PREFLIGHT_PYTHON`, `STEWARD_LAUNCHER_DIR`,
`STEWARD_JOB_RECORDS_DIR`, `STEWARD_LAUNCHER_CONFIG` (default `runner.json` next to
the program).

Files this part writes under `control/` with a replace (`mode.json`, the sender
and listener state files, and `heartbeat-steward` when it has to be created) get
mode 0644 whatever the umask, as the collector writes them: another account reads
them.

## Tests

Unit (stdlib `unittest`, hermetic, fake Telegram in-process that enforces the
4096-character limit, a stand-in `hermes_cli.plugins` for check 4; about 100 s):

    cd ci/estate-steward/runner && python3 -m unittest discover -s tests -p 'test_*.py'
    COLLECTOR_SRC=<collector part dir> ...   # also runs the collector's own clock reader

`tests/test_review_r1.py`, `test_review_r1_item1.py` and `test_review_r2.py` hold
one or more tests per review finding; `test_review_r3.py` holds the tests for the
three rulings of 2026-11-27 (with `COLLECTOR_SRC` it runs the collector's own
`job_failed` check on the launcher's failed-run records).

Twin acceptance (only on the estate twin; fake token, mock model, fake Telegram):

    tests/twin/run_twin_tests.sh quick   # T3 quiet hours, T4s hang-kill (stub process),
                                         # T5 send-fail, T6 other chat, T7 tokens not
                                         # stored (each shape), T9 failed launch
    tests/twin/run_twin_tests.sh live    # T1/T2 pause by phone and by ctl each stop the
                                         # next tool call of a running mock run; T4 a hung
                                         # real `hermes -z` run is stopped at its limit
                                         # (client + the home's daemon), nothing from it
                                         # afterwards, other gateways untouched, next run
                                         # normal; T11 the client of a real run is
                                         # killed from outside: daemon stopped, lock
                                         # held meanwhile, nothing from it afterwards;
                                         # T8 the
                                         # launcher refuses a real run when the guard
                                         # cannot load or is disabled; T10 it refuses
                                         # when Hermes skips the plugin (plugin.yaml not
                                         # YAML) and while a daemon started without the
                                         # guard is up; later runs use its own daemon
    tests/twin/run_twin_tests.sh unit    # one launcher tick through systemd/twin/run.sh
    tests/twin/run_twin_tests.sh accounts  # two accounts (starts as root in the twin):
                                         # mode.json and heartbeat-steward stay readable
                                         # by a second account; a gateway of another
                                         # account is reported, not counted as gone;
                                         # U3 the launcher as the steward's account
                                         # writes only heartbeat-steward under control/

`tests/twin/steps_mock.py` is this card's throwaway rig (like the tools card's): a
steps-capable OpenAI-compatible model on 127.0.0.1 inside the twin container; its
`gate_paused` step holds the model turn until `control/mode.json` says paused, so
the pause lands deterministically while the run is mid-flight.

Note on semantics: `steward pause` makes the effective mode read-only (design 3.6),
so the tool call that pause stops is the run's next *acting* call (rung-1/board
actions refuse with class `mode`); read actions continue, matching the reviewed
guard (M1a-4). Acceptance T1/T2 prove the refusal of the acting call mid-run.

## systemd (twin)

`systemd/twin/` holds the twin-timer units and `run.sh` (copy-and-run pattern like
the collector's). The twin has no `hermes` on PATH for the run account, so `run.sh`
passes the command that exists there (`/usr/bin/python3 -m hermes_cli.main` with the
twin checkout on `PYTHONPATH`). Host go-live units come with the M1a integration,
not this card.

## Known limits

- A set-aside (HTTP 400) record has `error` and no `accepted_at`; if it is the
  newest line of `control/sender.jsonl` the collector's sender-failing window
  counts from it until the next accepted send.
  The same holds for a `duplicate_id` record.
- `out/notify/sent/` and `rejected/` are not pruned by this part.
- Check 4 asks a fresh Hermes process, not the daemon: for a daemon that is already
  up the launcher relies on having seen it start (check 5), not on a question put
  to the daemon. A daemon someone else starts while one of the launcher's runs is
  in progress would be taken for that run's own.
- Check 4 reads two Hermes internals (`PluginManager._plugins`, `hooks_registered`)
  for the hook names; where they are missing it falls back to the public hook count.
- A gateway process of another account cannot be inspected: it is reported
  (`daemon_unreadable`) and does not by itself stop new runs. Launcher and daemon
  must be one account for the limit and for check 5 to mean anything.
- `preflight_python` `auto` resolves the Hermes interpreter each tick via `hermes --print-runtime-command` (validated as `windows_ssh_runtime._resolve_direct_command`); explicit absolute `STEWARD_PREFLIGHT_PYTHON` keeps the old behaviour. `hermes_root` (`STEWARD_HERMES_ROOT`, default `$HERMES_KANBAN_HOME/hermes-agent`) must contain `hermes_bootstrap.py`; PRELUDE mirrors `hermes_cli._launchers.runtime_command()` (pop PYTHONHOME/PYTHONPATH/VIRTUAL_ENV, sys.path.insert, import bootstrap).
- Intermittent EACCES on `control/mode.json` is under investigation: the launcher unit runs as `hermes-steward`, and both `arch` and `hermes-steward` are in group `estate` (verified 2026-12-03: `Groups: 988 1001` and `sudo -u hermes-steward cat .../control/mode.json` succeeds). The file and directory are `0640 arch:estate` / `0750 arch:estate` and the suggested `chgrp`/mode relaxation is already in place yet the EACCES recurs (journal 19/5/27/36 per day Nov 30-Dec 3, all uid 1001, each co-occurring same-second with a preflight `exec` EACCES on the rotated venv path — see review t_97af294f receipts). No remediation is proposed here; open root-cause question handed to sw-devops.
- Not settled here (needs an orchestrator ruling): a run that ends before the limit
  in any way but `ok` leaves its turn in the daemon with the lock free.
