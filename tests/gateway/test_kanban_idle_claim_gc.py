"""Tests: leaked claim locks on idle (``ready`` / ``review``) cards (LOCAL HOTFIX t_62b55430).

Only ``_claim_and_open_run`` ever sets ``claim_lock`` and it moves the card to
``running`` in the same UPDATE, so a claimable card that still carries a lock is
always a leak. The claim CAS requires ``claim_lock IS NULL`` and
``release_stale_claims`` only scans ``running``, so before this fix such a card
was invisible to every dispatcher path forever (gaudi t_3d6eef89: ``ready`` for
6.5 h behind lock ``ga01:106949`` from a dead gateway incarnation, left by a
worker's direct-SQL block that skipped the claim columns, then an
``unblock_task`` that preserved them).

Two layers:
1. ``unblock_task`` clears the claim columns (no idle status owns a claim).
2. ``reconcile_leaked_idle_claims`` (dispatcher reclaim phase, gated with
   ``kanban.reconcile_orphans``) releases expired or expiry-less leaked locks on
   ``ready``/``review`` cards, never beside a live host-local worker.
"""

from __future__ import annotations

import subprocess
import time
from pathlib import Path

import pytest

from hermes_cli import kanban_db as kb
from hermes_cli import kanban_db_connect as kbc
from hermes_cli import kanban_db_dispatch as kbd


@pytest.fixture
def kanban_home(tmp_path, monkeypatch):
    home = tmp_path / ".hermes"
    home.mkdir()
    monkeypatch.setenv("HERMES_HOME", str(home))
    monkeypatch.setenv("HERMES_KANBAN_HOME", str(home))
    monkeypatch.setenv("HERMES_KANBAN_CRASH_GRACE_SECONDS", "0")
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    from hermes_cli import profiles
    monkeypatch.setattr(profiles, "profile_exists", lambda name: True)  # synthetic assignee "w"
    db_path = kb.kanban_db_path(board="default")
    kb._INITIALIZED_PATHS.discard(str(db_path.resolve()))
    kb.init_db()
    return home


@pytest.fixture
def conn(kanban_home):
    with kbc.connect() as c:
        yield c


def _host() -> str:
    return kb._claimer_id().split(":", 1)[0]


def _dead_pid() -> int:
    p = subprocess.Popen(["true"])
    p.wait()
    return p.pid


def _leak(conn, tid, *, status="ready", lock=None, expires: "str | None" = "expired", pid=None, hb=None):
    """Force ``status`` with a leaked claim (what a direct-SQL transition leaves)."""
    now = int(time.time())
    lock = lock if lock is not None else f"{_host()}:999999"
    exp = {"expired": now - 3600, "future": now + 3600, None: None}[expires]
    conn.execute(
        "UPDATE tasks SET status=?, claim_lock=?, claim_expires=?, worker_pid=?, "
        "worker_started_at=NULL, last_heartbeat_at=? WHERE id=?",
        (status, lock, exp, pid, hb, tid),
    )
    conn.commit()


def _claim_cols(conn, tid):
    return conn.execute(
        "SELECT status, claim_lock, claim_expires, worker_pid, worker_started_at, "
        "last_heartbeat_at, current_run_id FROM tasks WHERE id=?", (tid,),
    ).fetchone()


class TestUnblockClearsClaim:
    def test_unblock_clears_leaked_claim_columns(self, conn):
        """The t_3d6eef89 path: blocked by direct SQL with the claim intact."""
        tid = kb.create_task(conn, title="direct-sql-block", assignee="w")
        kb.claim_task(conn, tid)
        now = int(time.time())
        conn.execute(
            "UPDATE tasks SET status='blocked', worker_pid=?, last_heartbeat_at=? WHERE id=?",
            (_dead_pid(), now, tid),
        )
        conn.commit()
        assert _claim_cols(conn, tid)["claim_lock"] is not None

        assert kb.unblock_task(conn, tid) is True

        row = _claim_cols(conn, tid)
        assert row["status"] == "ready"
        for col in ("claim_lock", "claim_expires", "worker_pid", "worker_started_at",
                    "last_heartbeat_at", "current_run_id"):
            assert row[col] is None, col
        assert kbd.has_spawnable_ready(conn) is True

    def test_unblocked_card_is_claimable_again(self, conn):
        tid = kb.create_task(conn, title="reclaimable", assignee="w")
        kb.claim_task(conn, tid)
        conn.execute("UPDATE tasks SET status='blocked' WHERE id=?", (tid,))
        conn.commit()
        assert kb.unblock_task(conn, tid) is True
        assert kb.claim_task(conn, tid) is not None
        assert _claim_cols(conn, tid)["status"] == "running"


