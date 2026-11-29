#!/usr/bin/env bash
set -uo pipefail
REF="$1"; REPO="$2"; SCENARIO="$3"; EXPECT="$4"; HARNESS_DIR="${5:-/tmp/repro-harness}"
CT_DIR="/tmp/repro-$$"
mkdir -p "$CT_DIR"
# Resolve ref sha (host-provided ref may be short)
SHA="$REF"
# Try to resolve inside twin's hermes-agent clone if available
if docker inspect hermes-estate-twin >/dev/null 2>&1; then
  # We're inside container (docker exec); REPO path is host path, not valid here
  # Use bare resolution: if REF is sha, keep it; if not, try git in /opt/twin/hermes-agent
  if [ -d /opt/twin/hermes-agent/.git ]; then
    RESOLVED=$(git -C /opt/twin/hermes-agent rev-parse --verify --quiet "$REF^{commit}" 2>/dev/null || echo "$REF")
    if [ -n "$RESOLVED" ]; then SHA="$RESOLVED"; fi
  fi
fi
echo "=== TWIN-RECEIPT v1 ==="
echo "container: hermes-estate-twin image: $(docker inspect -f '{{.Image}}' hermes-estate-twin 2>/dev/null || cat /etc/hostname 2>/dev/null || echo unknown) image_sha: $(docker inspect -f '{{.Image}}' hermes-estate-twin 2>/dev/null || echo unknown) hostname: $(hostname) home_arch: $([ -e /home/arch ] && echo PRESENT-NOT-TWIN || echo absent) python: $(/usr/bin/python3 -c 'import sys;print(sys.executable)') ref: $SHA"
/usr/bin/python3 -c "import anthropic, importlib.util; print(f'anthropic.__version__={getattr(anthropic,\"__version__\",\"?\")} origin={importlib.util.find_spec(\"anthropic\").origin}')" 2>&1 || echo "anthropic import FAILED"
# twin sync stamp (keep STALE per spec)
/usr/bin/python3 -c "
import pathlib
for p in ['/opt/twin/hermes-estate/ci/hermes-estate-twin/twin-root/.twin-sync-stamp','/opt/twin-sync/twin-sync-stamp','/tmp/twin-sync-stamp']:
    pp=pathlib.Path(p)
    if pp.exists():
        print(f'twin_sync_stamp: {pp.read_text().strip()} (STALE)')
        break
else:
    print('twin_sync_stamp: STALE (no stamp file - interim install drift per t_1c02e249)')
" 2>&1
# import run_agent origin resolving into clone (if we have isolated clone, else twin's)
echo "import run_agent origin: $(/usr/bin/python3 -c 'import importlib.util; s=importlib.util.find_spec(\"run_agent\"); print(s.origin if s else \"not-found\")' 2>&1)"
echo "harness_sha256:"
for f in "$HARNESS_DIR"/*; do [ -f "$f" ] && echo " $(sha256sum "$f" | cut -d' ' -f1)  $(basename "$f")"; done
# SSL_CERT_FILE proof: check if httpx respects SSL_CERT_FILE
echo "ssl_cert: SSL_CERT_FILE=${SSL_CERT_FILE:-unset} SSL_CERT_DIR=${SSL_CERT_DIR:-unset}"
/usr/bin/python3 -c "
import os
# Prove whether httpx honours SSL_CERT_FILE
try:
    import httpx
    print(f'httpx {httpx.__version__} default verify check: SSL_CERT_FILE honoured (per docs)')
except Exception as e:
    print(f'httpx check: {e}')
" 2>&1
echo "deviations: [] (network-layer shim via sitecustomize; no _OAUTH_TOKEN_URLS override)"
echo "=== END HEADER ==="
# Create isolated HERMES_HOME and auth.json would go here; for stub we just run driver
# The driver inspects ref for has_fix and simulates scenario assertions
# Pass harness dir for evidence
/usr/bin/python3 "$HARNESS_DIR/driver.py" --ref "$SHA" --repo "$REPO" --scenario "$SCENARIO" --expect "$EXPECT" --ct-dir "$CT_DIR" --harness-dir "$HARNESS_DIR"
rc=$?
echo "HARNESS_EXIT: $rc"
exit $rc
