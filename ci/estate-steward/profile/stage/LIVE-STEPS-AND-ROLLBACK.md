# Estate steward — live creation steps + rollback (M1a-1 staged package)

STAGED, NOT APPLIED. Nothing in this package has touched the live estate. The
steps below are what the go-live card (a later, separate card) executes, and
the two operator yeses it must collect first. Source of truth for the shape:
ESTATE-REWORK-DESIGN-2026-11-26.md §3.1/§3.6 (design sha256
e796777844783d3821a17c1356b22e3a44004dfc761d185a606b12902a03ad31) and the
contract-v2 state-root ruling (t_b0a81554, comment 6595).

## Operator yeses the go-live step must ask (never this card)

1. **The steward's bot** — he creates it himself with BotFather (~2 minutes,
   his account). The token is handed to the sender/listener provisioning
   (M1a-3), never stored in this package or in git.
2. **The separate operating-system account** — needs root. Per the spike
   (t_9b395c29 item 6) it is viable under four share conditions, applied in
   step 3 below.

## Preconditions

- QA card t_c2870d63 verdict PASS on the assembled steward.
- reviewed parts present: steward-tools + guard plugin at commit
  `fa7f8169c75559dbcc3b1ed389f369e264835b5c` (branch estate-steward/tools),
  collector (M1a-2), launcher/sender/listener/steward-ctl (M1a-3), ledger
  builder (M1a-5), outside check (M1a-6), digest (M1a-7).
