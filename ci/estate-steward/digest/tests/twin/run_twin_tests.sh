#!/usr/bin/env bash
# Host driver for the digest twin acceptance (card t_438aa736 AC4).
# Copies this part and the runner's sender into the running estate twin container, runs the
# unit tests there (twin Python) and the end-to-end against the twin's fake Telegram.
# Nothing is written on the live estate; the twin has no route out; the token is made up.
#
#   RUNNER_SRC_HOST=/path/to/ci/estate-steward/runner ./run_twin_tests.sh
set -euo pipefail
HERE=$(cd "$(dirname "$0")" && pwd)
SRC=$(cd "$HERE/../.." && pwd)
CONTAINER=${CONTAINER:-hermes-estate-twin}
RUNNER_SRC_HOST=${RUNNER_SRC_HOST:-/local/projects/software-co/.worktrees/t_d674f83d/ci/estate-steward/runner}
OUT=${OUT:-$HERE/receipts}
STAMP=$(date -u +%Y%m%dT%H%M%SZ)
mkdir -p "$OUT"
docker inspect -f '{{.State.Running}}' "$CONTAINER" 2>/dev/null | grep -q true || { echo "container $CONTAINER is not running" >&2; exit 1; }
[ -f "$RUNNER_SRC_HOST/sender.py" ] || { echo "no sender.py in $RUNNER_SRC_HOST" >&2; exit 1; }
LOG="$OUT/digest-twin-$STAMP.log"
{
  echo "=== DIGEST-TWIN-RECEIPT v1 card=t_438aa736 stamp=$STAMP ==="
  echo "image: $(docker inspect -f '{{.Config.Image}}' "$CONTAINER") id=$(docker inspect -f '{{.Image}}' "$CONTAINER")"
  echo "digest source commit: $(git -C "$SRC" rev-parse --short HEAD) (changed files: $(git -C "$SRC" status --porcelain . | wc -l))"
  echo "runner source commit: $(git -C "$RUNNER_SRC_HOST" rev-parse --short HEAD)"
} > "$LOG"
docker exec "$CONTAINER" rm -r -f /opt/twin-digest /opt/twin-digest-runner /tmp/digest-receipts
docker cp "$SRC" "$CONTAINER:/opt/twin-digest"
docker cp "$RUNNER_SRC_HOST" "$CONTAINER:/opt/twin-digest-runner"
docker exec "$CONTAINER" rm -r -f /opt/twin-digest/tests/twin/receipts
set +e
docker exec -u 1000:1000 -e HOME=/home/hermes -e RUNNER_SRC=/opt/twin-digest-runner -e DIGEST_SRC=/opt/twin-digest \
    -e RECEIPT_DIR=/tmp/digest-receipts "$CONTAINER" bash -c '
  echo "hostname=$(hostname) interpreter=$(python3 -V 2>&1) uid=$(id -u)"
  echo -n "host-home-absent: "; [ ! -e /home/arch ] && echo yes || echo NO
  cd /opt/twin-digest && echo "--- unit tests (twin python)" && python3 -W ignore -m unittest discover -s tests -t . 2>&1 | tail -8
  echo "--- end-to-end against fake-telegram" && python3 tests/twin/twin_e2e.py' >> "$LOG" 2>&1
RC=$?
set -e
echo "e2e rc=$RC" >> "$LOG"
docker cp "$CONTAINER:/tmp/digest-receipts/." "$OUT/" 2>/dev/null || true
cat "$LOG"
exit $RC
