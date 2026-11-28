# STUDY: one shared MariaDB/Postgres for all profiles vs per-profile SQLite

- Card: t_101b10b3 (software-co), sw-architect, run 3834, 2026-11-28 UTC
- Status: report only. No migration, no database created, no config edited.
- Trigger: operator, 2026-11-28 (verbatim): "I'm thinking if we should now explore a mariadb for all the profiles rather than SQLite"
- Sibling fix card: t_5db97673 (gateway CPU + read-pool saturation, sw-dev-a, running when this study closed)
- HTML reading view: `/local/artifacts/2026-11/shared-db-vs-sqlite-2026-11-28.html`, generated from this doc's facts and attached to the card

## Bottom line

**Pick: keep SQLite and fix the pool/scan bug (option A). Do not move to MariaDB. Do not put Hermes on LiteLLM's Postgres.**

The "read pool at capacity (8)" warnings are not SQLite running out of capacity. They come from a Hermes-side permit budget: one ceiling of 24 read connections is shared by all 69 state.db files in the gateway process. The warning text prints the per-file number (8) whichever gate refused. The load behind them is about 5 degraded reads per minute. SQLite on this host serves thousands of indexed reads in a fraction of a second.

A server database would not remove the CPU either. The CPU is in Python sweep threads, and a server would add a network hop to every one of their queries.

Postgres is the right next step only once upstream ships a provider for it. MariaDB has no upstream or community path.

## 1. What upstream supports (pinned NousResearch/hermes-agent `02f83f432d6f473202b2d3d2db0368d3cee2b46c`, origin/main fetched 2026-11-26)

| Fact | Evidence |
|---|---|
| A backend-neutral storage interface (`persistence/`, 22 repository protocols) landed on main on 2026-11-17 | PRs #149565–#149571; design issue #149558 (closed as completed 2026-11-24); maintainer comment on RFC #23717, 2026-11-17 |
| The only provider is `sqlite`. `persistence.provider` is read from config and anything else raises `ValueError` | `persistence_assembly.py:44` `_KNOWN_PROVIDERS = ("sqlite",)`; `:140` `_provider_for_home`; `:172` `_assemble` ("the one provider branch") |
| The interface does anticipate remote backends: `remote`, `cross_process` and `physical_admin` capability flags | `persistence/core/capabilities.py:20-30`; SQLite declares `remote=False` (`persistence/sqlite/_backend.py:85`) |
| The second backend that passes `tests/contracts/` is the in-memory reference, not Postgres | `tests/contracts/_reference/backend.py`; a 2026-11-27 community question on #23717 confirms `_KNOWN_PROVIDERS` is still sqlite-only |
| Postgres work exists only as open community PRs, unreviewed | #160383 "Feature/postgres persistence" (open, 0 reviews, +1088/-143, 45 files, provider plugin + `persistence.file_stores`); #120561 "optional PostgreSQL conversation storage" (open) |
| The RFC for pluggable PostgreSQL/MySQL is still undecided | #23717 open, labels `needs-decision`, `sweeper:risk-session-state`, `sweeper:risk-compatibility` |
| MySQL/MariaDB: no code, no PR, no plan on main | `git grep -i "mysql\|mariadb"` over persistence/, docs, pyproject: no backend hits |
| Kanban has no storage seam: raw `sqlite3` in 9 files, 10,463 lines | `hermes_cli/kanban_db*.py` (`kanban_db.py:22` `import sqlite3`); #149558 itself lists kanban's own retry/repair copy as a follow-up |
| 77 non-test modules outside `persistence/` still import `sqlite3` (cron, projects, delivery ledger, metrics...) | `git grep -l "import sqlite3"` at the pin |
| The interface contract has local-process assumptions: lease and compression-lock reclaim probe `pid=<n>` holder liveness | `persistence/authority/coordination.py:5`; flagged in #149558 as something "a second backend would have to probe processes too" |
| LCM (context engine) is coupled to sqlite3 by its own code | hermes-lcm#534, cross-referenced on #23717 (2026-09-17) |

