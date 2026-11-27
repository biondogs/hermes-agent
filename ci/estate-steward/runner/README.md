# estate-steward / runner

The four small programs around the steward, none with AI in them (design
ESTATE-REWORK-DESIGN-2026-11-26 §3.1/3.3/3.5/3.6/3.7; card t_d674f83d).
Build contract v2 (ruling t_b0a81554): state root is `$HERMES_KANBAN_HOME/steward/`
— always the estate home; `$HERMES_HOME` is never used to find it.

| Program | Job |
|---|---|
| `launcher.py tick` | Start one steward run when events wait or at the top of the hour; flock = one run at a time; at 15 min the run is stopped (the client and the steward home's own gateway daemon, see "At the limit" below); writes `control/heartbeat-steward` after every run; run records in `control/launcher-runs.jsonl`. Refuses (exit 2, nothing started) if `control/mode.json` is unreadable or the guard plugin is not enabled, is in `plugins.disabled`, or does not load (tried in a child interpreter: the plugin must import and register its `pre_tool_call` hook). A launch that fails is recorded `failed-to-launch` and exits 1. Only a run that ends `ok` marks the events and the hour as swept; after any other ending the trigger stays due and is retried (45 s, then doubling up to 15 min). |
| `sender.py sweep` / `send` | The only path to the steward bot. Veto notices batch into one message per sweep (split only at Telegram's 4096-character limit). `control/sender.jsonl` records each attempt: `{"id": <attempt>, "kind", "ids": [<notice ids>], "accepted_at"}` the moment Telegram's server accepted it (the veto clock starts there; `ids` is the key the collector's clock reader looks in), or `error` (no clock; the notice stays queued). A notice accepted once is never sent again. A notice the server refuses as such (HTTP 400) is set aside with a record (`set_aside`) and does not hold up the others; any other failure stops the sweep until the next one. 23:00–07:00 Eastern holds non-urgent notices for the 07:00 batch; `repair`/`unstick`/urgent pass through the night in their own message. Every message shows the notice id. |
| `listener.py` | Accepts only `STEWARD_OPERATOR_CHAT_ID`. Text shaped like a key or token is checked first, on the whole message, and dropped unsaved with a reply that it was not stored and the key should be changed. `no <id>`, `steward hold/pause/resume/promote`, `overturn <id>` (case, extra spaces, a leading slash and trailing punctuation do not matter) write `control/veto.jsonl`, `control/mode.json`, `control/overturns.jsonl` within seconds. The reply says what took effect and no more. Any other text is a note (`control/notes.jsonl`) acknowledged in one line. |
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
left. The launcher must run as the account that owns the daemon (it cannot see
another account's processes). A run that ends by itself leaves its daemon alone
(later runs attach to it; it exits after 600 s idle).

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
`STEWARD_RETRY_FIRST_S`, `STEWARD_LAUNCHER_CONFIG` (default `runner.json` next to
the program).

## Tests

Unit (stdlib `unittest`, hermetic, fake Telegram in-process that enforces the
4096-character limit; about 50 s):

    cd ci/estate-steward/runner && python3 -m unittest discover -s tests -p 'test_*.py'
    COLLECTOR_SRC=<collector part dir> ...   # also runs the collector's own clock reader

`tests/test_review_r1.py` holds one or more tests per round-1 review finding.

Twin acceptance (only on the estate twin; fake token, mock model, fake Telegram):

    tests/twin/run_twin_tests.sh quick   # T3 quiet hours, T4s hang-kill (stub process),
                                         # T5 send-fail, T6 other chat, T7 tokens not
                                         # stored (each shape), T9 failed launch
    tests/twin/run_twin_tests.sh live    # T1/T2 pause by phone and by ctl each stop the
                                         # next tool call of a running mock run; T4 a hung
                                         # real `hermes -z` run is stopped at its limit
                                         # (client + the home's daemon), nothing from it
                                         # afterwards, other gateways untouched, next run
                                         # normal; T8 the
                                         # launcher refuses a real run when the guard
                                         # cannot load or is disabled
    tests/twin/run_twin_tests.sh unit    # one launcher tick through systemd/twin/run.sh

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
- `out/notify/sent/` and `rejected/` are not pruned by this part.
- The guard load check proves the plugin imports and registers its hook in a child
  interpreter; it does not ask the running Hermes whether it loaded the plugin.
