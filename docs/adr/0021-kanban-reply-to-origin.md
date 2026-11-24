# ADR-0021: per-card `reply_to_origin` on `kanban_create` (result pictures/videos back to the creating chat)

- Status: ACCEPTED (piece 1, narrowed) / REJECTED (piece 2) — sw-architect, card t_161d57aa (software-co), 2026-11-24
- Base read: hermes-agent `9e320f4932` (`local/hotfix-carried-2026-11-21-0234`, the live estate line)
- Reference: gargantua01 t_3f7672a5 (H3-ESTATE-INTEGRATION design + watcher baseline), gargantua01 t_fd8aa095 (worker CLI-fence specimen)
- Delivery shape: LOCAL HOTFIX on the estate line; upstream filing only via G-06 operator final gate + G-46 submit seat (sw-devops). Nothing public from this chain.

## 1. Context

Operator ask (g01-butler Telegram chat, 2026-11-24, verbatim): "when its done i want to be able
to message you over telegram and have you reply with an image or video of what i've asked for".

Live baseline (no Hermes change): the butler creates a generation card; the worker declares the
PNG/MP4 in `kanban_complete(artifacts=[...])`; `~/.hermes/scripts/board-followthrough.py`
(system cron `*/5`) sends the landing line + declared photos/videos from the board's butler bot
(G-42 media lane). Weakness: up to 300 s after completion, on top of an ~11 s render.

The gateway notifier already does the delivery leg natively and within one 5 s tick:

| Leg | Where (at 9e320f4932) | State |
|---|---|---|
| Build the caller's chat row (platform, chat, thread, DM-topic anchors, user ids, profile) | `tools/kanban_tools.py` `_resolve_notify_target()` L1274-1317 | exists |
| Idempotent row insert, born caught-up (`last_event_id = MAX(task_events.id)`) | `hermes_cli/kanban_db_notify.py` `add_notify_sub()` L133 | exists |
| Per-row kinds allowlist intersected at claim | `unseen_events_for_sub()` L549 | exists |
| Claim `completed` etc. every 5 s | `gateway/kanban_watchers.py` `_kanban_notifier_watcher(interval=5.0)` L64; `_claim_for_sub` (`kinds=TERMINAL_KINDS`) notifier L537 | exists |
| Passive ping + native photo/video upload of `payload["artifacts"]` | notifier `_send_event()` L958 → `_deliver_kanban_artifacts()` kanban_watchers.py L165 | exists |
| Declared scratch artifacts rewritten to durable attachment paths in the completed payload | `hermes_cli/kanban_db.py` `_persist_scratch_completion_artifacts()` L3303 | exists |
| Render via the board owner's bot (same bot the watcher uses) | notifier `_derive_board_render_profile()` L453 | exists |
| Children inherit the origin row (creator lineage + parents + link) | `_inherit_notify_subs()` kanban_db_notify.py L235, called from kanban_db.py L1451/L1677 and kanban_db_graph.py L22 | exists |
| **Write ONE row for THIS card only, on request** | — | **missing** |

The only write path today is `_maybe_auto_subscribe()` (kanban_tools.py L1320), gated by the
global `kanban.auto_subscribe_on_create`, which is `false` in root config and in every butler
profile (operator ruling against notification clutter). Workers cannot subscribe their own card:
there is no tool, and the CLI fence refuses worker mutations (t_fd8aa095, correct by design).

## 2. Decision

### 2.1 Piece 1 — ACCEPT: `kanban_create(reply_to_origin: bool = false)`

When true and the caller is a gateway chat session on a push platform, `kanban_create` writes
exactly one `kanban_notify_subs` row for the new card to the caller's own chat, passive, limited
to the result + terminal-failure kinds. Default off. The global switch is not read, not changed.

### 2.2 Piece 2 — REJECT: worker-safe `kanban_notify_subscribe`

