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
| `gateway-deadman.diff` | `diff -u` of the two. One hunk, 524 lines added, one removed: the live file's last line (`sys.exit(main())`) gives way to the added part and a last block that calls it after `main()`. |
| `make_diff.py` | Re-makes `gateway-deadman.diff` and prints its shape; refuses when the live file is no longer the baseline. Writes nothing else. |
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
| Heartbeat file cannot be used (missing, empty, not a number whatever bytes it holds, a time more than 2 minutes ahead of the clock) | It never makes a part look healthier than its last good heartbeat did. The last good heartbeat is kept in the state file, and silence is counted from it; when there never was one (a fresh install), from the moment the check first saw the file that way. While the file cannot be used an open incident is never cleared, the issue is not closed and direct mode is not switched off: only a usable heartbeat does that. A time that was refused for being ahead of the clock is not believed later either, when the clock reaches it; a file holding another time is. |
| An incident is open | It is cleared only by a heartbeat the check had not seen when it alerted: the number in the file is kept in the state (`alerted_on`) and compared, not ordered, so a real new heartbeat written after the clock was set back counts. The verdict also depends on `events.jsonl` and on the wall clock; a change in either with the heartbeat unchanged sends no "back" line, closes no issue and does not run `direct_off_cmd`. |

The two parts are judged one after the other, each on its own. A fault while one
part is judged (the file, the events, the sink, the direct-mode command) is
logged once per invocation as `the <part> could not be judged on this read`, and
the other part is still judged in the same read. What a read has sent is written
to the state file even when that read then fails, so one alert per incident holds
then too.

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
The watch is measured on the monotonic clock from the start of the process, so a
wall clock that is set back does not lengthen it.

**How long one invocation can hold the crontab lock.** The gateway check runs
only when a new invocation starts, so the settings that decide this are cut at
fixed caps, and a cut value is logged:

| Setting | Cap |
|---|---|
| `watch_s` | 290 s |
| `direct_cmd_timeout_s` | 60 s |
| `events_tail_bytes` | 8 MiB |

In the normal case the process ends 290 s after it started. The worst case is
530 s: no read of the heartbeats starts after the 290 s mark, and the last read
can at most send one collector alert or clear (the sink is stopped after 90 s),
run one direct-mode command (60 s) and send one steward alert or clear (90 s).
The same sum holds when the gateway check itself was slow (its two sink calls,
180 s, then one read). So one crontab run at most is skipped by `flock -n`, and
the gateway check is then made 5 minutes late, against its 45-minute limit.

State: `~/.hermes/state/outside-check-state.json` (the gateway's state file is not
touched). It holds, for each part, the last good heartbeat and the open incident,
and the control folder that was read. It is rewritten when a heartbeat changes
(about once a minute for the collector). Log: the same
`~/.hermes/logs/gateway-deadman.log`, one line per run
plus one per alert, clear or direct-mode attempt. `--dry-run` prints the verdicts
and whether each of the two direct-mode commands is set, and changes nothing.
`--simulate-stale` (the gateway self-test) skips this part.
A fault in the added part is logged and never changes the gateway check's result
or exit code.

If the control folder was there on an earlier run and is gone, the check logs one
line per run saying so, sends nothing and keeps the open incidents as they are.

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

- `tests/test_review_r1.py`: review round 1. A heartbeat file that becomes
  unusable (removed, emptied, text, `nan`, dated ahead) during an incident or 200 s
  into a silence; the caps and the monotonic watch; the estate home given to the
  direct-mode command; the `--dry-run` line about the commands; the control folder
  that is gone.
- `tests/test_review_r2.py`: review round 2. A heartbeat file holding bytes that
  are not text, for both parts, during an incident and into a silence; one part
  made to fail while the other is alerted once over three runs, both ways, in the
  process and as the crontab runs it; an open incident with the heartbeat
  unchanged while the events file is removed, emptied or rotated or the clock is
  set back, then a real new heartbeat and one clear.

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
3. `python3 ~/.hermes/scripts/gateway-deadman.py --dry-run` prints both verdicts
   and a line that says whether `direct_on_cmd` and `direct_off_cmd` are set. Both
   must read `set` before the first incident.
4. Rollback: put the previous file back (it is `baseline/gateway-deadman.live.py`)
   and remove `outside-check.json` and `state/outside-check-state.json`.

The steward's install creates `control/heartbeat-steward` once (runner handoff,
point O3). If the outside check goes live before the launcher does, that file is
missing and the steward alert fires after 2 run slots. Install in that order, or
expect that alert.

## Known limits

- After the host was off or rebooting for longer than the limits, the first run
  sends one alert for each part whose heartbeat is older than its limit, and one
  clear line for each when that part writes its heartbeat again (the collector
  within about a minute, the steward after its next run).
- The process now lives for about 290 s of every 300 s. If an alert or a clear is
  sent in its last seconds and the sink is slow, the process can still be running
  when the next crontab minute comes; `flock -n` then skips that one run, and the
  gateway check is made 5 minutes later. The gateway's limit is 45 minutes. The
  worst-case length of one invocation is 530 s (see above).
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
- A part that could not be judged is only logged (`gateway-deadman.log`); nothing
  tells the operator. An alert for "the outside check failed N runs in a row"
  would be a design addition (review round 2, point P1 for the orchestrator).
- An open incident waits for a new heartbeat even when the verdict has dropped
  for another reason (the clock was set back, `collector_silent_s` was raised):
  the "back" line then comes with the collector's next minute or the steward's
  next run.
- The number compared is the last one the check read. A heartbeat written and
  replaced between two reads is never seen, and a file put back with a number
  from before the last one read counts as new.
