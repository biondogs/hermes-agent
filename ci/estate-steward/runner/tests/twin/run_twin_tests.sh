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
        echo "image: $IMAGE_TAG id=sha256:$IMAGE_SHA"
        docker exec "$CONTAINER" bash -c \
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
    cp "$log" /dev/stdout
    return $rc
}

case "$PHASE" in
    quick) run_phase quick ;;
    live)  run_phase live ;;
    all)   run_phase quick && run_phase live ;;
    *) echo "usage: run_twin_tests.sh quick|live|all" >&2; exit 2 ;;
esac
