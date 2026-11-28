# PORT-NOTES — durable-workers/v5 (39396c7d09 → 91b6c847b8)

## Lineage
- Base: 39396c7d09 (local/hotfix-carried-2026-11-21-0234)
- Tip: 91b6c847b8
- Source: 657982d3b1..e99d0e5466 (40 commits)
- Ported: 30 commits (10 harness-only skipped) + 3 v5-compat fixups (321c41579d/fbd3d7358b/91b6c847b8)
- merge-base: 39396c7d09

## Skipped commits (harness-only, empty after strip)
a6517068c6, 0544e0e0ff, fc3ffb49f8, 405c5db964, c5ac353843, 160f3d0a58, 22b5ba0e58, c85fcae923, e85d68ec95, e99d0e5466

## Conflicts resolved

### 1. agent/managed_worker.py (d9a2b7f530, 1c8a930f48)
- HEAD added `_drain_background_delegations` on EOF; v4 replaces read() with detached logic. Took v4's detached path (spec: worker detaches, not drains). Preserves v4 behaviour.

### 2. gateway/run_shutdown.py (d9a2b7f530, multiple)
- `_kanban_detached_count()` subtraction: kept both `_active_async_delegation_count()` (HEAD) and detached subtraction (v4). Merged.

### 3. gateway/session_authority.py (27211884db, 3b96eaf2d9, a9bbbbfcde, 03760e8949)
- Boot settlement: v4 adds exclude_execution_ids for detached workers; HEAD adds backfill calls. Merged: compute exclude set then pass to settle_recovered_unattended, then run backfills.
- receipt() fallback: v4 adds LiveSession.settling fallback for adopted workers; ported RuntimeStoreError→AuthorityRefusal.
- S-12 session_id exclusion: v4 filters by both execution_id and target_session_id.
- Post-port compat (91b6c847b8): `admission_row` now handles dict inputs (tests pass dicts, live uses dataclass records); `receipt` wraps `authority_persistence().admissions` in try/except for test-constructed authorities via `__new__`.

### 4. gateway/session_unattended_unknown.py (27211884db, 3fe43ac5de)
- _unattended_unknown() gains exclude_execution_ids param; merged with HEAD's admission_row mapping.

### 5. hermes_cli/kanban_worker_client.py (c7042ffc9e, c29d6fc3d5)
- _restartable() helper + _TRANSIENT_OWNER_STATES/_TRANSIENT_RPC_REASONS/_RESTART_CONTROL_REASONS ported (absent owner-gap + runtime_exited start-race) but conflict resolution left run() calling base gateway_owner_restart.restartable (line 91) — dead code, broke S-12 restart window. Fixed post-port: run() now calls local _restartable(exc); removed base import from run(); added comment that local sets intentionally differ from gateway_owner_restart (shared with cli_init_mixin). Wiring test test_s12_run_wiring_uses_local_restartable guards it. Previous intermediate broken commit b38b918389 also dropped constants; fixed in 800ef2be3c.

### 6. gateway/session_managed_worker.py (5b1bda0e21)
- managed_worker lost handler: HEAD uses storage_user_copy.error_type_name, v4 uses RuntimeStoreError name. Kept HEAD's import + v4's S-12 guards.

### 7. agent/turn_facade_lease.py (1c8a930f48)
- stale_epoch handling: v4 adds epoch refresh on stale_epoch; ported hermes_state_errors import to storage_errors.is_lock_contention.
- Post-port compat (91b6c847b8): `refresh_tick` first-persistence access via `getattr`; stale_epoch retry uses same backend as initial call (persistence vs db), not hardcoded `self.db`.

### 8. persistence/sqlite/_state/errors.py + persistence/core/errors.py + persistence/sqlite/authority/_runtime.py (fc62177575)
- hermes_state_runtime.py deleted upstream (be3d6affc8). Its _epoch detail fix (current_epoch in stale_epoch) ported to persistence/sqlite/authority/_runtime.py.
- hermes_state_errors.py worker_persistence bucket: HEAD already has it in _state/errors.py, added to core/errors.py.
- Post-port compat (91b6c847b8): `storage_errors.py` gains `_PERSISTENCE_CAUSE_BY_PHRASE` entry for `worker_persistence` (markers: workerpersistenceerror, pending_receipt, stale_epoch, worker_persistence) — the v4 hermes_state_errors.py phrase table was not ported to the new storage_errors taxonomy.

### 9. gateway/kanban_detached_supervisor.py (test fixup)
- Still imported from hermes_state_runtime.get_session_admission; patched to try new persistence.sqlite.authority._admission_store first.

### 10. gateway/session_persistence.py (91b6c847b8)
- `authority_persistence()` now falls back to `db`/`_db` when `persistence` attr missing (test constructs via `__new__`).

## hermes_state_runtime.py relocation map
| Old | New |
|-----|-----|
| hermes_state_runtime._epoch(detail) | persistence/sqlite/authority/_runtime._epoch(detail) |
| hermes_state_runtime.RuntimeStoreError | persistence/core/errors.AuthorityRefusal (or .FenceStale) |
| hermes_state_errors.classify_persistence_error | storage_errors.classify_persistence_error (via _state/errors.py) |
| hermes_state_errors.PERSISTENCE_ERROR_CAUSES | persistence/core/errors.PERSISTENCE_ERROR_CAUSES |
| hermes_state_runtime.get_session_admission | persistence/sqlite/authority/_admission_store.get_session_admission |
| hermes_state_errors worker_persistence phrase table | storage_errors._PERSISTENCE_CAUSE_BY_PHRASE entry |

## Known gaps
- Intermediate commit b38b918389 is broken (references undefined _TRANSIENT_* constants); fixed in next commit. Tip is correct.
- Twin own suites: 55/55 green (4 files: 35+9+2+9, twin-final @ 91b6c847b8, STALE 22h, sha256:97f7e4b6).
- Sibling: 74/74 green at base 39396c7d09 vs 74/74 at tip — 0 new failures.
- Live checkout untouched.
- Drill AC4: REAL gateway SIGTERM timing harness staged at /tmp/extract-harness/harness-r20/ (needs base/tip pin update for 39396c7d09→91b6c847b8); 30min+2 runs via twin drill-gateway.

## Worktree
/home/arch/.hermes/hermes-agent-wts/t_3fd0add3 on branch durable-workers/v5
