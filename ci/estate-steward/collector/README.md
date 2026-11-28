# estate-steward collector

Part of the estate rework (design `hermes-estate/docs/plans/ESTATE-REWORK-DESIGN-2026-11-26.md`,
card t_29569475). A plain Python-3-stdlib program with **no AI in it**: an
operating-system timer runs it every minute; it reads the estate, writes wake
events and control state, and holds the logic for idle, veto-window release and
automatic demotion (§3.4–3.7).

## What it is

    collector.py                     one run: every due check, each in its own process
    collector.py --loop 5            the same every minute for 5 minutes (where there is no systemd)
    collector.py --only a,b          one run of the named checks only
    collector.py --check NAME        run one check, print its result as JSON (the run uses this)
    collector.py list                the check names
    collector.py status              the last run's status file
    collector.py direct-mode on|off|status [--reason TEXT]   §3.5 direct mode

`steward_collector/` is the package: `common.py` (paths, config, JSONL helpers),
`boards.py` (read-only board access, idle rule §3.5/§0, label rule §3.4),
`runner.py` (the one-minute run: fork per check, per-check time limit, event
write, direct mode), `checks/board_checks.py` (idle, new-block, decisions copy,
veto release, recurring-misfire), `checks/source_checks.py` (jobs, alerts,
drift, gateway boot identity, watchlist, hourly), `checks/control_checks.py`
(demotion §3.6 triggers, scorecard inputs).

Every check runs as a **separate process** with its own time limit
(`check_timeout_s`, per-check `check_timeouts`): one failing, hanging or killed
check never stops the others, and is itself reported — a line in
`control/check-log.jsonl`, a status entry in `control/collector-status.json`,
and an `alert` event with `source: collector` (re-reported at most once an hour
per failing check).

## Files it owns (contract v2: state root `$HERMES_KANBAN_HOME/steward/`)

Writes: `control/events.jsonl`, `control/heartbeat-collector`,
`control/mode.json` (demotion only; the listener shares the file),
`control/veto.jsonl` (release records), `control/claims.jsonl` and
`ledger/decisions.jsonl` (append-only copies of the card stamps),
`control/scorecard.json`, `control/check-log.jsonl`, `control/loop-guard.jsonl`,
`control/collector-state/*.json` (its cursors), `control/direct-flag.json`,
`control/direct-sent.jsonl`. It never writes `steward/out/`, never writes a
board database (boards open `mode=ro` + `PRAGMA query_only`; every change goes
through `hermes kanban`), and never posts a card comment.

Event ids are content-stable (`ev-…` from type/board/card/key), so a restarted
run cannot duplicate an episode.

## Checks (13)

`card-idle`, `new-block`, `job-failed`, `recurring-misfire`, `alert`, `drift`,
`gateway-restart`, `watchlist`, `hourly`, `veto-release`, `decisions-copy`,
`demotion`, `scorecard` — covering the §3.5 event set
(card-idle / new-block / job-failed / alert / drift / gateway-restart /
watchlist / hourly).

## Configuration

`STEWARD_COLLECTOR_CONFIG` points at a JSON file merged over
`steward_collector/common.py:DEFAULT_CONFIG` (the DEFAULT_CONFIG carries the
estate board table and the §3.4 label rules: `production_boards`,
`known_boards`, `submit_seats`, patterns). Board sources are discovered from
`$HERMES_KANBAN_HOME` — `<home>/kanban.db` plus
`<home>/kanban/boards/*/kanban.db`. The kanban command line can be overridden
with `STEWARD_KANBAN_CMD`.

## Timer

`systemd/twin/estate-steward-collector-twin.{service,timer}` + `run.sh`: the
twin is a container without an init, so the operating-system timer runs in the
host's **user** instance and each minute does one
`docker exec … python3 collector.py --quiet` inside `hermes-estate-twin`, with
`HERMES_KANBAN_HOME=/opt/twin/hermes-home` set in the unit (contract v2). The
unit is named `-twin` and touches nothing outside that container; installing it
on the live estate is a separate go-live step, not this card. Install:

    systemctl --user link …/systemd/twin/estate-steward-collector-twin.{service,timer}
    systemctl --user enable --now estate-steward-collector-twin.timer

(Or symlink the two files into `~/.config/systemd/user/` and
`daemon-reload`.) `run.sh` re-copies the source into
`/opt/twin-steward-collector` whenever a content hash changes, so a rebuilt
twin container picks the current source up on its next minute.

## Tests

Unit (stdlib `unittest`, host and twin container, Python ≥3.11):

    cd ci/estate-steward/collector
    python3 -m unittest discover -s tests -t tests -p 'test_*.py'

Twin acceptance (criterion 8; throwaway estate home under /tmp, boards and
cards planted **only** through the kanban command line):

    python3 tests/twin_acceptance.py --phase quick   # B labels, C isolation,
                                                     # D five demotion triggers,
                                                     # E veto release by CLI
    python3 tests/twin_acceptance.py --phase idle    # A idle event within 2 min
                                                     # of the 20-minute mark;
                                                     # a heartbeating card stays silent

## What this part retires (§2.4)

13 crontab watchers fold into checks here: `stall-sentinel`,
`board-sweep --sweep`, `board-sweep --relay`, `gate-followthrough`,
`post-restart-check`, `decision-delivery-watchdog`, `kinds-restamp-watch`,
`wake-census`, `recur-misfire-sentinel`, `lane-scope-audit`, `kanban-bulletin`
(removal only on the operator's ruling, §9 item 8), `aistack-health-watch` and
`ga01-storage-watch` (removal only after the matching monitoring-hub alert is
shown firing). Scripts: the same watchers' `.py`/`.sh` files plus
`fleet-idle-watch.py`. Removal happens only after 2 clean weeks (G4) and never
from this card.
