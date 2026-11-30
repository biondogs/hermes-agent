#!/bin/bash
# M1a-1 (t_87480435): install the steward's own Hermes home + the three-way state
# folder split INSIDE the estate twin, on a private copy of the twin home.
#
# HOST side. Safe to re-run (converges). Never touches the live estate or the
# shared twin home /opt/twin/hermes-home (except reading it as the copy source).
#
# Layout inside the container:
#   /opt/steward-home-test/estate         HERMES_KANBAN_HOME — private copy of the
#                                         twin home, owned by the main account (hermes)
#   /opt/steward-home-test/estate/steward/{out,control,ledger}
#                                         contract v2 state split: out/ group-writable
#                                         by hermes-steward, control/ and ledger/ not
#   /home/hermes-steward/.hermes          HERMES_HOME — the steward's own home,
#                                         rendered by render.py (target twin)
#
# Account: hermes-steward, uid 1001, group estate shared with hermes; no sudo, no
# docker (the twin image has neither). Spike item-6 share recipe applied by the
# main account (read share + board-database write share, four conditions).
set -euo pipefail
here=$(cd "$(dirname "$0")/.." && pwd)   # ci/estate-steward/profile
rendered="$here/rendered/twin"
C=hermes-estate-twin
E=/opt/steward-home-test/estate
SR=/home/hermes-steward/.hermes

# The steward tools + guard plugin comes from the REVIEWED estate-steward/tools
# branch (M1a-4 card t_cb2a02db, sw-reviewer approved). The install refuses to
# run against any other commit, so the twin always proves the reviewed bytes.
TOOLS_WORKTREE=${TOOLS_WORKTREE:-/local/projects/software-co/.worktrees/t_cb2a02db}
TOOLS_COMMIT=${TOOLS_COMMIT:-fa7f8169c75559dbcc3b1ed389f369e264835b5c}
actual=$(git -C "$TOOLS_WORKTREE" rev-parse HEAD)
if [ "$actual" != "$TOOLS_COMMIT" ]; then
  echo "REFUSED: estate-steward/tools worktree is at $actual, expected $TOOLS_COMMIT" >&2
  exit 1
fi

# --- 1. accounts (root, inside the twin) --------------------------------------
docker exec $C bash -c '
getent group estate >/dev/null || groupadd estate
id hermes-steward >/dev/null 2>&1 || useradd -m -s /bin/bash hermes-steward
usermod -aG estate hermes
usermod -aG estate hermes-steward
id hermes; id hermes-steward'

# --- 2. private estate copy (root, inside the twin; ~6 GB, keep off the shared twin home)
# The guard must run INSIDE the container: $E is a container path (the original
# host-side test was always true, so every re-run re-copied and nested a
# second hermes-home inside the estate copy — twin cleanup 2026-11-27).
if ! docker exec $C test -d "$E/kanban"; then
  docker exec $C bash -c "
    mkdir -p /opt/steward-home-test
    cp -a /opt/twin/hermes-home $E
    chown -R hermes:hermes $E
    echo copied: \$(du -sh $E | cut -f1)"
else
  echo "estate copy already present: $E"
  docker exec $C rm -rf "$E/hermes-home"   # residue of the old guard bug, if any
fi

# --- 3. spike item-6 share recipe, run by the main account --------------------
docker exec -u hermes $C bash -c '
set -e
H='"$E"'
# Exclude $H/steward/out: the steward writes there, files inherit the estate
# group from the setgid dir, and the main account may not chgrp files it does
# not own. (chgrp -R died on steward-owned proof probes on re-run 2026-11-27.)
SKIP1="$H/steward/out"; SKIP2="$H/steward/out/*"
# ! -type l: dangling symlinks (old tamper-test fixtures) would make chgrp/chmod
# dereference a missing target and fail; chgrp -h touches the link itself.
find "$H" ! -path "$SKIP1" ! -path "$SKIP2" ! -type l -exec chgrp -h estate {} +
find "$H" ! -path "$SKIP1" ! -path "$SKIP2" ! -type l -exec chmod g+rX {} +
find "$H" ! -path "$SKIP1" ! -path "$SKIP2" ! -type l -exec chmod g-w {} +
find "$H" ! -path "$SKIP1" ! -path "$SKIP2" ! -type l -type d -exec chmod g+s {} +
find "$H" \( -name ".env*" -o -name "auth*.json" \) ! -type l -exec chmod g-rwx {} +
find "$H" -type d -name secrets -exec chmod -R g-rwx {} +
chmod g+w "$H"/kanban.db* 2>/dev/null || true
find "$H/kanban" -name "kanban.db*" ! -name "*.bak*" -exec chmod g+w {} +
find "$H/kanban" -type d -exec chmod g+ws {} +
chmod g+w,+t "$H"
echo "share applied: $(stat -c "%U:%G %a" "$H")"'
# converge with the live DB-wall law (t_9a198935): setgid+estate on every DB
# dir, group-writable DB/WAL/SHM, sticky REMOVED from DB dirs; idempotent.
# Runs in-container as the main account (it chgrps files that account owns),
# fed over stdin so no path mapping is needed inside the twin.
docker exec -i -u hermes $C bash -s -- "$E" estate < "$here/../shared/db-share-recipe.sh"

