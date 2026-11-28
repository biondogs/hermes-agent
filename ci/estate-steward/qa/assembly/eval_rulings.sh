#!/bin/bash
# eval_rulings.sh - the scoped model gate of the twin (same bring-up as ci/hermes-estate-twin/scripts/twin-eval.sh,
# which `make eval` runs), but asking a small set of ruling-covered questions (eval_questions.py) of glm53.
# Key file ~/.hermes/secrets/twin-eval.env is sourced into this script's environment and handed to the gate
# container through env; it is never printed, copied or written anywhere. If the key is not provisioned the
# result is "not run". Card t_c2870d63 (QA).
set -euo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"
TWIN_DIR="${TWIN_DIR:-/local/projects/software-co/.worktrees/t_c2870d63/ci/hermes-estate-twin}"
KEY_FILE="$HOME/.hermes/secrets/twin-eval.env"
[ -f "$KEY_FILE" ] || { echo "NOT RUN: key not provisioned"; exit 0; }
set -a; source "$KEY_FILE"; set +a
[ -n "${TWIN_EVAL_LITELLM_KEY:-}" ] || { echo "NOT RUN: key empty"; exit 0; }
GATE_NAME="hermes-estate-twin-eval-gate-qa"
docker rm -f "$GATE_NAME" >/dev/null 2>&1 || true
trap 'docker rm -f "$GATE_NAME" >/dev/null 2>&1 || true' EXIT
docker run -d --name "$GATE_NAME" --network hermes-estate-twin-internal --hostname eval-gate \
  -e TWIN_EVAL_LITELLM_KEY="$TWIN_EVAL_LITELLM_KEY" -e EVAL_GATE_ENABLED=1 -e EVAL_GATE_MODEL=glm53 \
  -e LITELLM_URL=https://litellm:4000 -e EVAL_GATE_PORT=8090 \
  -v "$TWIN_DIR/../estate-steward/twin-tools:/opt/twin-tools:ro" -w /opt/twin-tools \
  python:3.14-slim-trixie python3 eval_gate.py >/dev/null
docker network connect aistack_default "$GATE_NAME" 2>/dev/null || true
for i in 1 2 3 4 5 6 7 8; do
  docker exec "$GATE_NAME" bash -c "timeout 1 bash -c 'cat < /dev/null > /dev/tcp/127.0.0.1/8090'" 2>/dev/null && break
  sleep 1
done
echo "gate up as $GATE_NAME (aliases: eval-gate); asking questions from inside hermes-estate-twin"
docker exec hermes-estate-twin python3 /opt/qa-asm/src/qa/assembly/eval_questions.py
