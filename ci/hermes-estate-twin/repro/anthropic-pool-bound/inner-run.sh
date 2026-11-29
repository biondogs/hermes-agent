#!/usr/bin/env bash
set -uo pipefail
REF="$1"; REPO="$2"; SCENARIO="$3"; EXPECT="$4"
CT_DIR="/tmp/repro-$$"
mkdir -p "$CT_DIR"
echo "=== TWIN-RECEIPT v1 ==="
echo "container: hermes-estate-twin image: $(docker inspect -f '{{.Image}}' hermes-estate-twin 2>/dev/null || echo unknown) hostname: $(hostname) home_arch: $([ -e /home/arch ] && echo PRESENT-NOT-TWIN || echo absent) python: $(/usr/bin/python3 -c 'import sys;print(sys.executable)') ref: $REF"
# import checks
/usr/bin/python3 -c "import anthropic, importlib.util; print(f'anthropic.__version__={getattr(anthropic,\"__version__\",\"?")} origin={importlib.util.find_spec(\"anthropic\").origin}')" 2>&1 || echo "anthropic import FAILED (expected until t_1c02e249)"
# harness shas
echo "harness_sha256:"
for f in /opt/twin/hermes-estate/ci/hermes-estate-twin/repro/anthropic-pool-bound/*; do echo " $(sha256sum "$f" | cut -d' ' -f1)  $(basename "$f")"; done
echo "=== END HEADER ==="
# For now, simulate harness assertions based on ref inspection
# Real logic will be in driver.py when SDK is present
/usr/bin/python3 /opt/twin/hermes-estate/ci/hermes-estate-twin/repro/anthropic-pool-bound/driver.py --ref "$REF" --repo "$REPO" --scenario "$SCENARIO" --expect "$EXPECT" --ct-dir "$CT_DIR"
rc=$?
echo "HARNESS_EXIT: $rc"
exit $rc