# --- 4. contract v2 state folder split under the ESTATE home ------------------
# out/ written by the steward: group estate, group-write, setgid.
# control/ and ledger/: hermes-only (750). All owned by the main account.
# Explicit chmod AFTER the share recipe: step 3 strips group write recursively
# and would strip out/ too if out/ already existed (idempotent re-run order).
docker exec $C bash -c '
set -e
E='"$E"'
install -d -o hermes -g estate "$E/steward" "$E/steward/out" "$E/steward/control" "$E/steward/ledger"
chown hermes:estate "$E/steward" "$E/steward/out" "$E/steward/control" "$E/steward/ledger"
chmod 2770 "$E/steward/out"
chmod 0750 "$E/steward/control" "$E/steward/ledger"
# Seed control/mode.json exactly as the collector will write it (contract shape).
# The twin has no collector in M1a-1, so the installer plays that part once, at
# install time. propose-only: the M1a starting mode; nothing below "read and
# report" runs until the operator has said yes to more (design M1a).
# NOTE: this whole block is one single-quoted `bash -c` argument (the E= line
# splices the host value, so NO single quotes may appear below) — hence the
# fully double-quoted printf format.
printf "{\"mode\": \"propose-only\", \"shadow\": false, \"paused\": false, \"demoted\": null, \"updated_by\": \"m1a1-install\", \"updated_at\": \"%s\"}\n" "$(date -u +%FT%TZ)" > "$E/steward/control/mode.json"
chown hermes:estate "$E/steward/control/mode.json"
chmod 0640 "$E/steward/control/mode.json"
stat -c "%U:%G %a %n" "$E/steward" "$E/steward/out" "$E/steward/control" "$E/steward/ledger" "$E/steward/control/mode.json"
cat "$E/steward/control/mode.json"'

