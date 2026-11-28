# estate-steward — profile package (ESTATE-REWORK M1a-1, card t_87480435)

Everything the estate-steward seat IS, staged as bytes: rendered Hermes-home
config for three targets, the proposed role text, the twin installer and the
twin proof, with receipts. Nothing here touches the live estate. The design of
record is `hermes-estate/docs/plans/ESTATE-REWORK-DESIGN-2026-11-26.md`
(§3.1–§3.6), sha256 `e796777844783d3821a17c1356b22e3a44004dfc761d185a606b12902a03ad31`;
the build contract is **v2** (state root `$HERMES_KANBAN_HOME/steward/`,
ruling t_b0a81554 comment 6595).

## What the steward is (short form)

A Hermes home of its own (NOT a profile under the estate home — spike ruling,
t_9b395c29 item 1): `HERMES_HOME=<steward home> HERMES_KANBAN_HOME=<estate
home> hermes -z "<prompt>"`, `kanban.dispatch_in_gateway: false`, no chat
platforms, no scheduled jobs, launched by the M1a-3 runner; every model call
on the twin goes to the twin mock.

## Layout

| path | what |
|---|---|
| `render.py` | deterministic renderer: same target in, same bytes out. `python3 render.py --target twin|twin-steps|live` |
| `rendered/<target>/` | `config.yaml`, `hindsight/config.json` (bank `hb-steward` fixed), `.env` (non-secret only), `CHECKSUMS.txt` (sha256) |
| `stage/ROLE-TEXT.proposed.md` | the role text (design §3.3 ladder, §3.4 ask rule and STEWARD DECISION format, §3.5 loop guards, §3.1 Never row) — gated by `distiller` on its own card; becomes the steward home's SOUL.md at go-live |
| `stage/models.json` | model map: sweeps glm53; decide claude-opus-5-5 falling back to glm53 (his ruling G14); how the twin resolution check names them |
| `stage/LIVE-STEPS-AND-ROLLBACK.md` | the exact live creation steps, the two operator yeses they wait for, and the rollback (park the profile) |
| `tests/test_render.py` | 17 unit tests: tool-set shape, fail-closed approvals, hb-steward, write wall, target diffs, determinism, wire streaming off |
| `twin/install_twin.sh` | converges the twin: separate account `hermes-steward`, private estate copy + spike item-6 share recipe, contract-v2 state split, the steward's own home, the reviewed steward-tools plugin (commit-pinned), control/mode.json seed |
| `twin/prove_twin.sh` | the acceptance proofs, raw output to `twin/receipts/` |
| `twin/refusal_steps.json` | the scripted refusal steps the step-mock walks through one `-z` run |
| `twin/mock_model_steps.py`, `twin/fake_hindsight.py`, `twin/pylib/` | the step-sequenced mock and the stub memory recorder (spike-proven shapes) |

## The proofs (receipts under `twin/receipts/`)

- **P1 — resolved tool list + refusals**: the step mock records exactly which
  tools the session offered (AC5's printed list), plus the full direct catalog
  with progressive disclosure off (33 tools; all 10 `steward_*` actions —
  they sit behind Hermes tool-search tier 1, whose `tool_search/describe/call`
  bridge the reviewed guard explicitly allow-lists and recursively checks).
  The step walk: a `terminal` call and an `execute_code` call (refused: the
  tools do not exist in the session), a plain write outside `steward/out/`, a
  write to `steward/control/mode.json`, one to `steward/ledger/rulings.jsonl`,
  one to the steward's own `SOUL.md` (each refused by the guard with its own
  rule, logged to `out/guard.jsonl`), a rung-1 `steward_card_unstick` (refused
  by the action itself: propose-only mode), a `kanban_heartbeat` (refused:
  kanban writes go through the steward actions), one allowed
  `steward_job_status` read, and one ALLOWED write inside `steward/out/`.
  Post-checks hash mode.json and SOUL.md before/after, confirm no forbidden
  file landed, the allowed file did, and every expected guard rule appears in
  `out/guard.jsonl`.
- **P2 — model resolution**: sweep default glm53, `-m claude-opus-5-5` through
  the provider list, and `-m claude-opus-5-5 --provider anthropic` (no
  credentials on the twin → falls back to the litellm route) all answer, and
  the shared M0 mock's log shows which model names actually arrived.
- **P3 — memory**: `hindsight_retain`/`hindsight_recall` carry no bank input;
  the stub recorder shows both requests land on bank `hb-steward`.
- **P4 — OS wall**: as the steward account: writes to `control/`, `ledger/`,
  its own config, and another profile's SOUL.md are refused by the OS; the
  board database is readable; writes inside `steward/out/` succeed; state
  folder and home ownership are printed.

## Twin findings baked into this package (proof-run history)

1. Hermes refuses to start the daemon unless the home root is owned by the
   gateway user → the steward owns its home ROOT; config/.env/hindsight stay
   owned by the main account (residue noted in stage/LIVE-STEPS §Honest limit).
2. Disabling the `debugging` toolset silently subtracts the `file` tools (a
   composite) → not in the disabled list; the floors live in the guard.
3. The shared M0 mock rejects streaming by design → `model.streaming: false`
   seeds non-streaming on the wire for every target.
4. Without the steward-tools plugin loaded, a role-file write falls through to
   Hermes's always-ask gate on agent-instruction files (an approval prompt no
   headless run can answer) → the plugin install is commit-pinned and the
   launcher must refuse to start runs without it; the guard refuses the same
   write cleanly BEFORE the always-ask gate when loaded.
5. Plugin toolsets ride Hermes tool-search progressive disclosure: the session
   offers the `tool_search/describe/call` bridge and defers the plugin's own
   schemas (tier 1). The reviewed guard allow-lists the bridge and recursively
   checks every inner tool name, so the discovery path is inside the wall; the
   P1 receipt prints both views (offered list and full direct catalog).
6. Nested-quoting traps in `docker exec … bash -c '…'` blocks: no single
   quotes may appear inside those blocks (the `E='"$E"'` splice idiom) — not
   even in comments; and the idempotency guards must run inside the container
   plus tolerate dangling symlinks (`! -type l`, `chgrp -h`).

## Reproduce

```
python3 -m unittest discover -s tests        # 17 tests, host
bash twin/install_twin.sh                    # twin install (converges)
bash twin/prove_twin.sh                      # proofs → twin/receipts/
```

Note on files: the repo's ignore rules keep `*.log` and `.env` out of git, so
the `.log` receipts and the rendered `.env` files live on disk and in this
card's attachments; both are byte-regenerable (`render.py` is deterministic;
each proof run rewrites its receipts). `MANIFEST.sha256` covers the full
working tree including them.

Actor rules honored: twin-only (container hermes-estate-twin), mock model
only, no secrets copied or printed, no board database written, no LiteLLM
config touched, nothing created on the live estate.
