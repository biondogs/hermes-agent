"""Gateway adopt lease-refresh discriminators (F-R51.1/2): real _rearm_worker_execution_db on real sqlite.

Drives the REAL gateway adopt path (no hand-simulated expires_at bump, no
FakeCoordination on refresh). Three shapes, all through the same direct-fallback
DB path (r42 fixture shape, runner-safe: short tmpdir, no AF_UNIX):

  (a) plain session                — lease keyed at session_id itself
  (b) compression lineage          — lease keyed at lineage root
  (c) explicit fork-child of lineage — lease keyed at fork session (fork break)

Canonical key resolver is ``_session_turn_lease_key_on_raw_conn`` (fork/delegate/
tool/reset break). Runner-safe by construction; no skips on canonical runner.
"""
import json
import os
import sqlite3
import time
from unittest.mock import MagicMock, patch

import pytest


def _init_state_db(path, execution_id, session_rows, lease_rows, epoch=1, status="running"):
    conn = sqlite3.connect(str(path), timeout=5)
    conn.row_factory = sqlite3.Row
    conn.executescript("""
        CREATE TABLE IF NOT EXISTS sessions (
            id TEXT PRIMARY KEY, runtime_generation INTEGER DEFAULT 0,
            parent_session_id TEXT, end_reason TEXT, source TEXT, model_config TEXT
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
        CREATE TABLE IF NOT EXISTS session_turn_leases (
            conversation_id TEXT PRIMARY KEY,
            holder TEXT NOT NULL,
            acquired_at REAL NOT NULL,
            expires_at REAL NOT NULL
        );
    """)
    sid = session_rows[0][0]
    for row in session_rows:
        conn.execute(
            "INSERT OR REPLACE INTO sessions(id, runtime_generation, parent_session_id,"
            " end_reason, source, model_config) VALUES(?,?,?,?,?,?)",
            row,
        )
    conn.execute(
        "INSERT OR REPLACE INTO session_admissions(admission_id, target_session_id, generation,"
        " owner_epoch, status, principal_id, lineage_json) VALUES(?,?,?,?,?,?,?)",
        ("aid-1", sid, 0, epoch, status, "kanban_card_v1", "[]"),
    )
    conn.execute(
        "INSERT OR REPLACE INTO worker_executions(execution_id, session_id, owner_epoch,"
        " generation, status) VALUES(?,?,?,?,?)",
        (execution_id, sid, epoch, 0, status),
    )
    now = time.time()
    for conv, holder in lease_rows:
        conn.execute(
            "INSERT OR REPLACE INTO session_turn_leases(conversation_id, holder, acquired_at,"
            " expires_at) VALUES(?,?,?,?)",
            (conv, holder, now, now + 20.0),
        )
    conn.commit()
    conn.close()


def _drive_rearm(tmp_path, session_id, session_rows, lease_rows):
    profile = tmp_path / "p" / ("x" * 20)
    profile.mkdir(parents=True)
    exec_id = "admission-worker:eeeeeeee-0000-4000-a000-0000000000aa"
    _init_state_db(profile / "state.db", exec_id, session_rows, lease_rows)

    auth = MagicMock()
    auth.epoch = 2
    auth.sessions = {}
    broken_store = MagicMock()
    broken_store.holder.return_value = MagicMock(spec=[])
    auth.persistence = broken_store
    auth.db = None

    scope = {
        "execution_id": exec_id,
        "session_id": session_id,
        "generation": 0,
        "epoch": 2,
        "profile_id": str(profile),
        "home": str(profile),
        "pid": os.getpid(),
        "kanban": {"task_id": "t-probe", "board": "b", "db": str(tmp_path / "kanban.db"),
                   "claim_lock": "c", "run_id": "r1"},
    }
    from gateway.kanban_detached_supervisor import _rearm_worker_execution_db
    with patch("hermes_constants.get_hermes_home", return_value=str(tmp_path / "root")):
        _rearm_worker_execution_db(auth, scope)
    conn = sqlite3.connect(str(profile / "state.db"))
    conn.row_factory = sqlite3.Row
    rows = {r["conversation_id"]: r["expires_at"] for r in
            conn.execute("SELECT conversation_id, expires_at FROM session_turn_leases")}
    exe = conn.execute("SELECT owner_epoch, status FROM worker_executions WHERE execution_id=?",
                       (exec_id,)).fetchone()
    conn.close()
    return rows, exe


def _mk(sid, parent=None, end_reason=None, model_config=None, source=None):
    return (sid, 0, parent, end_reason, source, model_config)


def test_gateway_adopt_extends_plain_session_lease(tmp_path):
    sid = "sess-plain"
    rows, exe = _drive_rearm(tmp_path, sid, [_mk(sid)], [(sid, "holder-plain")])
    assert exe["owner_epoch"] == 2
    assert rows[sid] > time.time() + 250, f"plain session lease not extended: {rows[sid]}"


def test_gateway_adopt_extends_compression_root_lease(tmp_path):
    root = "sess-root"
    cont = "sess-cont"
    rows, exe = _drive_rearm(
        tmp_path, cont,
        [_mk(root, end_reason="compression"), _mk(cont, parent=root)],
        [(root, "holder-cont")],
    )
    assert exe["owner_epoch"] == 2
    assert rows[root] > time.time() + 250, f"compression lineage root not extended: {rows[root]}"


def test_gateway_adopt_extends_fork_child_own_lease(tmp_path):
    root = "fk-root"
    cont = "fk-cont"
    fork = "fk-fork"
    cfg = json.dumps({"_branched_from": cont})
    rows, exe = _drive_rearm(
        tmp_path, fork,
        [_mk(root, end_reason="compression"),
         _mk(cont, parent=root, end_reason="compression"),
         _mk(fork, parent=cont, model_config=cfg)],
        [(fork, "holder-fork"), (root, "holder-old-conv")],
    )
    assert exe["owner_epoch"] == 2
    assert rows[fork] > time.time() + 250, (
        f"fork-child own lease not extended: fork={rows[fork]} root={rows[root]}"
    )
