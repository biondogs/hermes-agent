# SUCCESSOR-GUARD v2-A — deferred re-check for suppressed `fresh_work_queued` wakes (design, 2026-11-26)

- Card of record: software-co `t_d00e5d3a` (design leg). Chain: `t_29b05c3a` build (sw-dev-a, branch `successor-guard/v2`) → `t_030c1bce` review (sw-reviewer) → `t_92de6935` land (kanban-board-architect, fleet-change). Router decision: parent `t_3f0b9ade`, comment 6460.
- Author: sw-architect. Status: design settled. **build_proceed: true** (no fatal flaw found; see §9).
- Extends: `hermes-estate/docs/SUCCESSOR-GUARD-DESIGN-2026-11-19.md` §4 (discharge), §5 (wake), §6 (config). Nothing in §3/§4 (the hard gate) changes.
- Evidence: `profiles/kanban-board-architect/receipts/t_ceee9982/measurement-table.md` §(d); gargantua01 `kanban.db` read with `mode=ro`.
- Code anchors: `/home/arch/.hermes/hermes-agent` branch `local/hotfix-carried-2026-11-21-0234` @ `ad1d06c205af9aab2435c5056208e3fd0c35519c` (checked 2026-11-26). sha256 at that commit: `hermes_cli/kanban_db.py` `964747a0…d919` (4795 lines), `hermes_cli/config_defaults.py` `a5dd41fb…2817`, `tests/hermes_cli/test_kanban_successor_guard.py` `a40b7b32…808f` (507 lines). Every `L<n>` below is in `hermes_cli/kanban_db.py` at that sha unless another file is named.

## 1. Problem

v1's wake (design §5 rule 4) suppresses a wake while other fresh work is queued on the board, and records `successor_wake_skipped {reason: fresh_work_queued, queued, matched}` (L2996–2999). Nothing ever looks at that card again. When the queued work drains, the next step the completion named is not routed by anyone.

7-day review (590 completions): 9 `fresh_work_queued` skips. 8 were discharged by other means, and 1 was a real orphan.

**Orphan timeline (gargantua01, verbatim from `task_events`, local EST):**

| time | card | event |
|---|---|---|
| 2026-11-24 23:51:29 | t_2d78ec50 (LLAMA-TURBO-262K, g01-ops) | created `ready`; claimed 23:51:46, running |
| 2026-11-24 23:55:57 | t_a8f7dd95 (qwen38-turbo 262K, g01-butler) | created |
| 2026-11-25 00:17:12 | t_a8f7dd95 | `completed` (summary ends "Next step is the orchestrator-side Hermes context_length pin — not butler work.") + `successor_wake_skipped {"reason":"fresh_work_queued","queued":["t_2d78ec50"],"matched":"\\bnext (gap\|step\|card\|peel\|phase\|layer\|run)\\b"}` |
| 2026-11-25 00:18:58 | t_2d78ec50 | `completed` (via worker `complete_task`), `successor_wake_skipped {reason: no_pattern}` |
| — | t_a8f7dd95 | nothing re-evaluated; step recovered only by default-board follow-through `t_7fe068a9` |

Correction to the card body: t_2d78ec50's `completed_at` is **00:18:58**. At 00:22:18 there is only a g01-butler comment on it. Counterfactual: at 00:18:58 no other card on gargantua01 was created or run-started within the 6 h window and still open (query: `tasks.created_at`/`task_runs.started_at` in [T−21600, T] and not closed before T; 0 rows). **The re-check designed here would have fired the wake at 00:18:58, in the same process that completed t_2d78ec50.**

## 2. Mechanism in one paragraph

When v1 suppresses a wake for `fresh_work_queued`, the skip event is **armed**: the existing payload gains `recheck_armed: true`, the routing `board` and a `recheck_due_by` epoch. The armed event is the whole pending state, stored as a row in `task_events` (no new table). Each kernel transition that takes a card out of the queue runs one bounded **re-check pass** after its commit: `complete_task`, `archive_task` and `block_task`, in whatever process made the call. The pass re-runs the wake decision for (a) armed cards whose watch set (the `queued` ids) included the card that just transitioned and has now fully drained, and (b) any armed card on the board whose bound (default 6 h after the original skip) has passed, plus (c) cards a previous pass made due but could not reach because of the batch cap. Discharge (§4) is re-tested inside one IMMEDIATE transaction. The outcome is exactly one terminal event, or one `deferred` event with a new watch set when the queue still holds fresh work. A fire mints the same `[SUCCESSOR-WAKE]` card v1 would have minted, with the same idempotency key `successor-wake:<id>`.

## 3. Decisions D1–D7

