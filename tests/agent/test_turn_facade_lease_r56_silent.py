"""D10 r56: silent-never-lands — adopt-extended row but worker authority re-read never lands.

Forced double-restart path: completer gateway's adopt DID extend the committed
session_turn_leases row (turn lease refreshed exp=+300s, SUT-recorded at
13:38:37,772Z), yet the turn's own in-flight renewal never landed and the
exhausted-authority guard killed at completer-adopt-T+11.313s with
ZERO worker.persist refused / stale_epoch / reconciled / grace lines (r55
receipt: 0 vs 3 at r54-884, byte-identical staged shape). The r55
convergence machinery never engaged because there were no refusals to converge.

Root cause: _refresh_authority_from_db's non-contention read failures were
misclassified as definitive "not-extended" (return False) instead of unknown.
After the second cgroup-kill, the worker's store view can throw a transient
non-contention exception (stale handle, closed connection, transient I/O) that
is_lock_contention() does not recognise; the row IS extended on disk but the
re-read cannot see it. Returning False kills the turn via "stayed locked
through its lifetime" even though the next tick would have seen the extension.

Fix: transient read failures (any exception not recognised as lock contention)
are unknown → return None → _stop_on_exhausted_authority grants one-tick grace
instead of killing. Only a successful read that returns a non-extended expiry
is a definitive miss.

Causal discriminator: real sqlite store, real epoch fence, real double bump +
gateway re-arm; asserts ZERO refusals shape, row extended, authority re-read
transient failure → at parent 67dbfb88f4 the turn dies (False), at fixed tip
it gets grace (None) and survives.
"""
import threading
import time
from types import SimpleNamespace
from unittest.mock import MagicMock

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


def _real_store(path, session_id="s1"):
    from persistence_assembly import open_persistence, profile_scope
    from tests.fixtures.storage_seed import seed_session
    handle = open_persistence(profile_scope(home=path))
    seed_session(handle, session_id, "test")
    assert handle.coordination.try_acquire_turn_lease(session_id=session_id, holder="h-real")
    return handle


def _mock_coordination(handle, expires_fn=None):
    coord = MagicMock(wraps=handle.coordination)
    if expires_fn is not None:
        coord.turn_lease_expires_at = expires_fn
    mock_persistence = MagicMock()
    mock_persistence.coordination = coord
    mock_persistence.read_only = False
    return mock_persistence


def test_r56_silent_never_lands_transient_read_failure_grants_grace(tmp_path, caplog):
    """Adopt extended the committed row, but worker's authority re-read throws a
    transient non-contention exception (stale handle after double-restart).
    At r55 this was definitive miss → death; after fix it is unknown → grace.
    Asserts ZERO refusals shape: no stale_epoch, no reconciled, no contention.
    """
    handle = _real_store(tmp_path, "s1")
    # Simulate completer adopt extending the row by +300s
    handle.coordination.refresh_turn_lease(session_id="s1", holder="h-real", ttl_seconds=300.0)
    committed = handle.coordination.turn_lease_expires_at(session_id="s1", holder="h-real")
    assert committed > time.time() + 250, "adopt extension must be visible on disk"

    agent = _wired_agent("s1")
    interrupts = []
    agent.interrupt = lambda msg, **kw: interrupts.append(msg)

    # Lease nearly expired locally (simulates in-flight renewal that never landed)
    lease = DurableTurnLease(agent, None, "s1", "h-real", expires_at=time.time() + 1.0, persistence=handle)
    lease.turn_active = True

    # Simulate transient read failure: worker store view throws generic exception
    # (not lock contention, not stale_epoch — the silent shape)
    def transient_failure(*, session_id, holder):
        raise RuntimeError("transient: stale store handle after double-restart")

    mock_persist = _mock_coordination(handle, expires_fn=transient_failure)
    lease.persistence = mock_persist

    # Need a db fallback that also fails transiently (covers all paths)
    mock_db = MagicMock()
    mock_db.session_turn_lease_expires_at = MagicMock(side_effect=RuntimeError("transient db"))
    mock_db._read_one = MagicMock(side_effect=RuntimeError("transient _read_one"))
    lease.db = mock_db

    with caplog.at_level("INFO", logger="run_agent"):
        result = lease.refresh_tick()

    # Fixed tip: transient failure → unknown → grace (None), not death (False)
    # Also asserts zero-refusal shape: no stale_epoch, no reconciled, no lock contention
    assert result is None, f"expected grace (None), got {result}"
    assert interrupts == [], f"turn must not die on transient read failure: {interrupts}"
    assert lease._authority_deadline > time.time() + 30, "grace deadline not granted"
    # Zero-refusal shape assertions (the discriminator must not drive refuse path)
    assert "stale_epoch" not in caplog.text.lower()
    assert "reconciled to epoch" not in caplog.text
    assert "database is locked" not in caplog.text.lower()
    handle.close()


