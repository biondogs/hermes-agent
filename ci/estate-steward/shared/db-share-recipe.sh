#!/usr/bin/env bash
# db-share-recipe.sh — the sanctioned cross-user SQLite share for estate homes
# the steward account reads (STEWARD-DB-WALL t_9a198935; incident of 2026-11-28
# 14:12 ET, where one steward read stranded kanban.db-wal/-shm as
# hermes-steward:hermes-steward 0644 and froze main-board dispatch for ~1.5 h).
#
# The law this enforces (standing requirement on t_5c421f1e):
#   the steward account must never open a Hermes SQLite DB as its own user
#   unless the DB's directory is group-shared (setgid on a shared group,
#   umask 002 at the reader) — or access goes through a proxy.
# Why: a WAL-mode connection REQUIRES every opener to read AND write the
# -wal and -shm files. Their ownership comes from:
#   * group  -> the directory's setgid bit (without it: the opener's primary
#               group, i.e. hermes-steward — the incident);
#   * mode   -> the DATABASE FILE's mode (SQLite >= 3.22 forces -wal to match
#               the DB's protection — measured on the twin: db 664 + reader
#               umask 077 still yields a 664 -wal; db 600 yields 600). So the
#               DB file itself must be group-writable in the shared group.
#   umask 002 remains part of the law: every OTHER file an opener creates
#   (rollback journals in delete-mode, lock files, a rebuilt/vacuumed db)
#   follows 0666 & ~umask, and a straggler at 022 can strand those.
# So: directory setgid into the shared group, existing DB/WAL/SHM files
# group-writable in that group, and every steward-side opener runs with
# umask 002 (launcher.py/collector.py set it in-process; the systemd units
# carry UMask=0002; manual runs must `umask 002` first). Even a READ that
# fails strands the -wal/-shm (measured) — ownership is the whole battle.
#
# Usage:
#   db-share-recipe.sh <estate_home> [group]         apply (idempotent)
#   db-share-recipe.sh --check <estate_home> [group] verify; exit 1 on drift
# Run it as the PRIMARY user (or root). chown is never performed; secrets,
# .env* and auth*.json patterns are never widened; *.bak* files are skipped.
# Best-effort extra (never fatal): where setfacl exists and the filesystem
# supports ACLs, a default ACL g:<group>:rw is pinned on DB dirs so a future
# opener with a wrong umask still lands group-writable WAL/SHM files.
set -u

MODE=apply
case "${1:-}" in
  --check) MODE=check; shift ;;
esac
H=${1:?usage: db-share-recipe.sh [--check] <estate_home> [group]}
GRP=${2:-estate}
H=$(cd "$H" && pwd) || { echo "no such estate home: $1" >&2; exit 2; }
MARK="${TMPDIR:-/tmp}/dbwall.$$"

dbdirs() {  # every directory directly containing a board database — LIVE ONLY
  # Scope: only live boards (kanban/boards/<name> where <name> != _archived)
  # and NOT state-snapshots / profiles / workspaces / _archived / tmp clones.
  # The MAIN board at $H/kanban.db itself lives in $H (kept 700 per wall law
  # t_9a198935) and is never demanded to be setgid; it is reported as SKIP.
  find "$H" -type f -name 'kanban.db' ! -path '*.bak*' \
    ! -path "*/_archived/*" ! -path "*/state-snapshots/*" \
    ! -path "*/profiles/*" ! -path "*/workspaces/*" \
    ! -path "*/.tmp/*" ! -path "*/.hermes-work/*" \
    -printf '%h\n' 2>/dev/null | sort -u | while read -r d; do
      if [ "$d" = "$H" ]; then
        continue
      fi
      case "$d" in
        "$H"/kanban) continue ;;
      esac
      echo "$d"
    done
}

# ancestors of every DB dir, inside $H (traversal for the group)
ancdirs() {
  dbdirs | while read -r d; do
    while [ "$d" != "$H" ] && [ "$d" != "/" ]; do echo "$d"; d=$(dirname "$d"); done
  done
  echo "$H"
}

if [ "$MODE" = apply ]; then
  # traversal only on ancestors (g+x; this script never widens READS beyond
  # what the share recipe already gave — only the execute bit needed to
  # reach the DB dirs, plus the DB dirs themselves)
  ancdirs | sort -u | while read -r d; do
    case "$d" in "$H") ;; *) chmod g+x "$d" 2>/dev/null || true ;; esac
  done
  dbdirs | while read -r d; do
    chgrp "$GRP" "$d" 2>/dev/null || true
    # g+rwx + setgid, and REMOVE sticky: a sticky bit on a DB dir would stop
    # the primary user from unlinking a stranded WAL (a second lockout door).
    chmod g+rwx,g+s,g-t "$d"
    # existing DB + WAL/SHM must be group-writable, or the group wall still bites
    for f in "$d"/kanban.db "$d"/kanban.db-wal "$d"/kanban.db-shm; do
      [ -e "$f" ] || continue
      chgrp "$GRP" "$f" 2>/dev/null || true
      chmod g+w "$f"
    done
    if command -v setfacl >/dev/null 2>&1; then
      setfacl -d -m "g:$GRP:rw" "$d" 2>/dev/null || true
    fi
  done
  echo "db-share-recipe: applied on $H (group $GRP)"
fi

# ---- verify (also the tail of every apply, so apply prints what it proved) --
# Scope: only live board dirs are checked; archived/snapshot/profile/workspace copies excluded.
# The estate home itself ($H) holding MAIN kanban.db is SKIPPED (wall law t_9a198935: 700). Apply never widens it.
um=$(umask)
[ "$MODE" = check ] && echo "db-share-recipe: --check on $H (group $GRP, this shell's umask $um; scope=live-boards only)"
if [ -f "$H/kanban.db" ] && [ "$MODE" = check ]; then
  echo "SKIP: $H (MAIN board dir; wall law t_9a198935 keeps 700, not checked)"
fi
dbdirs | while read -r d; do
  mode=$(stat -c '%A' "$d"); grp=$(stat -c '%G' "$d")
  case "$mode" in
    *ws*) ;;
    *) echo "DRIFT: $d not setgid-group-writable ($mode)"; echo FAIL > "$MARK" ;;
  esac
  [ "$grp" = "$GRP" ] || { echo "DRIFT: $d group is $grp, want $GRP"; echo FAIL > "$MARK"; }
  for f in "$d"/kanban.db "$d"/kanban.db-wal "$d"/kanban.db-shm; do
    [ -e "$f" ] || continue
    fg=$(stat -c '%G' "$f")
    [ "$fg" = "$GRP" ] || { echo "DRIFT: $f group is $fg, want $GRP"; echo FAIL > "$MARK"; }
    if [ -n "$(find "$f" ! -perm /g+w)" ]; then
      echo "DRIFT: $f not group-writable"; echo FAIL > "$MARK"
    fi
  done
done
if [ -s "$MARK" ]; then rm -f "$MARK"; exit 1; fi
rm -f "$MARK"
[ "$MODE" = check ] && echo "OK: every board DB dir is group-shared for $GRP"
exit 0