`_inherit_notify_subs` already gives every card created by the opted-in card's worker
(`creator_task_id` → `inherit_creator_origin`) and every card created with / linked under it
(`parents`, `link_tasks`) a copy of the origin row, kinds included. "A chat already subscribed on
an ancestor" therefore needs no new surface. The remaining case — a worker pointing its own card
at a chat its creator did not choose — is a routing-authority escalation the CLI fence correctly
forbids. The creator decides, at create time, with the flag.

### 2.3 Narrowings against the card body (each a decision, with reason)

| Card body suggested | Decided | Reason |
|---|---|---|
| kinds completed + blocked, gave_up, crashed, timed_out | **completed, blocked, gave_up** | `crashed` / `timed_out` are re-queued by the dispatcher (failure_limit 3); their terminal form is `gave_up`. A crash ping followed by a successful picture is the clutter the operator ruled against. |
| row written "when the caller is a gateway chat session" (silent otherwise) | **fail-before-create** when the flag cannot be honoured | The failure being fixed is "the picture silently never comes". An explicit request that cannot be met must be a tool error with no card created, so the chat seat can fall back (omit the flag; the watcher still delivers in ≤5 min). |
| delivery_mode "notify" | "notify" for a NEW row; an EXISTING row for the same chat keeps its mode, kinds are unioned | Same rule `_maybe_auto_subscribe` already follows (L1336-1341): an opt-in must never turn a passive destination into a wake, nor silently turn a wake row passive. |
| — | TUI / local / api_server callers refused | Session-bound platforms (`_SESSION_BOUND_PLATFORMS`, notifier L178) have no push channel; a passive row there delivers nothing (api_server needs a wake). Native media is a push-platform feature. |
| — | dispatcher-owned worker callers refused | A worker's origin is its card, not a chat; its children inherit the card's rows already (2.2). Any session env a worker sees is not its own chat. |

## 3. Normative spec (implementation card conforms to this)

### 3.1 Schema — `tools/kanban_tools_schemas.py` `KANBAN_CREATE_SCHEMA` (L395)

Add one property, after `goal_max_turns`/`completion_contract` (placement free):

```python
"reply_to_origin": _prop("boolean", (
    "Chat seats only. When true, this card's result (the completion line plus any "
    "pictures/videos declared in kanban_complete artifacts) and a block or give-up "
    "notice are sent back to the chat you are talking in, within seconds. Only this "
    "card (and cards spawned under it) is affected. Fails, creating nothing, when "
    "called from a worker or from a session with no push chat (CLI, cron, TUI, API)."
)),
```

### 3.2 Constant — `hermes_cli/kanban_db_notify.py`

```python
REPLY_TO_ORIGIN_KINDS: tuple[str, ...] = ("completed", "blocked", "gave_up")
```

One owner; tests and the handler import it. Every member must be in the notifier's
`TERMINAL_KINDS` (assert this in a test so a later TERMINAL_KINDS edit cannot silently drop one).

### 3.3 Handler — `tools/kanban_tools.py` `_handle_create` (L1184)

Order of operations (all inside the existing handler; no kernel/DB-schema change):

1. Parse: `reply = _parse_bool_arg(args, "reply_to_origin")` next to `triage`/`goal_mode` (L1200).
2. **Pre-create validation** (before `kb.create_task`, so a refusal creates nothing):
   - if `reply` and `os.environ.get("HERMES_KANBAN_TASK") and _is_dispatcher_owned_worker()` →
     `_Reject("reply_to_origin is for chat seats; a worker's new cards already inherit the "
     "origin chat of the card it is working on")`.
   - `target = _resolve_notify_target()` (reuse unchanged). If `reply` and
     (`target is None` or `target["platform"].lower() in {"tui", "local", "api_server"}`) →
     `_Reject("reply_to_origin needs a gateway chat session (telegram, discord, slack, ...); "
     "this caller has none — omit the flag")`.
     Define the platform set once (import `_SESSION_BOUND_PLATFORMS` from the notifier module or
     move it to `kanban_db_notify` and re-export; do NOT duplicate the literal).
