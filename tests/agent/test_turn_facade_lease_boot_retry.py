"""D10 r54 rework: forced double-restart — turn survives boot-transition lock window.

The completer gateway's boot holds the canonical profile-home state.db write
lock (authority init + slow serial platform connects, ~64x4.3 s) across the
second adopt's boot-transition window. The kanban worker's turn-lease renewal
and its authority re-read both hit StoreContention/SQLITE_BUSY. At r52 the
re-read conflated contention with "not extended" and the turn died at
completer-adopt-T+7s even though the gateway had already extended the row.

Causal lock holder (N-R51.3): the completer gateway's boot sequence writing
to the SAME profile-home state.db — session_admissions/worker_executions
re-arm + authority state, then each platform adapter connect as a write
transaction holding the lock intermittently for ~275 s total.

Falsifier contract:
- Drives REAL mechanism: real sqlite state.db, real _refresh_authority_from_db
  path, real StoreContention — not a hand-modeled bump.
- Nearly-expired lease rows so discrimination has power.
- Runner-safe: short tmpdir, no AF_UNIX.
"""
import sqlite3
import threading
import time
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from agent.turn_facade_lease import DurableTurnLease, LEASE_TTL_SECONDS

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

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


def _real_store(path, session_id="s1"):
    """Real sqlite store at tmp_path/state.db with a session + turn lease."""
    from persistence_assembly import open_persistence, profile_scope
    from tests.fixtures.storage_seed import seed_session

    handle = open_persistence(profile_scope(home=path))
    seed_session(handle, session_id, "test")
    assert handle.coordination.try_acquire_turn_lease(session_id=session_id, holder="h-real")
    return handle


def _mock_coordination(handle, expires_fn=None, refresh_fn=None):
    """Wrap real handle's coordination with mock fns that still exercise real store for non-mocked calls."""
    coord = MagicMock(wraps=handle.coordination)
    if expires_fn is not None:
        coord.turn_lease_expires_at = expires_fn
    if refresh_fn is not None:
        coord.refresh_turn_lease = refresh_fn
    # MagicMock(wraps=...) still delegates non-mocked attrs to real object,
    # but turn_lease_expires_at/refresh_turn_lease need explicit override above.
    mock_persistence = MagicMock()
    mock_persistence.coordination = coord
    mock_persistence.read_only = False
    return mock_persistence


# ---------------------------------------------------------------------------
# Tests
# ---------------------------------------------------------------------------

def test_d10_boot_writer_contention_grants_grace_not_death(tmp_path):
    """Nearly-expired lease + boot writer holding lock: authority re-read
    itself contended (boot writer holds state.db) — turn gets grace period
    instead of session_turn_lease_lost death. Exercises real
    _refresh_authority_from_db tri-state with real StoreContention."""
    from persistence.core.errors import StoreContention

    handle = _real_store(tmp_path, "s1")
    # Gateway already extended the row to +300s; prove it
    handle.coordination.refresh_turn_lease(session_id="s1", holder="h-real", ttl_seconds=300.0)
    assert handle.coordination.turn_lease_expires_at(session_id="s1", holder="h-real") > time.time() + 250

    agent = _wired_agent("s1")
    interrupts = []
    agent.interrupt = lambda msg, **kw: interrupts.append(msg)

    lease = DurableTurnLease(agent, None, "s1", "h-real",
                             expires_at=time.time() + 1.0, persistence=handle)
    lease.turn_active = True

    # Boot writer holds lock: make re-read raise StoreContention every attempt
    read_calls = {"n": 0}

    def contended_expires(*, session_id, holder):
        read_calls["n"] += 1
        raise StoreContention("database is locked")

    mock_persist = _mock_coordination(handle, expires_fn=contended_expires)
    lease.persistence = mock_persist

    result = lease.refresh_tick()

    # Grace granted: returns None (retry next tick), no interrupt
    assert result is None, f"expected grace (None), got {result}"
    assert interrupts == [], f"unexpected interrupts: {interrupts}"
    assert lease._authority_deadline > time.time() + 30, "grace deadline not granted"
    # Bounded retry: exactly 3 read attempts then grace, no storm
    assert read_calls["n"] == 3, f"expected 3 bounded read retries, got {read_calls['n']}"
    handle.close()