### D1 — Trigger and process surface

**Decision.** There are two triggers. Both are evaluated by one function, `successor_recheck_pass(conn, *, trigger_task=None, now=None) -> dict`, which is called post-commit from three kernel transitions in `kanban_db.py`:

| call site | where (anchor) | `trigger_task` |
|---|---|---|
| `complete_task` | immediately after `recompute_ready(conn)` at L3124 (after the v1 wake at L3118–3121, before `_cleanup_workspace`) | the completed id |
| `archive_task` | immediately after `recompute_ready(conn)` at L4391 | the archived id |
| `block_task` | immediately before `_fire_task_hook("kanban_task_blocked", …)` at L3599 (only the main path that reaches it; the early `return True` of the classify-in-place branch at ~L3558 is not a drain and is not hooked) | the blocked id |

1. **Named-drain trigger (primary).** The pass looks up armed candidates whose current watch set `W` contains `trigger_task`. It evaluates one only when **every** id in `W` is now outside `_QUEUED_STATUSES` (L2759: `todo, ready, running, triage`). Done, archived, blocked, review, scheduled and missing all count as drained. This is the card's own wording ("when the last fresh queued card named in its skip payload reaches a terminal state").
2. **Bound trigger (backstop).** On every pass, whoever the caller is, any armed candidate on the board with `now >= origin_at + recheck_bound_s` is evaluated, drained or not. `origin_at` is the `created_at` of the *original* armed skip event. Deferrals never move it, so the bound is a hard ceiling counted from the first suppression. The bound uses the `recheck_bound_s` value in force at pass time; the payload's `recheck_due_by` is informational only.
3. **Overflow carry (batching).** A candidate the named trigger made due, but which a pass could not evaluate because of the batch cap (D5), is written down with an empty watch set (`successor_recheck_deferred{trigger:"overflow", queued:[]}`). **A pending candidate with an empty W is due on every pass.** The next transition anywhere on the board picks it up, so overflow never waits for the bound. An empty W can only come from overflow.

So a candidate is **due** iff (W is empty) or (`trigger_task` ∈ W and all of W is drained) or (bound expired).

**Process consequence.** All three call sites run in the caller's process: the worker's own `kanban_complete` / `kanban_block` tool call, `hermes kanban complete|archive|block` on the CLI, or the gateway (dashboard archive, butler chat sessions, dispatcher auto-block). Worker and CLI processes are short-lived and import `hermes_cli` from disk, so they run the new code at their next spawn. **No gateway bounce is needed.** The gateway keeps the old code until its next natural restart. Until then, in-gateway completions do not arm and in-gateway transitions do not trigger. Armed skips stay pending and still resolve on the next worker-side transition (named trigger) or at the bound. The forward-compatibility comes from the events-only state (D2): old code ignores the new keys and kinds.

**Reason.** In the real orphan the drain was a worker-side `complete_task` (t_2d78ec50, 00:18:58), so the named trigger fires at the earliest correct moment, in a process that has the new code. The design does not depend on any long-lived process. Every board transition is a chance to evaluate, and state survives any crash (D2).

**Why named and not board-wide drain detection.** A board-wide "has anything drained?" sweep on every transition would also fire on drains the kernel did not perform. The v1 test `test_3h_wake_suppressed` (test file L204–220) drains its fresh card by direct SQL and then asserts that no wake card exists after the next completion. A board-wide sweep would turn that test red, and the card requires the v1 suite unchanged. With the named trigger the suite stays green: the triggering card (`tid2`) is not in `W` and the bound has not expired. Drains outside the three hooked paths (review→done later is still a `complete_task`; scheduled; aging out of the window) are covered by the next named trigger or by the bound.

**Rejected alternatives (one line each).**
- *Dispatcher tick seam* (`recompute_ready` is called every tick from `kanban_db_dispatch.py` L2407 in `_run_reclaim_phase`): runs in the gateway, so it only activates after a bounce. It mints cards inside the dispatcher's critical section. In the gateway, `get_current_board()` is not pinned per board (`gateway/kanban_watchers_dispatcher.py` L189–195 opens per-slug connections with no board override). Tick-only drains/bounds are a rare residual (see §8 revisit).
- *Hook inside `recompute_ready`*: same tick consequence, plus it adds side effects to roughly 10 unrelated callers (`kanban.py`, `kanban_db_graph.py`, `kanban_swarm.py`, `tools/kanban_tools.py`, …).
- *Cron sweep / watcher job*: a new surface, and a single long-lived or scheduled agent process is exactly what failed in the orphan (the `turbo262k-pin-watcher` cron was cut off mid-run at 00:28).
- *In-process timer armed at skip time*: dies with the worker process that armed it, seconds later.
- *Hooking every status-leaving path (`request_review`, `schedule_task`, `delete_task`, `unblock`)*: more diff in hot functions for drains that end in a hooked `complete_task` anyway or are covered by the bound.

