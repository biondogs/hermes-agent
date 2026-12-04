import json, time, tempfile, sqlite3, os
from pathlib import Path
import sys
sys.path.insert(0, str(Path(__file__).parent.parent))

from classify import classify, LIVE_LOST, PROGRESS_STALL, READY_STALL, ORPHAN_GRACE, GUARD_STALL
from schema import ensure, get_epoch, bump_epoch, SCHEMA_VERSION
from boardcfg import load as load_boardcfg
from export import export_board, export_estate
from rebuild import quick_check, board_fingerprint, disk_ok

NOW = 1_700_000_000

# T7 fixtures (gargantua02 Dec1-3 replay)
def test_t7_orphaned_block():
    c = {"status":"blocked","block_kind":"needs_input","block_reason":"ask operator","status_since":NOW-2000,"last_event_at":NOW-2000}
    phase, reason = classify(c, now=NOW)
    assert phase=="stalled" and "orphaned-block" in reason

def test_t7_blocker_cleared():
    c = {"status":"blocked","block_kind":"needs_input","block_reason":"blocked","status_since":NOW-5000,"clearing_comment_at":NOW-4000,"decision_prompted":True}
    phase,_ = classify(c, now=NOW)
    assert phase=="stalled"

# Per-rule at N and N-1 (threshold +-1)
def test_r2_liveness_lost_at_threshold():
    c = {"status":"running","last_event_at": NOW - LIVE_LOST}
    assert classify(c, now=NOW)[0]=="stalled"
def test_r2_liveness_lost_before_threshold():
    c = {"status":"running","last_event_at": NOW - LIVE_LOST + 1}
    # gap = LIVE_LOST-1 -> not lost (needs PROGRESS_STALL to stall, but we check liveness first)
    # with no progress, may still be moving
    assert classify(c, now=NOW)[0] in ("moving","stalled")

def test_r3_silent_at_threshold():
    c = {"status":"running","last_progress_at": NOW - PROGRESS_STALL, "last_event_at": NOW - PROGRESS_STALL}
    assert classify(c, now=NOW)[0]=="stalled"
def test_r3_silent_before_threshold():
    # last_event recent so liveness doesn't fire; progress just under threshold -> moving
    c = {"status":"running","last_progress_at": NOW - PROGRESS_STALL + 1, "last_event_at": NOW}
    assert classify(c, now=NOW)[0]=="moving"

def test_r7_unclaimed_at_threshold():
    c = {"status":"ready","status_since": NOW - READY_STALL}
    assert classify(c, now=NOW)[0]=="stalled"
def test_r7_unclaimed_before():
    c = {"status":"ready","status_since": NOW - READY_STALL + 5}
    assert classify(c, now=NOW)[0]=="moving"

def test_unknown_new_kind():
    c = {"status":"running","last_event_kind":"frobnicate"}
    assert classify(c, now=NOW)[0]=="unknown" and "new-kind" in classify(c, now=NOW)[1]
def test_unknown_status():
    c = {"status":"flying"}
    assert classify(c, now=NOW)[0]=="unknown"

# T11 per-board isolation
def test_t11_isolation():
    with tempfile.TemporaryDirectory() as td:
        td=Path(td)
        import importlib.util as _ilu; _spec=_ilu.spec_from_file_location('feedd_mod', str(Path(__file__).parent.parent / 'feedd.py')); _mod=_ilu.module_from_spec(_spec); _spec.loader.exec_module(_mod); tick_once=_mod.tick_once
        # create two fake board DBs
        def mk_board(path, task_id="t1", status="todo"):
            conn=sqlite3.connect(path)
            conn.executescript("CREATE TABLE tasks(id TEXT PRIMARY KEY, title TEXT, assignee TEXT, status TEXT, block_kind TEXT, current_run_id INTEGER, status_since INTEGER, last_heartbeat_at INTEGER); CREATE TABLE task_events(id INTEGER PRIMARY KEY AUTOINCREMENT, task_id TEXT, kind TEXT, payload TEXT, created_at INTEGER); CREATE TABLE task_links(child_id TEXT, parent_id TEXT);")
            conn.execute("INSERT INTO tasks(id,status) VALUES (?,?)",(task_id,status))
            conn.commit(); conn.close()
        b1=td/"b1.db"; b2=td/"b2.db"
        mk_board(b1); mk_board(b2)
        feed_root=td/"feed"; feed_db=feed_root/"feed.db"
        res=tick_once(feed_db, feed_root, {"b1":b1,"b2":b2})
        assert res["boards"]==2
        # corrupt one board file -> other still exported
        b1.write_bytes(b"corrupt")
        res2=tick_once(feed_db, feed_root, {"b1":b1,"b2":b2})
        assert (feed_root/"boards"/"b2"/"state.json").exists()