def test_r56_silent_never_lands_full_real_double_bump_gateway_rearm(tmp_path):
    """Full-real twin probe: real sqlite, real epoch fence, real double bump +
    gateway re-arm extending the row, worker's next authority re-read must
    survive via real store (not mock) even if one tick was missed.

    Drives the same shape end-to-end: two epoch bumps (owner_epoch 1→2→3),
    gateway re-arm via direct state.db update (profile-home path), worker lease
    row adopt-extended, worker's deadline nearly expired but real re-read finds
    the extension.
    """
    from persistence_assembly import open_persistence, profile_scope
    from tests.fixtures.storage_seed import seed_session

    # Use real profile home for both worker and gateway (same state.db file)
    home = tmp_path / "phome"
    home.mkdir()
    # Seed session and acquire lease as worker
    h_worker = open_persistence(profile_scope(home=home))
    seed_session(h_worker, "s1", "test")
    assert h_worker.coordination.try_acquire_turn_lease(session_id="s1", holder="h-real")
    orig_exp = h_worker.coordination.turn_lease_expires_at(session_id="s1", holder="h-real")

    # First epoch bump + re-arm (successor adopt)
    h_gateway1 = open_persistence(profile_scope(home=home))
    assert h_gateway1.runtime.begin_epoch(instance_id="succ") == 1
    # Simulate gateway re-arm: direct DB write + lease refresh (same txn as production _refresh_turn_lease)
    import sqlite3, pathlib, time as _t
    sdb = home / "state.db"
    conn = sqlite3.connect(str(sdb), timeout=5)
    conn.row_factory = sqlite3.Row
    try:
        # Walk to conversation_id same as production
        from persistence.sqlite.conversation._store.compression import _session_turn_lease_key_on_raw_conn
        ck = _session_turn_lease_key_on_raw_conn(conn, "s1")
        new_exp = _t.time() + 300.0
        rc = conn.execute("UPDATE session_turn_leases SET expires_at=? WHERE conversation_id=?", (new_exp, ck)).rowcount
        assert rc == 1, f"gateway re-arm must update row, got {rc}"
        conn.commit()
    finally:
        conn.close()
    mid_exp = h_worker.coordination.turn_lease_expires_at(session_id="s1", holder="h-real")
    assert mid_exp > orig_exp

    # Second epoch bump + re-arm (completer adopt)
    h_gateway2 = open_persistence(profile_scope(home=home))
    assert h_gateway2.runtime.begin_epoch(instance_id="comp") == 2
    conn = sqlite3.connect(str(sdb), timeout=5)
    conn.row_factory = sqlite3.Row
    try:
        ck = _session_turn_lease_key_on_raw_conn(conn, "s1")
        new_exp2 = _t.time() + 300.0
        rc = conn.execute("UPDATE session_turn_leases SET expires_at=? WHERE conversation_id=?", (new_exp2, ck)).rowcount
        assert rc == 1
        conn.commit()
    finally:
        conn.close()
    final_exp = h_worker.coordination.turn_lease_expires_at(session_id="s1", holder="h-real")
    assert final_exp > mid_exp
    assert final_exp > _t.time() + 250

    # Worker lease nearly expired locally — but real re-read must find extension
    agent = _wired_agent("s1")
    interrupts = []
    agent.interrupt = lambda msg, **kw: interrupts.append(msg)
    lease = DurableTurnLease(agent, None, "s1", "h-real", expires_at=_t.time() + 1.0, persistence=h_worker)
    lease.turn_active = True
    result = lease.refresh_tick()
    assert result is None, f"expected survive (None), got {result}"
    assert interrupts == []
    assert lease._authority_deadline > _t.time() + 250

    h_worker.close()
    h_gateway1.close()
    h_gateway2.close()
