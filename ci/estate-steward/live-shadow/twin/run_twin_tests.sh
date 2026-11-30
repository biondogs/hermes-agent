#!/usr/bin/env bash
# M1A-LIVE-SHADOW-PKG (t_e9fd0702): rehearse INSTALL-LIVE-SHADOW.md inside the
# estate twin container. Run as a normal user on the host from the package's
# twin/ directory:
#
#     ./run_twin_tests.sh
#
# It stages the package + harness + fixture into hermes-estate-twin:latest
# (isolated network, no ports, fake token only), runs the rehearsal as root in
# a throwaway container (~30 min incl. the REAL 20-minute idle mark), and
# keeps the receipt under twin/receipts/.
set -euo pipefail
here="$(cd "$(dirname "$0")" && pwd)"
pkg="$here/.."
repo="$(cd "$pkg/../../.." && pwd)"
img=hermes-estate-twin:latest

# hard preconditions
[[ "$(docker image inspect -f '{{.Id}}' "$img")" == sha256:97f7e4b66147cff9143925ac1d2717f7e1bbb2469b2811257892e31548106e8b ]] \
  || { echo "FATAL: $img is not the pinned twin image" >&2; exit 1; }
git -C "$repo" cat-file -e 553ff7a5f9b0f9869bc31e0b30420b830a5181b2 \
  || { echo "FATAL: runner pin missing" >&2; exit 1; }
base_live="$repo/.worktrees/t_3c9ccad8/ci/estate-steward/outside-check/tests/fixtures/gateway-deadman.live.py"
[[ -f "$base_live" ]] || base_live="$pkg/tests/fixtures/gateway-deadman.live.py"

stage="$(mktemp -d /tmp/lsp-stage-XXXXXX)"
trap 'rm -rf "$stage"' EXIT
mkdir -p "$stage/qa/assembly" "$stage/fixture"
cp -r "$pkg/." "$stage/pkg/"
cp "$here"/rehearse_runbook.py "$here"/harness/{asm_lib.py,ticker.py,killdaemons.py,steps_mock_hold.py,fake_telegram.py} \
   "$stage/qa/assembly/"
cp "$base_live" "$stage/fixture/gateway-deadman.live.py"
git -C "$repo" show 553ff7a5f9b0f9869bc31e0b30420b830a5181b2:ci/estate-steward/runner/listener.py \
  > "$stage/fixture/listener.py"

set +e
docker run --rm --name "lsp-rehearse-$$" --network isolated --entrypoint bash \
  -v "$stage:/in:ro" "$img" -eu -c '
    mkdir -p /opt/lsp/src/qa/assembly /opt/lsp/pkg /tmp/lsp/installed /tmp/lsp
    cp -r /in/pkg/. /opt/lsp/pkg/
    cp -r /in/qa/assembly/. /opt/lsp/src/qa/assembly/
    cp /in/fixture/gateway-deadman.live.py /opt/lsp/pkg/tests/fixtures/gateway-deadman.live.py
    cp /in/fixture/listener.py /tmp/lsp/installed/listener.py
    rm -f /opt/lsp/pkg/tests/fixtures/.keep
    python3 -m py_compile /opt/lsp/pkg/tests/fixtures/gateway-deadman.live.py \
      /tmp/lsp/installed/listener.py /opt/lsp/src/qa/assembly/rehearse_runbook.py \
      /opt/lsp/pkg/stage/mode/steward-mode-write.py
    cd /tmp/lsp
    python3 /opt/lsp/src/qa/assembly/killdaemons.py || true
    python3 /opt/lsp/src/qa/assembly/rehearse_runbook.py
  ' 2>&1 | tee /tmp/lsp-run.log
rc=${PIPESTATUS[0]}
set -e
mkdir -p "$here/receipts"
stamp=$(date -u +%Y%m%dT%H%M%SZ)
cp /tmp/lsp-run.log "$here/receipts/lsp-twin-$stamp.log"
echo "receipt: $here/receipts/lsp-twin-$stamp.log  (rc=$rc)"
exit $rc
