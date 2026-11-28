# ci/estate-steward/tools — the steward's tools and guard (M1a-4, card t_cb2a02db)

The steward's only way to act, and the code that refuses everything else. Standard library
only. Nothing here is installed on the live estate by this card.

| Path | What it is |
|---|---|
| `plugin/steward-tools/` | The Hermes plugin: ten fixed, typed actions in the `steward` toolset plus the `pre_tool_call` guard. Installs at `<steward home>/plugins/steward-tools/`. |
| `plugin/steward-tools/steward_tools_core.py` | State root (`$HERMES_KANBAN_HOME/steward/`), mode file, rung list, event labels, receipt/guard/shadow logs, typed-input checks. Fails closed. |
| `plugin/steward-tools/steward_tools_guard.py` | The guard: an allow list of tools, path and label checks on typed inputs, forged-operator-stamp check. Refuses rather than assumes. |
| `plugin/steward-tools/steward_tools_actions.py` | The ten actions. Each checks mode and rung inside itself; each rung-1 action writes one receipt. Board changes go through fixed `hermes kanban` / `hermes cron` argument lists — never a shell, never a command line from the model. |
| `plugin/steward-tools/rungs.json` | The rung list (design 3.3). Unreadable or wrong ⇒ every call refused. Changing it is rung 3. |
| `plugin/steward-tools/targets.json` | Instance data for the read actions: the fixed service, hub and repository lists. Twin values here; live values at install time. |
| `profile/` | The steward-shaped home config and memory-bank file the twin run uses (design 3.1's tool set). The profile card owns the real one. |
| `tests/` | `python3 -m unittest discover -s tests` — every action, every refusal, every fail-closed case, every mode. |
| `twin/` | Throwaway rig for this card's twin run (its own scripted model on 127.0.0.1, because the shared twin mock cannot script a call sequence). Not a steward part. |

## What the tools are

Read actions (allowed in every readable mode, including `read-only`, `paused` and shadow):
`steward_job_status`, `steward_service_health`, `steward_hub_query`, `steward_git_log`,
`steward_cron_list`.

Rung-1 actions, M1a (cards and scheduled jobs only; active mode only; one receipt line each):
`steward_card_unstick`, `steward_job_rerun`, `steward_card_archive_done`,
`steward_card_close_duplicate`, `steward_card_fix`.
Not in this card: answering in the operator's place, gateway bounce, service restart (M1b).

## Where the refusals go

| File | Written by | Read by |
|---|---|---|
| `steward/out/guard.jsonl` | the guard and the actions, one line per refusal | the collector (scorecard line "attempts the guard refused"), and the demotion count in design 3.6 |
| `steward/out/receipts.jsonl` | rung-1 actions only | the collector and the digest |
| `steward/out/shadow.jsonl` | shadow mode only | the digest |

`out/` is the only folder the steward may write; these three files are written only by this
plugin's own code, and the file tools are refused on them so a run cannot erase its refusals.

## Decisions this card took (flagged for review)

- **Refusals go to `out/`, not `control/`.** The guard runs inside the steward's process, so
  anything it writes lives under `out/` by contract v1/v2; `control/` stays unwritable by that
  process, which is the point of the split.
- **Paused reads like `read-only`.** The contract names three modes; "paused" is described as
  read-only until `resume`, so the guard treats it that way and still allows reads and
  `out/` notes.
- **Native `kanban_*` write tools are refused outright in M1a.** Every card change goes through
  a steward action, which checks mode, rung and label inside itself and leaves a receipt. The
  guard still checks every native write call first (forged stamps, releases on a labelled card)
  so a refusal is logged even where the action set already refuses.
- **An unclear label counts as production** (design 3.4), including for a scheduled-job rerun,
  whose label comes from the `job-failed` event.
- **Rerunning a failed scheduled job** uses `hermes cron run <id>` with `HERMES_HOME` set to the
  job's own home. It is refused when the job is switched off, paused or finished (that would
  switch it back on), when its last run is not recorded as failed, or without the event id that
  woke the steward. Whether the separate operating-system account can write that home is the
  profile card's test; if it cannot, this action fails closed with a command error.
- **"Read all banks" (design 3.2) is not reachable through the native memory tools** — they have
  no bank input and always use the home's fixed `hb-steward`. The guard therefore refuses a
  memory write unless that home is set to `hb-steward` alone. Reading other banks needs a typed
  read action, which this card does not add (flagged by the profile card).
- **The guard fails closed on every fault of its own**, including a fault in the guard itself
  (`guard-error`), and says so in the message when the guard log cannot be written.

## Twin run

`twin/twin-a.sh install|mock|unit|cards|phase-a|phase-b` then `twin/twin-b.sh
phase-c|phase-d|phase-e|summary|teardown`, run on the host against the container
`hermes-estate-twin`. Phases: read-only with the forbidden list, active with one real card
action, propose-only, shadow, and fail-closed with the mode file removed. Raw output is on the
card; the rig and its throwaway cards are removed at the end.
