#!/usr/bin/env bash
# Host driver for the runner twin acceptance (card t_d674f83d AC5).
# Copies this part + the reviewed steward-tools plugin into the running estate
# twin container and runs the in-container acceptance there. Nothing is written
# on the live estate; the twin network has no route out; the token is fake.
#
#   TOOLS_SRC=/path/to/ci/estate-steward/tools  ./run_twin_tests.sh quick|live|all
set -euo pipefail
HERE=$(cd "$(dirname "$0")" && pwd)              # .../ci/estate-steward/runner/tests/twin
SRC=$(cd "$HERE/../.." && pwd)                   # .../ci/estate-steward/runner
CONTAINER=${CONTAINER:-hermes-estate-twin}
TOOLS_SRC=${TOOLS_SRC:-/local/projects/software-co/.worktrees/t_cb2a02db/ci/estate-steward/tools}
PHASE=${1:-all}
OUT=${OUT:-$HERE/receipts}
STAMP=$(date -u +%Y%m%dT%H%M%SZ)
mkdir -p "$OUT"

docker inspect -f '{{.State.Running}}' "$CONTAINER" 2>/dev/null | grep -q true || {
    echo "container $CONTAINER is not running; cd /local/projects/software-co/ci/hermes-estate-twin && make up" >&2
    exit 1
}
[ -d "$TOOLS_SRC/plugin/steward-tools" ] || { echo "TOOLS_SRC has no steward-tools plugin: $TOOLS_SRC" >&2; exit 1; }

IMAGE_SHA=$(docker inspect -f '{{.Image}}' "$CONTAINER")
IMAGE_TAG=$(docker inspect -f '{{.Config.Image}}' "$CONTAINER")
RECEIPT_HEAD="=== RUNNER-TWIN-RECEIPT v1 card=t_d674f83d stamp=$STAMP ==="

run_phase () {
    local phase=$1
    local log="$OUT/runner-twin-$phase-$STAMP.log"
    {
        echo "$RECEIPT_HEAD"
        echo "image: $IMAGE_TAG id=$IMAGE_SHA"
        docker exec -u 1000:1000 "$CONTAINER" bash -c \
          'echo "hostname=$(hostname) interpreter=$(python3 -V 2>&1) uid=$(id -u)"; \
           echo "hermes-agent head=$(cd /opt/twin/hermes-agent && git rev-parse --short HEAD)"; \
           echo -n "host-home-absent: "; [ ! -e /home/arch ] && echo yes || echo NO'
    } > "$log"
    docker exec "$CONTAINER" rm -rf /opt/twin-runner /opt/twin-runner-tools /tmp/runner-twin
    docker exec "$CONTAINER" mkdir -p /opt/twin-runner-tools
    docker cp "$SRC" "$CONTAINER:/opt/twin-runner"
    docker cp "$TOOLS_SRC/plugin/steward-tools" "$CONTAINER:/opt/twin-runner-tools/steward-tools"
    docker exec "$CONTAINER" sh -c 'pkill -f steps_mock.py || true'
    set +e
    docker exec -u 1000:1000 -e HOME=/home/hermes -e USER=hermes \
        -e RUNNER_SRC=/opt/twin-runner -e PLUGIN_SRC=/opt/twin-runner-tools/steward-tools \
        "$CONTAINER" bash -c 'cd /opt/twin-runner && python3 tests/twin/twin_acceptance.py --phase '"$phase" \
        >> "$log" 2>&1
    local rc=$?
    set -e
    echo "phase $phase rc=$rc" >> "$log"
    cat "$log"
    return $rc
}

