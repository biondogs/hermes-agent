> Status: plan of record (card t_c2cdd571, kanban-board-architect, 2026-11-28). Build routed to the software-co board (intake card t_9867124f, §6). Companion docs: `docs/STANDING-CONTAINERS-PATTERN.md` §2(e), `docs/CI-CONTAINERS-GUIDANCE.md` §3 + §5c.
> Operator direction, 2026-11-28, live Telegram chat with default (verbatim): "Yes and all of this should really be built and tested on the estate twin dev container".

# Twin drill rig: gateway and worker restart drills move into the estate twin

## Plain-language summary (for the operator)

- Restart drills (stop or restart a test Hermes gateway while a test card is
  running, then check the worker survived) move off ga01's host and into a
  new drill container that sits next to the estate twin.
- The drill container runs its own real `systemd`, so a restart inside it
  kills and keeps processes exactly the way the live gateway's unit does. That
  is the one thing the current twin cannot do, and the reason drills went to
  the host.
- Once it is built, drills need no host drill units, no one-time restart
  scripts and no go-ahead from you per drill. Nothing in the approval rules
  changes: the drill gateway is test equipment inside an isolated container,
  not the estate's gateway.
- Still yours, unchanged: landing the change on the live gateway (one graceful
  restart at an update window), and tonight's already-approved re-drill #3 on
  the host, which runs as planned.

## 1. Why the current twin cannot run the drill

| Fact (checked 2026-11-28) | Consequence |
|---|---|
| `hermes-estate-twin` PID 1 is `sleep infinity` (`/proc/1/comm` = `sleep`); no systemd, no user manager, no `systemctl`, no `ps` | No real unit, no cgroup, no `KillMode=mixed`, no `systemd-run --user` scopes (hjob). |
| In-twin drills r20 to r32 emulated the unit stop with an `INVOCATION_ID` + `PATH` shim | Reviewers would not accept a shim as proof that a real cgroup kill spares the worker (the v4 twin review was overturned for exactly this), so the forced restart went to the host unit `hermes-gateway-drill-3f`. |
| Twin interpreter Python 3.13.5; live gateway Python 3.14.7 | Version gap in every twin run today. |
| Live host: Ubuntu 24.04.5, systemd 255 (255.4-1ubuntu8.19), cgroup v2; Docker 29.10.0, cgroup driver systemd | A drill image on `ubuntu:24.04` gets the same systemd as the host. |
| Host drill today: transient unit `hermes-gateway-drill-3f.service` (`KillMode=mixed`, `TimeoutStopSec=330`) + host mock model `hjob-t_5bafbcff-mock-drill-3f` + `/tmp/hermes-drill-3f*`; restart only via one-time ROOT scripts on a per-run operator GO, because the 28-glob gateway deny list (`systemctl* restart *gateway*`) blocks every seat | Each drill costs a fleet-change card, a script, a revert card and an operator prompt. |

## 2. What the rig needs to reproduce the forced-restart drill faithfully

R1. **A separate standing container** `hermes-estate-twin-drill`, a compose
service in `ci/hermes-estate-twin/` on the existing `internal: true` network
with `mock-model` and `fake-telegram`. The standing twin is not changed (its
PID 1 stays `sleep`; it keeps serving tests). Bringing the drill service up
must not recreate or restart the twin or the mock containers.

R2. **Image**: `FROM ubuntu:24.04` pinned by digest (host OS, so systemd 255
matches the host), plus `systemd`, `dbus-user-session`, `procps`; Python
3.14.7 baked at build time (the live interpreter's version; the network
exists only at build), the twin runtime requirements. No estate data in
layers.