### D2 — Persistence and crash-safety

**Decision.** Events only, with no schema change. The pending state of card `X` is derived from `X`'s own `task_events`:

- **Decision-event kinds** (the set the pass reads): `successor_wake_fired`, `successor_wake_skipped`, `successor_wake_unroutable` (v1), plus every `successor_recheck_*` kind from D4.
- `X` is **pending** iff its *newest* decision event is one of:
  - (a) `successor_wake_skipped` with `reason == "fresh_work_queued"` and `recheck_armed == true`;
  - (b) `successor_recheck_deferred`;
  - (c) `successor_recheck_error` with `final != true`.
- `origin_at` = `created_at` of the newest armed `successor_wake_skipped` event of `X`. `W` = the `queued` list of the newest (a)/(b) event. An empty W (overflow deferral, D1 trigger 3) makes `X` due on every pass.
- Re-completing `X` (reopen → done) writes a fresh v1 decision event, which supersedes the old pending state automatically.

**Candidate query** (per pass, in this order):
1. Read the config. Return at once if `recheck` or `wake` is false.
2. `SELECT t.id, t.status, t.priority, t.title, t.created_by FROM tasks t WHERE t.status IN ('done','archived') AND t.completed_at >= :now - :horizon AND EXISTS (SELECT 1 FROM task_events e WHERE e.task_id = t.id AND e.kind = 'successor_wake_skipped' AND e.payload LIKE '%fresh_work_queued%') ORDER BY t.completed_at`. This uses `idx_tasks_status` (L1100) plus `idx_events_task` (L1104).
3. For each row, read the newest decision event with one `task_id`-indexed query (`… WHERE task_id=? AND kind IN (…) ORDER BY id DESC LIMIT 1`). Parse the payload in Python with `json.loads`. The codebase has no `json_extract` use; stay in its grain.

`_RECHECK_HORIZON_S = 604800` (7 days, a module constant, not config). Measured cost on the largest boards: 142 to 199 `done|archived` cards completed in 7 days (gargantua01, software-co, gaudi) and up to 85,739 event rows, so a few indexed lookups per transition.

**No backfill.** Only armed skips are candidates. Skips written by v1 code before the land (the adjudicated 9, incl. t_a8f7dd95) carry no `recheck_armed` and are never re-checked. Landing must not mint wakes for cases the review already adjudicated.

**Crash-safety.** Every pass decides each candidate under `write_txn(conn)` (IMMEDIATE, `kanban_db_connect.py` L1243). Inside that transaction the newest decision event is re-read: if it is no longer pending, skip. Then evaluate, then mint and append the outcome event in the **same** transaction. `create_task` opts into nesting (`allow_nested=True`, L1377), so the mint and its terminal event commit atomically. A process that dies mid-pass leaves either the pending state untouched (re-evaluated by the next pass) or the complete outcome.

**Rejected.**
- *New `successor_pending` table*: a schema migration that runs on every board DB at `connect()`. The retirement review counts events anyway.
- *New column on `tasks`*: the same migration cost, and it couples the hot table to a fallback mechanism.
- *Index on `task_events(kind)`*: `CREATE INDEX` on 85k-row live tables at first connect takes the write lock fleet-wide. Not needed given the tasks-first query.
- *Process memory / timers*: not crash-safe (D1).

### D3 — Config

**Decision.** Two new keys under `kanban.successor_guard`, added to `DEFAULT_CONFIG` in `hermes_cli/config_defaults.py` (block at L1932–1945, after `fresh_window_s`):

```yaml
recheck: true            # code default true — arm fresh_work_queued skips and run the re-check pass
recheck_bound_s: 21600   # code default 6 h — hard ceiling from the first suppression to a forced re-check
```