3. `kb.create_task(...)` unchanged.
4. **After create, before `_maybe_auto_subscribe`:** new helper
   `_subscribe_reply_to_origin(conn, new_tid, target) -> dict`:
   - task already terminal (`status in {"done", "archived"}` — reachable via `idempotency_key`
     dedupe) → write nothing, return `{"status": "task_already_done"}`.
   - existing row for the same `(task, platform, chat_id, thread_id or "")` (inherited from a
     parent/creator, or explicit): if its kinds are NULL (unfiltered) → leave it; else call
     `add_notify_sub(..., kinds=<existing ∪ REPLY_TO_ORIGIN_KINDS>, delivery_mode=None)` so mode
     is untouched → return `{"status": "already_subscribed"}` or `{"status": "widened"}`.
   - else `add_notify_sub(conn, task_id=new_tid, **{**target, "delivery_mode": "notify",
     "kinds": REPLY_TO_ORIGIN_KINDS})` → `{"status": "subscribed"}`.
   - Every return also carries `"platform": target["platform"]` and `"kinds": [...]` as stored.
     Never echo chat_id / user ids in the tool result.
   - Any exception: `logger.warning("reply_to_origin subscribe failed for %s: %r", ...)`, return
     `{"status": "failed", "fallback": "board follow-through watcher (≤5 min)"}`; `ok` stays
     true — the card exists and bookkeeping must never fail `kanban_create` (same contract as
     `_maybe_auto_subscribe`).
5. `_maybe_auto_subscribe` runs after, unchanged. With the global switch on it finds the row
   from step 4 and returns `True` without rewriting it (existing L1338-1341 behaviour) — the
   explicit per-card intent wins.