R3. **systemd as PID 1** (`/sbin/init`, stop signal `SIGRTMIN+3`), its own
cgroup namespace (`cgroupns: private`), tmpfs `/run` and `/run/lock`. A
`hermes` user with linger on, so a real `systemd --user` manager and user
D-Bus run inside: `systemctl --user` and `systemd-run --user` (hjob) behave
as on the host. **Feasibility spike first.** Not allowed without the
operator's own words: `privileged: true`, a bind mount of the host's
`/sys/fs/cgroup`, `/run/user/*`, the host D-Bus, or anything under
`/home/arch`. If systemd will not boot without one of them, stop and block
`needs_input` with a DECISION-SUMMARY (that is a host-security choice).

R4. **Gateway unit rendered from the live unit.** Read
`~/.config/systemd/user/hermes-gateway.service` read-only and substitute only
paths (HERMES_HOME, interpreter and checkout in `ExecStart`/`ExecStop`/
`ExecStopPost`, `WorkingDirectory`, `PATH`, `LD_LIBRARY_PATH`). Every other
line stays byte-identical: `KillMode=mixed`, `KillSignal=SIGTERM`,
`TimeoutStopSec=330`, `Restart=always`, `RestartSec=5`,
`RestartForceExitStatus=75`, `SuccessExitStatus=75`,
`RestartPreventExitStatus=78`, `ExecStop=… gateway.systemd_stop_mark`,
`ExecStopPost=… gateway.cgroup_cleanup`, `HERMES_SUPERVISED_CHILD=1`. The
render script asserts this and the receipt carries the live unit's sha256,
the rendered unit's sha256 and the substitution diff.

R5. **hjob inside the rig**: the estate's `scripts/hjob` (from the scrubbed
twin-root sync), path-rewritten for the throwaway home, so worker jobs land
in real transient `systemd --user` units and scopes, as on the host.

R6. **One throwaway world per drill, built inside the standing container**:
`drill-up --ref <rev>` builds an isolated checkout of the ref (the
`twin-clone-test` method: twin object store plus a pack of what it lacks),
creates a fresh HERMES_HOME under `/var/lib/drill/<run>` with one drill
worker profile on `mock-model` and its own kanban board DB, installs the
rendered unit, starts the gateway (the dispatcher runs in-process), and
creates the throwaway card with the in-container `hermes kanban` CLI. A
`mock-model` fixture keeps the worker mid-turn, with one child job launched
through hjob, past the restart moment. Every drill step is a `docker exec`
into the standing container: no per-drill `compose up`, `down`, `restart` or
container restart.

R7. **Restart paths, one command each**: `drill-restart --path`
`forced` (`systemctl --user restart hermes-gateway`, the operator-style bar),
`stop-start` (`systemctl --user stop` then `start`), `usr1` (the SIGUSR1 the
graceful-bounce script sends) and `crash` (SIGKILL of the gateway main PID
only; `Restart=always` brings it back).

R8. **Verdict from what the system under test produced, never from the
driver's own measurements**: kanban events (run id unchanged, no `crashed`
or `reclaimed`, successor adopted the worker), worker PID alive before and
after, `/proc/<pid>/cgroup` of every process in the card's tree before and
after, gateway main PID changed, restart wall time from the journal. Receipt
header `=== DRILL-RECEIPT v1 ===`: image digest, ref sha, live unit sha,
rendered unit sha, systemd version, Python version, hostname, twin sync
stamp, restart path, UTC start and end.

