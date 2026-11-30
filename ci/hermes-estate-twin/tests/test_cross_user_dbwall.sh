#!/usr/bin/env bash
# test_cross_user_dbwall.sh — the steward DB-wall twin test (t_9a198935).
#
# The default's specified pair, tested exactly — and hardened with the
# incident's real mechanism. Empirical facts this encodes (twin, sqlite
# 3.46.1, the live WAL shape):
#   * a clean-closed connection deletes -wal/-shm; what strands a board is
#     an opener that leaves UNCLEANLY (killed run / surviving daemon — the
#     2026-11-28 14:12 diagnostic run left a 0-byte -wal exactly like the
#     crash-close leg below) or holds one open;
#   * every WAL-mode opener must READ and WRITE the -wal/-shm — one
#     steward-owned copy of them walls the primary user off the whole board
#     ("kanban.db-wal is read-only for this user", dispatch frozen ~1.5 h).
#
#   RED   the steward account reads + leaves a committed WAL on every board
#         in the pre-fix layout (group dirs, NO setgid): the WAL strands
#         hermes-steward:hermes-steward and the primary account can write
#         NONE of the boards (incident reproduced).
#   RED2  with the dirs setgid+estate but the DB file itself NOT group-
#         writable (644), the stranded WAL mirrors the DB's mode (SQLite
#         >=3.22 forces -wal to the DB file's protection — measured) and the
#         primary is locked out again: the recipe's DB-file g+w half is
#         load-bearing, not decoration.
#   GREEN the sanctioned regime: after db-share-recipe.sh (setgid estate
#         dirs, group-writable DB/WAL/SHM) and reader umask 002 (what the
#         launcher/collector/units carry), the steward reads EVERY board DB
#         AND can strand even a WAL — and the primary account can STILL
#         WRITE EVERY board DB, recovering the steward's committed frames.
#
# Rig at /tmp/estate-dbwall-rig inside the twin container: the main board is
# the twin's real kanban.db (the default-resolved DB every board-less kanban
# open touches); each twin board dir gets a copy of that real schema (the
# twin sync ships no per-board DBs). The twin home is never mutated.
set -uo pipefail
SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
TWIN_DIR="$(cd "$SCRIPT_DIR/.." && pwd)"
RECIPE="$TWIN_DIR/../estate-steward/shared/db-share-recipe.sh"
C=hermes-estate-twin
R=/tmp/estate-dbwall-rig
FAILS=0
ok()  { echo "  PASS: $*"; }
bad() { echo "  FAIL: $*" >&2; FAILS=$((FAILS+1)); }

docker ps --format '{{.Names}}' | grep -qx "$C" || { echo "twin container $C not running" >&2; exit 1; }
[ -f "$RECIPE" ] || { echo "missing recipe script: $RECIPE" >&2; exit 1; }

echo "=== Cross-user DB wall test (t_9a198935) ==="
echo "  surface=in-twin host=$(docker exec $C hostname) image=$(docker inspect -f '{{.Config.Image}} {{.Image}}' "$C" | cut -c1-64) sqlite=$(docker exec $C sqlite3 --version | cut -d' ' -f1)"