- The code reads them as `cfg.get("recheck", True)` and `cfg.get("recheck_bound_s", 21600)`. The defaults also live in the code, because tests and partial configs replace the whole dict (v1 tests stub `_successor_guard_config`, test file L73–90, without these keys). `recheck_bound_s` that is not a positive int falls back to 21600, with one `_log.warning`.
- The pass is a no-op (no events) unless `wake` and `recheck` are both true. With `wake_require_idle_queue: false` no `fresh_work_queued` skips are produced, so nothing is armed.
- **Existing keys are unchanged in meaning**: `gate`, `wake`, `wake_require_idle_queue`, `fresh_window_s`, `wake_patterns`, `routers`. The bound gets its own key rather than reusing `fresh_window_s`, because "what counts as fresh" and "how long a suppressed wake may wait" are different questions.
- **Estate activation: no config edit.** The root `~/.hermes/config.yaml` `kanban.successor_guard` (lines 428–434: `gate`, `wake`, `wake_require_idle_queue`, `fresh_window_s`, `routers`) has neither key. `_successor_guard_config` (L2762–2782) merges the root dict over `DEFAULT_CONFIG`, so the re-check is ON the moment the code is live. Kill switch, if the land leg or a later review needs it: root `kanban.successor_guard.recheck: false`. It is read on every call, so workers pick it up with no bounce.

**Rejected.** *Default OFF plus an estate config edit*: an extra fleet-change step for a mechanism the router already decided to activate. *Bound = `fresh_window_s`*: silently widens an existing key's meaning.

### D4 — Event vocabulary

**Decision.** All events go on the **skipped card `X`**, never on the triggering card. Counting rule for the next retirement review: total wakes = `successor_wake_fired` + `successor_recheck_fired`.

| kind | when | payload | terminal? |
|---|---|---|---|
| `successor_wake_skipped` (v1 kind, extended) | v1 suppression at L2996–2999 with `recheck` on | v1 keys unchanged `{reason:"fresh_work_queued", queued, matched}` **+** `recheck_armed: true, board: <slug>, recheck_due_by: <epoch>` | arms |
| `successor_recheck_deferred` | (i) due via named drain, but the idle-queue test still finds fresh work and the bound has not expired; or (ii) due but beyond the pass's batch cap | (i) `{trigger:"drained", queued:[…new W…], origin_at, matched}`; (ii) `{trigger:"overflow", queued:[], origin_at, matched}` | no (new W; empty W = due on every pass) |
| `successor_recheck_fired` | wake card minted | `{wake_task, matched, trigger:"drained"\|"bound", origin_at, waited_s}` | yes |
| `successor_recheck_discharged` | §4 discharge found | `{via:"child"\|"created_cards"\|"waiver"\|"wake_card", origin_at, waited_s, trigger}` (`card` = the child/wake id when `via` is child or wake_card) | yes |
| `successor_recheck_skipped` | the source is no longer wakeable | `{reason:"source_archived"\|"source_not_done"\|"recursion_guard", origin_at, trigger}` | yes |
| `successor_recheck_unroutable` | no live router profile | `{board, matched, origin_at}` | yes |
| `successor_recheck_error` | an exception while evaluating `X` | `{error: str(exc)[:200], attempt: n, final: n >= 3}` | only when `final` |

- Error backoff: a candidate whose newest event is a non-final error less than 900 s old is skipped by the pass. After the 3rd error the candidate is closed (`final: true`) so a persistent fault cannot write an event on every transition forever. Errors are written in their own small transaction, outside the failed one.
- Passes where nothing is due write **nothing**: there is no per-pass heartbeat event. Event volume is bounded by the number of drains of each W plus one terminal event.
- `matched` is carried from the armed payload; the pattern is not re-run, because the completion text cannot change.

**Rejected.** *Re-using `successor_wake_fired` for re-check fires*: the review could no longer tell suppressed-then-recovered from immediate wakes. *Events on the triggering card*: they would scatter one card's outcome across unrelated cards.

### D5 — Discharge re-test and interactions

**Evaluation order for a due candidate `X`.** Steps 1–8 run under one IMMEDIATE `write_txn`. Router resolution and config are read before the transaction.

1. **Still pending?** Re-read the newest decision event. If it is not pending, stop with no event (another process already decided).
2. **Source state.**
   - `X.status == 'archived'` → `successor_recheck_skipped{reason:"source_archived"}`. Archiving is a deliberate close by a person or butler after the completion.
   - Any other non-`done` status → `skipped{reason:"source_not_done"}`. The card was reopened; its next completion runs v1 afresh.
