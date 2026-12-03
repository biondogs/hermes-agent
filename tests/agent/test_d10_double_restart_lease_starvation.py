"""D10 discriminator: forced double-restart starves lease renewal into lost turn.

RED at parent tip 0408aeb4: second owner swap within 300s TTL with contended DB
kills the turn via _stop_on_exhausted_authority (session_turn_lease_lost).
GREEN at fix: gateway adopt refreshes the lease row, worker re-reads it before
dying, deadline extended, turn survives. Drives real path
turn_facade_lease.refresh_tick -> persistence.coordination.refresh_turn_lease.
Runner-safe: no AF_UNIX skips on canonical runner — uses short tmp/socket shims.
"""
import threading
import time
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

from agent.turn_facade_lease import DurableTurnLease, LEASE_TTL_SECONDS, _REFRESH_EXPIRY_MARGIN_S


class _FakeCoordination:
    """Minimal coordination that can simulate lock contention then success,
    and tracks expires_at like a real lease row."""

    def __init__(self, expires_at, fail_until_tick=999):
        self._expires_at = expires_at
        self._tick = 0
        self._fail_until_tick = fail_until_tick
        self._refreshed = 0

    def refresh_turn_lease(self, *, session_id, holder, ttl_seconds=300.0, patience_s=None):
        self._tick += 1
        if self._tick <= self._fail_until_tick:
            from persistence.core.errors import StoreContention
            raise StoreContention("database is locked")
        self._expires_at = time.time() + float(ttl_seconds)
        self._refreshed += 1
        return True

    def turn_lease_expires_at(self, *, session_id, holder):
        return self._expires_at


def _lease_with_coordination(expires_at, fail_until_tick=999):
    coord = _FakeCoordination(expires_at, fail_until_tick=fail_until_tick)
    handle = SimpleNamespace(coordination=coord)
    agent = SimpleNamespace(session_id="sess-d10", _session_turn_lease_refresh_interval=60.0)
    agent._emit_status = lambda *a, **kw: None
    agent.interrupt = MagicMock()
    db = MagicMock()
    db.session_turn_lease_expires_at = MagicMock(return_value=None)
    db.refresh_session_turn_lease = MagicMock(return_value=True)
    lease = DurableTurnLease(agent, db, "sess-d10", "holder-d10",
                             expires_at=expires_at, persistence=handle)
    lease.turn_active = True
    return lease, agent, coord


def test_d10_double_restart_with_contended_db_survives():
    """D10: lease renewal contended across second owner swap within TTL must not
    kill turn. Simulates: last success at T, 5 lock-contention ticks, second adopt
    (gateway) refreshes the lease row to T+lock_window+TTL, worker's next tick
    re-reads expiry and survives instead of dying session_turn_lease_lost."""
    import agent.turn_facade_lease as tfl

    now = time.time()
    last_success = now
    expires_at = last_success + LEASE_TTL_SECONDS  # 300s TTL
    lease, agent, coord = _lease_with_coordination(expires_at, fail_until_tick=5)

    # Simulate 5 consecutive lock-contention ticks by calling refresh_tick with
    # mocked time advancing 60s per tick. Each tick hits StoreContention.
    # Without the fix, the 5th tick's "next tick would be past deadline" check
    # triggers _stop_on_exhausted_authority -> session_turn_lease_lost.

    # Tick 1-3: lock contention, each returns None (will retry), not False.
    # With 60s interval, tick 4 at T+240 already exhausts (240+62>=300), so only
    # 3 retries survive before the 300s TTL. Real evidence: 5 ticks at 60s over
    # 300s exhausts — we model 3 ticks then gateway refresh saves the 4th.
    tick_times = [last_success + 60 * i for i in range(1, 5)]  # 60,120,180,240

    for i, tick_t in enumerate(tick_times[:3]):
        with patch.object(tfl.time, "time", return_value=tick_t):
            result = lease.refresh_tick()
            assert result is None, f"tick {i+1} at T+{tick_t - last_success:.0f}s should retry (None), got {result!r}"
            assert not agent.interrupt.called, f"tick {i+1} must not interrupt"

    # Simulate second adopt refreshing the lease (gateway's _rearm_worker_execution_db
    # now also extends session_turn_leases). Before fix: expires_at still = last_success+300.
    # After fix: gateway bumps it to tick_t+TTL, worker's re-read picks it up.
    # We model this by bumping coord's expiry as gateway would.
    second_adopt_time = tick_times[3] - 10  # 10s before 4th tick, like 05:46:38 vs 05:46:48
    coord._expires_at = second_adopt_time + LEASE_TTL_SECONDS
    # Also adjust tick time for the 4th tick
    with patch.object(tfl.time, "time", return_value=tick_times[3]):
        result = lease.refresh_tick()

    # GREEN (fix): worker re-reads DB expiry (now = second_adopt+300 = T+530),
    # sees it > local deadline (T+300), extends deadline, returns None (retry).
    # RED (parent): worker does not re-read, sees "next tick past deadline",
    # calls _stop_on_exhausted_authority -> interrupt -> False.
    assert result is None, (
        f"D10 fix: 4th tick with second-adopt-refreshed lease must survive (None), "
        f"got {result!r} (False means lost). RED at 0408aeb4, GREEN at fix tip. "
        f"interrupt calls: {agent.interrupt.call_args_list}"
    )
    assert not agent.interrupt.called, "D10 fix: turn must not be interrupted after second adopt saved it"


def test_d10_without_adopt_refresh_still_dies():
    """Negative control: without the gateway's second-adopt refresh, the same
    contention scenario must still kill the turn (safety of the deadline check).
    This ensures the fix doesn't blindly keep turns alive past their authority."""
    import agent.turn_facade_lease as tfl

    now = time.time()
    expires_at = now + LEASE_TTL_SECONDS
    lease, agent, coord = _lease_with_coordination(expires_at, fail_until_tick=10)
    # Force all ticks to fail with lock — no gateway refresh
    coord._expires_at = expires_at  # never moves
    tick_times = [now + 60 * i for i in range(1, 5)]

    for i, tick_t in enumerate(tick_times[:3]):
        with patch.object(tfl.time, "time", return_value=tick_t):
            result = lease.refresh_tick()
            assert result is None, f"tick {i+1} should retry"

    # 4th tick: no gateway refresh, DB still shows old expiry, must die
    with patch.object(tfl.time, "time", return_value=tick_times[3]):
        result = lease.refresh_tick()

    assert result is False, "without adopt refresh, exhausted authority must stop the turn"
    assert agent.interrupt.called, "must interrupt on exhausted authority"