# --- rig setup (root in the twin) ---------------------------------------------
docker exec $C bash -c '
set -e
getent group estate >/dev/null || groupadd estate
id hermes-steward >/dev/null 2>&1 || useradd -m -s /bin/bash hermes-steward
usermod -aG estate hermes 2>/dev/null || true
usermod -aG estate hermes-steward 2>/dev/null || true
rm -rf '"$R"'
mkdir -p '"$R"'/estate/kanban/boards
TH=/opt/twin/hermes-home
if [ -f "$TH/kanban.db" ]; then cp "$TH/kanban.db" '"$R"'/estate/kanban.db
else sqlite3 '"$R"'/estate/kanban.db "CREATE TABLE tasks(id INTEGER PRIMARY KEY, title TEXT);"; fi
# one real-schema copy per board dir on the twin (sync ships no per-board DBs)
n=0
for b in "$TH"/kanban/boards/*/; do
  [ -d "$b" ] || continue
  name=$(basename "$b")
  mkdir -p '"$R"'/estate/kanban/boards/"$name"
  cp '"$R"'/estate/kanban.db '"$R"'/estate/kanban/boards/"$name"/kanban.db
  n=$((n+1))
done
[ "$n" -ge 2 ] || for b in synthA synthB; do
  mkdir -p '"$R"'/estate/kanban/boards/$b
  cp '"$R"'/estate/kanban.db '"$R"'/estate/kanban/boards/$b/kanban.db
done
# WAL journal (the live estate shape), checkpointed clean
find '"$R"'/estate -name kanban.db -exec sqlite3 {} "PRAGMA journal_mode=WAL; PRAGMA wal_checkpoint(TRUNCATE);" \; >/dev/null
# pre-fix LIVE layout: hermes-owned, estate-group rwx dirs, NO setgid
chown -R hermes:hermes '"$R"'/estate
chgrp -R estate '"$R"'/estate
find '"$R"'/estate -type d -exec chmod 770 {} +
find '"$R"'/estate -name kanban.db -exec chmod 664 {} +
true' || { bad "rig build"; exit 1; }
dbs=$(docker exec $C bash -c "find $R/estate -name kanban.db | sort")
total=$(echo "$dbs" | grep -c .)
[ "$total" -ge 3 ] || { bad "rig has only $total DBs"; exit 1; }
ok "rig built: $total board DBs (real twin main kanban.db + per-board real-schema copies)"

# legs: one docker exec each, paths/umask via env (no nested-quoting traps)
read_leg() {   # $1=user $2=umask: read every DB the way a kanban read does
  local u=$1 um=$2 bad=0
  for db in $dbs; do
    docker exec -e DBPATH="$db" -e UMASKV="$um" "$C" \
      su -s /bin/sh "$u" -c 'umask $UMASKV; sqlite3 "$DBPATH" "SELECT count(*) FROM sqlite_master;"' >/dev/null 2>&1 || bad=1
  done
  return $bad
}
crash_one() {  # $1=user $2=umask $3=db: commit a frame, exit(9) UNCLEANLY —
  # the incident shape (killed run / surviving daemon left the 0-byte WAL)
  docker exec -e DBPATH="$3" -e UMASKV="$2" "$C" su -s /bin/sh "$1" \
    -c 'umask $UMASKV; python3 -c "import sqlite3,os,sys;c=sqlite3.connect(sys.argv[1]);c.execute(\"CREATE TABLE IF NOT EXISTS _dbwall_w(x)\");c.execute(\"INSERT INTO _dbwall_w VALUES(1)\");c.commit();os._exit(9)" "$DBPATH"' >/dev/null 2>&1
}
crash_leg() { local db; for db in $dbs; do crash_one "$1" "$2" "$db"; done; }
write_probe() {  # $1=db $2=user: a real write txn (needs usable -wal/-shm)
  docker exec -e DBPATH="$1" "$C" su -s /bin/sh "$2" -c \
    'sqlite3 "$DBPATH" "CREATE TABLE IF NOT EXISTS _dbwall_p(x); INSERT INTO _dbwall_p VALUES(1); SELECT count(*) FROM _dbwall_w;"' >/dev/null 2>&1
}
clear_wall() {   # the 15:37-style cleanup: only root reliably can (files may
  docker exec "$C" bash -c "find $R/estate \( -name 'kanban.db-wal' -o -name 'kanban.db-shm' \) -delete" 2>/dev/null
}

# --- RED: the incident, exactly ------------------------------------------------
read_leg hermes-steward 022 || bad "RED: a steward read errored"
crash_leg hermes-steward 022
strand=0
for db in $dbs; do
  own=$(docker exec "$C" stat -c '%U:%G %a' "$(dirname "$db")/kanban.db-wal" 2>/dev/null || echo MISSING)
  case "$own" in hermes-steward:hermes-steward\ *) strand=$((strand+1));; *) bad "RED: $(dirname "$db") -wal unexpected: $own";; esac
done
[ "$strand" = "$total" ] && ok "RED: steward-opened WAL stranded as hermes-steward:hermes-steward on ALL $total DBs (incident mechanism reproduced)"
locked=0
for db in $dbs; do write_probe "$db" hermes || locked=$((locked+1)); done
[ "$locked" = "$total" ] && ok "RED: primary account locked out of ALL $total boards by steward-owned WAL (the fleet lockout, reproduced)" || bad "RED: primary still wrote $((total-locked)) board(s) — reproduction failed"

# cleanup (root), then the fix, run AS THE PRIMARY USER exactly as step 3 says
clear_wall
docker cp "$RECIPE" "$C":/tmp/db-share-recipe.sh >/dev/null
docker exec "$C" su -s /bin/sh hermes -c "bash /tmp/db-share-recipe.sh $R/estate estate" >/tmp/dbwall-recipe.log 2>&1 \
  && ok "fix applied: db-share-recipe.sh as the primary user" || { bad "recipe apply failed"; cat /tmp/dbwall-recipe.log >&2; }

# --- RED2: the DB file's own g+w half is load-bearing (WAL mirrors the DB) -----
UM=$(echo "$dbs" | head -1)
docker exec "$C" chmod 644 "$UM"          # DB not group-writable (dir already fixed)
crash_one hermes-steward 002 "$UM"
m2=$(docker exec "$C" stat -c '%U:%G %a' "$(dirname "$UM")/kanban.db-wal" 2>/dev/null || echo MISSING)
case "$m2" in
  hermes-steward:estate\ 644)
    if write_probe "$UM" hermes; then
      bad "RED2: primary wrote despite a 644 group-estate WAL — unexpected"
    else
      ok "RED2: WAL mirrored the non-group-writable DB file (estate 644) and locked the primary out — DB-file g+w is load-bearing"
    fi ;;
  *) bad "RED2: unexpected -wal state with DB at 644: $m2" ;;
esac
docker exec "$C" chmod 664 "$UM"          # restore recipe state for GREEN
clear_wall

# --- GREEN: the sanctioned regime — the default's exact pair --------------------
read_leg hermes-steward 002 \
  && ok "GREEN(1/2): the steward READ every board DB ($total/$total) at regime umask 002" \
  || bad "GREEN: a steward read errored"
crash_leg hermes-steward 002   # and strand WALs anyway — the worst case
safe=0
for db in $dbs; do
  own=$(docker exec "$C" stat -c '%U:%G %a' "$(dirname "$db")/kanban.db-wal" 2>/dev/null || echo MISSING)
  case "$own" in hermes-steward:estate\ 664) safe=$((safe+1));; *) bad "GREEN: $(dirname "$db") -wal not steward:estate 664: $own";; esac
done
[ "$safe" = "$total" ] && ok "GREEN: every stranded -wal landed hermes-steward:estate 664 (setgid dir + umask 002)"
wrote=0
for db in $dbs; do write_probe "$db" hermes && wrote=$((wrote+1)); done
[ "$wrote" = "$total" ] \
  && ok "GREEN(2/2): primary WROTE every board DB after the steward read/stranded them all ($wrote/$total) — the default's pair holds, steward frames recover" \
  || bad "GREEN: primary could NOT write $((total-wrote)) board(s) — the fix does not hold"

# drift detection usable as an un-wall precondition (with live WAL/SHM present)
docker exec "$C" su -s /bin/sh hermes -c "bash /tmp/db-share-recipe.sh --check $R/estate estate" >/tmp/dbwall-check.log 2>&1 \
  && ok "--check clean with live WAL/SHM in place (usable before any un-wall)" \
  || { bad "--check failed with live WAL present"; cat /tmp/dbwall-check.log >&2; }

docker exec "$C" rm -rf "$R" /tmp/db-share-recipe.sh

if [ "$FAILS" = 0 ]; then
  echo "=== CROSS-USER-DBWALL VERDICT: PASS (RED incident reproduced; setgid+umask002 regime GREEN; spec pair proven on $total DBs) ==="
  exit 0
fi
echo "=== CROSS-USER-DBWALL VERDICT: FAIL ($FAILS assertions) ===" >&2
exit 1
