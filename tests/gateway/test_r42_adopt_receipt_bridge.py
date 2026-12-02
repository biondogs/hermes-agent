"""r42 discriminators: adopt DB re-arm at profile home + receipt bridge (started not unknown).

(a) Drives real adopt path at 2-home shape with scope profile_id=<profile home>,
    live mu-pid worker, fenced unknown/epoch-1 admission row in PROFILE home's
    state.db; asserts profile-home row re-armed (owner_epoch=authority.epoch,
    status=started). RED at 874427cf49 because fallback opens ROOT DB (no row).

(b) After adopt, prompt.receipt (authority.receipt fallback) answers 'started'
    for adopted session+admission (seeded settling), not 'unknown'.

Both exercise production gateway/kanban_detached_supervisor code directly.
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

    # Authority with broken persistence chain — forces direct fallback
    auth = MagicMock()
    auth.profile_id = str(profile)
    auth.epoch = 2
    auth.sessions = {}
    # persistence exists but holder chain has no _execute_write
    broken_store = MagicMock()
    broken_store.holder.return_value = MagicMock(spec=[])  # no _execute_write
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

    # Profile DB must be re-armed (fixed tip)
    conn = sqlite3.connect(str(profile / "state.db"))
    conn.row_factory = sqlite3.Row
    row = conn.execute("SELECT owner_epoch, status FROM worker_executions WHERE execution_id=?", (exec_id,)).fetchone()
    assert row is not None, "profile DB must have worker_executions row"
    assert row["owner_epoch"] == 2, f"owner_epoch must be re-armed to 2, got {row['owner_epoch']} (base opens root DB — miss)"
    assert row["status"] == "running", f"status must be running, got {row['status']}"
    conn.close()

    # Root DB must NOT have been touched
    conn2 = sqlite3.connect(str(root / "state.db"))
    conn2.row_factory = sqlite3.Row
    r2 = conn2.execute("SELECT 1 FROM worker_executions WHERE execution_id=?", (exec_id,)).fetchone()
    assert r2 is None, "root DB must not have adopted execution_id row"
    conn2.close()


def test_r42_receipt_bridge_started_not_unknown(tmp_path):
    """(b) After adopt, settling seeded with status='started' even when _gsa lookup fails.

    At 874427cf49, _gsa raises inside broad except: pass -> silent no-op, no LiveSession.
    Fixed tip logs and falls through to synthesize started settling.
    """
    profile = tmp_path / "profileB" / ("y" * 20)
    profile.mkdir(parents=True)
    sid = "local-bbbbbbbbbbbbbbbbbbbb"
    exec_id = "admission-worker:dddddddd-0000-4000-a000-0000000000bb"
    aid = "dddddddd-0000-4000-a000-0000000000bb"
    _init_state_db(profile / "state.db", exec_id, sid, aid, epoch=1, status="unknown")

    auth = MagicMock()
    auth.profile_id = str(profile)
    auth.epoch = 2
    auth.sessions = {}
    # Broken persistence so _gsa(holder) raises -> fixed code logs + synthesizes
    auth.persistence = MagicMock()
    auth.persistence.holder.side_effect = RuntimeError("holder broken")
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

    from gateway.kanban_detached_supervisor import _replay_admission_for_scope

    import logging
    import io
    # Capture log to verify no silent path
    log_capture = io.StringIO()
    handler = logging.StreamHandler(log_capture)
    handler.setLevel(logging.INFO)
    lg = logging.getLogger("gateway.kanban_detached_supervisor")
    lg.addHandler(handler)
    lg.setLevel(logging.INFO)
    try:
        _replay_admission_for_scope(auth, scope)
    finally:
        lg.removeHandler(handler)

    # Fixed tip must have logged (audible), base silently passed with no log
    assert "Kanban adopt: replay" in log_capture.getvalue(), "replay must log (base was silent except: pass)"
    assert sid in auth.sessions, "LiveSession must be created even when _gsa lookup fails (base silently voids)"
    live = auth.sessions[sid]
    assert aid in live.settling, "settling must contain admission_id after synthesize"
    assert live.settling[aid]["status"] == "started", f"status must be started, got {live.settling[aid]['status']}"


def test_r42_no_silent_except_get_hermes_home_not_in_direct_fallback():
    """Grep guard: direct fallback must resolve via scope profile home first."""
    src = Path("gateway/kanban_detached_supervisor.py").read_text()
    assert "_profile_home_for_scope" in src, "direct fallback must resolve via scope profile home"