3. **Recursion guard** (as at L2982): `created_by == "kanban-successor-guard"` or title starts with `[SUCCESSOR-WAKE]` → `skipped{reason:"recursion_guard"}`. This cannot normally happen, because v1 checks the guard before the idle test. It is kept as a defensive check.
4. **Discharge (design §4), any one ends the candidate with `successor_recheck_discharged`:**
   - (a) `via:"child"`: `_has_live_child(conn, X)` (L2809–2815) finds a non-archived linked child. This is the leg that can really arrive after the completion: someone links or creates the successor with `parents=[X]`.
   - (b) `via:"created_cards"`: the newest `completed` event's `verified_cards` (written by `_completed_event_payload`, L3223) is non-empty.
   - (c) `via:"waiver"`: `_successor_waiver_reason(meta)` (L2799–2806) on the closing run's metadata (`task_runs` newest row for `X` with `outcome='completed'`) gives a ≥12-character `no_successor`.
   - (d) `via:"wake_card"`: **any** task with `idempotency_key = 'successor-wake:<X>'`, **including archived**. This is stricter than v1's `already_woken` (L2992–2995, non-archived only) on purpose: the re-check is a second chance, not a second wake. An archived wake card means a router or the operator already saw it.
   - (b) and (c) are fixed at completion, and v1 checks both before the idle test (L2987–2990). They can only change through a re-completion, which step 1 already catches. They are re-tested anyway so the re-check is a full §4 re-test, as the card requires.
5. **Idle queue.**
   - Only if `wake_require_idle_queue` is true **and** the bound has not expired.
   - Compute fresh queued cards with the v1 predicate `_successor_fresh_queued(conn, X, fresh_window_s, now)` (L2899–2909), then **drop wake cards** (`created_by == "kanban-successor-guard"`) from the result. The re-check filters after the call; v1's own call at L2997 is unchanged.
   - Non-empty → `successor_recheck_deferred{queued: <filtered list>}`, which becomes the new W. Empty → continue.
   - Cards created after the skip count: an unlinked successor queued by the same butler is exactly the "already in flight" case the idle test exists for.
6. **Route.**
   - `board` = armed payload `board`. It was recorded at skip time with `get_current_board()`, the same value v1 would have used at L3000. If the key is missing, use `get_current_board()`.
   - `assignee = _successor_wake_assignee(cfg, board)` (L2912–2927). `None` → `successor_recheck_unroutable`.
7. **Mint.** Same card as v1 (L3005–3010): title `[SUCCESSOR-WAKE] <title[:80]>`, `created_by="kanban-successor-guard"`, `priority = X.priority or 0`, `parents=[X]` (X is `done`, so the card lands `ready`), `idempotency_key="successor-wake:<X>"`.
   - Body: `_successor_wake_body(task, summary, result, matched, metadata, deferred=<line>)`. Inputs: `summary`/`metadata` from the closing run, `result` from `tasks.result`.
   - The new optional `deferred` parameter appends one CONTEXT bullet after "Metadata keys": `- Deferred: wake suppressed at <UTC ISO of origin_at> because fresh work was queued (<ids of the original W>); re-checked on <trigger> after <waited_s>s.` With `deferred=None` (v1 call) the body is byte-identical to today.
8. **Event.** Append `successor_recheck_fired{wake_task, matched, trigger, origin_at, waited_s}` in the same transaction.

**Interactions.**
- **`wake_require_idle_queue`**: true → step 5 applies until the bound. False at re-check time → step 5 is skipped and the wake fires if nothing has discharged it, which matches v1's meaning of `false` ("fire on every unmatched keyword completion").
- **`wake` false or `recheck` false at pass time** → pass no-op, no events. Pending state is preserved and resumes if re-enabled within the horizon.
- **Wake-card recursion guard**: step 3 for the source. Wake cards completing are ordinary transitions and *do* run the pass for other cards (a wake card can be in some W only if it was queued and fresh at that skip, which is legitimate).
- **Multi-skip batching (no stampede):**
  - (i) One pass evaluates at most `_RECHECK_BATCH = 10` due candidates, oldest `origin_at` first.
    - Named-drain candidates past the cap get an overflow deferral (D1 trigger 3; one small transaction each, with the step-1 re-read), so any later transition on the board takes the next 10.
    - Bound-expired candidates past the cap need no event: their condition persists to the next pass.
  - (ii) Wake cards are excluded from the re-check idle test (step 5). The first fire in a pass therefore does not defer the others behind it, and wakes are not serialized one router turn at a time.
  - (iii) Per-candidate IMMEDIATE transaction with the step-1 re-read: two processes passing at once (two workers completing on the same board) cannot both mint. The loser sees the winner's terminal event and stops. This also closes `create_task`'s own documented pre-txn idempotency race (L1351–1352: "a concurrent-create race may insert twice").
- **The completing card's own skip**: `complete_task(X)` arms X at L2996–2999, then the pass runs at L3124. X's `W` is still queued and the bound is not expired, so it is not due.
- **No new refusal paths.** The pass runs strictly after each transition's commit. It is wrapped in `try/except Exception` with a warning log, so it can never raise into `complete_task` / `archive_task` / `block_task` and never changes their return values. `_gate_successor` (L2822–2853) and `MissingSuccessorError` are not touched. The 0-false-refusal record is unaffected.
- **Delegated-child processes**: `write_txn` asserts no delegated mutation (`kanban_db_connect.py` L1253). In such a process the transition itself already refuses first. If the pass is ever reached there, its exception is swallowed (fail-open).

