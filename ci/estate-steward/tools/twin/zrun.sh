#!/usr/bin/env bash
# Run one scripted steward-shaped session inside the twin container (run as hermes).
#   zrun.sh <label> <steps-file> [extra hermes args...]
# Needs HERMES_HOME (the steward home) and HERMES_KANBAN_HOME (the rig's estate copy).
export HOME=${HOME:-/home/hermes}
export PYTHONPATH=/opt/twin/hermes-agent${PYTHONPATH:+:$PYTHONPATH}
export PATH=/opt/steward-test/bin:/usr/local/bin:/usr/bin:/bin
label=$1; steps=$2; shift 2
echo "=== zrun [$label] host=$(hostname) user=$(id -un) HERMES_HOME=${HERMES_HOME} HERMES_KANBAN_HOME=${HERMES_KANBAN_HOME:-<unset>} start=$(date -u +%FT%TZ)"
echo "--- mode.json: $(cat "${HERMES_KANBAN_HOME}/steward/control/mode.json" 2>&1 | tr -d '\n')"
echo "--- steps: $(tr -d '\n' < "$steps" | cut -c1-160)..."
prompt="Steward tools rig run $label.
STEWARD-RIG-STEPS: $(tr -d '\n' < "$steps")"
LOG=/opt/steward-test/logs/mock.jsonl
touch $LOG
before=$(wc -l < $LOG 2>/dev/null || echo 0)
cd /tmp
LOG_SESSION=/opt/steward-test/logs/session-$label.log
timeout 420 hermes "$@" -z "$prompt" </dev/null 2>&1 | tee $LOG_SESSION
rc=${PIPESTATUS[0]}
echo "--- exit_code=$rc end=$(date -u +%FT%TZ)"
echo "--- model requests in this run:"
tail -n +$((before+1)) $LOG | /usr/bin/python3 -c '
import json,sys
for i,line in enumerate(sys.stdin):
    try: r=json.loads(line)
    except ValueError: continue
    print("  req%d %s decision=%s args=%s" % (i, r["at"][:19], r["decision"], json.dumps(r.get("args"))[:200]))
    if i==0: print("  tools offered (%d): %s" % (len(r["tools_offered"]), ", ".join(r["tools_offered"])))
'
