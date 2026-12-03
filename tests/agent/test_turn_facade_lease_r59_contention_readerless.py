"""r59 discriminator: FIRST read StoreContention + db=None must NOT kill.

F-R59.1 contention-read regression: r58's readerless `return False` fired on
the FIRST contended attempt (did_read=False, read_contention=True, db is None)
BEFORE the 3-attempt bounded retry and the contention grace. This resurrects
the D10 r54 defect class: a boot writer holding state.db → immediate
\"stayed locked\" kill instead of grace.

3-point causality: GREEN at eda25d4da5 and 204338d87d, RED at 3427dd51a3;
GREEN at the r59 tip. exercises _refresh_authority_from_db directly with the
minimal shape: db=None + persistence StoreContention → 3 bounded retries →
grace (None), not definitive miss (False).
"""
import threading
import time
from types import SimpleNamespace
from unittest.mock import MagicMock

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


def test_r59_contention_with_no_reader_grants_grace_not_death():
    """First read StoreContention + db=None → bounded retries → grace, not death.

    Causal-RED at 3427dd51a3 (readerless early-return killed contention grace);
    GREEN at r59 tip (contention handled before readerless fallback).
    """
    from persistence.core.errors import StoreContention

    agent = _wired_agent("s1")
    # db=None shape (adopted-worker); persistence raises contention on every read
    read_calls = {"n": 0}

    def contended_expires(*, session_id, holder):
        read_calls["n"] += 1
        raise StoreContention("database is locked")

    coord = MagicMock()
    coord.turn_lease_expires_at = contended_expires
    mock_persistence = MagicMock()
    mock_persistence.coordination = coord
    mock_persistence.read_only = False

    agent.interrupt = lambda msg, **kw: None
    lease = DurableTurnLease(agent, None, "s1", "h-readerless",
                             expires_at=time.time() + 1.0, persistence=mock_persistence)
    lease.turn_active = True

    result = lease._refresh_authority_from_db()
    assert result is None, f"expected contention grace (None), got {result!r} — contention killed instead of grace"
    assert read_calls["n"] == 3, f"expected 3 bounded retries, got {read_calls['n']}"


def test_r59_readerless_no_contention_still_dies():
    """Keep-property: genuinely readerless + NO contention → immediate death.

    No mock of contention; the r58/r55 contract (frozen row immediate kill)
    must stay intact after the r59 fix.
    """
    agent = _wired_agent("s1")
    # db=None, persistence None -> readerless, no contention pending
    agent.interrupt = lambda msg, **kw: None
    lease = DurableTurnLease(agent, None, "s1", "h-readerless",
                             expires_at=time.time() + 1.0, persistence=None)
    lease.db = None  # explicit
    lease.turn_active = True

    result = lease._refresh_authority_from_db()
    assert result is False, f"genuinely readerless with no contention must be definitive miss (False), got {result!r}"


def test_r59_keep_real_reader_missing_row_one_grace_then_death(tmp_path, caplog):
    """Keep leg A: real-reader missing row → one grace then bounded death."""
    from persistence_assembly import open_persistence, profile_scope
    from tests.fixtures.storage_seed import seed_session

    home = tmp_path / "keepA"
    home.mkdir()
    h = open_persistence(profile_scope(home=home))
    seed_session(h, "s1", "test")
    assert h.coordination.try_acquire_turn_lease(session_id="s1", holder="h-real")

    agent = _wired_agent("s1")
    agent.interrupt = lambda msg, **kw: None
    # Delete row so real reader returns None (key divergence)
    h.coordination.release_turn_lease(session_id="s1", holder="h-real")

    lease = DurableTurnLease(agent, None, "s1", "h-real",
                             expires_at=time.time() + 0.5, persistence=h)
    lease.turn_active = True
    with caplog.at_level("WARNING", logger="run_agent"):
        r1 = lease.refresh_tick()
    assert r1 is None, f"first missing row must grant grace, got {r1!r}"
    lease._authority_deadline = time.time() + 0.5
    with caplog.at_level("WARNING", logger="run_agent"):
        r2 = lease.refresh_tick()
    assert r2 is False, f"second consecutive missing row must kill, got {r2!r}"
    h.close()


def test_r59_keep_concrete_not_extended_is_death(tmp_path):
    """Keep leg C: concrete non-extended expiry → definitive miss (False)."""
    from persistence_assembly import open_persistence, profile_scope
    from tests.fixtures.storage_seed import seed_session

    home = tmp_path / "keepC"
    home.mkdir()
    h = open_persistence(profile_scope(home=home))
    seed_session(h, "s1", "test")
    assert h.coordination.try_acquire_turn_lease(session_id="s1", holder="h-real")
    committed = h.coordination.turn_lease_expires_at(session_id="s1", holder="h-real")
    assert committed is not None
    agent = _wired_agent("s1")
    agent.interrupt = lambda msg, **kw: None
    lease = DurableTurnLease(agent, None, "s1", "h-real",
                             expires_at=committed + 100.0, persistence=h)
    lease.turn_active = True
    result = lease._refresh_authority_from_db()
    assert result is False, f"concrete non-extended expiry must be False, got {result!r}"
    h.close()
