#!/usr/bin/env bash
# Host driver for the outside-check twin acceptance (card t_3c9ccad8, criteria 4 and 5).
# Copies this part, and the reviewed collector and runner parts, into the running
# estate twin container and runs twin/twin_acceptance.py there as uid 1000.
# Nothing is written on the live estate; the twin network has no route out; the
# alert sink is the stand-in (twin/alert-sink-stub.py), so nothing leaves the twin.
#
#   ./run_twin_tests.sh gateway|live|all
#
# The live phase takes about 25 minutes: start it through ~/.hermes/scripts/hjob.
set -euo pipefail
HERE=$(cd "$(dirname "$0")" && pwd)              # .../ci/estate-steward/outside-check/twin
SRC=$(cd "$HERE/.." && pwd)                      # .../ci/estate-steward/outside-check
REPO=${REPO:-$(git -C "$SRC" rev-parse --show-toplevel)}
CONTAINER=${CONTAINER:-hermes-estate-twin}
# The reviewed commits of the two parts whose heartbeats are watched.
COLLECTOR_REF=${COLLECTOR_REF:-3f881adef7}
RUNNER_REF=${RUNNER_REF:-fa19cf3c8dbe970b76095dc2be026949ce4467c9}
PHASE=${1:-all}
OUT=${OUT:-$HERE/receipts}
STAMP=$(date -u +%Y%m%dT%H%M%SZ)
DEST=/opt/twin-outside-check
mkdir -p "$OUT"

docker inspect -f '{{.State.Running}}' "$CONTAINER" 2>/dev/null | grep -q true || {
    echo "container $CONTAINER is not running; cd /local/projects/software-co/ci/hermes-estate-twin && make up" >&2
    exit 1
}
IMAGE_SHA=$(docker inspect -f '{{.Image}}' "$CONTAINER")
IMAGE_TAG=$(docker inspect -f '{{.Config.Image}}' "$CONTAINER")

stage () {
    docker exec "$CONTAINER" sh -c "mkdir -p $DEST && find $DEST -mindepth 1 -delete && mkdir -p $DEST/collector $DEST/runner"
    docker cp "$SRC" "$CONTAINER:$DEST/part"
    git -C "$REPO" archive "$COLLECTOR_REF" ci/estate-steward/collector |
        docker exec -i "$CONTAINER" tar -x -C "$DEST/collector" --strip-components=3
    git -C "$REPO" archive "$RUNNER_REF" ci/estate-steward/runner |
        docker exec -i "$CONTAINER" tar -x -C "$DEST/runner" --strip-components=3
    docker exec "$CONTAINER" sh -c "chown -R 1000:1000 $DEST; mkdir -p /tmp/oc-twin; chown 1000:1000 /tmp/oc-twin"
}

run_phase () {
    local phase=$1
    local log="$OUT/outside-check-twin-$phase-$STAMP.log"
    {
        echo "=== OUTSIDE-CHECK-TWIN-RECEIPT v1 card=t_3c9ccad8 phase=$phase stamp=$STAMP ==="
        echo "image: $IMAGE_TAG id=$IMAGE_SHA"
        echo "part: $(git -C "$SRC" rev-parse HEAD) $(git -C "$SRC" status --porcelain -- "$SRC" | grep -v receipts/ | wc -l) uncommitted file(s) in the part"
        echo "delivered script sha256: $(sha256sum "$SRC/gateway-deadman.py" | cut -d' ' -f1)"
        echo "collector: $(git -C "$REPO" rev-parse "$COLLECTOR_REF")  runner: $(git -C "$REPO" rev-parse "$RUNNER_REF")"
        docker exec -u 1000:1000 "$CONTAINER" bash -c \
          'echo "hostname=$(hostname) interpreter=$(python3 -V 2>&1) uid=$(id -u)"; \
           echo "hermes-agent head=$(cd /opt/twin/hermes-agent && git rev-parse --short HEAD)"; \
           echo -n "host-home-absent: "; [ ! -e /home/arch ] && echo yes || echo NO'
    } > "$log"
    set +e
    docker exec -u 1000:1000 -e HOME=/home/hermes -e USER=hermes -e OC_SRC="$DEST" \
        "$CONTAINER" bash -c "cd $DEST/part && python3 twin/twin_acceptance.py --phase $phase" \
        >> "$log" 2>&1
    local rc=$?
    set -e
    echo "phase $phase rc=$rc" >> "$log"
    cat "$log"
    return $rc
}

stage
case "$PHASE" in
    gateway) run_phase gateway ;;
    live)    run_phase live ;;
    all)     run_phase gateway && run_phase live ;;
    *) echo "usage: run_twin_tests.sh gateway|live|all" >&2; exit 2 ;;
esac