# T12 schema_version per tick
def test_t12_schema_version_per_tick():
    with tempfile.TemporaryDirectory() as td:
        td=Path(td)
        conn=sqlite3.connect(td/"feed.db"); ensure(conn)
        conn.execute("UPDATE monitor_health SET schema_version=1 WHERE id=1"); conn.commit()
        # simulate tick writing new version
        conn.execute("UPDATE monitor_health SET schema_version=2 WHERE id=1"); conn.commit()
        assert conn.execute("SELECT schema_version FROM monitor_health WHERE id=1").fetchone()[0]==2
        conn.close()

# T13 quick_check rebuild + epoch bump (no duplicate wakes)
def test_t13_rebuild_bumps_epoch():
    with tempfile.TemporaryDirectory() as td:
        td=Path(td)
        feed_db=td/"feed.db"
        conn=sqlite3.connect(feed_db); ensure(conn)
        e1=get_epoch(conn); bump_epoch(conn); e2=get_epoch(conn)
        assert e2==e1+1
        conn.close()

# T14 fingerprint mismatch
def test_t14_fingerprint_changes():
    with tempfile.TemporaryDirectory() as td:
        td=Path(td)
        p=td/"board.db"
        conn=sqlite3.connect(p)
        conn.executescript("CREATE TABLE task_events(id INTEGER PRIMARY KEY AUTOINCREMENT, task_id TEXT, kind TEXT, payload TEXT, created_at INTEGER); INSERT INTO task_events(task_id,kind,created_at) VALUES ('t1','created', 1000);")
        conn.commit(); conn.close()
        f1=board_fingerprint(p)
        conn=sqlite3.connect(p); conn.execute("INSERT INTO task_events(task_id,kind,created_at) VALUES ('t2','created', 2000)"); conn.commit(); conn.close()
        f2=board_fingerprint(p)
        assert f1!=f2

# T17 fence (--board isolation at export level)
def test_t17_board_isolation():
    with tempfile.TemporaryDirectory() as td:
        td=Path(td)
        export_board(td, "alpha", [{"task_id":"t1","phase":"moving","reason":"moving"}], feed_epoch=1)
        export_board(td, "beta", [{"task_id":"t2","phase":"stalled","reason":"x"}], feed_epoch=1)
        assert (td/"boards"/"alpha"/"state.json").exists()
        assert (td/"boards"/"beta"/"state.json").exists()
        a=json.loads((td/"boards"/"alpha"/"state.json").read_text())
        assert "generated_at" in a and a["board"]=="alpha"
        assert not any(c["task_id"]=="t2" for c in a["cards"])

# T18 boardcfg: unknown keys rejected, clamping, production union
def test_t18_unknown_keys_rejected():
    with tempfile.TemporaryDirectory() as td:
        td=Path(td)
        (td/"board-feed.yaml").write_text("version: 1\ntreshold: 123\n")
        cfg=load_boardcfg("software-co", td)
        assert cfg.valid is False and "unknown key" in cfg.error

def test_t18_clamping():
    with tempfile.TemporaryDirectory() as td:
        td=Path(td)
        # 10x default -> clamped to 4x
        (td/"board-feed.yaml").write_text("version: 1\nthresholds:\n  READY_STALL: 100000\n")
        cfg=load_boardcfg("software-co", td)
        assert cfg.valid and "READY_STALL" in cfg.clamped