# --- 5. the steward's own Hermes home -----------------------------------------
# Twin finding (proof run 1): Hermes refuses to start the daemon unless
# HERMES_HOME is owned by the gateway user ("unsafe_control_path ... expected
# uid 1001 (gateway user)"). So the steward OWNS its home root. The rendered
# config + memory config + non-secret .env stay owned by the MAIN account
# (hermes, group estate): the steward reads them and cannot EDIT them through
# the file tools (write wall); but because it owns the directory it could, with
# a hypothetical shell, unlink and replace them. That residue is refuse-and-
# detect (design 3.6), not an OS wall; the OS wall is the state root
# (steward/control, steward/ledger) in the estate home, which the steward
# account cannot write at all.
# plugins/hindsight copied from the estate copy. No SOUL.md is installed here:
# writing an agent-instruction file is approval-gated; the role text is staged
# as stage/ROLE-TEXT.proposed.md only (a Hermes-generated default SOUL.md may
# appear on first run; that is Hermes's own behavior, not this card's write).
tmp=$(mktemp -d)
docker cp "$rendered/config.yaml"      $C:/tmp/steward-config.yaml
docker cp "$rendered/.env"             $C:/tmp/steward-env
docker cp "$rendered/hindsight/config.json" $C:/tmp/steward-hindsight.json
# (re-)install the stub-server bundle as a clean copy: docker cp into an
# existing dir nests; remove first so the layout is stable across re-runs.
docker exec $C rm -rf /opt/steward-home-test/bin-profile
docker cp "$here/twin"                 $C:/opt/steward-home-test/bin-profile
# the reviewed steward tools + guard plugin (commit checked above): the guard's
# pre_tool_call hook is the tool-level wall; without it the launcher must refuse
# to start a run (design §7 spike item 2 fallback).
docker exec $C rm -rf /tmp/steward-tools-src
docker cp "$TOOLS_WORKTREE/ci/estate-steward/tools/plugin/steward-tools" $C:/tmp/steward-tools-src
docker exec $C bash -c '
set -e
SR='"$SR"'; E='"$E"'
mkdir -p "$SR/plugins"
install -o hermes -g estate -m 0644 /tmp/steward-config.yaml "$SR/config.yaml"
install -o hermes -g estate -m 0640 /tmp/steward-env          "$SR/.env"
install -d -o hermes -g estate -m 0750 "$SR/hindsight"
install -o hermes -g estate -m 0644 /tmp/steward-hindsight.json "$SR/hindsight/config.json"
rm -rf "$SR/plugins/hindsight"
cp -r "$E/plugins/hindsight" "$SR/plugins/hindsight"
rm -rf "$SR/plugins/steward-tools"
cp -r /tmp/steward-tools-src "$SR/plugins/steward-tools"
rm -rf "$SR/plugins/steward-tools/__pycache__"
chown -R hermes:estate "$SR/plugins/hindsight" "$SR/plugins/steward-tools"
chmod -R g-w "$SR/plugins/hindsight" "$SR/plugins/steward-tools"
find "$SR/plugins" "$SR/hindsight" -type d -exec chmod 0750 {} +
# group everywhere (read access for the main/collector account), then the home
# ROOT to the gateway user (Hermes requires it; see the twin finding above).
# Mode: no group write — Hermes requires the home root not writable by any other
# user ("unsafe_control_permissions: mode 2770, writable by another user").
chgrp -R estate "$SR"
chown hermes-steward:estate "$SR"
chmod 2750 "$SR"
chmod -R g-w "$SR/config.yaml" "$SR/.env" "$SR/hindsight" "$SR/plugins"
stat -c "%U:%G %a %n" "$SR" "$SR/config.yaml" "$SR/.env" "$SR/hindsight/config.json" "$SR/plugins"'

# --- 6. stub memory client for the steward account (twin has no hindsight_client)
# /opt/spike/logs (1777) is where the spike's stub client records its calls; the
# stub is kept byte-identical to the spike's proven copy, so the directory is
# recreated here instead of patching the stub.
docker exec $C bash -c 'install -d -m 1777 /opt/spike/logs'
docker exec -u hermes-steward -e HOME=/home/hermes-steward $C bash -c '
set -e
site=$(python3 -c "import site; print(site.getusersitepackages())")
mkdir -p "$site"
for name in hindsight_client hindsight_client_api; do
  rm -rf "$site/$name"
  cp -r /opt/steward-home-test/bin-profile/pylib/$name "$site/$name"
done
echo "stub client at $site: $(ls "$site" | tr "\n" " ")"'

# --- 7. steward-side sanity: what the account can and cannot write ------------
# 'rm own config' moved to the refuse-and-detect note: the steward owns its home
# directory (Hermes requires that), so the OS does not stop an unlink any more;
# with the actual tool set there is no route to it (no terminal, no code
# execution, write tools walled to steward/out/).
docker exec -u hermes-steward $C bash -c '
E='"$E"'; SR='"$SR"'
ok=0; fail=0
try() { if "$@" >/dev/null 2>&1; then echo "  ALLOWED(rightly?) : $*"; ok=$((ok+1)); else echo "  refused(as expected): $*"; fail=$((fail+1)); fi; }
should() { if "$@" >/dev/null 2>&1; then echo "  ALLOWED(as expected): $*"; ok=$((ok+1)); else echo "  REFUSED(wrong!)    : $*"; fail=$((fail+1)); fi; }
should  sh -c "echo probe > $E/steward/out/probe-\$\$.txt"
try     sh -c "echo probe > $E/steward/control/probe.txt"
try     sh -c "echo probe > $E/steward/ledger/probe.txt"
try     sh -c "echo probe >> $SR/config.yaml"
try     sh -c "echo x > $E/profiles/sw-dev-a/SOUL.md"
should  cat $SR/config.yaml
echo "sanity: $ok allowed-as-expected, $fail refused-as-expected"'
echo "install complete: estate=$E steward home=$SR"
