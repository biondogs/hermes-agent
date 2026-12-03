"""r46 discriminator: lease persistence survives starting up to 900s, non-starting dies at 180s."""
import threading
from unittest import mock

import pytest

from agent import runtime_session_store as rss


class _Rpc:
    def __init__(self, failures, error):
        self.failures = failures
        self.error = error
        self.calls = 0

    def __call__(self, method, **params):
        self.calls += 1
        if self.calls <= self.failures:
            raise self.error
        return {}


def _store(tmp_path, rpc):
    s = rss.RuntimeSessionStore.__new__(rss.RuntimeSessionStore)
    s.rpc, s.failure, s.lock = rpc, None, threading.RLock()
    s.scope = {"session_id": "s"}
    s.path = tmp_path / "pending.json"
    s._outbox_owner = mock.Mock(closed=False)
    s.max_bytes = 1 << 20
    s.journal = {"scope": s.scope, "next_sequence": 2, "pending": [{"sequence": 1, "operation": "x", "payload": {}}]}
    s._compression_receipt_journal = lambda cand, result: cand
    return s


class _StillWaiting(Exception):
    pass


def _fake_clock(monkeypatch, target_s, exc_class=_StillWaiting):
    t = [0.0]

    def fake_sleep(s):
        t[0] += s
        if t[0] >= target_s:
            raise exc_class(f"still waiting at t={t[0]:.0f}")

    monkeypatch.setattr(rss.time, "monotonic", lambda: t[0])
    monkeypatch.setattr(rss.time, "sleep", fake_sleep)
    monkeypatch.setattr(rss.random.uniform, "__call__", lambda a, b: 1.0) if False else None
    return t


def test_lease_starting_survives_past_180s(tmp_path, monkeypatch):
    """Starting errors must still be retrying at t=250 (past old 180s bound)."""
    err = rss.WorkerPersistenceError("Gateway starting: not_ready")
    err.state = "starting"
    rpc = _Rpc(10**9, err)
    s = _store(tmp_path, rpc)
    t = [0.0]
    monkeypatch.setattr(rss.time, "monotonic", lambda: t[0])

    def fake_sleep(s):
        t[0] += s
        if t[0] >= 250:
            raise _StillWaiting(f"still waiting at t={t[0]:.0f}")

    monkeypatch.setattr(rss.time, "sleep", fake_sleep)
    with pytest.raises(_StillWaiting):
        s.retry_pending()


def test_lease_starting_hard_bound_900s(tmp_path, monkeypatch):
    """Starting errors that never clear must host_lost at ~900s, not 180s."""
    err = rss.WorkerPersistenceError("Gateway starting: not_ready")
    err.state = "starting"
    rpc = _Rpc(10**9, err)
    s = _store(tmp_path, rpc)
    t = [0.0]
    monkeypatch.setattr(rss.time, "monotonic", lambda: t[0])
    monkeypatch.setattr(rss.time, "sleep", lambda s: t.__setitem__(0, t[0] + s))
    with pytest.raises(rss.WorkerPersistenceError, match="host_lost"):
        s.retry_pending()
    assert t[0] >= 900, f"died at {t[0]:.0f}s before 900s"
    assert t[0] < 1200, f"outlived 900s bound: {t[0]:.0f}s"


def test_lease_non_starting_dies_at_180s(tmp_path, monkeypatch):
    """Non-starting retryable errors (drain/absent/network) still die at ~180s."""
    rpc = _Rpc(10**9, rss.WorkerPersistenceError("owner_unavailable"))
    s = _store(tmp_path, rpc)
    t = [0.0]
    monkeypatch.setattr(rss.time, "monotonic", lambda: t[0])
    monkeypatch.setattr(rss.time, "sleep", lambda s: t.__setitem__(0, t[0] + s))
    with pytest.raises(rss.WorkerPersistenceError, match="host_lost"):
        s.retry_pending()
    assert t[0] >= 180, f"died at {t[0]:.0f}s before 180s"
    assert t[0] < 400, f"outlived 180s bound for non-starting: {t[0]:.0f}s"


def test_lease_constants_match_owner_wait():
    assert rss.WORKER_PERSIST_RETRY_BUDGET_S == 180
    assert rss.WORKER_PERSIST_BOOT_RETRY_BUDGET_S == 900