# One launcher tick through the shipped twin unit script (systemd/twin/run.sh),
# against the rig the in-container `serve` phase holds up (review item 7).
run_unit () {
    local log="$OUT/runner-twin-unit-$STAMP.log"
    {
        echo "$RECEIPT_HEAD"
        echo "image: $IMAGE_TAG id=$IMAGE_SHA"
        docker exec -u 1000:1000 "$CONTAINER" bash -c \
          'echo "hostname=$(hostname) interpreter=$(python3 -V 2>&1) uid=$(id -u)"; \
           echo -n "hermes on PATH for this account: "; command -v hermes || echo "no (rc 127)"; \
           echo -n "host-home-absent: "; [ ! -e /home/arch ] && echo yes || echo NO'
    } > "$log"
    docker exec "$CONTAINER" rm -rf /opt/twin-runner /opt/twin-runner-tools /tmp/runner-twin /opt/twin-steward-runner
    docker exec "$CONTAINER" mkdir -p /opt/twin-runner-tools
    docker cp "$SRC" "$CONTAINER:/opt/twin-runner"
    docker cp "$TOOLS_SRC/plugin/steward-tools" "$CONTAINER:/opt/twin-runner-tools/steward-tools"
    docker exec "$CONTAINER" sh -c 'pkill -f steps_mock.py || true'
    docker exec -d -u 1000:1000 -e HOME=/home/hermes -e USER=hermes \
        -e RUNNER_SRC=/opt/twin-runner -e PLUGIN_SRC=/opt/twin-runner-tools/steward-tools \
        "$CONTAINER" bash -c 'cd /opt/twin-runner && python3 tests/twin/twin_acceptance.py --phase serve --hold-s 110 > /tmp/runner-twin-serve.log 2>&1'
    sleep 8
    local steps='[{"tool": "steward_service_health", "args": {"service": "fake-telegram"}}]'
    local rc=0 tick
    for tick in 1 2; do
        echo "--- tick $tick: KANBAN_HOME=/tmp/runner-twin/estate STEWARD_HOME=/tmp/runner-twin/steward-home sh systemd/twin/run.sh launcher" >> "$log"
        set +e
        SRC="$SRC" CONTAINER="$CONTAINER" KANBAN_HOME=/tmp/runner-twin/estate \
          STEWARD_HOME=/tmp/runner-twin/steward-home STEWARD_RUN_LIMIT_S=90 \
          STEWARD_PROMPT="Runner rig unit tick. Keep answers short.
STEWARD-RIG-STEPS: $steps" \
          sh "$SRC/systemd/twin/run.sh" launcher >> "$log" 2>&1
        echo "tick $tick exit=$?" >> "$log"
        set -e
    done
    echo "--- launcher-runs.jsonl, the run's session log, the heartbeat" >> "$log"
    docker exec "$CONTAINER" sh -c 'L=/tmp/runner-twin/steward-home/launcher; cat $L/launcher-runs.jsonl; for f in $L/runs/*.log; do echo "== $f"; cat "$f"; echo; done; echo "heartbeat-steward: $(cat /tmp/runner-twin/estate/steward/control/heartbeat-steward 2>/dev/null)"; echo "control/ holds: $(ls /tmp/runner-twin/estate/steward/control | tr "\n" " ")"' >> "$log" 2>&1
    grep -q '"outcome":"ok"' "$log" || rc=1
    grep -q 'tick 2 exit=0' "$log" || rc=1
    grep -q 'idle: no events waiting' "$log" || rc=1
    echo "phase unit rc=$rc (tick 1 must record outcome ok through run.sh; tick 2 must be idle)" >> "$log"
    cat "$log"
    return $rc
}

# Two accounts (review round 2, items C and H; the account ruling: U3). Starts as
# root inside the twin only to become uid 1000 (the estate account) and uid 1001
# (a second account, the steward's).
run_accounts () {
    local log="$OUT/runner-twin-accounts-$STAMP.log"
    {
        echo "$RECEIPT_HEAD"
        echo "image: $IMAGE_TAG id=$IMAGE_SHA"
        docker exec "$CONTAINER" sh -c \
          'echo "hostname=$(hostname) interpreter=$(python3 -V 2>&1) started-as-uid=$(id -u)"; \
           echo -n "host-home-absent: "; [ ! -e /home/arch ] && echo yes || echo NO'
    } > "$log"
    docker exec "$CONTAINER" rm -rf /opt/twin-runner /tmp/runner-twin-accounts
    docker cp "$SRC" "$CONTAINER:/opt/twin-runner"
    set +e
    docker exec -e RUNNER_SRC=/opt/twin-runner -e HERMES_SRC=/opt/twin/hermes-agent "$CONTAINER" \
        python3 /opt/twin-runner/tests/twin/twin_accounts.py >> "$log" 2>&1
    local rc=$?
    set -e
    echo "phase accounts rc=$rc" >> "$log"
    cat "$log"
    return $rc
}

case "$PHASE" in
    quick) run_phase quick ;;
    live)  run_phase live ;;
    unit)  run_unit ;;
    accounts) run_accounts ;;
    all)   run_phase quick && run_phase live && run_unit && run_accounts ;;
    *) echo "usage: run_twin_tests.sh quick|live|unit|accounts|all" >&2; exit 2 ;;
esac
