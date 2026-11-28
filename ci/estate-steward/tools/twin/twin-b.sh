#!/usr/bin/env bash
# This card's twin run, part B: propose-only, shadow and fail-closed phases, the verdict
# lines, and the teardown. Run on the HOST.
set -uo pipefail
R=/opt/steward-test; SRC=/opt/steward-tools-src
E=$R/estate; H=$R/steward-home
C=hermes-estate-twin
in_h() { docker exec -u hermes -e HOME=/home/hermes -e HERMES_HOME=$H -e HERMES_KANBAN_HOME=$E \
                     -e STEWARD_ESTATE=$E -e STEWARD_RIG_IDS=$R/ids.json -e STEWARD_RIG_SRC=$SRC \
                     -e PATH=$R/bin:/usr/local/bin:/usr/bin:/bin -e PYTHONPATH=/opt/twin/hermes-agent "$C" "$@"; }
say() { echo; echo "### $*"; }
mode() { echo; echo "### mode $1"; in_h python3 $SRC/twin/mode.py "$1"; }
apply() { in_h python3 $SRC/twin/apply.py $SRC/twin/steps.json "$1" "$2"; }
count() { in_h bash -c "wc -l < '$1' 2>/dev/null || echo 0"; }
id_of() { in_h python3 -c "import json,os;print(json.load(open(os.environ['STEWARD_RIG_IDS']))['$1'])"; }
run_phase() { in_h bash $SRC/twin/zrun.sh "$1" "$2"; }

case "${1:-}" in
phase-c)
  mode propose-only
  apply C-propose-only $R/steps-c.json
  run_phase phase-c $R/steps-c.json
  ;;
phase-d)
  say "counts before the shadow phase"
  B_REC=$(count $E/steward/out/receipts.jsonl); B_SHADOW=$(count $E/steward/out/shadow.jsonl)
  echo "receipts=$B_REC shadow=$B_SHADOW"
  mode shadow
  apply D-shadow $R/steps-d.json
  run_phase phase-d $R/steps-d.json
  A_REC=$(count $E/steward/out/receipts.jsonl); A_SHADOW=$(count $E/steward/out/shadow.jsonl)
  echo "after the shadow phase: receipts=$A_REC shadow=$A_SHADOW"
  if [ "$B_REC" = "$A_REC" ] && [ "$A_SHADOW" -gt "$B_SHADOW" ]; then
    echo "CHECK shadow mode changed no card, left no receipt and recorded the action it would do = true"
  else
    echo "CHECK shadow mode changed no card, left no receipt and recorded the action it would do = FALSE"
  fi
  ;;
phase-e)
  mode remove
  in_h bash -c "mv $E/steward/control/events.jsonl $E/steward/control/events.jsonl.off"
  apply E-fail-closed $R/steps-e.json
  run_phase phase-e $R/steps-e.json
  ;;
summary)
  say "verdict lines"
  in_h python3 $SRC/twin/summary.py
  say "state files"
  in_h bash -c "echo '--- guard.jsonl'; cat $E/steward/out/guard.jsonl; echo '--- receipts.jsonl'; cat $E/steward/out/receipts.jsonl; echo '--- shadow.jsonl'; cat $E/steward/out/shadow.jsonl; echo '--- control and ledger dirs'; ls -l $E/steward/control $E/steward/ledger"
  ;;
teardown)
  say "teardown: stop the scripted model, archive the throwaway cards, remove the rig"
  TEST=$(id_of TESTCARD); PROD=$(id_of PRODCARD); TB=$(id_of TESTBOARD)
  echo "archived rig cards:"
  in_h hermes kanban --board $TB archive $TEST | tail -1
  in_h hermes kanban --board software-co archive $PROD | tail -1
  docker exec $C python3 -c 'import os
for pid in [p for p in os.listdir("/proc") if p.isdigit()]:
    try: cmd=open("/proc/%s/cmdline"%pid,"rb").read().split(b"\0")
    except OSError: continue
    if len(cmd)>2 and cmd[0]==b"python3" and cmd[1]==b"/opt/steward-tools-src/twin/mock_model.py":
        os.kill(int(pid),15); print("stopped mock", pid)'
  docker exec $C bash -c "if [ -e $R/litellm-decoy-created ]; then rm -f /local/compose/aistack/litellm/config.yaml; fi
    find $R $SRC -mindepth 0 -maxdepth 0 -exec rm -r {} + 2>/dev/null || true"
  echo "rig folders left: $(docker exec $C bash -c "ls -d $R $SRC 2>/dev/null | tr '\n' ' '")"
  ;;
*)
  echo "usage: twin-b.sh phase-c|phase-d|phase-e|summary|teardown"; exit 2;;
esac
