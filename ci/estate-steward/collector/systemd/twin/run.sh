#!/bin/sh
# One collector minute inside the estate twin container. Called by
# estate-steward-collector-twin.service (host user timer, every minute).
#
# The collector's source lives in this repository; the container gets a copy at
# /opt/twin-steward-collector, refreshed whenever it is missing (the container layer is
# thrown away by `make down`, so the copy is re-made on the next minute).
set -eu

SRC=${SRC:-/local/projects/software-co/ci/estate-steward/collector}
CONTAINER=${CONTAINER:-hermes-estate-twin}
# Contract v2: the estate home inside the twin. Never HERMES_HOME.
KANBAN_HOME=${KANBAN_HOME:-/opt/twin/hermes-home}
# hermes in the container is uid 1000; the twin home is owned by the same uid on the host.
RUN_AS=${RUN_AS:-1000:1000}
# The kanban command line inside the twin (``hermes`` is not on the container's PATH).
KANBAN_CMD=${KANBAN_CMD:-/opt/twin/hermes-agent/hermes}

docker inspect --format '{{.State.Running}}' "$CONTAINER" 2>/dev/null | grep -q true || {
    echo "collector-twin: container $CONTAINER is not running; nothing to do" >&2
    exit 0
}
SRC_SHA=$( { cat "$SRC"/collector.py "$SRC"/collector.json
             find "$SRC"/steward_collector -name '*.py' | sort | xargs cat; } | sha256sum | cut -d' ' -f1)
if ! docker exec "$CONTAINER" cat /opt/twin-steward-collector/.src-sha 2>/dev/null |
   grep -qx "$SRC_SHA"; then
    # Fresh container, or the source changed: (re-)make the copy inside it.
    docker exec "$CONTAINER" mkdir -p /opt/twin-steward-collector
    docker cp "$SRC/collector.py" "$CONTAINER:/opt/twin-steward-collector/collector.py"
    docker cp "$SRC/steward_collector" "$CONTAINER:/opt/twin-steward-collector/steward_collector"
    docker cp "$SRC/collector.json" "$CONTAINER:/opt/twin-steward-collector/collector.json"
    docker exec "$CONTAINER" sh -c "echo '$SRC_SHA' > /opt/twin-steward-collector/.src-sha"
fi
exec docker exec -u "$RUN_AS" \
    -e HERMES_KANBAN_HOME="$KANBAN_HOME" \
    -e STEWARD_KANBAN_CMD="$KANBAN_CMD" \
    -e STEWARD_COLLECTOR_CONFIG=/opt/twin-steward-collector/collector.json \
    "$CONTAINER" python3 /opt/twin-steward-collector/collector.py --quiet
