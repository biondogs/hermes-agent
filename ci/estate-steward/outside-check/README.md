# estate-steward / outside-check

The outside check of the estate rework (design `ESTATE-REWORK-DESIGN-2026-11-26`
§3.7, §3.5 "Independent alarms"; card t_3c9ccad8). It is the existing gateway
dead-man, `~/.hermes/scripts/gateway-deadman.py`, with one part added: it also
watches the collector's and the steward's heartbeats and alerts through
`alert-sink.sh` on both channels when either goes quiet. It alerts and nothing
else: no recovery agent, no restart (that is M1b).

Nothing here is installed on the live estate. Installing is the go-live step.

## Files

| File | What it is |
|---|---|
| `gateway-deadman.py` | The delivered script: the live file with an added tail. |
| `baseline/gateway-deadman.live.py` | The live file as read on 2026-11-27, sha256 `2d6f917e94b58774f041a6d1c65027955e018c503946a25ca7cdbb448c14df32`. Not edited. |
| `gateway-deadman.diff` | `diff -u` of the two. One hunk, 377 lines added, one removed: the live file's last line (`sys.exit(main())`) gives way to the added part and a last block that calls it after `main()`. |
| `outside-check.json.example` | The settings, with their defaults. |
| `tests/` | Unit tests (`python3 -m unittest`). |
| `twin/` | Stand-in alert sink, twin acceptance, host driver, receipts. |

## What the added part does

It runs after the gateway check, in the same process, from the same crontab line
(`*/5`, `flock -n`). The gateway check is not changed and runs first.

It reads three files and imports no collector or steward code:

- `<estate home>/steward/control/heartbeat-collector` (epoch seconds, written by
  the collector every minute);
- `<estate home>/steward/control/heartbeat-steward` (epoch seconds, written by the
  launcher after every steward run);
- `<estate home>/steward/control/events.jsonl`, read only, to see whether events
  have been waiting since the steward's last run.

The estate home is `$HERMES_KANBAN_HOME` (build contract v2, ruling t_b0a81554),
and `~/.hermes` when that is not set, which is the case under the crontab.
`$HERMES_HOME` is never used. If `<estate home>/steward/control` does not exist,
the steward is not installed and the added part does nothing and logs nothing.

| Verdict | Rule |
|---|---|
| Collector silent | No heartbeat for 300 s (`collector_silent_s`). |
| Steward missed 2 runs | A run is due when an event has been waiting since the last run, and at every top of the hour. One run slot is 1200 s (`run_slot_s`: one launcher tick, the 15-minute run limit, slack). Events waiting for 2 slots (40 minutes), or 2 hourly marks each passed by one slot, are 2 missed runs. |
| Heartbeat file missing or unreadable | Counts as silent from the moment the check first saw it that way, so a fresh install gets the same time as a healthy part. A time more than 2 minutes ahead of the clock is treated as unreadable. |

On each verdict:

- **One alert per incident**: `alert-sink.sh --tag <tag> --channel both`. Tags:
  `steward-collector-silent`, `steward-missed-runs`. There is no re-alert while the
  incident stands (the gateway alert keeps its own 6-hour re-alert).
- **One line when it clears**: one call, `--channel both --close`: one Telegram
  line, and the same line as a comment that closes the issue.
- **Steward alert only**: before the alert it runs `direct_on_cmd`, the command
  that tells the collector to switch to direct mode, and the alert says whether
  that worked. On recovery it runs `direct_off_cmd` if it had switched it on. A
  command that fails is tried again every 300 s; that never sends a second alert.
  The check does not write `control/` itself: that folder belongs to the collector
  and the listener, so the collector's own command line writes the flag.
- It never calls the steward's sender, starts no agent and restarts nothing.

**One invocation keeps watching for 290 s** (`watch_s`) of the 300 s between two
crontab runs. It sleeps until the moment a limit would be reached and looks again
at least every 20 s (`poll_s`). So the alert leaves when the silence reaches its
limit, not up to 5 minutes later, and a recovery is seen within about 20 s. With
`watch_s: 0` the check reads once per run and exits, as the gateway check does.

