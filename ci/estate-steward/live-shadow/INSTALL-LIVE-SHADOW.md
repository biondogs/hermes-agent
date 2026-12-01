# INSTALL-LIVE-SHADOW — estate steward live shadow run (M1a)

Package: branch `estate-steward/live-shadow-pkg` (card t_e9fd0702). This
installs the launcher, sender, collector, digest, outside check and
`steward-ctl` on the LIVE estate with **actions still off**, per the operator's
ruling on t_777f7d91 (2026-11-30 17:29 EST, verbatim): *"Install those parts
with the actions still off, let it log what it would do for at least 3 days,
then decide with its results in hand."* — and ADR-0023
(`/local/projects/software-co` docs/adr/0023-estate-steward-live-shadow-mode.md
@ d2ffaf1b44): the switch line is **`mode=active` + `shadow=true`** — active
only gets rung-1 calls past the tool gate so they are recorded as would-do
lines; shadow is what keeps every action off. Every report of this state says
"active + shadow: nothing acts", never just "active".

The installer executes the steps below in order, with receipts. Steps 1–5 are
root; step 6 is the mode write (one argv, under the collector's mode lock) and
happens **after** the parts verify and **before** any timer beats, so no
propose-only run can consume events before the evidence stream exists.

Source bytes (the only base this package ships):

| Part | Branch @ commit | Verified hashes |
|---|---|---|
| runner (launcher, sender, runner_common, steward-ctl, runner.json) | `estate-steward/db-wall-t_9a198935` @ `553ff7a5f9` | launcher.py `1a0b7a19…4712` (git blob `0a2de4cf`), runner_common.py `0a36fb28…53ea`, sender.py `7bdd1023…49cce`, steward-ctl in SHA256SUMS |
| listener | same commit | `77e9d039…5161` (blob `98ba82f0`) — **already live; this package never copies it** |
| collector | `estate-steward/collector` @ `3f881adef7` (review-approved) | per SHA256SUMS |
| digest | `estate-steward/digest` @ `3ecab5c9f9` (review round-3 approved, t_438aa736) | per SHA256SUMS |
| outside check | `estate-steward/outside-check` @ `8abc1f1c8f` (review round-3 approved, t_3c9ccad8) | delivered `gateway-deadman.py` `8e292d2a…2f94`, diff `0aa3aa1a…628f` (1 hunk, +524/−1) |
| tools/guard plugin | `estate-steward/tools` @ `fa7f8169c7` | **already installed in the steward home at go-live — never reinstalled here**; pre-check P3 only compares its live hashes |

`launcher.py`/`listener.py` deliberately come from `553ff7a5f9`, **not** from
runner tip `fa19cf3c8d` — that is where the live `/opt/estate-steward/runner`
bytes came from (finding on t_777f7d91); `runner_common.py` and `sender.py`
are byte-identical on both.

## (a) Pre-checks — measure, do not change

Run all of them first. Any drift from the 2026-11-30T22:40Z snapshot below is
a **finding**: stop and report on the install card; do not adapt on the fly.

```
P1  sha256sum /opt/estate-steward/runner/launcher.py \
          /opt/estate-steward/runner/runner_common.py \
          /opt/estate-steward/runner/sender.py \
          /opt/estate-steward/runner/listener.py
P2  cat /home/arch/.hermes/steward/control/mode.json
    sha256sum /home/arch/.hermes/steward/control/mode.json
P3  sha256sum /home/hermes-steward/.hermes/plugins/steward-tools/*.py \
          /home/hermes-steward/.hermes/plugins/steward-tools/*.json
P4  systemctl is-active estate-steward-listener; systemctl is-enabled estate-steward-listener
    systemctl show estate-steward-listener -p ExecMainStartTimestamp -p User
P5  sha256sum /home/arch/.hermes/scripts/gateway-deadman.py
P6  stat -c '%a %U:%G %n' /home/arch/.hermes /home/hermes-steward \
          /home/arch/.hermes/steward/control
P7  sudo -u arch bash -c '/usr/bin/python3 -c "import os; os.umask(0o002); import sqlite3; \
      [sqlite3.connect(\"file:\"+p+\"?mode=ro\",uri=True).execute(\"select 1\") for p in \
      [\"/home/arch/.hermes/kanban.db\",\"/home/arch/.hermes/kanban/boards/software-co/kanban.db\"]]"'
    # and as the STEWARD account (the account the launcher will run the sweep under):
    sudo -u hermes-steward bash -c '/usr/bin/python3 -c "import os; os.umask(0o002); import sqlite3; \
      [sqlite3.connect(\"file:\"+p+\"?mode=ro\",uri=True).execute(\"select 1\") for p in \
      [\"/home/arch/.hermes/kanban.db\",\"/home/arch/.hermes/kanban/boards/software-co/kanban.db\"]]"'
    sudo -u hermes-steward /home/arch/.local/bin/hermes --version
P8  test -f /home/arch/.hermes/steward/runtime.env && grep -o '^[A-Z_]*=' /home/arch/.hermes/steward/runtime.env
    sudo test "$(stat -c '%a %U:%G' /home/arch/.hermes/steward/runtime.env)" = "600 root:arch" && echo runtime.env-ok
    crontab -u arch -l | grep 'gateway-deadman.py'
```

Measured 2026-11-30T22:40Z on this host (root reads needed only for P3;
everything else is an ordinary read):

* `launcher.py 1a0b7a1942d4bb720e9bd8a48655904ad43c64b9ac9de5e6e79ea76b1b214712`
  (= the pinned commit), `runner_common.py 0a36fb286851f2933c89fc847c809f3ae45d13217b5bc8d99a2740b6ff4b53ea`,
  `sender.py 7bdd1023c1190ce4bb0a4610c9681c69768bc9720e9eca86160c5773d7d49cce`,
  `listener.py 77e9d039751ad2e7883b2d3005b49456c29cf406c689557758d85e175e955161`
  (= the reviewed listener bytes).
* `mode.json` (138 bytes, sha256 `fd024c64809bbb00f8a5214e0caa8ad2c18bdbbda0b49433d21f4a5428ff05f8`,
  arch:estate 640):
  `{"mode": "propose-only", "shadow": true, "paused": false, "demoted": null, "updated_by": "go-live", "updated_at": "2026-11-28T18:58:39Z"}`
  — the go-live seed. **`shadow:true` is already true; `mode` is what changes.**
* P3 (guard plugin, root read) — the install card records these against the
  tools@fa7f8169 bytes (`sha256sum` in
  `/local/projects/software-co/.worktrees/t_cb2a02db/ci/estate-steward/tools/plugin/steward-tools/`).
  A mismatch with the reviewed bytes is a finding; **do not reinstall** — the
  running plugin in the steward home is the one the go-live card installed and
  the launcher refuses runs when it is not loaded.
* listener: `active`, `enabled`, `User=arch`, active since 2026-11-30 16:35:08 ET.
  **Nothing in this runbook touches the listener**: different unit file, no
  restart, no reload of its token. The listener's bytes (P1) must equal the
  same value before and after the whole install.
* `gateway-deadman.py 2d6f917e94b58774f041a6d1c65027955e018c503946a25ca7cdbb448c14df32`
  (= the outside-check baseline; the shipped diff is against exactly these
  bytes — if it moved, the diff does not apply and this is a finding).
* Traversal snapshot (P6): `/home/arch/.hermes` was **700** and
  `/home/hermes-steward` was **750 hermes-steward:hermes-steward** on
  2026-11-30. Both are the operator's walls; step B4 opens *traverse* only
  (`g+x`, no listing) for the estate group — the minimum that lets the
  steward-side programs reach the group-shared board DBs (design §3.1 "read
  access to the estate"; the DB files themselves are already 664 arch:estate
  with setgid dirs from the t_9a198935 live apply). P7 must otherwise fail
  **before** B4 (that is the wall working) and pass **after** it.
* runtime.env exists with exactly the keys `HERMES_KANBAN_HOME=`,
  `STEWARD_OPERATOR_CHAT_ID=`, `STEWARD_BOT_TOKEN=` (names only — never print
  values). crontab holds the `*/5 … flock -n … gateway-deadman.py` line.

## (b) Root steps, in order

`$PKG` = the checked-out `ci/estate-steward/live-shadow` of this branch. The
`SHA256SUMS` there covers every file the installer copies; verify it first and
re-verify from `/opt` at the end of B2.

### B1. Stage dirs

```
install -d -m 755 -o root -g estate /opt/estate-steward/runner \
    /opt/estate-steward/collector /opt/estate-steward/digest \
    /opt/estate-steward/live-shadow /etc/estate-steward
```

### B2. Copy the reviewed bytes (never listener.py — it is live and untouched)

```
(cd "$PKG" && sha256sum -c SHA256SUMS)                      # must be clean
install -m 644 -o root -g estate \
    "$PKG"/stage/runner/launcher.py "$PKG"/stage/runner/runner_common.py \
    "$PKG"/stage/runner/sender.py   "$PKG"/stage/runner/runner.json \
    /opt/estate-steward/runner/
install -m 755 -o root -g estate "$PKG"/stage/runner/steward-ctl /opt/estate-steward/runner/steward-ctl
install -m 644 -o root -g estate "$PKG"/stage/collector/collector.py \
    "$PKG"/stage/collector/collector.json /opt/estate-steward/collector/
install -d -m 755 -o root -g estate /opt/estate-steward/collector/steward_collector/checks
install -m 644 -o root -g estate \
    "$PKG"/stage/collector/steward_collector/*.py /opt/estate-steward/collector/steward_collector/
install -m 644 -o root -g estate \
    "$PKG"/stage/collector/steward_collector/checks/*.py /opt/estate-steward/collector/steward_collector/checks/
install -m 644 -o root -g estate "$PKG"/stage/digest/*.py "$PKG"/stage/digest/baseline.json /opt/estate-steward/digest/
install -m 644 -o root -g estate "$PKG"/stage/mode/steward-mode-write.py /opt/estate-steward/live-shadow/
install -m 644 -o root -g estate "$PKG"/INSTALL-LIVE-SHADOW.md "$PKG"/SHA256SUMS /opt/estate-steward/live-shadow/
install -m 640 -o root -g estate "$PKG"/stage/env/live.env /etc/estate-steward/live.env
install -m 644 -o root -g estate "$PKG"/stage/units/*.service "$PKG"/stage/units/*.timer /etc/systemd/system/
```

Group `estate` owns them (mode 644/755): the code stays **root-writable only**
(neither the steward nor a compromised run can edit the programs), while
`hermes-steward` can read the launcher it must run.

### B3. steward-ctl on a root-owned PATH entry

```
install -m 755 -o root -g root "$PKG"/stage/bin/steward-ctl /usr/local/bin/steward-ctl
```

It is a thin root-owned wrapper (not a bare symlink) that supplies
`HERMES_KANBAN_HOME` and execs the reviewed
`/opt/estate-steward/runner/steward-ctl` — one word over SSH, works with
Telegram down (`steward-ctl pause` writes the same mode file the listener
would, under the same lock).

### B4. State-root preconditions (runner review point O3 + the wall law)

```
[ -e /home/arch/.hermes/steward/control/heartbeat-steward ] || \
  install -o arch -g estate -m 664 /dev/null /home/arch/.hermes/steward/control/heartbeat-steward
install -d -o arch -g estate /home/arch/.hermes/hjobs
ln -sfn /home/hermes-steward/.hermes/launcher/jobs/steward-launcher \
        /home/arch/.hermes/hjobs/steward-launcher      # collector's job-failed view (S1 workaround)
chmod g+x /home/arch/.hermes            # traverse for estate; NO listing (700 -> 710)
chgrp estate /home/hermes-steward && chmod g+x /home/hermes-steward   # 750, group estate
# the share law check (scope: live boards only — see recipe header):
# The check verifies only live board dirs (kanban/boards/<active>); it
# SKIPs _archived, state-snapshots, profiles, workspaces and the estate
# home itself (MAIN kanban.db dir kept 700 per wall law t_9a198935).
sudo -u arch "$PKG"/../../shared/db-share-recipe.sh --check /home/arch/.hermes   # must print OK (plus one SKIP line for MAIN)
```

Then repeat P7 **as `hermes-steward`** — the DB reads and `hermes --version`
must now pass (the launcher refuses to start a run otherwise, so this is also
its precondition test). The heartbeat file is 664 arch:estate because the
launcher writes it **in place**; the hjobs link is dangling until the first
non-ok run — that is the shape runner review O3/S1 recorded.

### B5. Outside check: the reviewed diff onto the live dead-man

The part ships as a diff against the live file's sha256 (measured in P5 =
`2d6f917e…` = the diff's own baseline — if P5 drifted, stop).

```
cp -p /home/arch/.hermes/scripts/gateway-deadman.py /root/gateway-deadman.py.bak-m1a
sha256sum /root/gateway-deadman.py.bak-m1a                     # == P5 value
patch /home/arch/.hermes/scripts/gateway-deadman.py "$PKG"/stage/outside-check/gateway-deadman.diff
sha256sum /home/arch/.hermes/scripts/gateway-deadman.py        # == 8e292d2a…2f94 (delivered)
install -m 644 -o arch -g arch "$PKG"/stage/outside-check/outside-check.json \
        /home/arch/.hermes/scripts/outside-check.json
```

The crontab line is **not touched** — the added part runs from the same
`*/5 … flock -n` invocation and does nothing until `steward/control` exists
(which it already does). Recommended hardening for the operator's yes on the
install card (reviewer R1 on t_3c9ccad8, not part of this package's byte
chain): prefix that crontab command with `timeout 600` so a wedged check can
never hold the lock past the next slot.

### B6. Parts verify (this gates the mode write)

All reads; nothing starts yet — no timer is enabled.

```
(cd /opt/estate-steward/live-shadow && sha256sum -c SHA256SUMS.map)   # see below
python3 -B -c 'import sys; sys.path[:0]=["/opt/estate-steward/runner","/opt/estate-steward/collector","/opt/estate-steward/digest"]; import launcher, sender, runner_common, collector, digest'
sudo -u arch env HERMES_KANBAN_HOME=/home/arch/.hermes STEWARD_KANBAN_CMD=/home/arch/.local/bin/hermes \
    python3 -B /opt/estate-steward/collector/collector.py list
sudo -u arch env HERMES_KANBAN_HOME=/home/arch/.hermes \
    python3 -B /opt/estate-steward/digest/digest.py text
steward-ctl status                       # root here; the operator runs it the same way
python3 -B /home/arch/.hermes/scripts/gateway-deadman.py --dry-run
systemd-analyze verify /etc/systemd/system/estate-steward-*.service /etc/systemd/system/estate-steward-*.timer
```

`/opt/estate-steward/live-shadow/SHA256SUMS.map` is generated at install from
the copied files:

```
(cd /opt/estate-steward && { cd live-shadow && sha256sum steward-mode-write.py INSTALL-LIVE-SHADOW.md; \
  cd ../runner && sha256sum launcher.py runner_common.py sender.py runner.json steward-ctl; \
  cd ../collector && sha256sum collector.py collector.json steward_collector/*.py steward_collector/checks/*.py; \
  cd ../digest && sha256sum digest.py common.py records.py scorecard.py baseline.json; \
  cd /etc/systemd/system && sha256sum estate-steward-launcher.* estate-steward-sender.* estate-steward-collector.* estate-steward-digest.*; \
  sha256sum /etc/estate-steward/live.env /usr/local/bin/steward-ctl \
            /home/arch/.hermes/scripts/gateway-deadman.py /home/arch/.hermes/scripts/outside-check.json; } \
  > /opt/estate-steward/live-shadow/SHA256SUMS.map)
(cd /opt/estate-steward/live-shadow && sha256sum -c SHA256SUMS.map)
```

The digest `text` run must print the shadow banner only once the mode line
says active+shadow; at this gate the seed is still propose-only, so it prints
the normal "nothing acted" text — that is the expected output, and it proves
the digest can read every input file as `arch`. If any line of B6 fails, fix
or stop: **do not** write the mode line against unverified parts.

## (c) The mode write — its own step, under the collector's mode lock

One script, one argv, run as the **collector account** (`arch` — the account
that owns `control/` and holds `control/mode.json.lock` in its normal use), so
a concurrent collector demotion and this write serialize on the same flock
`runner_common._ModeLock` uses. It backs the current bytes up **under the
same lock** (the backup is provably the bytes the switch held), then writes
exactly the ADR-0023 line with `updated_by="m1a-live-shadow"`. Never edit
`mode.json` by hand.

```
sudo -u arch env HERMES_KANBAN_HOME=/home/arch/.hermes \
  /usr/bin/python3 /opt/estate-steward/live-shadow/steward-mode-write.py \
  live-shadow --backup-out /home/arch/.hermes/steward/mode.json.pre-m1a
```

Expected tail: `wrote the ADR-0023 live-shadow line (updated_by=m1a-live-shadow)`
and the new line, e.g.
`{"mode": "active", "shadow": true, "paused": false, "demoted": null, "updated_by": "m1a-live-shadow", "updated_at": "<UTC ISO>"}`.
Undo = the restore command in (e) — one line, byte-exact.

## (d) Start and read back

```
systemctl daemon-reload
systemctl enable --now estate-steward-launcher.timer estate-steward-sender.timer \
                   estate-steward-collector.timer estate-steward-digest.timer
```

Reads that must hold (first minute, then again after the top of the hour):

```
systemctl is-active estate-steward-launcher.timer estate-steward-sender.timer \
                  estate-steward-collector.timer estate-steward-digest.timer
sudo -u hermes-steward tail -n1 /home/hermes-steward/.hermes/launcher/launcher-runs.jsonl   # first run recorded (trigger "hourly")
date -d @$(cat /home/arch/.hermes/steward/control/heartbeat-collector)   # age < 120 s
date -d @$(cat /home/arch/.hermes/steward/control/heartbeat-steward)     # fresh after the first launcher run
sudo -u arch cat /home/arch/.hermes/steward/control/mode.json            # the ADR-0023 line, unchanged bytes
sudo -u arch tail -n3 /home/arch/.hermes/steward/control/events.jsonl    # growing
systemctl is-active estate-steward-listener                              # still active — never touched
tail -n4 /home/arch/.hermes/logs/gateway-deadman.log                     # next cron read includes the outside-check verdict
```

Within the first hours: `control/sender.jsonl` gets the digest/notify sends
and, once the steward first wants to touch a card, `steward/out/shadow.jsonl`
gets one would-do line per action while `out/receipts.jsonl` **must not
exist** and the boards must be unchanged (that trio is the shadow contract;
the QA card t_66f06ce5 grades it after 3 days). Pause works from both sides:
`steward-ctl pause` over SSH, `steward pause` on Telegram.

## Known limits (from the runner README @ 553ff7a5f9)

The runner documents its own limits in `ci/estate-steward/runner/README.md`
("## Known limits") at the pinned commit `553ff7a5f9`. All six are repeated
here in plain words so the 3-day shadow read can be done without hiding
anything or digging through the repo. Nothing below is a fault of the
install — these are how the programs behave.

1. **One stray send-error line keeps a "sender failing" clock running.**
   A send the server set aside (HTTP 400) or refused as a duplicate
   (`duplicate_id`) is recorded in `control/sender.jsonl` with `error` and
   **no `accepted_at`**. While such a line is the newest line of that file,
   the collector's sender-failing window counts from it until the next
   accepted send. The consequence, said plainly: one stray send-error line
   can keep the sender-failing window open and feed a demotion trigger or
   the outside-check view. So when a "sender failing" note appears during
   the 3-day read, first check whether a new accepted send landed after it
   (the newest line that *does* have `accepted_at`) before reading meaning
   into the note.
2. **The out/notify dirs are not pruned.** `out/notify/sent/` and
   `rejected/` grow with every send — this part does not prune them.
   Steady dir growth here is expected, not a fault signal.
3. **Daemon attribution.** Check 4 asks a *fresh* Hermes process, not the
   daemon: the launcher relies on having seen the daemon start. So a Hermes
   daemon that someone else starts while one of the launcher's runs is in
   progress would be taken for that run's own daemon.
4. **Check 4 reads two Hermes internals** (`PluginManager._plugins`,
   `hooks_registered`) for the hook names; where they are missing it falls
   back to the public hook count — a weaker check, but one that keeps
   working as Hermes changes.
5. **`daemon_unreadable` means "could not look", not "acted".** A gateway
   process owned by another account cannot be inspected: it is reported
   (`daemon_unreadable`) and does not by itself stop new runs. Said plainly:
   `daemon_unreadable` in the evidence log means the steward could NOT
   inspect that process — it is *not* the steward acting on the gateway.
6. **Not settled (needs an orchestrator ruling): an early-exit run leaves
   its turn behind.** A run that ends before the limit in any way other
   than `ok` leaves its turn in the daemon with the lock free — the next
   run can start while that turn is still alive in the daemon.

## (e) ROLLBACK

Order matters: stop the writes (mode), stop the beats (timers), then remove
the entry point. The listener must stay running throughout — every step below
touches only the new units.

```
# 1. mode line back to the seed bytes, under the same lock (one argv):
sudo -u arch env HERMES_KANBAN_HOME=/home/arch/.hermes \
  /usr/bin/python3 /opt/estate-steward/live-shadow/steward-mode-write.py \
  restore --from /home/arch/.hermes/steward/mode.json.pre-m1a
#    prints "restored the seed line byte-exact" — verify:
sudo -u arch sha256sum /home/arch/.hermes/steward/control/mode.json    # == the P2 value

# 2. the beats:
systemctl disable --now estate-steward-launcher.timer estate-steward-sender.timer \
                      estate-steward-collector.timer estate-steward-digest.timer
systemctl stop estate-steward-launcher.service estate-steward-sender.service \
               estate-steward-collector.service estate-steward-digest.service || true

# 3. the entry point:
rm /usr/local/bin/steward-ctl

# 4. the outside check (its alarms would otherwise fire on the now-still
#    heartbeats): bytes back first, wiring second.
cp -p /root/gateway-deadman.py.bak-m1a /home/arch/.hermes/scripts/gateway-deadman.py
sha256sum /home/arch/.hermes/scripts/gateway-deadman.py              # == 2d6f917e…
rm /home/arch/.hermes/scripts/outside-check.json

# 5. optional (operator's word): close the traversal again —
#    chmod 700 /home/arch/.hermes; chgrp hermes-steward /home/hermes-steward; chmod 750 /home/hermes-steward
#    The /opt/estate-steward trees and unit files stay in place (root-owned,
#    inert; re-install converges). control/ notes and shadow.jsonl stay: they
#    are the evidence that was collected.

# 6. proof the listener survived (it was never part of this package):
systemctl is-active estate-steward-listener                            # active
sha256sum /opt/estate-steward/runner/listener.py                       # == 77e9d039…
```

`control/heartbeat-steward`, the hjobs link and the mode backup stay (they are
inert and they are the receipts). Full removal of the account/home is the
LIVE-STEPS-AND-ROLLBACK "full removal" path and only on the operator's word.