### D6 — Test spec (ordered; the build implements all, extending `tests/hermes_cli/test_kanban_successor_guard.py`)

Fixtures: reuse `conn` (L37–49) and `_wake_on` (L68–90), unchanged. The stub config has no `recheck` keys, so it also proves the code-level default is ON. Inject time with the pass's `now=` argument. `origin_at` is the real event `created_at` from `_append_event` (L1934–1941). For the bound legs call `kb.successor_recheck_pass(conn, now=origin_at + bound + 1)`, or monkeypatch `time.time` where a full `complete_task` is the trigger. Add `T_A8F7DD95_SUMMARY` / `T_A8F7DD95_TITLE` constants copied verbatim from gargantua01 (`mode=ro`): the closing-run summary of t_a8f7dd95, whose last sentence is "Next step is the orchestrator-side Hermes context_length pin — not butler work.", and the t_2d78ec50 title.

1. **(a) t_a8f7dd95 timeline — positive.**
   - Setup: `_wake_on`; create sibling B (title of t_2d78ec50), status `running` (fresh). Create A (title of t_a8f7dd95, body plain). `complete_task(A, summary=T_A8F7DD95_SUMMARY)`.
   - Assert A's newest decision event is `successor_wake_skipped` with `reason=="fresh_work_queued"`, `queued==[B]`, `recheck_armed is True`, `board=="default"`, and `abs(recheck_due_by - (event.created_at + 21600)) <= 1`. Assert there is no wake card.
   - Complete B (`summary` with no wake pattern).
   - Assert exactly one task with `idempotency_key == f"successor-wake:{A}"`: `status=='ready'`, `created_by=='kanban-successor-guard'`, link parent == A, `assignee=='coder'` (router), title `"[SUCCESSOR-WAKE] " + A.title[:80]`, priority == A.priority, body contains the `- Deferred:` bullet naming B.
   - Assert A has `successor_recheck_fired{wake_task==that id, trigger=="drained", matched==<the `next (…step…)` pattern>}`. Then `kbd.dispatch_once(conn, spawn_fn=stub)` claims the wake card in one tick (same shape as `test_3g`, L188–200).
2. **(b) Discharged — negative, four legs (same setup as 1 up to "complete B"):**
   - (b1) Before B completes, create C with `parents=[A]` (live child) → after B completes: no wake card; `successor_recheck_discharged{via:"child"}`.
   - (b2) Existing wake card: create a task with `idempotency_key=f"successor-wake:{A}"` → `discharged{via:"wake_card"}`, no second card.
   - (b3) Waiver: rewrite A's closing-run metadata to carry `no_successor` ≥12 chars by a direct `task_runs` UPDATE → `discharged{via:"waiver"}`. A comment in the test says why: in production a waiver can only arrive through a re-completion, which supersedes the armed event (D5 step 1, covered by case 9). This leg proves the §4 re-test is wired.
   - (b4) Verified created_cards: likewise via the `completed` event's `verified_cards` → `discharged{via:"created_cards"}`.
   - Each leg asserts there is exactly one terminal re-check event and no new wake card.