The running estate gateway (pid 2556574, up since 2026-11-27 01:30 EST) runs `51e779ed71`: upstream base `a3b993b98a` (2026-11-21) plus 42 local commits. It already contains the `persistence/` layer. The read-pool code is unchanged between that base and the pin.

Side note, not this card's scope: since 2026-11-27 17:06 the live tree has `durable-workers/v4` checked out, while the gateway still runs code loaded from `51e779ed71`. The next bounce would load a different tree. Worth a look by the estate seat that owns bounces.

## 2. Is SQLite the bottleneck? No.

Live read-only measurements, 2026-11-28 ~00:45 UTC. Sibling card numbers are pending; see the end of this section.

1. **The warning names the wrong limit.** `persistence/sqlite/_state/readpool.py`:
   - `_READ_POOL_MAX = 8` is per file (`:35`).
   - `_READ_POOL_PROCESS_MAX = 24` is per process, across every state.db (`:44`). Its own comment calls it "three profiles' worth".
   - `_PathReadBudget.acquire()` (`:197`) refuses on the fd-headroom gate, then the process ceiling, then the per-file ceiling.
   - `note_read_pool_exhausted()` (`:270`) always prints `_READ_POOL_MAX` (8).
   - One gateway serving 68 profiles has 69 state.db files competing for 24 permits.
2. **Journal pattern (gateway unit, since 01:30 EST):**
   - 2,901 warnings plus about 2,900 suppressed degraded reads, across all 68 distinct DBs.
   - 32 bursts in which 20 or more *different* DBs warned in the same second (max 67 at 07:25:55, 63 at 19:43:32).
   - Each DB sees about one degraded read per 60 s window.
   - That is a fan-out sweep across every profile exhausting the shared process budget. It is not one hot file saturating 8 readers.
3. **CPU by thread** (cumulative CPU-seconds from /proc, process at 94.8% average over 18 h):

   | Thread | CPU-seconds |
   |---|---|
   | main | 7,246 |
   | hermes-change-watcher | 4,324 |
   | cron-scheduler | 4,076 |
   | gateway-housekeeping | 3,683 |
   | each hermes-sqlite thread | about 630 |

   The cost sits in Python scan loops.
4. **Handles:** 366 open fds on state.db main files and 92 on `-wal` files, for 69 DBs (8 on the root state.db). Several SessionDB handles per path is the duplicate-handle shape the code itself warns about.
5. **SQLite headroom (twin experiment, below):** 16,000 indexed reads plus 500 committed writes, concurrent, finished in 0.18–0.33 s on 2 CPUs. The live degraded-read rate (about 5 per minute) is 4–5 orders of magnitude below that.

Twin experiment receipt:
- Container `hermes-estate-twin` (hostname confirmed), sqlite 3.46.1, cgroup `cpu.max=200000 100000` (2 CPUs).
- Input: a copy of `/opt/twin/hermes-estate/snapshots/hermes/kanban/boards/software-co/kanban.db.gz` (46 MB; 1,991 tasks, 89,133 events), WAL mode, in `/tmp/swco-bench`.
- 1 reader × 2,000 indexed `task_events` lookups: 0.032 s.
- 8 readers × 2,000 lookups with 1 concurrent writer × 500 autocommit inserts (`.timeout 5000`): runs of 0.177 s, 0.325 s and 0.266 s. All 2,500 bench rows landed; `integrity_check` returned ok. Window 2026-11-28T00:48:06.483Z–00:48:07.442Z.
- With no busy timeout set, one reader hit `database is locked (5)` once. That is the documented WAL open-time busy case, so busy_timeout must stay set.

**Inference:** the cause is the read budget (a process-wide ceiling that does not scale with profile count, plus a misleading log line) and the cross-profile sweep pattern. The SQLite engine is not the cause. The decisive stack-level proof (py-spy in the twin under a 68-profile cron load) belongs to sibling card t_5db97673. Its numbers were not yet posted when this study closed. The request and these findings are on that card (comment 6716).

