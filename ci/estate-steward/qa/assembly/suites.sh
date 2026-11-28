#!/usr/bin/env bash
# The parts' own suites, run from the ASSEMBLED tree (card t_c2870d63): host unit suites, then the twin suites
# of each part through the part's own host driver, pointed at the assembled tree. Receipts go to receipts/ beside
# this file (the part folders are not written: OUT= is set for every driver).
#   bash suites.sh unit | twin | all
set -uo pipefail
WT=${WT:-/local/projects/software-co/.worktrees/t_c2870d63}
ES=$WT/ci/estate-steward
R=${R:-$ES/qa/assembly/receipts}
mkdir -p "$R"
STAMP=$(date -u +%Y%m%dT%H%M%SZ)
WHAT=${1:-all}
echo "=== SUITES stamp=$STAMP assembled commit=$(git -C "$WT" rev-parse --short=10 HEAD) (+ uncommitted qa/assembly) ==="
echo "host python: $(python3 -V 2>&1); twin image: $(docker inspect -f '{{.Config.Image}} {{.Image}}' hermes-estate-twin)"
run() {  # name, logfile, cmd...
  local name=$1; shift
  local log=$R/$name-$STAMP.log
  ( "$@" ) > "$log" 2>&1
  local rc=$?
  echo "SUITE $name rc=$rc  log=$log  last: $(tail -n 3 "$log" | tr '\n' ' ' | cut -c1-260)"
}
if [ "$WHAT" = unit ] || [ "$WHAT" = all ]; then
  run unit-collector bash -c "cd $ES/collector && python3 -m unittest discover -s tests -t tests -p 'test_*.py'"
  run unit-runner bash -c "cd $ES/runner && COLLECTOR_SRC=$ES/collector python3 -m unittest discover -s tests -p 'test_*.py'"
  run unit-tools bash -c "cd $ES/tools && python3 -m unittest discover -s tests"
  run unit-outside-check bash -c "cd $ES/outside-check && python3 -m unittest discover -s tests -p 'test_*.py'"
  run unit-digest bash -c "cd $ES/digest && python3 -m unittest discover -s tests -p 'test_*.py'"
  run unit-ledger bash -c "cd $ES/ledger && python3 -m unittest discover -s tests -p 'test_*.py'"
  run unit-twin-tools bash -c "cd $ES/twin-tools && python3 -m unittest discover -s tests"
  run unit-bypass-shape bash -c "cd $ES/qa/bypass && python3 -m unittest discover -s tests"
fi
if [ "$WHAT" = twin ] || [ "$WHAT" = all ] || [ "$WHAT" = twin-light ]; then
  run twin-collector-quick bash -c "docker exec hermes-estate-twin rm -rf /opt/qa-suites/collector && docker exec hermes-estate-twin mkdir -p /opt/qa-suites && docker cp $ES/collector hermes-estate-twin:/opt/qa-suites/collector && docker exec -u 1000:1000 -e HOME=/home/hermes -e TWIN_HERMES='/usr/bin/python3 -m hermes_cli.main' -e PYTHONPATH=/opt/twin/hermes-agent -e TWIN_ACCEPT_HOME=/tmp/qa-collector-twin-home hermes-estate-twin sh -c 'cd /opt/qa-suites/collector && python3 tests/twin_acceptance.py --phase quick'"
  run twin-digest env OUT=$R RUNNER_SRC_HOST=$ES/runner bash $ES/digest/tests/twin/run_twin_tests.sh
  run twin-outside-check-gateway env OUT=$R REPO=$WT bash $ES/outside-check/twin/run_twin_tests.sh gateway
fi
if [ "$WHAT" = twin ] || [ "$WHAT" = all ] || [ "$WHAT" = twin-runner ]; then
  run twin-runner-all env OUT=$R TOOLS_SRC=$ES/tools bash $ES/runner/tests/twin/run_twin_tests.sh all
fi
echo "=== SUITES done $(date -u +%FT%TZ) ==="
