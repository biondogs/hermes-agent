#!/usr/bin/env bash
# Stage the assembled tree (working tree of the QA assembly worktree) into the estate twin.
#   stage.sh            -> /opt/qa-asm/src  (ci/estate-steward of the worktree, byte copy)
set -euo pipefail
C=${CONTAINER:-hermes-estate-twin}
WT=${WT:-/local/projects/software-co/.worktrees/t_c2870d63}
docker exec "$C" sh -c 'rm -rf /opt/qa-asm/src && mkdir -p /opt/qa-asm/src'
tar -C "$WT/ci/estate-steward" --exclude=__pycache__ --exclude=receipts -cf - . | docker exec -i "$C" tar -x -C /opt/qa-asm/src
docker exec "$C" sh -c 'chmod -R a+rX /opt/qa-asm/src; find /opt/qa-asm/src -type f | wc -l; sha256sum /opt/qa-asm/src/qa/assembly/bypass_harness.py | cut -c1-16'
