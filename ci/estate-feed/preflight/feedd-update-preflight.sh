#!/usr/bin/env bash
# W3(c) pre-update gate
set -uo pipefail
REPO="${HERMES_REPO:-$HOME/.hermes/hermes-agent}"
CANDIDATE="${1:-}"
if [ -z "$CANDIDATE" ]; then echo "usage: $0 <candidate-commit> [--repo <path>]" >&2; exit 2; fi
while [ $# -gt 0 ]; do case "$1" in
  --repo)
    if [ $# -lt 2 ]; then echo "usage: $0 <candidate-commit> [--repo <path>]" >&2; exit 2; fi
    REPO="$2"; shift 2;;
  *) CANDIDATE="$1"; shift;;
esac; done
SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
CHECKER="$SCRIPT_DIR/feedd_update_preflight.py"
if command -v docker >/dev/null 2>&1; then
  STATE="$(docker inspect -f '{{.State.Status}}' hermes-estate-twin 2>/dev/null || true)"
  if [ "$STATE" != "running" ]; then
    echo "preflight: TWIN UNAVAILABLE (container $STATE) - fail-open with alert" >&2
    "$HOME/.hermes/scripts/alert-sink.sh" --tag feedd-preflight-twin-down --title "feedd preflight: twin unavailable, update allowed with alert" --body "candidate $CANDIDATE could not be checked (twin $STATE)" --channel both 2>/dev/null || true
    echo "preflight: twin unavailable - proceeding (alert sent)" >&2
    exit 0
  fi
fi
if [ -f "$CHECKER" ]; then
  python3 "$CHECKER" --repo "$REPO" --ref "$CANDIDATE"
  rc=$?
  if [ $rc -eq 2 ]; then echo "preflight: update REFUSED (candidate $CANDIDATE incompatible)" >&2; exit 2; fi
  if [ $rc -ne 0 ]; then echo "preflight: checker error rc=$rc - fail-open with alert" >&2; "$HOME/.hermes/scripts/alert-sink.sh" --tag feedd-preflight-error --title "feedd preflight checker error" --body "checker rc=$rc for $CANDIDATE" --channel both 2>/dev/null || true; exit 0; fi
  echo "preflight: PASS for $CANDIDATE" >&2; exit 0
else
  echo "preflight: checker missing $CHECKER - fail-open with alert" >&2
  "$HOME/.hermes/scripts/alert-sink.sh" --tag feedd-preflight-missing --title "feedd preflight checker missing" --body "checker not found at $CHECKER" --channel both 2>/dev/null || true
  exit 0
fi
