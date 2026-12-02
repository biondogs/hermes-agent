"""r42 discriminators: adopt DB re-arm at profile home + receipt bridge (started not unknown).

(a) Drives real adopt path at 2-home shape with scope profile_id=<profile home>,
    live mu-pid worker, fenced unknown/epoch-1 admission row in PROFILE home's
    state.db; asserts profile-home row re-armed (owner_epoch=authority.epoch,
    status=started). RED at 874427cf49 because fallback opens ROOT DB (no row).

(b) Two-home receipt mechanism: after DB re-arm via direct fallback, the
    PROFILE home's session_admissions + worker_executions rows must show
    status='started' and owner_epoch re-armed. At 874427cf49 the fallback
    opens ROOT DB (miss), so profile rows stay fenced/unknown — the receipt
    would answer 'unknown'. Also asserts LiveSession settling seeded with
    status='started'.

(c) Logging is an additional assert, never the only RED reason.
"""
import json
import os
import sqlite3
import sys
import types
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest


def _init_state_db(path: Path, execution_id, session_id, admission_id, epoch=1, status="unknown"):
    conn = sqlite3.connect(str(path), timeout=5)
    conn.row_factory = sqlite3.Row
    conn.executescript("""
        CREATE TABLE IF NOT EXISTS sessions (
            id TEXT PRIMARY KEY, runtime_generation INTEGER DEFAULT 0
        );
        CREATE TABLE IF NOT EXISTS session_admissions (
            admission_id TEXT PRIMARY KEY,
            target_session_id TEXT, generation INTEGER,
            owner_epoch INTEGER, status TEXT,
            principal_id TEXT, lineage_json TEXT DEFAULT '[]',
            payload_json TEXT DEFAULT '{}', seq INTEGER DEFAULT 0
        );
        CREATE TABLE IF NOT EXISTS worker_executions (
            execution_id TEXT PRIMARY KEY,
            session_id TEXT, kind TEXT DEFAULT 'compute',
            owner_epoch INTEGER, generation INTEGER DEFAULT 0,
            status TEXT, adoption_digest TEXT
        );
    """)
    conn.execute("INSERT OR REPLACE INTO sessions(id, runtime_generation) VALUES(?,?)", (session_id, 0))
    conn.execute(
        "INSERT OR REPLACE INTO session_admissions(admission_id, target_session_id, generation, owner_epoch, status, principal_id, lineage_json) VALUES(?,?,?,?,?,?,?)",
        (admission_id, session_id, 0, epoch, status, "kanban_card_v1", json.dumps([session_id])),
    )
    conn.execute(
        "INSERT OR REPLACE INTO worker_executions(execution_id, session_id, owner_epoch, generation, status) VALUES(?,?,?,?,?)",
        (execution_id, session_id, epoch, 0, status if status != "unknown" else "unknown"),
    )
    conn.commit()
    conn.close()


def _query_profile_rows(profile_db, execution_id, admission_id):
    conn = sqlite3.connect(str(profile_db))
    conn.row_factory = sqlite3.Row
    w = conn.execute("SELECT owner_epoch, status FROM worker_executions WHERE execution_id=?", (execution_id,)).fetchone()
    s = conn.execute("SELECT owner_epoch, status FROM session_admissions WHERE admission_id=?", (admission_id,)).fetchone()
    conn.close()
    return w, s


def test_r42_rearm_profile_home_not_root(tmp_path):
    """(a) DB re-arm touches PROFILE home's state.db via direct fallback, not ROOT.

    Uses an authority with BROKEN persistence chain (no _execute_write anywhere),
    forcing the (direct) fallback path — which at 874427cf49 opens get_hermes_home()/state.db
    (root, no row) and logs success despite no-op. Fixed tip opens scope profile_id/state.db.
    """
    root = tmp_path / "root"
    profile = tmp_path / "profileLong" / ("x" * 40)
    root.mkdir(parents=True)
    profile.mkdir(parents=True)

    sid = "local-aaaaaaaaaaaaaaaaaaaa"
    exec_id = "admission-worker:cccccccc-0000-4000-a000-0000000000aa"
    aid = "cccccccc-0000-4000-a000-0000000000aa"
    _init_state_db(profile / "state.db", exec_id, sid, aid, epoch=1, status="unknown")
    _init_state_db(root / "state.db", "other-exec", "other-sid", "other-aid", epoch=1, status="started")

    auth = MagicMock()
    auth.profile_id = str(profile)
    auth.epoch = 2
    auth.sessions = {}
    broken_store = MagicMock()
    broken_store.holder.return_value = MagicMock(spec=[])
    broken_store.scope = type("S", (), {"profile_dir": profile})()
    auth.persistence = broken_store
    auth.db = None

    sock = tmp_path / "ctl.sock"
    sock.touch()
    scope = {
        "execution_id": exec_id,
        "session_id": sid,
        "admission_id": aid,
        "generation": 0,
        "epoch": 2,
        "profile_id": str(profile),
        "home": str(profile),
        "pid": os.getpid(),
        "control_socket_path": str(sock),
        "kanban": {"task_id": "t-aaa", "board": "b", "db": str(tmp_path / "kanban.db"), "claim_lock": "c", "run_id": "r1"},
    }

    from gateway.kanban_detached_supervisor import _rearm_worker_execution_db

    with patch("hermes_constants.get_hermes_home", return_value=str(root)):
        _rearm_worker_execution_db(auth, scope)

    conn = sqlite3.connect(str(profile / "state.db"))
    conn.row_factory = sqlite3.Row
    row = conn.execute("SELECT owner_epoch, status FROM worker_executions WHERE execution_id=?", (exec_id,)).fetchone()
    assert row is not None, "profile DB must have worker_executions row"
    assert row["owner_epoch"] == 2, f"owner_epoch must be re-armed to 2, got {row['owner_epoch']} (base opens root DB \u2014 miss)"
    assert row["status"] == "running", f"status must be running, got {row['status']}"
    conn.close()

    conn2 = sqlite3.connect(str(root / "state.db"))
    conn2.row_factory = sqlite3.Row
    r2 = conn2.execute("SELECT 1 FROM worker_executions WHERE execution_id=?", (exec_id,)).fetchone()
    assert r2 is None, "root DB must not have adopted execution_id row"
    conn2.close()


