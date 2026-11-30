# Twin rehearsal (t_e9fd0702)

`./run_twin_tests.sh` (host, docker access) stages this package plus the QA
assembly harness into the pinned image `hermes-estate-twin:latest`
(sha256:97f7e4b66147…, isolated network, no ports) and runs
`rehearse_runbook.py` as root in a throwaway container. ~30-35 minutes — the
idle-card leg waits the REAL 20-minute collector mark. Receipt lands in
`receipts/`.

Legs (each prints a `RESULT` line):

| Leg | Card requirement it proves |
|---|---|
| R1a-R1g | the runbook from a seed-state estate: pre-checks (pins, SHA256SUMS, `hermes-steward` DB read), staged install of every unit + env + wrapper, parts verify (imports, collector `list`, digest `text`, `steward-ctl status`), the **mode write with the installed script under the collector's mode lock** (backup == seed bytes), then units started from their parsed unit files, first launcher run recorded, heartbeats fresh |
| R2 | planted transient-blocked card + planted idle running card (real 20-min mark): each produces an `out/shadow.jsonl` would-do line; board unchanged for both cards (status, assignee, runs, events, comments); **no `out/receipts.jsonl`**; digest lists both under its shadow banner and the sender sends it to the fake Telegram |
| R3 | `steward-ctl pause` stops the next tool call (guard refusal `class=mode`, zero new shadow lines during the paused run); resume restores it |
| R4 | rollback: `mode.json` byte-exact back to the seed (138 bytes), new units stopped, `steward-ctl` removed, dead-man restored — listener alive throughout |

Stand-ins (stated, as in every estate-steward twin leg):

| Live | Twin stand-in | Why it's faithful |
|---|---|---|
| systemd timers/services | `ticker.py` loops that EXEC THE PARSED UNIT FILES (`ExecStart`/`User`/`EnvironmentFile` read from the installed units) | the unit text is the contract under test; the twin has no PID 1 |
| `User=arch` (estate account) | `User=hermes` (mapped in the staged units) | the twin's estate account is `hermes` |
| model (claude via LiteLLM) | the twin's scripted mock model (`STEWARD-RIG-STEPS`) | actions are recorded would-do, never executed — the mock's steps are the *would* part |
| Telegram bot | fake Telegram on loopback | the same sender/listener code path |
| token | literal fake string | never a real value anywhere |
| traversal step B4 | not rehearsed | the twin has no estate share wall; live pre-check P7 + step B4 cover it |
| live `hermes-steward` launcher run | runs as `hermes-steward` with the rig's board DB (no estate DB in twin) | same account, same launcher bytes, same guard plugin |