3. **(c) Double-trigger idempotency.**
   - (c1) After case 1's fire, call `successor_recheck_pass(conn, trigger_task=B)` again and `successor_recheck_pass(conn, now=origin_at+21601)` (bound) → still exactly one wake card, and no new events on A (the newest is terminal).
   - (c2) Archived wake: after the fire, `archive_task(wake)`, then run both triggers again → no new card; A unchanged.
   - (c3) Archived wake before re-check: create and archive a `successor-wake:<A>` card while A is still pending, then complete B → `discharged{via:"wake_card"}` (shows step 4d includes archived, where v1's `already_woken` would not).
   - (c4) Two connections: run the pass on two `kbc.connect()` connections to the same DB back-to-back with B drained → one wake card, one `fired` event.
4. **(d) Bound expiry.**
   - B stays `running` and never completes, and it keeps a fresh current run (`task_runs.started_at` refreshed so B still counts as fresh).
   - `successor_recheck_pass(conn, now=origin_at + 21600 - 1)` → nothing (no events). `successor_recheck_pass(conn, now=origin_at + 21600)` → wake minted, `fired{trigger:"bound"}`, with B still queued.
   - Repeat with a custom `recheck_bound_s=3600` in the stub config → fires at `origin_at+3600`.
5. **(e) v1 regression — unchanged.** Every existing test in the file (L94–507, incl. `test_3i_mtp_p9_replay_gate_and_wake` and `test_3h_wake_suppressed`) passes with **no edits**. Assert this in the review by `git diff base..tip -- tests/hermes_cli/test_kanban_successor_guard.py` showing additions only.
6. **(f) Both config states of each new key.**
   - (f1) `recheck: false` in the stub config → the fresh_work_queued skip payload equals exactly the v1 dict `{reason, queued, matched}` (no `recheck_armed`/`board`/`recheck_due_by`). B completes → no wake, and A gets no `successor_recheck_*` events.
   - (f2) Armed with `recheck: true`, then flipped to `false` before B completes → pass no-op (no events). Flip back to true and call the pass with the bound expired → it fires.
   - (f3) Default (key absent) == ON (case 1 already proves this; assert it explicitly once).
   - (f4) `recheck_bound_s` absent → 21600; `"junk"` / `0` / `-5` → 21600 plus a warning; `3600` → honoured (case 4).
   - (f5) `wake: false` → pass no-op even with an armed event present.
7. **Deferral.** W = [B]; while B is queued, create fresh card D. Complete B → `successor_recheck_deferred{trigger:"drained", queued:[D]}`, no wake. Complete D → `fired{trigger:"drained"}`. Also assert that a queued `[SUCCESSOR-WAKE]` card on the board does **not** cause a deferral (step 5 filter).
8. **Batching.** Arm 12 skipped cards on one shared W=[B]. Complete B → exactly 10 `fired` (oldest `origin_at` first). The 2 newest get `successor_recheck_deferred{trigger:"overflow", queued:[]}` and no wake. Complete an **unrelated** card E (not in any W, bound not expired) → the 2 overflowed candidates fire. Total wake cards 12, no duplicates. A further pass writes nothing.
9. **Source states.** Archive A before B completes → `skipped{reason:"source_archived"}`, no wake. Reopen-style: set A to `ready` → `skipped{reason:"source_not_done"}`.
10. **Unroutable.** Router names a dead profile → `successor_recheck_unroutable`, no card, terminal (a second drain writes nothing).
11. **Fail-open / no new refusals.** Monkeypatch the per-candidate evaluator to raise. `complete_task(B)` still returns `True`, and B is `done`. A gets `successor_recheck_error{attempt:1, final:false}`. A second pass within 900 s writes nothing. Passes at +901 s and +1802 s write attempts 2 and 3, and the 3rd has `final:true`; any later pass writes nothing. Same for `archive_task` and `block_task` returning their normal values. No test in the gate group (3a–3e, 3j, the CLI and tool-layer tests) changes.
12. **Hook coverage.** The named trigger fires from each of the three call sites: B drained by `archive_task` → fire; B drained by `block_task(kind="needs_input")` → fire.
13. **No backfill.** Insert an unarmed v1-shaped `fresh_work_queued` skip event (no `recheck_armed`) on a done card whose W is drained and whose bound has expired → the pass ignores it (no events, no card).
14. **Mutation proof** (required by the build card). With the named-trigger call in `complete_task` removed (or `successor_recheck_pass` returning early), case 1 goes red. Record the red run in the receipts.

### D7 — File list

**Decision.** Three files only:

| file | change |
|---|---|
| `hermes_cli/kanban_db.py` | (1) L2996–2999: when `cfg.get("recheck", True)`, extend the skip payload with `recheck_armed`, `board` (`get_current_board()` wrapped in try, computed only in this branch), `recheck_due_by`; v1 order and other branches untouched. (2) `_successor_wake_body` (L2930–2946): optional `deferred: Optional[str] = None` kwarg; `None` gives a byte-identical v1 body. (3) New block after L3011 (end of `_maybe_wake_unguarded`): constants `_RECHECK_HORIZON_S`, `_RECHECK_BATCH`, `_RECHECK_ERROR_BACKOFF_S = 900`, `_RECHECK_MAX_ERRORS = 3`, `_SUCCESSOR_DECISION_KINDS`; helpers `_successor_latest_decision`, `_successor_recheck_candidates`, `_successor_recheck_one`; public `successor_recheck_pass` (fail-open wrapper). (4) Three call sites: after L3124 (`complete_task`), after L4391 (`archive_task`), before L3599 (`block_task`). |
| `hermes_cli/config_defaults.py` | `recheck: True`, `recheck_bound_s: 21600` inside the `successor_guard` dict (L1932–1945). |
| `tests/hermes_cli/test_kanban_successor_guard.py` | append D6 cases 1–13 (+ the mutation-proof receipt); existing tests unedited. |

**Out of bounds and why.**
- `hermes_cli/kanban_db_dispatch.py`: **not touched**. The tick seam is not used (D1).
- `gateway/*`: not touched, so there is no gateway code to bounce in.
- `tools/kanban_tools.py` and `agent/prompt_builder.py`: no worker-facing contract changes. No new tool fields, and the waiver/`created_cards` conventions are unchanged.
- The hard gate (`_gate_successor`, `MissingSuccessorError`), `wake_patterns`, root `config.yaml`, generated dirs, and the live checkout: not touched.

`hermes-estate/docs/SUCCESSOR-GUARD-DESIGN-2026-11-19.md` is outside the build diff. The land leg (doc owner kanban-board-architect) adds a one-line §5 pointer to this note after landing.

## 4. Estate activation and rollout (land leg consumes verbatim)

- **activation.config_edit: NO.** The code defaults `recheck: true` and `recheck_bound_s: 21600` take effect through the root merge (L2773–2781). The root `kanban.successor_guard` today has neither key. The land leg must **not** add them.
- **Kill switch:** root `kanban.successor_guard.recheck: false`. It is read on every call, so no bounce is needed for workers.
- **activation.bounce: NO.** All three call sites run in the transitioning process. Dispatched workers and the CLI load the new code from disk at their next spawn. The gateway may keep the old code until its next natural restart. The only effect is that in-gateway completions do not arm, and in-gateway archive/block (dashboard, dispatcher auto-block) do not trigger. Pending armed skips still resolve on the next worker-side transition or at the bound. The land leg must not force a bounce for this change.
- **Land verification (suggested for t_92de6935):**
  - After the land, read the live tip and confirm `successor_recheck_pass` is present.
  - On the next real `fresh_work_queued` skip on any board, confirm `recheck_armed: true` in its payload.
  - Within 24 h of the land, confirm no unarmed skip has received a `successor_recheck_*` event (no-backfill check: `SELECT … kind LIKE 'successor_recheck_%'` joined to unarmed origins = 0 rows).

## 5. Expected volume and cost

- Up to about 9 extra wake cards per 7 days fleet-wide: one per `fresh_work_queued` skip whose successor was not linked as a child.
- 8 of the 9 reviewed skips were "discharged elsewhere" by unlinked cards. Most re-check fires will be closed by the router with a `no_successor` waiver, which costs one cheap router turn each (v1 wakes closed in 45 s to 47 min).
- The value: the 1 real orphan in 7 days would have been routed within seconds of its drain, instead of never.

## 6. Non-goals

- No change to the hard gate, its refusal paths or its error texts.
- No wake-pattern tuning (178 keyword hits produced 5 wakes; patterns are fine).
- No dispatcher/tick changes and no gateway changes.
- No re-check of skips other than `fresh_work_queued`: `no_pattern`, `discharged`, `recursion_guard`, `disabled` and `error` are final by v1 design.
- No backfill of pre-land skips.
- No cross-board successor detection: an unlinked successor on another board is still the router's waiver case.
- Gap 2 (out-of-tree completion bypass) and the gaudi stopgaps (2195/2196 stay in force) are out of scope.

## 7. Consequences

- One more post-commit step on three transition paths. It is cheap and indexed (D2) and fails open.
- Wake cards can now appear minutes or hours after a completion, on the drain or at the bound. Each such card says so in its CONTEXT (the `Deferred:` bullet), so the router knows to check whether the queued ids already carried the step.
- Pending state is visible and auditable as events, so the retirement review can count arm, defer, fire, discharge and skip per board.

## 8. Revisit when (falsifiers)

- The next retirement review finds a `successor_recheck_fired{trigger:"bound"}` with `waited_s > recheck_bound_s + 21600`, or an armed skip unresolved for more than 24 h. That means the bound is being enforced late because transitions are sparse. Then add the dispatcher-tick seam (D1 rejected alternative 1) as a follow-up that touches `kanban_db_dispatch.py`, with a planned gateway bounce.
- Re-check fires closed by `no_successor` exceed about 15 per week, or more than 90 % of them are false positives. Then reconsider counting cards created on the board after the skip by the *same assignee* as discharge.
- A `source_archived` skip is later shown to have hidden a real orphan. Then fire for archived sources too (the wake card still lands `ready`, because archived parents satisfy `_parents_satisfied`, L2188–2195).

## 9. Build-stop check

No fatal flaw:
- the mechanism adds no refusal path;
- it changes no existing key's meaning;
- it keeps the v1 test file green unedited (named trigger, D1);
- it needs no schema change, no gateway bounce and no config edit;
- it would have caught the measured orphan at the moment of its drain (§1 counterfactual).

**build_proceed: true.**
