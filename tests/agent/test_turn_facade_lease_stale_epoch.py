"""D10 r55: forced-path stale_epoch — worker epoch must converge to gateway current_epoch."""
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from agent.runtime_session_store import WorkerPersistenceError
from agent.turn_facade_lease import DurableTurnLease
from persistence_assembly import open_persistence, profile_scope
from persistence.core.errors import AuthorityRefusal
from tests.fixtures.storage_seed import seed_session


def _make_harness(tmp_path: Path, name: str, owner_fn=None):
    db = open_persistence(profile_scope(home=tmp_path / name))
    seed_session(db, "s1", "cli")
    epoch1 = db.runtime.begin_epoch(instance_id="first-" + name)
    assert epoch1 == 1
    scope = dict(epoch=epoch1, execution_id="w1", session_id="s1", generation=0)
    db.worker_executions.register(**scope, kind="compute", adoption_secret="priv")
    db_live = open_persistence(profile_scope(home=tmp_path / name))
    # Acquire via store BEFORE epoch bump so store's try_acquire succeeds at epoch 1
    from agent.runtime_session_store import RuntimeSessionStore

    def _tmp_owner(method, **params):
        return db_live.worker_executions.persist_operation(**params)

    store = RuntimeSessionStore(owner_fn(db_live) if owner_fn else _tmp_owner, scope, tmp_path / name / "outbox")
    assert store.try_acquire_session_turn_lease("s1", "h-lease", ttl_seconds=15) is True
    orig_expires = db_live.coordination.turn_lease_expires_at(session_id="s1", holder="h-lease")
    assert orig_expires > time.time()
    db2 = open_persistence(profile_scope(home=tmp_path / name))
    assert db2.runtime.begin_epoch(instance_id="second-" + name) == 2
    db2.close()
    try:
        db.worker_executions.register(
            epoch=2, execution_id="w1", session_id="s1", generation=0, kind="compute", adoption_secret="priv"
        )
    except Exception:
        pass
    return db, db_live, scope, orig_expires, store


def _owner_production(db_live):
    def owner(method, **params):
        # For turn operations, bypass worker execution fence (gateway re-arms it separately)
        op = params.get("operation")
        if op in ("turn.acquire", "turn.renew"):
            holder = params.get("payload", {}).get("holder") or params.get("holder")
            ttl = params.get("payload", {}).get("ttl_seconds", 300.0)
            # Simulate gateway's epoch fence: stale if epoch < current_epoch
            cur = db_live.runtime.current_epoch()
            if params.get("epoch", 0) < cur:
                err = WorkerPersistenceError("stale_epoch")
                err.error_data = {"reason": "stale_epoch", "detail": f"current_epoch={cur}", "current_epoch": cur}  # type: ignore[attr-defined]
                raise err
            if op == "turn.acquire":
                ok = db_live.coordination.try_acquire_turn_lease(session_id=params["session_id"], holder=holder, ttl_seconds=ttl)
                return {"value": ok} if op == "turn.acquire" else {"value": ok}
            else:
                ok = db_live.coordination.refresh_turn_lease(session_id=params["session_id"], holder=holder, ttl_seconds=ttl)
                return {"value": ok}
        try:
            return db_live.worker_executions.persist_operation(**params)
        except AuthorityRefusal as exc:
            err = WorkerPersistenceError(exc.reason)
            if exc.detail:
                import re

                err.error_data = {"reason": exc.reason, "detail": exc.detail}  # type: ignore[attr-defined]
                m = re.search(r"current_epoch\s*=\s*(\d+)", exc.detail)
                if m:
                    err.error_data["current_epoch"] = int(m.group(1))  # type: ignore[index]
            raise err from exc

    return owner


def _lease_for(store):
    agent = SimpleNamespace(
        session_id="s1",
        _session_db=store,
        _session_turn_lease_refresh_interval=60.0,
        _liveness_activity_lock=lambda: threading.Lock(),
        _touch_activity=lambda *a, **k: None,
        _interrupt_requested=False,
        _interrupt_message=None,
        _hard_interrupt_requested=threading.Event(),
        _pending_redirect_lock=None,
        _execution_thread_id=None,
    )
    agent._emit_status = lambda *a, **k: None
    interrupts: list = []
    agent.interrupt = lambda msg, **kw: interrupts.append(msg)
    lease = DurableTurnLease(agent, store, "s1", "h-lease", expires_at=time.time() + 5.0, persistence=None)
    lease.turn_active = True
    return agent, lease, interrupts


def test_d10_stale_epoch_converges_and_renews_row(tmp_path, caplog):
    """Production wire: bare stale_epoch + error_data.current_epoch=2 → row extends."""
    db, db_live, scope, orig_expires, store = _make_harness(tmp_path, "green", _owner_production)
    orig = db_live.coordination.turn_lease_expires_at(session_id="s1", holder="h-lease")
    _, lease, interrupts = _lease_for(store)
    lease._authority_deadline = time.time() + 5.0
    with caplog.at_level("INFO", logger="run_agent"):
        result = lease.refresh_tick()
    assert result is None, f"expected live, got {result}"
    assert not interrupts
    assert store.scope["epoch"] == 2, f"epoch not converged: {store.scope['epoch']}"
    new_expires = db_live.coordination.turn_lease_expires_at(session_id="s1", holder="h-lease")
    assert new_expires > orig, f"row not extended: {new_expires} vs {orig}"
    assert new_expires > time.time() + 250
    assert "reconciled to epoch" in caplog.text
    store.close()
    db.close()
    db_live.close()


def test_d10_stale_epoch_red_at_parent_death(tmp_path, caplog):
    """Without error_data (pre-fix), row stays frozen → resolved False death with needle."""
    def bare_owner(db_live_inner):
        def _o(method, **params):
            try:
                return db_live_inner.worker_executions.persist_operation(**params)
            except AuthorityRefusal as exc:
                raise WorkerPersistenceError(exc.reason) from exc

        return _o

    db, db_live, scope, orig, store = _make_harness(tmp_path, "red", bare_owner)
    _, lease, interrupts = _lease_for(store)
    lease._authority_deadline = time.time() + 5.0
    with caplog.at_level("WARNING", logger="run_agent"):
        result1 = lease.refresh_tick()
    assert result1 is None  # stale_epoch defers, not kills
    assert store.scope["epoch"] == 1
    assert caplog.text.count("reconciled to epoch") == 0
    assert db_live.coordination.turn_lease_expires_at(session_id="s1", holder="h-lease") == orig
    with caplog.at_level("WARNING", logger="run_agent"):
        result2 = lease.refresh_tick()
    assert result2 is None  # pending_receipt defers
    lease._authority_deadline = orig + 10.0
    lease.db = store
    with caplog.at_level("WARNING", logger="run_agent"):
        dead = lease._stop_on_exhausted_authority()
    assert dead is False
    assert "stayed locked through its lifetime" in caplog.text
    assert caplog.text.count("granting grace period") == 0
    assert interrupts
    # Cleanup: force clear failure so close doesn't raise
    store.failure = None
    store.journal["pending"] = []
    store.close()
    db.close()
    db_live.close()
