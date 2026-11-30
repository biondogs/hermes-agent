# ADR-0022: Anthropic OAuth pool — the pre-request refresh keeps the bound entry (carry upstream PR #150990)

- Status: Accepted (architect), pending twin proof + review + apply
- Date: 2026-11-29
- Card: software-co t_031f5689 (filed by default on the operator's live-chat instruction, 2026-11-29)
- Decider: sw-architect
- Upstream: NousResearch/hermes-agent issue #118379 (open), PR #150990 (open, maintainer teknium1, head `0b59cd493990a88524060707cf01d4a8cf8ec850`)

## Context

On 2026-11-29 at 15:52 EST the live gateway's Telegram session (`20261127_101831_3b182185`, model
`claude-opus-5-5`, provider `anthropic`) printed "Model fallback … HTTP 401: OAuth access token has
expired" and ran one turn on local `glm53`. Both Claude logins were valid at that moment.

Log sequence (`~/.hermes/logs/agent.log`):

```
15:52:09 401 "OAuth access token has expired"
15:52:09 Credential auth failure — refreshed pool entry 85add6
15:52:10 401 (again)          15:52:10 refreshed pool entry 85add6
15:52:11 401 (again)          15:52:11 persists after 2 refreshes for pool entry 85add6 → fallback
15:52:12 Fallback activated: claude-opus-5-5 → glm53 (litellm)
15:56:42 401 → refreshed pool entry fb9118 → recovered (all later calls are opus)
```

### Mechanism (code reading at estate tip `a8b44b8dd6`, identical on upstream main `4b8866474c`)

1. Before every native Anthropic request, `ClientLifecycleMixin._create_request_anthropic_client`
   (agent/client_lifecycle.py:517) calls `_try_refresh_anthropic_client_credentials` (:844).
2. That helper calls the global `resolve_anthropic_token(model=self.model)`
   (agent/anthropic_credentials.py:700). With no `ANTHROPIC_*` env vars it returns
   `_resolve_anthropic_pool_token()` (:651): the access token of the **first available pool
   row**, enumerated from disk with `clear_expired=False, refresh=False`. There is no expiry check
   and no knowledge of which entry the agent is bound to. A row benched for this model is skipped.
3. If that token differs from the current one, the helper rebuilds the client with it and moves
   `_anthropic_api_key` and `api_key` to it. `_credential_pool_entry_id` stays on the **bound** entry.
4. On the resulting 401, `recover_with_credential_pool` → `recover_auth_failure`
   (agent/credential_auth_recovery.py) refreshes the entry named by `_credential_pool_entry_id`
   (`try_refresh_matching` looks up the id first). The refresh POST succeeds and `_swap_credential`
   installs the new token. Then step 1 on the retry puts the first row's dead token straight back.
   After two refreshes the cap (`_MAX_AUTH_REFRESH_ATTEMPTS = 2`) declares the login unrecoverable
   and the fallback chain fires.

### Why the first row's token was dead: it expired while benched

