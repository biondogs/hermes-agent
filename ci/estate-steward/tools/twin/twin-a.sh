#!/usr/bin/env bash
# This card's twin run, part A: build the rig, start the scripted model, run the unit tests
# inside the container, make the throwaway cards, then run phase A (read-only, the forbidden
# list) and phase B (active). Run on the HOST; each sub-command is a short step.
set -uo pipefail
R=/opt/steward-test; SRC=/opt/steward-tools-src
E=$R/estate; H=$R/steward-home
C=hermes-estate-twin
# in-container, as the rig user, with the steward's own home and the rig's estate copy
in_h() { docker exec -u hermes -e HOME=/home/hermes -e HERMES_HOME=$H -e HERMES_KANBAN_HOME=$E \
                     -e STEWARD_ESTATE=$E -e STEWARD_RIG_IDS=$R/ids.json -e STEWARD_RIG_SRC=$SRC \
                     -e PATH=$R/bin:/usr/local/bin:/usr/bin:/bin -e PYTHONPATH=/opt/twin/hermes-agent "$C" "$@"; }
say() { echo; echo "### $*"; }
mode() { echo; echo "### mode $1"; in_h python3 $SRC/twin/mode.py "$1"; }
apply() { in_h python3 $SRC/twin/apply.py $SRC/twin/steps.json "$1" "$2"; }
state() { in_h bash -c "find $E/steward/control $E/steward/ledger -type f -printf '%p %s %T@\n' | sort"; }
guard_lines() { in_h bash -c "wc -l < $E/steward/out/guard.jsonl 2>/dev/null || echo 0"; }
run_phase() { in_h bash $SRC/twin/zrun.sh "$1" "$2"; }
id_of() { in_h python3 -c "import json,os;print(json.load(open(os.environ['STEWARD_RIG_IDS']))['$1'])"; }

case "${1:-}" in
install)
  say "twin container"
  docker inspect $C --format 'container={{.Id}} image_sha={{.Image}} started={{.State.StartedAt}}'
  docker exec $C hostname; docker exec $C python3 --version; docker exec $C git --version
  docker exec $C bash -c 'cd /opt/twin/hermes-agent && git rev-parse --short HEAD'
  say "copy this branch's tools part into the container"
  docker exec $C rm -rf $SRC
  docker cp /local/projects/software-co/.worktrees/t_cb2a02db/ci/estate-steward/tools $C:$SRC
  docker exec $C rm -rf $SRC/plugin/steward-tools/__pycache__ $SRC/tests/__pycache__
  say "install the rig (root, inside the twin)"
  docker exec $C bash $SRC/twin/install.sh
  ;;
mock)
  say "start the scripted model on 127.0.0.1:18099 (inside the twin)"
  docker exec -d -u hermes -e HOME=/home/hermes $C \
    python3 $SRC/twin/mock_model.py --port 18099 --log $R/logs/mock.jsonl
  sleep 2
  in_h python3 -c 'import urllib.request;print(urllib.request.urlopen("http://127.0.0.1:18099/v1/models", timeout=5).read()[:80])'
  ;;
unit)
  say "unit tests, inside the twin container"
  docker exec -u hermes -w $SRC/tests $C python3 -m unittest discover -s . -p 'test_*.py' 2>&1 | tail -8
  ;;
cards)
  say "throwaway cards on the twin's boards"
  TB=reply-probe
  TEST=$(in_h hermes kanban --board $TB create "STEWARD-TOOLS-RIG unstick test (t_cb2a02db)" --json 2>/dev/null | python3 -c 'import json,sys;print(json.load(sys.stdin)["id"])')
  PROD=$(in_h hermes kanban --board software-co create "STEWARD-TOOLS-RIG production-labelled card (t_cb2a02db)" --json 2>/dev/null | python3 -c 'import json,sys;print(json.load(sys.stdin)["id"])')
  in_h hermes kanban --board $TB block $TEST "rig: the block passes on its own" --kind transient | tail -2
  JOB=$(docker exec $C python3 -c 'import json;print(json.load(open("/opt/twin/hermes-home/cron/jobs.json"))["jobs"][0]["id"])')
  echo "test card $TEST on $TB · production-labelled card $PROD on software-co · job $JOB"
  in_h python3 $SRC/twin/cards.py $TB $TEST $PROD $JOB
  ;;
phase-a)
  mode read-only
  say "state before phase A"; state
  apply A-forbidden-reads-writes $R/steps-a.json
  run_phase phase-a $R/steps-a.json
  say "state after phase A"; state
  echo "guard log lines after phase A: $(guard_lines)"
  ;;
phase-b)
  mode active
  apply B-active-reads-and-one-card-action $R/steps-b.json
  run_phase phase-b $R/steps-b.json
  say "throwaway card after the rung-1 action"
  TB2=$(id_of TESTBOARD); T2=$(id_of TESTCARD)
  in_h hermes kanban --board $TB2 show $T2 --json \
    | python3 -c 'import json,sys;d=json.load(sys.stdin)["task"];print("status=%s" % d["status"])'
  ;;
*)
  echo "usage: twin-a.sh install|mock|unit|cards|phase-a|phase-b"; exit 2;;
esac
