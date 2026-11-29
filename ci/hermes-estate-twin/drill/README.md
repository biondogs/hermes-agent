# Twin Drill Rig — `hermes-estate-twin-drill` (READY)

Standing container `hermes-estate-twin-drill` for gateway/worker restart drills — real `systemd` as PID 1 + `systemd --user` + `hjob` for transient units/scopes. Lives in `ci/hermes-estate-twin/drill/` on its own external network `hermes-estate-twin-internal` (`internal: true`). Plan: `docs/TWIN-DRILL-RIG-PLAN-2026-11-28.md`. Doctrine: `docs/CI-CONTAINERS-GUIDANCE.md` §5c. Review: card `t_5c7b235e` verdict **READY** (independent re-run of forced RED + GREEN + posture + render-unit audit).

## What it is

A drill restarts a test Hermes gateway while a throwaway card’s worker runs — `forced` (`systemctl --user restart hermes-gateway.service`), `stop-start`, `usr1` (SIGUSR1), `crash` (SIGTERM of the gateway MainPID, `Restart=always` brings it back) — then reads the verdict from what the system under test recorded. It replaces host-side drill units, one-time restart scripts and per-drill operator go-aheads. The live twin (`hermes-estate-twin`, PID 1 `sleep`) cannot prove a cgroup kill; this rig can.

Each drill builds a throwaway world inside the standing container (isolated checkout of the ref via twin object store + pack, fresh `HERMES_HOME` under `/var/lib/drill/<run>` with one drill profile on `mock-model` `http://mock-model:8080/v1`, own kanban board DB, rendered unit from the live `hermes-gateway.service` with path-only substitutions, dispatcher in-process, throwaway card via in-container `hermes kanban` CLI, mock fixture holding the worker mid-turn with one child hjob).

## Requirements

The twin project must be up — the drill shares its internal network and mock-model:

```sh
cd /local/projects/software-co-twin-harness/ci/hermes-estate-twin
make up   # or: docker compose up -d  (twin + mock-model + fake-telegram)
docker network inspect hermes-estate-twin-internal | grep '"Internal": true'
```

One-time build/start (operational root is the twin-harness checkout, so relative binds resolve):

```sh
cd /local/projects/software-co-twin-harness/ci/hermes-estate-twin/drill
docker compose -p hermes-estate-twin-drill -f docker-compose.yml up -d --build
docker exec hermes-estate-twin-drill ps -p 1 -o comm=   # -> systemd
docker exec hermes-estate-twin-drill systemd --version | head -1  # -> systemd 255
docker exec hermes-estate-twin-drill python3.14 --version        # -> Python 3.14.10
```

> **Coupling:** the drill uses the twin project’s internal network + mock-model, so a twin `make down` takes the drill’s connectivity with it — re-up both.

## Command surface — every drill step is `docker exec` (never per-drill `compose up/down/restart`)

### `drill-up --ref <rev> [--path <path>]`

```sh
docker exec hermes-estate-twin-drill bash ci/hermes-estate-twin/drill/drill-up --ref e99d0e5466b50836c0e0a4644c6afd21c512207b --path forced
# also: --path stop-start|usr1|crash  (default: forced)
```

Isolated checkout of `<rev>` into `/var/lib/drill/<run>` (twin-clone-test method: alternates + missing pack, source read-only), fresh `HERMES_HOME` + throwaway board, rendered unit installed, gateway started via `systemctl --user`, throwaway card created. Prints `RUN_DIR=/var/lib/drill/<run>` on success. A full drill cycle is `drill-up → drill-restart → drill-verify → drill-down`.

### `drill-restart --path <forced|stop-start|usr1|crash> [--run <run>]`

```sh
docker exec hermes-estate-twin-drill bash ci/hermes-estate-twin/drill/drill-restart --path forced
# --run defaults to the latest /var/lib/drill/<run>
```

Restarts the throwaway gateway through the real supervisor:

| `--path` | What it does |
|---|---|
| `forced` | `systemctl --user restart hermes-gateway.service` (operator-style bar) |
| `stop-start` | `systemctl --user stop` then `start` |
| `usr1` | `kill -USR1 $MAINPID` (graceful-bounce signal) |
| `crash` | `kill -9 $MAINPID` only; `Restart=always` brings it back |

### `drill-verify [--run <run>]`

```sh
docker exec hermes-estate-twin-drill bash ci/hermes-estate-twin/drill/drill-verify --run 20261129T035724Z-e99d0e5466
docker exec hermes-estate-twin-drill bash ci/hermes-estate-twin/drill/drill-verify   # latest run
```

Derives verdict **only from SUT artifacts** — kanban events (`run id` unchanged, no `crashed`/`reclaimed`, successor `Adopted` the worker), `/proc/<pid>/cgroup` of every process in the card tree before/after, gateway `MainPID` changed, journal walls from the journal — never from the driver’s own bookkeeping. Emits header `=== DRILL-RECEIPT v1 ===` (fields below) or `=== DRILL-RECEIPT v1 (ABORT) ===` on honest abort (no receipt when the worker died across the stop). Exit 0 on both `PASS` and `ABORT`; honest abort is signalled by `engine_rc` ≠ 0 and the `ABORT` marker, not by a non-zero verify exit.

### `drill-down [--run <run>]`

```sh
docker exec hermes-estate-twin-drill bash ci/hermes-estate-twin/drill/drill-down --run 20261129T035724Z-e99d0e5466
docker exec hermes-estate-twin-drill bash ci/hermes-estate-twin/drill/drill-down   # latest run
```

Stops throwaway units and removes `/var/lib/drill/<run>` inside the container. The standing container stays up.

### `render-unit`

```sh
bash ci/hermes-estate-twin/drill/render-unit
```

Host-side (so the container never needs `/home/arch`): reads `~/.config/systemd/user/hermes-gateway.service` read-only, substitutes only paths (`HERMES_HOME`, interpreter/checkout in `ExecStart`/`ExecStop`/`ExecStopPost`, `WorkingDirectory`, `PATH`, `LD_LIBRARY_PATH`), asserts every other line byte-identical (`Type=simple`, `Restart=always`, `RestartSec=5`, `RestartForceExitStatus=75`, `SuccessExitStatus=75`, `RestartPreventExitStatus=78`, `KillMode=mixed`, `KillSignal=SIGTERM`, `TimeoutStopSec=330`, `ExecStop` → `gateway.systemd_stop_mark`, `ExecStopPost` → `gateway.cgroup_cleanup`, `HERMES_SUPERVISED_CHILD=1`), prints both sha256s + substitution diff.

### `self-test`

```sh
docker exec hermes-estate-twin-drill bash ci/hermes-estate-twin/drill/self-test
```

Rig health check: (a) insider in `drill-sut.service` cgroup dies on `forced` restart, (b) detached-scope survives. Proves `KillMode=mixed` works.

## DRILL-RECEIPT v1 header

`drill-verify` emits exactly one of:

```
=== DRILL-RECEIPT v1 ===
=== DRILL-RECEIPT v1 (ABORT) ===
```

Header fields (verbatim, every receipt):

- `image_digest` — image digest `sha256:…` (pinned; same as `t_b8a20158` receipt `sha256:ac102ff7…`)
- `ref_sha` — full 40-char sha of the ref under test
- `live_unit_sha256` / `rendered_unit_sha256` — live unit + rendered unit sha256 (live `87debcb5…` at drill time)
- `systemd_version` — e.g. `systemd 255 (255.4-1ubuntu8.19)`
- `python_version` — e.g. `Python 3.14.10`
- `hostname` — `hermes-estate-twin-drill`
- `twin_sync_stamp` — `twin-root/STATUS.json` timestamp at rig build time (e.g. `2026-11-27T16:03:41Z`)
- `restart_path` — `forced` | `stop-start` | `usr1` | `crash`
- `utc_start` / `utc_end` — UTC wall interval of the verify phase
- `engine_rc` / `verdict` — `0` / `PASS` on success; `2` / `ABORT (no receipt — engine honest abort)` when the worker was killed (cgroup kill at RED)

