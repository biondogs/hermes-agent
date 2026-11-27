# estate-steward / runner

The four small programs around the steward, none with AI in them (design
ESTATE-REWORK-DESIGN-2026-11-26 §3.1/3.3/3.5/3.6/3.7; card t_d674f83d).
Build contract v2 (ruling t_b0a81554): state root is `$HERMES_KANBAN_HOME/steward/`
— always the estate home; `$HERMES_HOME` is never used to find it.

| Program | Job |
|---|---|
| `launcher.py tick` | start one steward run when events wait or at the top of the hour; flock = one run at a time; kill at 15 min (whole process group); refuses to start if the guard plugin is not loaded or `control/mode.json` is unreadable; writes `control/heartbeat-steward` after every run; run records in `control/launcher-runs.jsonl`. |
| `sender.py sweep` / `send` | the only path to the steward bot. Veto notices batch into one message per sweep; `control/sender.jsonl` records `accepted_at` the moment Telegram's server accepted the message (the veto clock starts there; a failed send records `error` and starts no clock); 23:00–07:00 Eastern holds non-urgent notices for the 07:00 batch; `repair`/`unstick`/`--urgent` pass through the night in their own message. Queue = one JSON file per notice under `out/notify/` (`{id, kind, text, at, urgent}`). Other parts send by piping stdin to `sender.py send` or importing `Sender.send_text` — the listener's acks take this path. |
| `listener.py` | accepts only `STEWARD_OPERATOR_CHAT_ID`. `no <id>`, `steward hold/pause/resume/promote`, `overturn <id>` write `control/veto.jsonl`, `control/mode.json`, `control/overturns.jsonl` within seconds. Any other text is a note (`control/notes.jsonl`) acknowledged in one line — except text shaped like a key or token, which is dropped unsaved with a reply that it was not stored and the key should be changed. |
| `steward-ctl` | `pause`, `resume`, `status` from a shell; writes the same `control/mode.json`, so pause works with Telegram down. |

## Run mode (spike t_9b395c29 + ruling t_b0a81554 — do not "improve" this)

`HERMES_HOME=<steward home> HERMES_KANBAN_HOME=<estate home> hermes -z "<prompt>"`
with `kanban.dispatch_in_gateway: false` in the steward home, no chat platforms, no
scheduled jobs there. **Never** `hermes -p estate-steward -z` (attaches to / starts
the estate main gateway) and **never** `gateway.standalone: true` (deprecated shim).
A headless run that exits 3 (approval prompt reached) is recorded as
`failed-approval-prompt`. The launcher supervises the `hermes -z` client process;
its kill covers the client's whole process group.

## Environment

`HERMES_KANBAN_HOME` (required, all parts) · `STEWARD_BOT_TOKEN` (sender/listener;
from the environment only, never logged) · `STEWARD_OPERATOR_CHAT_ID` (sender/
listener) · `STEWARD_TG_API` (default `https://api.telegram.org`; twin:
`http://fake-telegram:8081`) · launcher: `STEWARD_HERMES_HOME` (steward home),
`STEWARD_HERMES_CMD`, `STEWARD_RUN_LIMIT_S`, `STEWARD_PROMPT`,
`STEWARD_LAUNCHER_CONFIG` (default `runner.json` next to the program).

## Tests

Unit (stdlib `unittest`, hermetic, fake Telegram in-process):

    cd ci/estate-steward/runner && python3 -m unittest discover -s tests -p 'test_*.py'

Twin acceptance (only on the estate twin; fake token, mock model, fake Telegram):

    tests/twin/run_twin_tests.sh quick    # T3 quiet hours, T4 hang-kill, T5 send-fail,
                                          # T6 other chat ignored, T7 token not stored
    tests/twin/run_twin_tests.sh live     # T1/T2: pause by phone and by ctl each stop
                                          # the next tool call of a running mock run
                                          # (uses the reviewed tools plugin, TOOLS_SRC)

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
the collector's). Host go-live units come with the M1a integration, not this card.
