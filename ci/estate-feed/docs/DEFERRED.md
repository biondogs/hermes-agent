# P1c-a Deferred Items (F10)

The following spec items are deferred to H2 / P1-e install:

- `access` modes beyond `ssh`: `local`, `winssh`, `redfish`, `hub:<cluster>` — all watched hosts currently use `ssh` + `probe_linux.sh`; `probe_win.ps1` is shipped but not wired.
- Hub-first routing (read via Prometheus instead of ssh when `access=hub:*`) — hub read currently only for lane ages.
- 15-minute slow set and `observed:` writeback to `hardware.yaml`.
- Board threshold tuning (0.5×–4× clamping) — thresholds are estate defaults; per-board override not yet read.
- `estate-feed.service` / `estate-feed.timer` — moved to P1-e install card (removed from this branch).

These do not affect the opt-in, FREEZE, or state-machine correctness verified in P1c-b re-review.
