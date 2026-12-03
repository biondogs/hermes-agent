"""r47 discriminator: lease boot latch covers real owner_unavailable (D8)."""
import threading
import types
from unittest import mock

import pytest

from agent import runtime_session_store as rss


class _StillWaiting(Exception):
    pass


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


def _rpc_with_mocked_discovery(tmp_path_home, discovery_state):
    """Return an rpc callable that triggers the real WorkerRPC._connection with mocked discovery."""
    import hermes_cli.gateway_runtime as gr
    rpc = rss.WorkerRPC(tmp_path_home)

    def fake_discover(_home, timeout=5):
        return types.SimpleNamespace(state=discovery_state, endpoint=None, reason_code=None, detail=None)

    def rpc_call(method, **params):
        with mock.patch.object(gr, "discover_gateway_endpoint", side_effect=fake_discover):
            return rpc(method, **params)

    return rpc_call


def test_lease_starting_survives_past_180s(tmp_path, monkeypatch):
    """owner_unavailable while discovery == starting must still be retrying at t=250."""
    rpc = _rpc_with_mocked_discovery(tmp_path, "starting")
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
    """starting owner_unavailable that never clears must host_lost at ~900s."""
    rpc = _rpc_with_mocked_discovery(tmp_path, "starting")
    s = _store(tmp_path, rpc)
    t = [0.0]
    monkeypatch.setattr(rss.time, "monotonic", lambda: t[0])
    monkeypatch.setattr(rss.time, "sleep", lambda s: t.__setitem__(0, t[0] + s))
    with pytest.raises(rss.WorkerPersistenceError, match="host_lost"):
        s.retry_pending()
    assert t[0] >= 900, f"died at {t[0]:.0f}s before 900s"
    assert t[0] < 1200, f"outlived 900s bound: {t[0]:.0f}s"


def test_lease_non_starting_dies_at_180s(tmp_path, monkeypatch):
    """Non-starting owner_unavailable still dies at ~180s (absent/draining)."""
    rpc = _rpc_with_mocked_discovery(tmp_path, "absent")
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
