# shared/ — cross-account pieces of the estate steward

## db-share-recipe.sh — the DB wall law in one script

The steward is a separate OS account. Any Hermes SQLite board DB it opens must
sit in a **group-shared directory** (setgid into the shared group, group-writable
DB/WAL/SHM) **and** every steward-side opener must run with **umask 002** —
otherwise a mere *read* by the steward creates `kanban.db-wal`/`-shm` owned by
the steward account only, and the primary account is locked out of that board
until a human `chown`s the files (real incident: 2026-11-28 14:12 ET, main
board dispatch frozen ~1.5 h; see t_5c421f1e / t_9a198935).

* apply:  `db-share-recipe.sh <estate_home> [estate]` — run as the primary user,
  idempotent; converges drift (Hermes recreates 0600/0700 files after installs).
* verify: `db-share-recipe.sh --check <estate_home> [estate]` — exit non-zero
  and list every drift; run it before any live activity that has the steward
  read boards again (un-wall precondition), and from the twin test.
* process side: `launcher.py` / `collector.py` call `os.umask(0o002)` at entry;
  the packaged systemd units carry `UMask=0002`. A manual `hermes -z` run as
  the steward must `umask 002` first — there is no way to make WAL files safe
  against an opener with an unknown umask except ACLs (best-effort applied here)
  or a proxy.
* the twin harness runs the full RED/GREEN proof of this law as part of
  `make test` (`ci/hermes-estate-twin/tests/test_cross_user_dbwall.sh`).