6. Response: add `reply_to_origin=<dict from step 4>` only when the flag was true (absent key
   when false keeps every existing caller's response byte-identical).

### 3.4 What does NOT change

- `kanban.auto_subscribe_on_create`, `auto_subscribe_kinds`, `stream_notify_*`: not read by the
  new path, defaults untouched, no config migration.
- No existing `kanban_notify_subs` row is modified except the same-chat row of the card being
  created in this call (kinds widening, 3.3 step 4).
- Notifier, `_deliver_kanban_artifacts`, inheritance, GC: untouched.
- No new DB column, no new event kind, no CLI verb.

## 4. Test expectations (unit; `tests/tools/test_kanban_tools.py`)

Use a NON-worker fixture for the positive cases (the existing `worker_env` sets
`HERMES_KANBAN_TASK`; the flag refuses workers by design) — e.g. a `chat_env` fixture: isolated
`HERMES_HOME`, no `HERMES_KANBAN_TASK`, session bound via `set_session_vars(...)` (NOT env —
see the ContextVar quirk noted at test L1159-1161), config with `auto_subscribe_on_create: false`.

| # | Case | Expect |
|---|---|---|
| T1 | telegram session, flag true, global off | 1 row; `delivery_mode == "notify"`; `kinds == ["completed","blocked","gave_up"]`; `notifier_profile` = session profile; `chat_id`/`thread_id`/DM-topic `delivery_metadata` identical to what `_resolve_notify_target()` returns; response `reply_to_origin.status == "subscribed"`; `subscribed` False |
| T2 | telegram session, flag absent / false, global off | 0 rows; no `reply_to_origin` key in response |
| T3 | no session (CLI/cron) + flag true | tool error; **no task row created** (count tasks before/after) |
| T4 | TUI (`HERMES_SESSION_KEY` only) + flag true; api_server + flag true | tool error; no task created |
| T5 | dispatcher-owned worker (`worker_env`) with a telegram session bound + flag true | tool error; no task created |
| T6 | parent card holding a notify+wake row (kinds `blocked`) for the same chat; create child with `parents=[parent]` + flag | still 1 row for that chat; mode stays `notify+wake`; kinds == union; status `widened` |
| T7 | `idempotency_key` hits an existing DONE task + flag | no new row; status `task_already_done` |
| T8 | global `auto_subscribe_on_create: true` + flag | 1 row, `notify`, REPLY kinds (auto path did not overwrite to notify+wake) |
| T9 | `add_notify_sub` raises | `ok` true, task exists, status `failed`, WARNING logged |
| T10 | `set(REPLY_TO_ORIGIN_KINDS) <= set(TERMINAL_KINDS)` | passes |
| T11 | claim path: row from T1, append `crashed` then `completed` events; `claim_unseen_events_for_sub(kinds=TERMINAL_KINDS)` | returns only the `completed` event |
| T12 | schema: `reply_to_origin` declared boolean in `KANBAN_CREATE_SCHEMA` | passes (and any schema/handler arg-parity test stays green) |

Plus: the whole existing `tests/tools/test_kanban_tools.py` and `tests/hermes_cli/test_kanban_*notify*`
files green, attributed by ID-set baseline diff against `9e320f4932` (skill ci-standing-containers).

Containers: `hermes-upstream:fresh` via `ci/hermes-upstream/run-branch.sh <worktree>` (feature is
upstream-shaped) AND `hermes-estate-twin` via `twin-clone-test --ref <sha>` (it ships as an estate
hotfix). Receipts pin image tag + sha / sync stamp. `python3 scripts/check --only health` on the
host for the touched paths.

## 5. Live proof (deploy + probe card)

PROOF-BAR: on a non-production board on the live gateway running the hotfix, a card created with
`reply_to_origin=true` from a Telegram-bound chat context, completed with one PNG declared in
`kanban_complete(artifacts=[...])`, produces in `~/.hermes/logs/gateway.log` the line
`kanban notifier: delivered completed event for <card> to telegram/<chat> on board <probe-board>`
within 5 s (+ upload time) of the `completed` event's `created_at`, and the PNG arrives in that
chat as a native photo (Telegram message id recorded); a sibling card created in the same context
WITHOUT the flag has zero `kanban_notify_subs` rows. Opposite result (no line, line > 10 s after
completion, document instead of photo, or a row on the unflagged card) = FAILS.

Probe shape (keeps it off production boards and off the operator's attention budget):
- board: a throwaway board (e.g. `reply-probe`), archived after; the gateway's notifier ticks
  every board via `_list_boards`.
- caller: an in-process script on the gateway host calling `tools.kanban_tools._handle_create`
  under `set_session_vars(platform="telegram", chat_id=<operator DM chat id>, profile="swco-butler",
  ...)` and no `HERMES_KANBAN_TASK` — the same code path a gateway chat turn takes. A genuine
  chat-turn run (operator asks swco-butler) is OPTIONAL and only with his consent.
- completion: `kanban_complete` on the probe card with a small PNG (e.g. a generated 64×64 test
  image) as the declared artifact; then a second unflagged card, completed, no row.
- receipts: card ids, the `delivered completed event` log line with timestamp, the completed
  event `created_at`, the Telegram message id of the photo, `sqlite3` dump of
  `kanban_notify_subs` for both cards. The notifier does not log the sent message id at
  9e320f4932; take it from the Telegram adapter's send log if present, else record "not logged"
  as a FINDING (not a probe failure) and add the operator's confirmation that the photo arrived.
- The operator receives exactly one line + one picture in his swco-butler DM, labelled probe.

## 6. Watcher hand-off (designed here; built only after §5 passes, on its own card)

The baseline watcher stays live and unchanged until §5 passes. Then, to avoid double delivery,
`board-followthrough.py` gains ONE predicate, using columns that already exist:

```
notifier_has(card, kind, event_id, route) :=
  EXISTS row in kanban_notify_subs
   WHERE task_id = card AND platform = 'telegram' AND chat_id = route.home_chat_id
     AND (kinds IS NULL OR kind IN split(kinds, ','))
     AND last_ping_event_id >= event_id
notifier_owes(card, kind, route) := same row exists with the kind in its kinds,
                                    but last_ping_event_id < event_id
```

- **Landing text** for root R (event = R's latest `completed` event id): `notifier_has` → do not
  send; record the root as landed with `sent: "notifier"`; still post the
  `FOLLOW-THROUGH-SENT:` receipt comment ("delivered by the gateway notifier, ping event N") so
  the butler can answer questions about it.
- **Media**, per chain member M: skip M's attachments when `notifier_has(M, "completed", …)`.
  Members without a row keep today's behaviour (a chain can be mixed).
- **Block / give-up notices** for event E on card C: skip when `notifier_has(C, E.kind, E.id)`.
- **Grace**: `notifier_owes` and the event is < 600 s old (two watcher ticks) → defer this item,
  do not advance its state; retried next tick. ≥ 600 s → send as today (failover). A notifier
  delivery that lands after the failover duplicates once — accepted, bounded, rare (gateway down
  ≥ 10 min).
- Telegram DM chat ids are the user id, identical across bots, so a row created from the default
  chat for a butler-owned board compares equal to the butler route (and the notifier renders it
  through the board owner's bot anyway, `_derive_board_render_profile`).
- Tests: `--fake-send` + `--db SLUG=PATH` fixtures for: row pinged → no send + receipt; row owes,
  fresh → deferred; row owes, stale → sent; no row → unchanged output byte-for-byte.

## 7. Alternatives rejected

- **Turn on `auto_subscribe_on_create` (global).** Re-arms every card every chat seat creates;
  exactly the clutter the operator ruled out.
- **Worker self-subscribe tool (piece 2).** See 2.2.
- **Lift the CLI fence for `notify-subscribe`.** Opens a worker → arbitrary-chat route; the fence
  is a security boundary, not a bug.
- **Faster watcher (cron `*/1`).** No Hermes change, ~30 s mean latency, but still a 60 s-floor
  poll at 5× the all-board read cost; second-class to an existing 5 s native path. Kept as an
  operator-optional stopgap only.
- **Wake the butler instead (notify+wake) and let it reply with the media.** Spends a model turn
  per picture and the media upload is already done by the notifier; passive is strictly cheaper.

## 8. Consequences

- A chat seat (butler) gets result delivery in seconds per card, opt-in, with no global change.
- Rows inherit: a generation card whose worker spawns sub-cards (e.g. a review card) will also
  ping the chat when those finish (same kinds). This is the existing ACK-edge invariant and the
  reason piece 2 is unnecessary; it is a mild noise risk for multi-card generation chains.
- The passive ping is not mirrored into the butler's session transcript; if the operator replies
  "make it bluer", the butler reads the board (card id is in the ping header) — as today.
- Residual: the notifier records `last_ping_event_id` after the text ping; artifact upload errors
  are logged at WARNING and not checkpointed. After the §6 hand-off, an upload failure is not
  retried by the watcher. Accepted for v1; see falsifiers.
- Butler skills/SOUL must be taught to pass `reply_to_origin=true` on generation cards — an
  adoption step owned by the gargantua01 chain (t_3f7672a5), after deploy; not this chain.

## 9. Non-goals

- No change to the notifier, artifact uploader, inheritance, stream rows or GC.
- No worker-side subscribe surface; no CLI verb; no new DB column or event kind.
- No TUI/desktop/api_server delivery of the result.
- No change to `board-followthrough.py` until §5 passes (then only §6).
- No change to any gargantua01 card, skill or SOUL from this chain.
- No upstream filing (that is a separate G-06/G-46 decision for the operator).

## 10. Revisit when (falsifiers)

- The live probe (§5) shows the photo arriving as a document, late (> 10 s), or not at all —
  the "delivery leg already exists" premise is false; fix the leg before shipping the flag.
- An artifact upload WARNING (`image batch upload failed` / `artifact upload (...) failed`)
  appears for a reply_to_origin card after the §6 hand-off — add an artifact checkpoint
  (`last_artifact_event_id`) or keep the watcher sending media for such cards.
- Inherited pings from sub-cards draw operator complaints — mark origin rows as
  non-inheriting for `completed` (needs a column) or restrict to the root.
- Upstream ships an equivalent per-card subscribe parameter — rebase onto it, drop the hotfix.
- The operator re-enables `auto_subscribe_on_create` globally — the flag becomes a kinds/mode
  override only; re-check T8.