## 3. Options compared

| | A. Tuned SQLite (recommended) | B. Postgres (dedicated instance) | B′. Postgres on LiteLLM's `litellm_db` | C. MariaDB |
|---|---|---|---|---|
| What it means | Fix the read budget, dedupe handles, batch or stagger the cross-profile sweeps (sibling card). Optionally scale the process ceiling with profile count. | Write or adopt a `postgres` provider for `persistence/`, then separately port kanban, cron and the other 77 sqlite3 users | B on the existing LiteLLM Postgres 16 container | Same as B, on MariaDB |
| Effort | S: a local patch at a bounce, plus a test | XL: SQLite backend is ~44k lines and the contract suite 276 files. Adopting #160383 means carrying an unreviewed 45-file PR. Kanban (10.5k lines) has no seam, so port it yourself. | XL, as B | XL+: nothing to adopt. FTS5 trigram/substring search has no direct equivalent (MariaDB lacks MySQL's ngram parser, MDEV-10267). |
| Upstream divergence | None or small. The fix is upstreamable: the misattributed warning and the non-scaling ceiling are upstream bugs. | High until upstream merges a provider: a fork of the storage layer on a code area that changed in 114 commits in 10 days | High, as B | Permanent: no upstream interest in MySQL-family backends |
| Backup/restore | Unchanged: `.backup` snapshots (`estate-snapshot-dbs.py` small every run, big ≤12 h), `statedb-maintenance.py` archive+vacuum, restore drill already proven, twin byte-copy sync | All new: pg_dump or pgBackRest, a new restore drill, per-profile restore needs schema-per-profile, the twin needs a DB container, `hermes profile` copy/delete semantics change. Gains incremental backup (9.19 GB of state.db today). | As B, plus Hermes restores entangled with LiteLLM's spend/key data | As B with mariabackup; same rewrites |
| Failure blast radius | One file = one profile. A corrupt state.db hits one profile or board. | One server = all 68 profiles + all 7 boards. A DB outage or upgrade stops every session, claim and dispatch at once. | Worst: one Postgres outage or Hermes-driven VACUUM/upgrade also takes the model proxy (keys, spend) down. Every DDL there needs the operator's explicit yes (G-59, "ask before altering any database"). | As B |
| Fixes the observed problem? | Yes, it targets the measured cause | No: the cause is not in the engine. Network round-trips make the sweeps slower. | No | No |

## 4. Recommendation and how to revisit

1. **Now:** option A through the sibling card t_5db97673. Land it as a local patch at a bounce. Upstream the misattributed-limit warning and the ceiling that does not scale with profile count through the normal gate chain; this study files nothing.
2. **Do not** create a MariaDB or Postgres database for Hermes. Do not touch `litellm_db` (that would need a G-59 yes, and the blast radius is the model proxy).
3. **Revisit, and pick Postgres not MariaDB, when any of these is true:**
   - Upstream lists a non-sqlite provider in `_KNOWN_PROVIDERS` in a release, and kanban gets a seam.
   - After the sibling fix ships, py-spy in the twin shows gateway time in SQLite step or lock waits (not Python sweeps), or degraded-read warnings persist at more than 1/min per DB.
   - Profiles must share state across more than one host.
   - Total state.db passes about 50 GB, or a big-DB snapshot no longer fits its 12 h window (today 9.19 GB in total; root 1.78 GB, kanban-board-architect 1.72 GB).
4. If a revisit fires: a dedicated Postgres instance (not LiteLLM's), one schema per profile, bake in the twin with a full import of copied stores, then a design ADR before any GO.

## Non-goals

- No migration plan, schema mapping or data-import tooling.
- LCM stores (`/local/hermes-lcm/*.db`, never opened by this study) and Hindsight (already its own service) are out of scope beyond the notes above.
- No change to the sibling card's fix design.