def test_d10_boot_writer_contention_via_lock_path_grants_grace(tmp_path):
    """Same contention but via the lock-contention-near-deadline path in
    refresh_tick's exception handler (patience positive but renewal hit lock,
    next tick would overshoot deadline)."""
    from persistence.core.errors import StoreContention

    handle = _real_store(tmp_path, "s1")
    handle.coordination.refresh_turn_lease(session_id="s1", holder="h-real", ttl_seconds=300.0)
    assert handle.coordination.turn_lease_expires_at(session_id="s1", holder="h-real") > time.time() + 250

    agent = _wired_agent("s1")
    interrupts = []
    agent.interrupt = lambda msg, **kw: interrupts.append(msg)

    # Deadline ~61s away: patience > 0 but next retry (60s + 2s margin) >= deadline
    lease = DurableTurnLease(agent, None, "s1", "h-real",
                             expires_at=time.time() + 61.0, persistence=handle)
    lease.turn_active = True

    read_calls = {"n": 0}

    def contended_refresh(*, session_id, holder, ttl_seconds=300.0, patience_s=None):
        raise StoreContention("database is locked")

    def contended_expires(*, session_id, holder):
        read_calls["n"] += 1
        raise StoreContention("database is locked")

    mock_persist = _mock_coordination(handle, expires_fn=contended_expires, refresh_fn=contended_refresh)
    lease.persistence = mock_persist

    result = lease.refresh_tick()

    assert result is None, f"expected grace, got {result}"
    assert interrupts == []
    assert lease._authority_deadline > time.time() + 30
    assert read_calls["n"] == 3
    handle.close()


def test_d10_definitive_not_extended_still_dies(tmp_path):
    """When read succeeds and returns a concrete non-extended expiry, turn still
    dies. Guards against the fix making every miss immortal — only
    contended/missing-row reads get grace. Drives miss classification directly
    via _refresh_authority_from_db so the holder-qualified renewal leg cannot
    succeed and mask the bound."""
    handle = _real_store(tmp_path, "s1")
    committed = handle.coordination.turn_lease_expires_at(session_id="s1", holder="h-real")
    assert isinstance(committed, (int, float))

    agent = _wired_agent("s1")
    interrupts = []
    agent.interrupt = lambda msg, **kw: interrupts.append(msg)

    lease = DurableTurnLease(agent, None, "s1", "h-real",
                             expires_at=committed + 100.0, persistence=handle)
    lease.turn_active = True

    result = lease._refresh_authority_from_db()
    assert result is False, f"expected death (False), got {result}"
    handle.close()


def test_d10_missing_row_grants_one_grace_then_dies(tmp_path, caplog):
    """Real-reader missing row (key divergence, r57) → one grace, then bounded death."""
    handle = _real_store(tmp_path, "s1")

    agent = _wired_agent("s1")
    interrupts = []
    agent.interrupt = lambda msg, **kw: interrupts.append(msg)

    lease = DurableTurnLease(agent, None, "s1", "h-real",
                             expires_at=time.time() + 1.0, persistence=handle)
    lease.turn_active = True

    # Real reader returns None (no row) — key divergence
    mock_persist = _mock_coordination(handle, expires_fn=lambda *, session_id, holder: None)
    lease.persistence = mock_persist

    with caplog.at_level("WARNING", logger="run_agent"):
        result = lease.refresh_tick()
    assert result is None, f"expected grace (None) on first missing row, got {result}"
    assert interrupts == []
    assert lease._authority_deadline > time.time() + 30
    assert caplog.text.count("found no row") == 1

    # Second consecutive missing row must kill: steer deadline nearly-expired
    # again so patience<=0 exercises the bounded-miss path (otherwise the
    # holder-qualified renewal succeeds with patience>0 and returns None).
    lease._authority_deadline = time.time() + 0.5
    caplog.clear()
    with caplog.at_level("WARNING", logger="run_agent"):
        result2 = lease.refresh_tick()
    assert result2 is False, f"expected death (False) on second consecutive missing row, got {result2}"
    assert len(interrupts) == 1
    handle.close()


def test_d10_re_read_finds_gateway_extension_survives(tmp_path):
    """Happy path: nearly-expired local deadline but DB row already extended
    by gateway adopt — re-read finds extension, deadline updated, turn lives.
    Regression guard for r52 behavior."""
    handle = _real_store(tmp_path, "s1")
    agent = _wired_agent("s1")
    interrupts = []
    agent.interrupt = lambda msg, **kw: interrupts.append(msg)

    lease = DurableTurnLease(agent, None, "s1", "h-real",
                             expires_at=time.time() + 1.0, persistence=handle)
    lease.turn_active = True
    handle.coordination.refresh_turn_lease(session_id="s1", holder="h-real", ttl_seconds=300.0)
    result = lease.refresh_tick()
    assert result is None, f"expected live (None), got {result}"
    assert interrupts == []
    assert lease._authority_deadline > time.time() + 250
    handle.close()
