# Live install: the operator listener (DM answer path) — APPLIED 2026-11-30

STATUS: applied under OPERATOR GO (verbatim "Go install it now", 2026-11-30,
relayed by swco-butler on t_9a198935). Landing path chosen: the durable
`/opt/estate-steward/runner` (root:arch 644; listener.py sha256
77e9d039751ad2e7… = reviewed bytes) — NOT a worktree pin. Unit
`estate-steward-listener.service` installed, enabled, active since 16:35:08 ET;
runtime.env 0600 root:arch (3 lines: HERMES_KANBAN_HOME,
STEWARD_OPERATOR_CHAT_ID=8158007517, STEWARD_BOT_TOKEN copied by root, never
echoed). Live round-trip proven same minute: operator DMs answered, Telegram
message_ids 5 and 7, pending_update_count 0; receipts comment 7277 on
t_9a198935. The steps below are the runbook as executed (root steps; the
session guard blocked direct tee/install-into-/etc shapes, so they ran via
staged receipted root scripts). DB-wall live apply (setgid estate on all board
dirs, DB/WAL/SHM/locks 664 arch:estate, home wall kept at 700) preceded it the
same minute — rollback for both is on that card.

Why (t_9a198935, operator report 2026-11-30): the steward bot answered nothing
because **nothing ever polled it**. Receipts: `getWebhookInfo` shows
`url: ""`, `pending_update_count: 1` — the operator's DM (chat
`8158007517`, private, 2026-11-30 15:22:50 ET) is still sitting unread in
Telegram's queue. M1a deliberately shipped WITHOUT the timer/listener
(go-live receipt on t_5c421f1e: "M1a has no timer/listener yet, so park is
no-op"), and the chat allowlist was deliberately not provisioned ("provision
only what M1b needs"). This is a deploy gap, not a code defect; the code fix
(honest mode-aware ack, `runner/listener.py`, test
`tests/test_listener_honest_ack.py`) is on this branch.

## What the listener does with a task DM once installed
- his text is saved to `steward/control/notes.jsonl`;
- while `mode.json` says propose-only/shadow (live right now), the honest ack
  replies within ~2 s: "noted and saved: the steward is mode propose-only,
  shadow — it records this and changes nothing; acting needs the operator's
  yes."
- **nothing acts on tasks in propose-only + shadow.** Action-taking is rung 1
  (design M1b), gated on the operator's explicit yes; that gate is NOT
  provisioned (mode.json is the go-live seed).

## Steps (root; GO received and executed 2026-11-30 — kept as the re-apply/repair runbook)
1. Install the reviewed runner code durably first:
   `sudo install -d -m 755 -o root -g arch /opt/estate-steward/runner &&
    sudo install -m 644 -o root -g arch ci/estate-steward/runner/*.py /opt/estate-steward/runner/`
   (landing path chosen at apply time; verify sha256 of listener.py against the
   reviewed bytes). Then copy the unit, fixing the path:
   `sed "s#__RUNNER_DIR__#/opt/estate-steward/runner#" \
     ci/estate-steward/runner/systemd/live/estate-steward-listener.service \
     | sudo tee /etc/systemd/system/estate-steward-listener.service`
2. Runtime env (mode 0600, root:arch — contains the bot token value):
   ```
   sudo sh -c 'umask 077; { echo HERMES_KANBAN_HOME=/home/arch/.hermes
                        echo STEWARD_OPERATOR_CHAT_ID=8158007517
                        sed -n "s/^STEWARD_TELEGRAM_BOT_TOKEN=/STEWARD_BOT_TOKEN=/p" /home/arch/.hermes/secrets/steward-telegram.env; } \
                > /home/arch/.hermes/steward/runtime.env'
   ```
3. **DB-wall precondition** (do NOT skip): before anything running as
   `hermes-steward` may open a board DB again, run
   `ci/estate-steward/shared/db-share-recipe.sh /home/arch/.hermes` as arch and
   keep the current wall (`/home/arch/.hermes` mode 700) until it passes
   `--check`. The listener itself opens no board DB (it talks Telegram ↔
   control/), so the listener install alone does not require un-walling.
4. `sudo systemctl daemon-reload && sudo systemctl enable --now estate-steward-listener`
5. Smoke: send one DM from the operator chat; expect the honest ack within a
   poll (~2 s); verify `control/notes.jsonl` gained one line; then send the
   queued message through the receipt of this card.

Rollback: `sudo systemctl disable --now estate-steward-listener` and remove the
unit + runtime.env.