- `fb9118` (priority 0, `anthropic-oauth-2`, `manual:hermes_pkce`) carried a `claude-opus-5-5` model
  cooldown until **2026-11-29 13:59:59 EST** (auth.json `model_cooldowns`). The gateway session was
  bound to `85add6` (priority 1). While fb9118 was benched for opus, the resolver skipped it.
  Nothing held fb9118, so nothing refreshed it (Anthropic access tokens live 8 h and are renewed
  only by the holder's proactive or 401 path). Its token expired during the cooldown.
- The last gateway opus call before the cooldown lifted was at 13:07. The first one after was at
  15:52:03, and it was a 401. From that moment the resolver handed fb9118's expired token to the
  wire, and the 401 recovery kept refreshing 85add6.
- At 15:56:42 the restored session re-selected fb9118 itself. The 401 recovery then refreshed
  fb9118, the resolver's first row became fresh, and the session recovered.
- Corroboration: on 2026-11-28 21:51:49 the same session got a 401 on 85add6, refreshed it and
  recovered at once, because fb9118 was benched and the resolver therefore returned 85add6's fresh
  row. Between 07:42 and 13:07 on 11-29 the gateway's opus calls all succeeded on the 85add6 row as
  read from disk (rotated at 07:37 by g01-butler, a separate process). The gateway's own in-memory
  85add6 pair was by then a spent chain, which shows the wire key came from disk, not from the bound
  entry.

### Hypotheses named on the card

- *Stale in-memory token after refresh*: refined. The swap did rebuild the client with the new
  token; the per-request hook replaced it with another row's token before the request left.
- *Cross-process refresh-token rotation race (gateway vs TUI/CLI)*: refuted as the cause. Every
  refresh POST succeeded (each moved the on-disk expiry; 85add6 now expires 04:52:11Z = 15:52:11 EST
  + 8 h). The real cross-process rotation in the record (g01-butler, 07:37) was adopted harmlessly by
  the in-lock re-sync in `CredentialPool._refresh_entry`.

Upstream has the same diagnosis: issue #118379 (429 shape), with comments reporting the 401 shape
(moomooskycow, 2026-09-29) and this exact "expired on the bench" shape (visa360-org, 2026-10-14).

## Decision

Carry upstream PR **#150990** as one LOCAL HOTFIX on the estate stack. Do not write our own fix.

PR #150990 (three commits: `e0e7ce45a5`, `103875e1a0`, `0b59cd4939`; merge base `2281116525`):
- `_try_refresh_anthropic_client_credentials`: when the agent has an `anthropic` credential pool,
  the helper calls the new `_refresh_bound_anthropic_pool_entry(pool)` and never the global
  resolver. The binding is `api_key` (via `entry_id_for_api_key`), else `_credential_pool_entry_id`.
- `CredentialPool.try_refresh_matching(..., force=False)`: returns the bound entry unchanged unless
  it is near expiry (`_entry_needs_refresh`), renews it in place if so (the same locked
  sync → POST → write-back path `_refresh_entry` already uses for single-use tokens), and never
  moves the pool cursor. A bound `claude_code` row re-reads `~/.claude/.credentials.json` first.
- The adopted key goes through `_swap_credential`, so the wire key, `api_key` and entry id move
  together. `_move_anthropic_token_holders` moves the compressor key, the fallback-restore
  snapshot and the published aux runtime with it.
- Agents with no Anthropic pool keep the global resolver, unchanged.

It merges clean onto the estate tip (`git merge-tree --merge-base=2281116525 a8b44b8dd6 0b59cd4939`
→ tree `4b57d81af2`, no conflicts).

### What the fix does to the incident path

The pre-request hook keeps the bound entry (85add6) on the wire. A near-expiry bound token is renewed
before dispatch. A 401 on the bound entry refreshes that entry, which first re-reads auth.json under
the cross-process lock and adopts a peer's rotation without POSTing. The retry then goes out with
the NEW token, because nothing overwrites it any more. Fallback happens only when the refresh itself
fails (dead grant → `_recover_failed_refresh` → rotation; no entry left → fallback).

## Alternatives rejected

1. **Our own minimal patch (skip the resolver when pool-bound)**: this is closed upstream PR #118396's
   approach. It also stops renewing a near-expiry bound token before dispatch, so every 8 h expiry
   becomes a 401 round-trip. Rejected; #150990 keeps proactive renewal.
2. **Make the resolver skip expired rows**: this treats the symptom only. The wire would still
   carry a different account than the one the pool is bound to (wrong billing, wrong 429
   attribution: the original #118379 shape). Rejected.
3. **Raise `_MAX_AUTH_REFRESH_ATTEMPTS`**: more refreshes of the wrong entry never reach the wire.
   Rejected.
4. **Proactively refresh benched entries**: this would hide this one trigger but not the
   wire/binding split, and it spends single-use refresh tokens for accounts nobody uses. Rejected.
5. **Wait for upstream to merge #150990**: it has been open since 2026-11-08, and the operator saw
   a degraded turn today. A carry is cheap: three files, a clean merge, retired when upstream lands.
   Rejected as the only action.

## Conditional hardening (only if the twin proof's scenario S2 fails after the carry)

If the twin run shows a fallback in S2 (a peer process rotated the bound entry and that peer's token
has since expired too), add one guarded line in `CredentialPool._refresh_entry` (single-use
branch, the `return synced` taken when the in-lock re-sync found a different pair). When
`self._entry_needs_refresh(synced)` is true, continue to `self._refresh_entry_impl(synced, force=force)`
instead of returning the already-expired adopted pair. Expected not to be needed: the existing path
recovers on the second refresh, inside the cap. Do not add it pre-emptively.

## Consequences

- Positive: a valid, refreshable Anthropic OAuth login no longer triggers a model fallback when
  another pool row's token is dead. Requests bill to the bound account. 401/429s are blamed on the
  credential that sent them.
- Carry cost: one more LOCAL HOTFIX touching `agent/client_lifecycle.py` and `agent/credential_pool.py`,
  both hot upstream files, so expect rebase friction on updates. Retire it the moment #150990 (or a
  successor fixing #118379) lands on `origin/main`. Add a watch per the carry ledger.
- Behaviour change: when another process (for example a butler) rotates the bound row, the next
  request from the bound session costs one 401 round-trip before the in-lock re-sync adopts the new
  pair. BASE read the rotation from disk and paid nothing. This recovers inside
  `_MAX_AUTH_REFRESH_ATTEMPTS`, with no POST and no fallback (twin S2 at TIP). Accepted as upstream
  behaviour.
- Behaviour change: a pool-bound session no longer silently follows a fresh `ANTHROPIC_TOKEN` env
  var or a re-login in Claude Code unless that login is the bound row. This is intended upstream
  behaviour.
- The ratchet note in the PR (credential_pool.py held at its line cap) applies to upstream main.
  On the estate base, run `scripts/check --only health` and accept only findings on our paths.

## Non-goals

- PR #138356 (shared-pool 401 refreshes revoking sibling tokens, refresh-cap staleness): a separate
  bug on the 401-recovery path. Not carried here.
- PR #144961 (explicit fallback-entry `api_key` replaced by the global resolver): separate trigger.
  Not carried.
- No change to `_MAX_AUTH_REFRESH_ATTEMPTS`, to fallback policy, or to model-cooldown durations.
- No change to `~/.hermes/auth.json` contents, to the pool rows, or to any profile config.
- No upstream filing: the issue and a maintainer PR already exist (see "Upstream").

## Upstream

The bug is upstream and already fully reported: #118379 is open, our exact 401 shape is in its
comments, and maintainer PR #150990 is open with Python CI green. A new issue would be a duplicate.
**Recommendation: file nothing.** Optional, low value: a short comment on #150990 noting an
independent production hit and a twin verification on a carried stack. That would go through the
normal G-06 gate chain and the operator's GO, and is not part of this card.

## Proof

The decisive experiment (PROOF-BAR on t_031f5689) runs in `hermes-estate-twin`: two Hermes
processes share one `auth.json` pool with two Anthropic OAuth rows; the priority-0 row is benched for
the model and its token expires on a mock Anthropic server; the session is bound to the priority-1
row. At the estate base, the bench lift must produce 401 → 3 refreshes → "Fallback activated"; at the
carry tip, the bound row stays on the wire and there is no fallback. A truly dead login (refresh
rejected) must still fall back at the carry tip.

### Scenario roles (amendment, 2026-11-29, card t_50264ec0)

The twin harness (`ci/hermes-estate-twin/repro/anthropic-pool-bound/`, branch
`repro/t_031f5689-anthropic-pool-bound`) runs three scenarios. Each one has one role, and only S1 is
a discriminator.

| Scenario | Role | Must hold at BASE `a8b44b8dd6` | Must hold at TIP `242d322dba` |
|---|---|---|---|
| S1 bench-lift | **Discriminator** (the incident) | `bug` (and `--expect fixed` exits 1) | `fixed` (and `--expect bug` exits 1) |
| S2 peer rotation | **Non-regression control** | nothing; `fixed` is the expected baseline | `fixed` |
| S3 dead login | **Positive control** (fallback still fires) | not required | `fixed` (fallback fired from A) |

**Why S2 cannot discriminate.** In S2, R0 is benched so that A binds R1. Process B then rotates R1 and
the mock revokes R1-g0. At BASE the pre-request hook is the global resolver. It reads auth.json
before every request and returns the first available row. With R0 benched, that row is R1, which is
also the bound row, so BASE sends B's new token straight away with no 401. The BASE defect needs
the resolver's first row to differ from the bound row, which is S1's shape. Any scenario that
tests only peer rotation on the row the resolver would pick passes at BASE for the same reason.
Wire records from the v3.1 harness at `ce32ec6e04`:

```
BASE  A R1-g0 200 | B token R1 200 → R1-g1 | A R1-g1 200                (0×401)
TIP   A R1-g0 200 | B token R1 200 → R1-g1 | A R1-g0 401 | A R1-g1 200  (1×401, no A token POST)
```

**Why S2 still gates at TIP.** The carry changes how a peer's rotation is adopted. Before, it was
read from disk on every request. Now the bound in-memory entry goes out, because
`try_refresh_matching(force=False)` does not re-read a non-`claude_code` row from disk. The 401
recovery's in-lock re-sync then adopts the peer's pair without a POST. That is a new code path for an
old behaviour, so S2 at TIP is the regression guard. It is also the trigger for the conditional
hardening above, which is not triggered: TIP S2 shows no fallback. TIP S2 passes on the harness rule
at `ce32ec6e04` (valid B-gate, B-attributed token 200, winning 200 on B's minted label, at most one
401, no fallback) with zero A-attributed `/v1/oauth/token` records for R1 after turn 2.

**Rejected: make S2 discriminate.** A variant "S2W" would keep R0 live with a fresh token after a
bench lift while B rotates R1. BASE would then send R0 (wrong account, 200) and TIP would adopt
R1-g1. It would discriminate, but only through the wire-follows-binding property that S1's fixed
rule already checks (every post-lift message on an R1 label). It adds no fix evidence for peer
rotation itself. Revisit if S1 is ever retired or changed so that it no longer checks the wire label.

## Revisit when

- Upstream merges #150990 or another fix for #118379: drop the carry and re-run the twin harness
  on the new base.
- Upstream changes `_try_refresh_anthropic_client_credentials`, `resolve_anthropic_token` or
  `try_refresh_matching` signatures: re-triage the carry on the next update.
- A gateway log shows `Credential auth failure — refreshed pool entry X` followed by a 401 within a
  second on a carried tree. That would falsify this ADR's claim that the wire key now follows the
  bound entry; reopen.