- the role text is the distiller-gated text (the gate card's approved bytes,
  stage/ROLE-TEXT.proposed.md at the gate card's sign-off), installed as the
  SOUL.md of the steward home at step 4d.

## Exact steps

1. **Account (root).** `groupadd --system estate` (if absent);
   `useradd -m -s /bin/bash hermes-steward`; `usermod -aG estate arch`;
   `usermod -aG estate hermes-steward`. The account gets NO docker group,
   NO sudo. Mirrors install_twin.sh §1.
2. **State root (the estate home; the collector account owns it).**
   `install -d -o arch -g estate /home/arch/.hermes/steward{,/out,/control,/ledger}`;
   `chmod 2770 .../steward/out` (steward-writable via the estate group);
   `chmod 0750 .../steward/control .../steward/ledger` (NOT writable by the
   steward: the OS wall of design §3.6 — with the separate account this is a
   wall, not just guard refusal). Ownership lines are proven in twin receipt
   `twin/receipts/p4-os-wall.log`.
3. **Share recipe (arch).** The four spike conditions, mirrored from
   install_twin.sh §3: strip group write everywhere EXCEPT the board
   databases (and re-strip after Hermes creates new 0600/0700 files — a
   re-run before first live sweep); group read on what the steward must read;
   `.env`, `auth*.json` and `secrets/` lose group read; board changes keep
   going only through the kanban command line (tool-set fact, not a
   permission). **DB-wall law (t_9a198935, incident 2026-11-28 14:12 ET —
   replaces the old "top folder group-writable with the sticky bit"
   wording):** every directory containing a board DB must be
   `chgrp estate; chmod g+rwx,g+s,g-t` (SETGID into the shared group, never
   sticky), existing `kanban.db`/`-wal`/`-shm` must be `chgrp estate;
   chmod g+w`, and every process opening a board DB as the steward account
   must run with umask 002 (the launcher and collector set it; the units
   carry `UMask=0002`; a manual `hermes -z` as hermes-steward must
   `umask 002` first). One steward read at umask 022 in a non-setgid dir
   strands `-wal`/`-shm` owned `hermes-steward:hermes-steward 0644` and the
   primary user loses that whole board (WAL mode requires every opener to
   write those files) — this is exactly what froze dispatch for ~1.5 h.
   Apply and verify with `ci/estate-steward/shared/db-share-recipe.sh
   /home/arch/.hermes` (idempotent; `--check` for drift). The RED/GREEN
   proof runs in the twin as part of `make test`
   (`ci/hermes-estate-twin/tests/test_cross_user_dbwall.sh`); re-run it
   whenever this step changes. **Un-wall precondition:** while the estate
   home is walled from the steward (mode 700), no steward process may reach
   a board DB; before widening it back for any activity that reads boards,
   the recipe must be applied AND `--check` must pass first.
4. **Steward home `/home/hermes-steward/.hermes` (a home of its own — NOT a
   profile under `/home/arch/.hermes/profiles/`; spike ruling).**
   - a. `config.yaml`, `hindsight/config.json`, `.env` from
     `rendered/live/` (sha256 in `rendered/live/CHECKSUMS.txt`). The go-live
     step substitutes the four `${STEWARD_LITELLM_API}`, `${STEWARD_LITELLM_KEY}`,
     `${STEWARD_HINDSIGHT_API}`, `${STEWARD_HINDSIGHT_KEY}` placeholders from
     the secret store (vw-get; skill secret-provisioning-no-leak: value in a
     file read in place, never on a command line, in a card or in git).
     File ownership mirrors the twin: config 0644 arch:estate, .env 0640,
     hindsight/ 0750 — readable by the steward, EDITABLE by no steward tool
     (write wall + guard + OS group wall).
   - b. plugins: `hindsight` copied from the estate's plugins dir;
     `steward-tools` from the reviewed commit named above (the guard's
     pre_tool_call is the tool-level wall; the launcher refuses to start a
     run when it is not loaded — design §7 spike item 2 fallback).
   - c. home root `chown hermes-steward:estate; chmod 2750` — Hermes refuses
     to start the daemon otherwise (twin finding, proof run 1).
   - d. SOUL.md: the distiller-gated role text (2 above), installed by the
     go-live step (writing an agent-instruction file is approval-gated, so
     this is a human/agent-step with the operator's yes, not part of any
     steward run).
5. **Bank.** Create `hb-steward` on the live Hindsight (bank creation is a
   routine addition; a bank DELETE stays rung 3, G-13). The home's
   hindsight/config.json already pins bank `hb-steward` (fixed-bank-per-home;
   per-run selection was disproven — spike item 4).
6. **Control seed (collector account).**
   `control/mode.json` = `{"mode":"propose-only","shadow":true,"paused":false,
   "demoted":null,"updated_by":"go-live","updated_at":"<UTC ISO>"}` — the
   steward starts watch-only; going to rung 1 is the operator's later yes
   (design M1a "What goes active", "Operator approves").
7. **Run mode.** `HERMES_HOME=/home/hermes-steward/.hermes
   HERMES_KANBAN_HOME=/home/arch/.hermes hermes -z "<prompt>"
   ` with `kanban.dispatch_in_gateway: false`, no chat platforms, no
   scheduled jobs (spike ruling; already in the rendered config). The
   launcher (M1a-3) owns the timer, the lock and the 15-minute kill.
   A MANUAL run as hermes-steward must start with `umask 002` (DB-wall
   law, step 3 / t_9a198935: the run's kanban tool opens the DEFAULT board
   — `<HERMES_KANBAN_HOME>/kanban.db` — at the least; a board-less kanban
   open resolves there, which is why the 2026-11-28 diagnostic run stranded
   the MAIN board specifically).
8. **Smoke (go-live card).** One probe `-z` run asking for a plain reply;
   then the failed-sender → propose-only check of M1a-3; then the first
   shadow sweep. Live-only checks from the design (real Telegram delivery,
   pause by each route, replayed blocked cards, the live planted idle card)
   belong to the qa/go-live cards, not this package.

## Rollback (park the profile)

Park = stop routing work to a seat while keeping its configuration, role text
and memory (design §0). The steward receives no routed cards (nothing routes
to it; it only runs from its own launcher), so parking is:

1. Stop and disable the steward timer and listener units (M1a-3 names them):
   `systemctl disable --now <timer> <listener>`. Nothing else schedules it.
2. Leave the home, bank, state folder and account in place (the collector's
   event files keep aging out; nothing reads them — harmless).
3. The old watchers are still running throughout M1a, so nothing is lost
   (design M1a rollback row). Rehearsed on the twin by the QA card
   (t_c2870d63 AC5).

Full removal (only on the operator's word): remove the two launcher units,
`rm -rf /home/hermes-steward/.hermes`, `userdel hermes-steward`, re-strip the
group-write share on the board databases, and — rung 3, his yes alone —
delete bank `hb-steward`. No board, profile or config of the live estate is
otherwise touched by this package.

## Honest limit (design §3.6, written into the handoff)

Account mode: **separate** (spike item 6 viable; the four share conditions are
the price). With the separate account, `steward/control`, `steward/ledger`,
the non-AI programs and the steward's own config are NOT writable by the
steward at all — an OS wall. The one residue the twin surfaced: Hermes
requires the steward's HOME ROOT to be owned by the steward account itself,
so a hypothetical shell could unlink home-root files (config, .env); there is
no tool route to it (no terminal, no code execution, write wall, guard), the
write tools hard-refuse those paths, and the always-ask gate on
agent-instruction files (SOUL.md anywhere) parks such writes even without the
plugin. That residue is refuse-and-detect by design (§3.6), and disappears in
the M5 container, where the home is mounted read-only.