On `PASS`, the attached `harness-r20.json` carries: `task_id`, `worker_pid`, four `gateway_pids` through harness phases, 20 clauses (all `PASS`) each with `source` (owning/successor/completer daemon log, `kanban.db` rows, `scope.json` + `/proc`, `task_runs`), `walls` (four wall measurements vs 2.0 s limit), `claim_lock` (`hermes-estate-twin-drill:<gateway-pid>`), control-channel inode pair, `Adopted` evidence lines.

## Verdict-from-SUT-artifacts rule

Never trust the driver’s own bookkeeping. The verdict comes from the SUT:

- **Kanban events** — `task_runs` run id unchanged, no `crashed`/`reclaimed`, `claim_lock = drill gateway pid`, card reaches `done`, `consecutive_failures 0`.
- **`/proc/<pid>/cgroup` before/after** — every process in the card tree; cgroup-kill shape vs detached-scope survival.
- **Gateway `MainPID` / journal walls** — MainPID changed across restart; wall from monotonic SIGTERM→exit deltas in the journal.
- **Journal `Adopted` line** — verbatim `gateway.kanban_detached_supervisor: Adopted detached kanban worker … pid=<worker-pid> …` from SUT’s own journal (not driver-synthesized). RED shape has no such line; GREEN has two.

## Drill-card PROOF-BAR convention

Every drill card (durable-workers re-drills, etc.) carries a `PROOF-BAR:` line naming:

```
PROOF-BAR: drill-restart --path <forced|stop-start|usr1|crash> in hermes-estate-twin-drill at <40-char ref sha>
```

Example (already stamped on apply card `t_506ca319` and re-drill #4 `t_759dee1b`):

```
PROOF-BAR: drill-restart --path forced in hermes-estate-twin-drill at e99d0e5466b50836c0e0a4644c6afd21c512207b
```

Receipt + `harness-r20.json` attachments prove it.

## Known gaps (plan §3 — state in the receipt when they matter)

1. **Docker CPU/memory caps** (container `mem 2g cpus 2.0`) — wall times indicative, not the host’s.
2. **Mock model + fake Telegram** — proves restart mechanics, not real model latency or Telegram reconnect.
3. **One drill profile + one throwaway board** — no fleet-size load effects.
4. **Not the live user manager** — live landing stays on the change’s apply card with one graceful bounce.

## Posture

`Privileged=false`, 4 read-only binds of the twin-harness `twin-root` only (`hermes-agent`, `hermes-estate`, `hermes-home`, `snapshots` → `/opt/twin/*:ro`), no `/home/arch`, no host cgroup/DBus mounts, no ports published, network `hermes-estate-twin-internal` `internal:true` only (live estate unreachable), `cgroup: private`, `apparmor: unconfined`, `cap_add: SYS_ADMIN` per spike `t_91030bed`.

## Status & history

- `STATUS.md` — current image digest, unit shas, RED/GREEN refs, twin sync stamp, review card + verdict, date.
- Plan `docs/TWIN-DRILL-RIG-PLAN-2026-11-28.md` §2 R11 + §6.
- Build commits on master: `8b1f24ca91`, `1e6764b6f2`, `2e41f22e3c`, `3e176bc50e`, `0486bf6c8d`, `9f6c7c2b7f`, `ec04e44a90`.
- Review card `t_5c7b235e` verdict `READY` (forced RED at `a7b7f72cb1…` ABORT shape — 6 pids reaped, no Adopted, `engine_rc 2`; forced GREEN at `e99d0e5466…` PASS shape — Adopted pid `35102`, claim_lock `hermes-estate-twin-drill:34930`, 20 clauses, card done, `cf0`, 4 walls; posture clean; render-unit path-only diff with all invariants; all 8 self-test runs verified).
