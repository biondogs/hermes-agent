# estate-steward / live-shadow — the LIVE install package (M1a shadow run)

Card t_e9fd0702. This package installs the launcher, sender, collector,
digest, outside check and `steward-ctl` on the live estate **with actions
off**: `control/mode.json` reads `mode=active, shadow=true` (ADR-0023 —
`active` only so the guard's mode gate lets rung-1 calls reach `_finish()`,
which records a would-do line in `out/shadow.jsonl` and returns before any
command; `shadow=true` is the switch the operator's actions-off ruling means).
Nothing here installs anything by itself: **INSTALL-LIVE-SHADOW.md** is the
runbook the install card (t_aa243bf5, sw-devops) executes with receipts.
The listener unit is live already and this package never touches it.

## Layout

| Path | What |
|---|---|
| `INSTALL-LIVE-SHADOW.md` | the runbook: pre-checks (with the hashes measured 2026-11-30T22:40Z), exact root steps in order, the mode write as its own step under the collector's mode lock, post-install reads, and ROLLBACK |
| `SHA256SUMS` | hashes of every file under `stage/` — what the installer copies |
| `stage/runner/` | launcher.py, runner_common.py, sender.py, runner.json, steward-ctl — `estate-steward/db-wall-t_9a198935` @ `553ff7a5f9` (where the live `/opt/estate-steward/runner` bytes come from; NOT runner tip `fa19cf3c8d`). No listener.py: it is live and untouched |
| `stage/collector/` | `estate-steward/collector` @ `3f881adef7` (review-approved) |
| `stage/digest/` | `estate-steward/digest` @ `3ecab5c9f9` (review-approved) |
| `stage/outside-check/` | the approved diff onto the live gateway-deadman (`8abc1f1c8f`, baseline sha `2d6f917e…` measured live and unchanged) + `outside-check.json` with the live paths |
| `stage/mode/steward-mode-write.py` | the mode write/restore: one argv, holds `control/mode.json.lock` (`runner_common._ModeLock`), backs the old bytes up under the lock, writes exactly the ADR-0023 line (`updated_by="m1a-live-shadow"`), restores byte-exact for rollback, refuses any line with `shadow:false` |
| `stage/units/` | live systemd units: launcher + sender + collector timers (every minute; the 15-min run stop is the launcher's own), digest timer (once a day 12:30 UTC) |
| `stage/env/live.env` | references only — paths, no token value anywhere (the token stays in the existing root-owned `runtime.env`, which only the sender unit also loads) |
| `stage/bin/steward-ctl` | the PATH entry installed at `/usr/local/bin/steward-ctl`: a root-owned wrapper that sets `HERMES_KANBAN_HOME` and execs the reviewed runner program — one word over SSH with Telegram down |
| `twin/` | the twin rehearsal of the whole runbook (seed state → install → mode write → planted cards → digest banner → pause/resume → rollback) and its receipts |
| `tests/` | host checks: pinned bytes, SHA256SUMS, unit/env hygiene, mode-write behavior under the lock (red/green on the real runner_common) |

## Account split (LIVE-STEPS §3/§7 + runner review point O3)

| Unit | Runs as | Why |
|---|---|---|
| launcher (timer+service) | `hermes-steward` | it must own the daemon it stops; its only control/ write is `heartbeat-steward` (pre-created 664 arch:estate, written in place) |
| sender, collector, digest (timers+services), mode write | `arch` (the estate/collector/control-writer account) | control/ and the ledger are the OS wall against the steward; the sender also gets the bot token from the existing root-owned runtime.env |
| outside check | `arch` via the existing crontab line | it is the existing dead-man with the reviewed diff; the crontab line is not touched |
| listener | `arch` (already live) | not part of this package |

## What is deliberately NOT here

* no reinstall of the tools/guard plugin (already in the steward home at
  go-live; the runbook's P3 compares its live hashes, a mismatch is a finding);
* no scorecard timer (weekly scorecard rides the collector; card scope is the
  daily digest);
* no crontab change (reviewer R1's `timeout 600` hardening is noted in the
  runbook as a separate operator yes, not part of this byte chain);
* no token, key or `.env` value anywhere (grep SHA256SUMS inputs: none);
* no edits to runner/collector/digest/tools logic — packaging only. The two
  things packaging *had* to decide, flagged for review:
  1. `steward-ctl` installs as a root-owned **wrapper** (sets the estate home
     for login shells), not a bare symlink — the card's "e.g." allowed either;
  2. step B4 opens **traverse-only** (`g+x`, no listing) on `/home/arch/.hermes`
     and `/home/hermes-steward` for the `estate` group. Live measured 700/750
     on 2026-11-30: with the wall closed nothing can run *as hermes-steward*,
     so no shadow evidence can ever be written; the design share recipe
     (§3.1 "read access to the estate", t_9a198935 DB law) is what B4 applies,
     and rollback closes it again. The DB files themselves were already
     shared (setgid dirs, 664 arch:estate) by the t_9a198935 live apply.

## Tests

* host: `python3 -m unittest discover -s tests -t .` (from this directory) —
  pinned bytes vs the commits named in INSTALL-LIVE-SHADOW.md, SHA256SUMS
  verification, unit/env hygiene (no token shapes, required keys), the mode
  write against the *real* runner_common (backup+write+restore byte-exact,
  lock path used, `shadow:false` refused), and the outside-check diff
  re-applying cleanly to the baseline bytes.
* twin (hermes-estate-twin, never the live estate): `twin/run_twin_tests.sh` —
  see `twin/README.md` for the stand-in table; rehearses the runbook end to
  end including the planted transient-blocked + 20-min idle cards, the digest
  shadow banner, `steward-ctl pause`/`resume` and the rollback returning the
  seed bytes with the listener left running.