State: `~/.hermes/state/outside-check-state.json` (the gateway's state file is not
touched). Log: the same `~/.hermes/logs/gateway-deadman.log`, one line per run
plus one per alert, clear or direct-mode attempt. `--dry-run` prints the verdicts
and changes nothing. `--simulate-stale` (the gateway self-test) skips this part.
A fault in the added part is logged and never changes the gateway check's result
or exit code.

## Settings

`outside-check.json` beside the script, or the path in `$OUTSIDE_CHECK_CONFIG`.
Every key is optional; a bad value is logged and the default is used. See
`outside-check.json.example`. The two direct-mode commands have no default: until
they are set the steward alert says that direct mode was not switched.

## Tests

Unit (standard library, hermetic; each test uses a throwaway home with the
stand-in sink, about 30 s on the host):

    cd ci/estate-steward/outside-check
    python3 -m unittest discover -s tests -p 'test_*.py'

- `tests/test_gateway_unchanged.py`: the live file and the delivered file are run
  side by side through the same situations (alive, stale, still dead, recovered,
  pid gone inside and past the grace, unreadable and missing heartbeat, re-alert
  after 6 hours, time without zone, `--dry-run`, `--simulate-stale`). Exit code,
  output, sink calls, state file and log must be equal. It also checks that the
  delivered file is the live file plus a tail.
- `tests/test_outside_check.py`: the counting rules with the clock given by hand,
  the script end to end, and that the added source starts only the sink and the
  configured command.

To see the new tests fail on the live file:
`OUTSIDE_CHECK_SCRIPT=$PWD/baseline/gateway-deadman.live.py python3 -m unittest tests/test_outside_check.py`.

Twin (container `hermes-estate-twin`; nothing leaves it, the sink is the stand-in):

    twin/run_twin_tests.sh gateway   # the unit suite inside the twin, and --dry-run,
                                     # --simulate-stale and a plain run of the live
                                     # file and the delivered file on the twin's own
                                     # synced gateway heartbeat
    twin/run_twin_tests.sh live      # about 25 minutes, through hjob: kill the
                                     # collector, stop the steward timer, recover

What is real and what is a stand-in in the live phase is listed at the top of
`twin/twin_acceptance.py`. In short: the script, its 5-minute schedule, the
collector and the launcher are real; the launcher's minute timer is a loop in the
test, the steward run is a stub that exits 0, and `run_slot_s` is 120 s there.

## Going live (not done by this card)

1. Check that `~/.hermes/scripts/gateway-deadman.py` still has the sha256 above.
   If it differs, re-make the diff first.
2. Copy `gateway-deadman.py` over it and put `outside-check.json` beside it with
   the two collector commands filled in. The crontab line stays as it is.
3. `python3 ~/.hermes/scripts/gateway-deadman.py --dry-run` prints both verdicts.
4. Rollback: put the previous file back (it is `baseline/gateway-deadman.live.py`)
   and remove `outside-check.json` and `state/outside-check-state.json`.

The steward's install creates `control/heartbeat-steward` once (runner handoff,
point O3). If the outside check goes live before the launcher does, that file is
missing and the steward alert fires after 2 run slots. Install in that order, or
expect that alert.

## Known limits

- The process now lives for about 290 s of every 300 s. If an alert or a clear is
  sent in its last seconds and the sink is slow, the process can still be running
  when the next crontab minute comes; `flock -n` then skips that one run, and the
  gateway check is made 5 minutes later. The gateway's limit is 45 minutes.
- An alert whose moment falls in the 10 s between two invocations is sent up to
  about 12 s late.
- The steward's heartbeat means "the launcher is alive and finishing runs", not
  "runs succeed": a run that fails still writes it (runner handoff, point O7).
  Failed runs reach the operator as the collector's `job-failed` events.
- Events written while a run was in progress carry a time before that run's
  heartbeat and are not counted as waiting. If the launcher dies at that moment,
  the hourly rule raises the alert (at most 2 hours 20 minutes after the last run).
- Only the last 1 MB of `events.jsonl` is read. An earlier waiting event is then
  missed and the count starts from a later one: the alert can be late, never early.
- While direct mode is on, the collector sends its events to the phone and does
  not queue them, so only the hourly rule sees a steward that stays down.
- If the state file cannot be written, an incident is alerted again on every run.