def test_r42_receipt_bridge_started_not_unknown(tmp_path):
    """(b) Receipt mechanism: profile DB rows re-armed to started/epoch-2 via direct fallback.

    Two-home fixture with fenced rows in PROFILE state.db. Calls _rearm_worker_execution_db
    via forced direct fallback (broken holder chain). RED reason is the DB mechanism:
    profile session_admissions still fenced/unknown at base (fallback opened root DB, miss),
    so a receipt poll would answer 'unknown'. Also verifies LiveSession settling seeded.
    """
    root = tmp_path / "root2"
    profile = tmp_path / "profileB" / ("y" * 20)
    root.mkdir(parents=True)
    profile.mkdir(parents=True)
    sid = "local-bbbbbbbbbbbbbbbbbbbb"
    exec_id = "admission-worker:dddddddd-0000-4000-a000-0000000000bb"
    aid = "dddddddd-0000-4000-a000-0000000000bb"
    _init_state_db(profile / "state.db", exec_id, sid, aid, epoch=1, status="unknown")
    _init_state_db(root / "state.db", "other-exec2", "other-sid2", "other-aid2", epoch=1, status="started")

    auth = MagicMock()
    auth.profile_id = str(profile)
    auth.epoch = 2
    auth.sessions = {}
    broken_store = MagicMock()
    broken_store.holder.return_value = MagicMock(spec=[])
    broken_store.scope = type("S", (), {"profile_dir": profile})()
    auth.persistence = broken_store
    auth.db = None

    sock = tmp_path / "ctl2.sock"
    sock.touch()
    scope = {
        "execution_id": exec_id,
        "session_id": sid,
        "admission_id": aid,
        "generation": 0,
        "epoch": 2,
        "profile_id": str(profile),
        "home": str(profile),
        "pid": os.getpid(),
        "control_socket_path": str(sock),
        "kanban": {"task_id": "t-bbb", "board": "b", "db": str(tmp_path / "kanban2.db"), "claim_lock": "c", "run_id": "r1"},
    }

    from gateway.kanban_detached_supervisor import _rearm_worker_execution_db, _replay_admission_for_scope

    with patch("hermes_constants.get_hermes_home", return_value=str(root)):
        _rearm_worker_execution_db(auth, scope)

    # MECHANISM assertion: profile DB session_admissions must be re-armed to started/epoch-2
    # At base this stays unknown/1 (fallback opened root DB, miss) -> receipt would be 'unknown'
    w_row, s_row = _query_profile_rows(profile / "state.db", exec_id, aid)
    assert w_row is not None, "profile worker_executions row must exist"
    assert w_row["owner_epoch"] == 2, f"worker owner_epoch must be 2, got {w_row['owner_epoch']} (base: still 1, opened root DB)"
    assert w_row["status"] == "running", f"worker status must be running, got {w_row['status']}"
    assert s_row is not None, "profile session_admissions row must exist"
    assert s_row["owner_epoch"] == 2, f"admission owner_epoch must be 2, got {s_row['owner_epoch']} (base: still 1 — receipt unknown)"
    assert s_row["status"] == "started", f"admission status must be started, got {s_row['status']} (base: still unknown — receipt unknown)"

    # Replay: seed LiveSession settling with started status
    # Use a separate auth shape where _gsa lookup fails (holder broken) so synthesize path is taken
    auth2 = MagicMock()
    auth2.profile_id = str(profile)
    auth2.epoch = 2
    auth2.sessions = {}
    auth2.persistence = MagicMock()
    auth2.persistence.holder.side_effect = RuntimeError("holder broken")
    auth2.db = None

    import logging
    import io
    log_capture = io.StringIO()
    handler = logging.StreamHandler(log_capture)
    handler.setLevel(logging.INFO)
    lg = logging.getLogger("gateway.kanban_detached_supervisor")
    lg.addHandler(handler)
    lg.setLevel(logging.INFO)
    try:
        _replay_admission_for_scope(auth2, scope)
    finally:
        lg.removeHandler(handler)

    # Settling must be seeded with started (mechanism for receipt 'started')
    assert sid in auth2.sessions, "LiveSession must be created even when _gsa lookup fails"
    live = auth2.sessions[sid]
    assert aid in live.settling, "settling must contain admission_id after synthesize"
    assert live.settling[aid]["status"] == "started", f"settling status must be started, got {live.settling[aid]['status']}"
    # Logging is additional, not the sole RED reason
    assert "Kanban adopt: replay" in log_capture.getvalue(), "replay must log (additional assert)"