R9. **The rig must be able to fail**: a self-test (a process left in the
gateway unit's cgroup dies on `forced`; a process in an hjob scope survives)
and a discriminator run, RED at a known-bad ref (`a7b7f72cb1`, the round-30
RED) and GREEN at the current durable-workers tip. A rig that cannot show RED
is not READY.

R10. **Teardown per drill**: `drill-down <run>` stops the throwaway units and
removes `/var/lib/drill/<run>` inside the container. The container itself
stays up (standing); no timer is needed because every drill home is built
fresh from the read-only twin-root.

R11. **Where it lives**: `ci/hermes-estate-twin/drill/` (Dockerfile.drill,
render-unit, drill-up, drill-restart, drill-verify, drill-down, README,
tests, STATUS.md), committed to software-co master: containers are repo
artifacts, not host pets.

## 3. Gaps against the host drill, stated plainly

1. **Nested under Docker, with resource caps.** The rig's systemd runs inside
   Docker's cgroup with its own CPU and memory caps; the host gateway has the
   whole machine. Restart mechanics are the same kernel and the same systemd
   version; wall times are indicative, not the host's.
2. **Mock model and fake Telegram.** The drill proves restart mechanics, not
   real model latency or Telegram reconnect behaviour.
3. **One drill profile and one throwaway board, not 68 profiles and 7 boards.**
   No load effects (read-pool saturation, dispatcher fan-out at fleet size).
4. **Not the live user manager.** No interaction with live hjob units, the
   host's logind session, or the live gateway's stop hooks acting on real host
   scopes. That last mile stays where it is today: the apply card lands the
   change with one graceful restart at an update window and proves it live.
5. **The spike may fail.** If systemd needs privileged mode or a host cgroup
   mount, the rig waits on an operator decision; until then, no new host
   drills are staged (re-drill #3 is unaffected).
6. **Python and systemd now match the host by construction** (3.14.7, 255),
   which today's twin does not; the receipt proves it on every run.

## 4. Approvals: what changes and what does not

- **Drills inside the drill container: no per-drill operator go-ahead, no
  ROOT restart scripts, no host drill units.** Basis: existing rules. The
  gateway bounce law and its deny list govern the estate's gateway and host
  units; a gateway inside the isolated container is test equipment, and
  in-twin gateway stops already ran without go-aheads in rounds 20 to 32.
  Nothing is worked around: a read-only probe through the live approval
  detector shows the deny list does not match
  `docker exec hermes-estate-twin-drill systemctl --user restart hermes-gateway`
  (it still matches `systemctl --user restart hermes-gateway-drill-3f`), and
  the rig cannot reach the live gateway (internal network, no host mounts).
  No approval configuration changes.
- **One-time, possibly**: building the image and starting the container. If
  the building seat's safety check refuses a compose verb, the exact one-liner
  goes to the operator once (the throwaway-instance rule in the
  `ci-standing-containers` skill); never routed around.
- **Unchanged**: landing on the live estate (apply card, one graceful restart,
  his landing decision as today); re-drill #3 on t_f02acd1a (operator GO
  2026-11-28, runs on the host as approved); retiring the host drill units
  happens only after re-drill #3 closes and stopping that unit stays behind
  the deny list (the operator's one action, or a one-time script on his word).

## 5. Durable-workers cards from here

| Card | What happens |
|---|---|
| t_f02acd1a re-drill #3 (host, GO'd) | Untouched; runs as approved. |
| t_97e760ba revert of the v5 one-time script | Untouched; runs after re-drill #3. |
| t_8296e70b host READY restage (todo, child of re-drill #3) | Superseded: a duplicate of done t_20e3feae; any later restage goes to the rig. software-co butler decides archive. |
| t_506ca319 apply | Any further pre-landing drill (re-drill #4 or a later version) names the rig as its PROOF-BAR target; the live-landing proof stays on this card. |
| Any new durable-workers drill card | PROOF-BAR: `drill-restart --path forced` in `hermes-estate-twin-drill` at ref <sha>; result read from the DRILL-RECEIPT. |

## 6. Routing

- Build: one intake card on software-co, **t_9867124f**, to `sw-pm` (owns
  intake and triage),
  which decomposes: spike, build, self-test and discriminator, independent
  review, docs, and the host-rig retirement card (gated on re-drill #3 and on
  the rig review).
- Doctrine text updated by this card: `docs/STANDING-CONTAINERS-PATTERN.md`
  §2(e), `docs/CI-CONTAINERS-GUIDANCE.md` §3 (row) + §5c, skill
  `ci-standing-containers` (section "Gateway and worker restart drills").
  How-to and routing wording only; no rule, approval or gate text.
