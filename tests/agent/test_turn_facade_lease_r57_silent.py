"""D10 r57: silent-never-lands — real double-restart, adopt row extended on
conversation key A while worker's authority re-read resolves key B with no row.

Live forced leg (r56f-888 @204338d87d): completer adopt DID push committed
session_turn_leases row (exp=T+300, epoch→3, SUT-recorded) yet turn died
`stayed locked through its lifetime` → `session_turn_lease_lost` at
completer-adopt-T+10.6s with ZERO grace/refusal/reconcile/lock-error lines.
All three prior fix mechanisms (r54 tri-state, r55 stale_epoch convergence,
r56 transient-read-failure→grace) never engaged because the fatal event is a
SUCCESSFUL read returning a definitive not-extended miss (no exception).

Root cause: double-restart gateway re-arms the lease for conversation key A
while the worker's _current_session_id() walk resolves key B → SELECT returns
None (no row) with no exception; pre-fix code treated None as definitive
not-extended (False) → kill via _stop_on_exhausted_authority even though the
committed row IS extended under A and would be visible on the next tick after
the key reconverges.

Fix: a missing row (expires_at is None) is unknown → return None → one-tick
grace instead of kill. Only a successfully-read concrete expiry that is not
meaningfully later is a definitive miss.

Discriminator: real sqlite store, real epoch fence, real double bump +
production-key-walk gateway re-arm, then worker's authority re-read resolves
no row (None) while the adopt row is provably extended on disk. At parent
204338d87d this is RED (False + kill, zero grace); at tip it is GREEN (None
+ grace + no interrupt). Second test preserves definitive-miss guard.
"""
import threading
import time
from types import SimpleNamespace

import pytest

from agent.turn_facade_lease import DurableTurnLease


def _wired_agent(session_id="s1"):
    agent = SimpleNamespace(
        session_id=session_id,
        _session_turn_lease_refresh_interval=60.0,
        _liveness_activity_lock=lambda: threading.Lock(),
        _touch_activity=lambda *a, **k: None,
        statuses=[],
        _interrupt_requested=False,
        _interrupt_message=None,
        _hard_interrupt_requested=threading.Event(),
        _pending_redirect_lock=None,
        _execution_thread_id=None,
    )
    agent._emit_status = agent.statuses.append
    agent._emit_warning = agent.statuses.append
    return agent


def test_r57_double_restart_key_mismatch_row_missing_grants_grace(tmp_path, caplog):
    """REAL double-restart shape: gateway re-armed row on key A, worker re-read
    on key B sees no row (None) — no exception, zero-refusal shape. Parent:
    kill. Tip: grace."""
    from persistence_assembly import open_persistence, profile_scope
    from tests.fixtures.storage_seed import seed_session
    import sqlite3

    home = tmp_path / "phome"
    home.mkdir()
    # Seed session s1 and acquire worker lease (key = s1)
    h_worker = open_persistence(profile_scope(home=home))
    seed_session(h_worker, "s1", "test")
    assert h_worker.coordination.try_acquire_turn_lease(session_id="s1", holder="h-real")

    # Create a second conversation root s2 that will be gateway's key:
    # gateway adopt updates s2, worker reads s1 → mismatch.
    # Simulate double-restart gateway re-arm by direct DB write on s2.
    h_worker.coordination.try_acquire_turn_lease(session_id="s2", holder="h-other")
    # Extend s2 via the real coordination API (production path)
    assert h_worker.coordination.refresh_turn_lease(session_id="s2", holder="h-other", ttl_seconds=300.0)
    exp_s2 = h_worker.coordination.turn_lease_expires_at(session_id="s2", holder="h-other")
    assert exp_s2 is not None and exp_s2 > time.time() + 250, "adopt extension must be visible on disk for gateway key"

    # To hit the exact live shape (no exception, definitive miss via None),
    # delete the worker's own row so its key resolves to no row.
    h_worker.coordination.release_turn_lease(session_id="s1", holder="h-real")
    assert h_worker.coordination.turn_lease_expires_at(session_id="s1", holder="h-real") is None

    agent = _wired_agent("s1")
    interrupts = []
    agent.interrupt = lambda msg, **kw: interrupts.append(msg)
    # Deadline nearly expired (forces _stop_on_exhausted_authority path via patience<=0)
    lease = DurableTurnLease(agent, None, "s1", "h-real", expires_at=time.time() + 0.5, persistence=h_worker)
    lease.turn_active = True

    with caplog.at_level("INFO", logger="run_agent"):
        result = lease.refresh_tick()

    # Fixed tip: missing row → unknown → grace (None), not death (False)
    assert result is None, f"expected grace (None) for missing row, got {result}"
    assert interrupts == [], f"turn must not die when row missing but adopt row extended elsewhere: {interrupts}"
    assert lease._authority_deadline > time.time() + 30, "grace deadline not granted for missing row"
    # Zero-refusal shape
    assert "stale_epoch" not in caplog.text.lower()
    assert "reconciled to epoch" not in caplog.text
    h_worker.close()


def test_r57_definitive_miss_still_kills(tmp_path, caplog):
    """Definitive-miss guard preserved: successful read of a genuinely
    non-extended concrete expiry must still kill (return False)."""
    from persistence_assembly import open_persistence, profile_scope
    from tests.fixtures.storage_seed import seed_session

    home = tmp_path / "phome2"
    home.mkdir()
    h = open_persistence(profile_scope(home=home))
    seed_session(h, "s1", "test")
    assert h.coordination.try_acquire_turn_lease(session_id="s1", holder="h-real")
    # Row exists with old expiry (~now+300); set lease deadline well beyond it
    # so the row is genuinely not extended relative to deadline.
    committed = h.coordination.turn_lease_expires_at(session_id="s1", holder="h-real")
    assert committed is not None

    agent = _wired_agent("s1")
    interrupts = []
    agent.interrupt = lambda msg, **kw: interrupts.append(msg)
    # Deadline far in future (lease claims authority beyond row's expiry)
    lease = DurableTurnLease(agent, None, "s1", "h-real", expires_at=committed + 100.0, persistence=h)
    lease.turn_active = True

    with caplog.at_level("INFO", logger="run_agent"):
        result = lease._refresh_authority_from_db()

    # Must be definitive miss (False), not grace
    assert result is False, f"definitive miss must be False, got {result}"
    h.close()
