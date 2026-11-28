"""GW read-pool rework: C1 real semaphore growth, C2 profile path, C3 maintenance on empty tick."""

import sys
import importlib
import threading

import pytest


def _reload_readpool():
    import persistence.sqlite._state.readpool as rp
    importlib.reload(rp)
    return rp


def test_c1_process_cap_actually_admits_272(tmp_path, monkeypatch):
    """C1: ensure_process_pool_for_profile_count truly grows the semaphore.

    Asserts real acquire capacity, not just the global int.
    """
    rp = _reload_readpool()
    # Simulate 68 profiles -> want 272
    rp.ensure_process_pool_for_profile_count(68)
    assert rp._READ_POOL_PROCESS_MAX == 272
    assert rp._process_read_permits_ceiling == 272
    # Actually acquire 272 permits
    acquired = []
    for _ in range(272):
        ok = rp._process_read_permits.acquire(blocking=False)
        assert ok, "semaphore should admit up to 272"
        acquired.append(1)
    # 273rd must fail
    assert not rp._process_read_permits.acquire(blocking=False)
    # Release
    for _ in range(272):
        rp._process_read_permits.release()
    _reload_readpool()


def test_c1_preserves_outstanding_permits(tmp_path):
    rp = _reload_readpool()
    # Hold 5 permits, then grow to 272
    for _ in range(5):
        assert rp._process_read_permits.acquire(blocking=False)
    rp.ensure_process_pool_for_profile_count(68)
    # Outstanding 5 should still be held: available = 272-5 = 267
    assert rp._process_read_permits._value == 267  # type: ignore
    # Can acquire 267 more
    count = 0
    while rp._process_read_permits.acquire(blocking=False):
        count += 1
    assert count == 267
    # Cleanup
    for _ in range(5 + 267):
        try:
            rp._process_read_permits.release()
        except ValueError:
            break
    _reload_readpool()


def test_c2_profile_count_uses_real_path(tmp_path, monkeypatch):
    """C2: _profile_count_for_ceiling reads HERMES_HOME/profiles."""
    rp = _reload_readpool()
    # Create fake home with profiles/
    home = tmp_path / "hermes_home"
    profiles = home / "profiles"
    profiles.mkdir(parents=True)
    for i in range(3):
        (profiles / f"p{i}").mkdir()
    (profiles / "not-a-dir.txt").write_text("hi")
    monkeypatch.setenv("HERMES_HOME", str(home))
    import hermes_constants
    assert rp._profile_count_for_ceiling() == 3
    _reload_readpool()


def test_c2_resolution_rule_doc():
    import persistence.sqlite._state.readpool as rp
    assert "get_hermes_home() / \"profiles\"" in rp._profile_count_for_ceiling.__doc__


# --- C3 behavioral tests: call _tick_admitted with stubbed scheduler ---

from unittest.mock import MagicMock


def _run_tick(tmp_path, monkeypatch, jobs_state):
    import cron
    import cron.scheduler_tick as st

    jf = tmp_path / "jobs.json"
    if jobs_state == "empty":
        jf.write_text('{"jobs": []}', encoding="utf-8")
    elif jobs_state == "nonempty":
        jf.write_text('{"jobs": [{"id": "j1", "schedule": "* * * * *"}]}', encoding="utf-8")

    mock_store = MagicMock()
    mock_store.jobs_file = jf

    mock_sched = MagicMock()
    mock_sched._should_yield_tick_to_fresh_gateway.return_value = None

    calls: list[str] = []

    monkeypatch.setattr(cron, "scheduler", mock_sched, raising=False)
    monkeypatch.setitem(sys.modules, "cron.scheduler", mock_sched)
    monkeypatch.setattr("cron.jobs._current_cron_store", lambda: mock_store)
    monkeypatch.setattr(
        "cron.jobs.record_ticker_heartbeat",
        lambda success=True: calls.append("heartbeat"),
    )
    monkeypatch.setattr(
        st, "_acquire_tick_lock_or_degrade", lambda _s: 1
    )
    monkeypatch.setattr(
        st, "_pre_dispatch_housekeeping",
        lambda _s, _h: calls.append("housekeeping"),
    )
    mock_sched._maybe_run_worktree_maintenance.side_effect = lambda: calls.append("worktree")
    mock_sched._sweep_mcp_orphans.side_effect = lambda: calls.append("orphan_sweep")

    estop = MagicMock()
    estop.check_paused.return_value = False
    monkeypatch.setitem(sys.modules, "agent.estop", estop)

    rc = st._tick_admitted(headless=False)
    return rc, calls, mock_sched


def test_c3_missing_jobs_file_runs_maintenance(tmp_path, monkeypatch):
    rc, calls, sched = _run_tick(tmp_path, monkeypatch, "missing")
    assert calls == ["housekeeping", "worktree", "heartbeat", "orphan_sweep"], calls
    assert rc == 0
    sched.get_due_jobs.assert_not_called()


def test_c3_empty_jobs_list_runs_maintenance(tmp_path, monkeypatch):
    rc, calls, sched = _run_tick(tmp_path, monkeypatch, "empty")
    assert calls == ["housekeeping", "worktree", "heartbeat", "orphan_sweep"], calls
    assert rc == 0
    sched.get_due_jobs.assert_not_called()


def test_c3_nonempty_jobs_takes_full_path(tmp_path, monkeypatch):
    rc, calls, sched = _run_tick(tmp_path, monkeypatch, "nonempty")
    assert "housekeeping" in calls
    assert "worktree" in calls
    sched.get_due_jobs.assert_called_once()
