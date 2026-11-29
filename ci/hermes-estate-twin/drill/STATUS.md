# Twin Drill Rig — STATUS

**State: READY** — review card `t_5c7b235e` verdict **READY** (2026-11-29).

## Identity

- **Image digest:** `sha256:ac102ff7d14f44a2ad0dae6f35d9560401590f702f72fda1991df9bebc4b79b5`
- **Live unit sha256:** `87debcb5b7cd7bc701126805df43676de754f46ed1f10dd8ec127a88b9385b04`
- **Rendered unit sha256 (in-container, SUT-authentic):** `c58f594c037343ef1767b14e3867988325828f553c4d2976082831488510a5c8`
- **Rendered unit sha256 (host-default `render-unit`):** `063e0de81fd0d4ced6cd9caeff0208fb198a4d39cf93fc40b82dc0df71387301`
- **Systemd:** `systemd 255 (255.4-1ubuntu8.19)` — `ubuntu@sha256:562111b88caa79c71391c0c4d3c2114a7d5c20561fd893cb1e07929e6b`
- **Python:** `Python 3.14.10` (spec 3.14.7; deadsnakes latest at build time)
- **Hostname:** `hermes-estate-twin-drill` — container `5df52d726a9f` (standing, `cgroup: private`)
- **Network:** `hermes-estate-twin-internal` (`internal: true`)
- **Twin sync stamp:** `2026-11-27T16:03:41Z` (`ci/hermes-estate-twin/twin-root/STATUS.json` at build time)

## Discrimination refs

- **RED (known-bad):** `a7b7f72cb1c33fed5cebd8dd558e05c22825a24a`
- **GREEN (durable-workers/v4 tip):** `e99d0e5466b50836c0e0a4644c6afd21c512207b`

Self-test + discriminator (`t_f83a4420`) verified the rig kills RED and spares GREEN through all four restart paths (`forced` | `stop-start` | `usr1` | `crash`) — eight runs total.

## Review

- **Review card:** `t_5c7b235e` — independent re-run of forced RED (cgroup-kill ABORT: 6 pids reaped, no Adopted, `engine_rc 2`) + forced GREEN (full PASS: Adopted pid `35102`, `claim_lock=hermes-estate-twin-drill:34930`, 20 clauses, card done, `cf0`, 4 walls) — both from SUT artifacts; posture clean (`Privileged=false`, 4 ro binds, no `/home/arch`, no ports, internal network only); render-unit path-only diff with all invariants; commits additive; 8 self-test runs verified.

## Build commits (master)

- `8b1f24ca91` — drill rig BUILD: `Dockerfile.drill` + compose + `render-unit` + `drill-up/restart/verify/down` + stubs
- `1e6764b6f2` — fix compose entrypoint + cgroupns
- `2e41f22e3c` — fix compose cgroup key (`cgroupns` → `cgroup`)
- `3e176bc50e` — board-integrated engine (`harness-r20` port foundation)
- `0486bf6c8d` — board-integrated `drill-up/verify` (GREEN receipts + RED honest abort)
- `9f6c7c2b7f` — venv python for gateway + sig per restart path
- `ec04e44a90` — add `--path stop-start|usr1|crash` to board-integrated engine

## Ops

- `drill-up --ref <rev> [--path <path>]` → `drill-restart --path <path>` → `drill-verify` → `drill-down` (all via `docker exec hermes-estate-twin-drill`; never per-drill compose verbs).
- Twin must be up (shared network + mock-model at `http://mock-model:8080/v1`); a twin `make down` removes the shared network — re-up both.
- Known gaps: Docker CPU/memory caps (wall times indicative); mock model + fake Telegram; one drill profile + one throwaway board (no fleet-size load); not the live user manager (live landing stays on the change’s apply card with one graceful bounce).

## Date

- `2026-11-29` — landed by card `t_53b9cad7` (this commit).