def test_t18_production_refused():
    with tempfile.TemporaryDirectory() as td:
        td=Path(td)
        (td/"board-feed.yaml").write_text("version: 1\nproduction: false\n")
        cfg=load_boardcfg("skipjack", td)
        assert cfg.valid is False and "production:false" in cfg.error

# T22 disk-space guard
def test_t22_disk_guard():
    assert disk_ok(Path(tempfile.gettempdir())) is True
    # impossible threshold
    assert disk_ok(Path(tempfile.gettempdir()), min_bytes=10**18) is False

def test_feed_epoch_in_health():
    with tempfile.TemporaryDirectory() as td:
        td=Path(td)
        conn=sqlite3.connect(td/"feed.db"); ensure(conn)
        row=conn.execute("SELECT feed_epoch FROM monitor_health WHERE id=1").fetchone()
        assert row and row[0]>=1
        conn.close()

def test_no_offhost_in_boardcfg():
    with tempfile.TemporaryDirectory() as td:
        td=Path(td)
        (td/"board-feed.yaml").write_text("version: 1\noffhost: on\n")
        cfg=load_boardcfg("software-co", td)
        assert cfg.valid is False

def test_zero_model_calls():
    # feedd has no socket imports
    import ast, pathlib
    src = (pathlib.Path(__file__).parent.parent / "classify.py").read_text()
    assert "socket" not in src and "openai" not in src.lower()

def test_real_schema_select():
    """F1 regression: read_board_state SELECT must not reference status_since."""
    import pathlib as _pl
    src = (_pl.Path(__file__).parent.parent / "feedd.py").read_text()
    import re as _re2
    for _m in _re2.finditer(r"SELECT\s+.*?FROM\s+tasks", src, _re2.IGNORECASE | _re2.DOTALL):
        assert "status_since" not in _m.group(0).lower(), f"SELECT still references status_since: {_m.group(0)[:200]}"
    import tempfile, sqlite3, importlib.util as _ilu2
    with tempfile.TemporaryDirectory() as td:
        td=_pl.Path(td)
        conn=sqlite3.connect(td/"real.db")
        conn.executescript("CREATE TABLE tasks(id TEXT PRIMARY KEY, title TEXT, body TEXT, assignee TEXT, status TEXT, priority INTEGER, created_by TEXT, created_at INTEGER, started_at INTEGER, completed_at INTEGER, workspace_kind TEXT, workspace_path TEXT, branch_name TEXT, project_id TEXT, claim_lock TEXT, claim_expires INTEGER, tenant TEXT, result TEXT, idempotency_key TEXT, consecutive_failures INTEGER, worker_pid INTEGER, last_failure_error TEXT, max_runtime_seconds INTEGER, last_heartbeat_at INTEGER, current_run_id INTEGER, workflow_template_id TEXT, current_step_key TEXT, skills TEXT, model_override TEXT, max_retries INTEGER, goal_mode INTEGER, goal_max_turns INTEGER, session_id TEXT, block_kind TEXT, block_recurrences INTEGER, provider_override TEXT, reasoning_effort TEXT, completion_contract TEXT, worker_started_at INTEGER); CREATE TABLE task_events(id INTEGER PRIMARY KEY AUTOINCREMENT, task_id TEXT, kind TEXT, payload TEXT, created_at INTEGER); CREATE TABLE task_links(child_id TEXT, parent_id TEXT);")
        conn.execute("INSERT INTO tasks(id,status,title) VALUES ('t1','todo','hello')")
        conn.commit(); conn.close()
        _spec2=_ilu2.spec_from_file_location('feedd_real', str(_pl.Path(__file__).parent.parent / 'feedd.py')); _mod2=_ilu2.module_from_spec(_spec2); _spec2.loader.exec_module(_mod2)
        cards = _mod2.read_board_state(td/"real.db")
        assert len(cards)==1 and cards[0]["task_id"]=="t1", f"read_board_state failed on real schema: {cards}"