class TestReconcileLeakedIdleClaims:
    def test_ready_expired_lock_released(self, conn):
        tid = kb.create_task(conn, title="stuck", assignee="w")
        _leak(conn, tid, lock="ga01:106949", pid=_dead_pid(), hb=int(time.time()) - 7200)

        assert kbd.reconcile_leaked_idle_claims(conn) == [tid]

        row = _claim_cols(conn, tid)
        assert row["status"] == "ready"
        for col in ("claim_lock", "claim_expires", "worker_pid", "worker_started_at",
                    "last_heartbeat_at"):
            assert row[col] is None, col
        assert kbd.has_spawnable_ready(conn) is True

    def test_ready_lock_without_expiry_released(self, conn):
        tid = kb.create_task(conn, title="no-expiry", assignee="w")
        _leak(conn, tid, expires=None)
        assert kbd.reconcile_leaked_idle_claims(conn) == [tid]
        assert _claim_cols(conn, tid)["claim_lock"] is None

    def test_review_expired_lock_released_and_stays_review(self, conn):
        tid = kb.create_task(conn, title="review-stuck", assignee="w")
        _leak(conn, tid, status="review")
        assert kbd.reconcile_leaked_idle_claims(conn) == [tid]
        row = _claim_cols(conn, tid)
        assert row["status"] == "review"
        assert row["claim_lock"] is None

    def test_unexpired_lock_left_alone(self, conn):
        tid = kb.create_task(conn, title="fresh", assignee="w")
        _leak(conn, tid, expires="future")
        assert kbd.reconcile_leaked_idle_claims(conn) == []
        assert _claim_cols(conn, tid)["claim_lock"] is not None

    def test_live_host_local_worker_defers(self, conn):
        tid = kb.create_task(conn, title="alive", assignee="w")
        sleeper = subprocess.Popen(["sleep", "30"])
        try:
            _leak(conn, tid, lock=f"{_host()}:1", pid=sleeper.pid)
            assert kbd.reconcile_leaked_idle_claims(conn) == []
            assert _claim_cols(conn, tid)["claim_lock"] == f"{_host()}:1"
        finally:
            sleeper.terminate()
            sleeper.wait()

    def test_other_statuses_untouched(self, conn):
        ids = {}
        for status in ("todo", "blocked", "scheduled", "triage", "done", "running"):
            tid = kb.create_task(conn, title=f"s-{status}", assignee="w")
            _leak(conn, tid, status=status)
            ids[status] = tid
        assert kbd.reconcile_leaked_idle_claims(conn) == []
        for status, tid in ids.items():
            assert _claim_cols(conn, tid)["claim_lock"] is not None, status

    def test_healthy_ready_card_untouched(self, conn):
        tid = kb.create_task(conn, title="clean", assignee="w")
        assert kbd.reconcile_leaked_idle_claims(conn) == []
        assert kb.list_events(conn, tid)[-1].kind != "reconciled"

    def test_event_and_comment_logged(self, conn):
        tid = kb.create_task(conn, title="stuck", assignee="w")
        _leak(conn, tid, lock="ga01:106949")
        kbd.reconcile_leaked_idle_claims(conn)
        recon = [e for e in kb.list_events(conn, tid) if e.kind == "reconciled"]
        assert len(recon) == 1
        assert recon[0].payload["reason"] == "leaked_idle_claim"
        assert recon[0].payload["claim_lock"] == "ga01:106949"
        assert recon[0].payload["status"] == "ready"
        assert any("claim" in (c.body or "").lower() for c in kb.list_comments(conn, tid))

    def test_open_run_closed(self, conn):
        """A leaked open run on an idle card is closed as reclaimed."""
        tid = kb.create_task(conn, title="open-run", assignee="w")
        kb.claim_task(conn, tid)
        run_id = _claim_cols(conn, tid)["current_run_id"]
        conn.execute(
            "UPDATE tasks SET status='ready', claim_expires=? WHERE id=?",
            (int(time.time()) - 60, tid),
        )
        conn.commit()
        assert kbd.reconcile_leaked_idle_claims(conn) == [tid]
        run = conn.execute("SELECT status, ended_at FROM task_runs WHERE id=?", (run_id,)).fetchone()
        assert run["status"] == "reclaimed"
        assert run["ended_at"] is not None
        assert _claim_cols(conn, tid)["current_run_id"] is None


class TestDispatchOnceReleasesIdleLocks:
    def test_dispatch_tick_releases_and_spawns(self, conn):
        tid = kb.create_task(conn, title="stuck", assignee="w")
        _leak(conn, tid, lock="ga01:106949")
        spawned = []

        def _spawn(task, workspace, *a, **k):
            spawned.append(task.id)
            return 4242

        result = kbd.dispatch_once(conn, spawn_fn=_spawn)

        assert tid in result.reconciled_orphans
        assert spawned == [tid]
        assert _claim_cols(conn, tid)["status"] == "running"

    def test_gated_by_reconcile_orphans(self, conn):
        tid = kb.create_task(conn, title="stuck", assignee="w")
        _leak(conn, tid, lock="ga01:106949")
        result = kbd.dispatch_once(conn, spawn_fn=lambda *a, **k: None,
                                   dry_run=True, reconcile_orphans=False)
        assert tid not in result.reconciled_orphans
        assert _claim_cols(conn, tid)["claim_lock"] == "ga01:106949"
