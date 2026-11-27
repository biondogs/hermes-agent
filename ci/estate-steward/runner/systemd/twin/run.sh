#!/bin/sh
# One launcher tick or sender sweep inside the estate twin container, from the
# host user timer (copy-and-run pattern, same as the collector's twin run.sh).
#   run.sh launcher | run.sh sender
set -eu

WHAT=${1:?usage: run.sh launcher|sender}
SRC=${SRC:-/local/projects/software-co/.worktrees/t_d674f83d/ci/estate-steward/runner}
CONTAINER=${CONTAINER:-hermes-estate-twin}
# Contract v2: the estate home inside the twin. Never HERMES_HOME.
KANBAN_HOME=${KANBAN_HOME:-/opt/twin/hermes-home}
STEWARD_HOME=${STEWARD_HOME:-/opt/twin/hermes-home/profiles/estate-steward}
RUN_AS=${RUN_AS:-1000:1000}
REMOTE=/opt/twin-steward-runner

docker inspect --format '{{.State.Running}}' "$CONTAINER" 2>/dev/null | grep -q true || {
    echo "runner-twin: container $CONTAINER is not running; nothing to do" >&2
    exit 0
}
SRC_SHA=$(cat "$SRC"/*.py "$SRC"/runner.json "$SRC"/steward-ctl 2>/dev/null | sha256sum | cut -d' ' -f1)
if ! docker exec "$CONTAINER" cat "$REMOTE/.src-sha" 2>/dev/null | grep -qx "$SRC_SHA"; then
    docker exec "$CONTAINER" mkdir -p "$REMOTE"
    docker cp "$SRC/runner_common.py" "$CONTAINER:$REMOTE/runner_common.py"
    docker cp "$SRC/launcher.py" "$CONTAINER:$REMOTE/launcher.py"
    docker cp "$SRC/sender.py" "$CONTAINER:$REMOTE/sender.py"
    docker cp "$SRC/listener.py" "$CONTAINER:$REMOTE/listener.py"
    docker cp "$SRC/steward-ctl" "$CONTAINER:$REMOTE/steward-ctl"
    docker cp "$SRC/runner.json" "$CONTAINER:$REMOTE/runner.json"
    docker exec "$CONTAINER" sh -c "chmod 755 $REMOTE/steward-ctl; echo '$SRC_SHA' > $REMOTE/.src-sha"
fi
# The twin has no `hermes` on PATH for the run account: the launcher is told the
# command that exists there (the image's interpreter and the twin's checkout).
HERMES_CMD=${HERMES_CMD:-/usr/bin/python3 -m hermes_cli.main}
HERMES_SRC=${HERMES_SRC:-/opt/twin/hermes-agent}
RUN_HOME=${RUN_HOME:-/home/hermes}
case "$WHAT" in
  launcher) exec docker exec -u "$RUN_AS" \
      -e HOME="$RUN_HOME" -e PYTHONPATH="$HERMES_SRC" -e PATH=/usr/local/bin:/usr/bin:/bin \
      -e HERMES_KANBAN_HOME="$KANBAN_HOME" -e STEWARD_HERMES_HOME="$STEWARD_HOME" \
      -e STEWARD_HERMES_CMD="$HERMES_CMD" \
      ${STEWARD_PROMPT:+-e STEWARD_PROMPT="$STEWARD_PROMPT"} \
      ${STEWARD_RUN_LIMIT_S:+-e STEWARD_RUN_LIMIT_S="$STEWARD_RUN_LIMIT_S"} \
      "$CONTAINER" python3 "$REMOTE/launcher.py" tick ;;
  sender)   exec docker exec -u "$RUN_AS" \
      -e HERMES_KANBAN_HOME="$KANBAN_HOME" \
      "$CONTAINER" python3 "$REMOTE/sender.py" sweep ;;
  *) echo "usage: run.sh launcher|sender" >&2; exit 2 ;;
esac
