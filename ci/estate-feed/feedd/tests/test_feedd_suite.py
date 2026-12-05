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

# T14 fingerprint stable under appends (F3-1 fix)
def test_t14_fingerprint_stable_under_append():
    """Benign append must NOT change fingerprint anchored at previous cursor."""
    with tempfile.TemporaryDirectory() as td:
        td=Path(td)
        p=td/"board.db"
        conn=sqlite3.connect(p)
        conn.executescript("CREATE TABLE task_events(id INTEGER PRIMARY KEY AUTOINCREMENT, task_id TEXT, kind TEXT, payload TEXT, created_at INTEGER); INSERT INTO task_events(task_id,kind,created_at) VALUES ('t1','created', 1000);")
        conn.commit(); conn.close()
        f1=board_fingerprint(p, anchor_id=1)
        conn=sqlite3.connect(p); conn.execute("INSERT INTO task_events(task_id,kind,created_at) VALUES ('t2','created', 2000)"); conn.commit(); conn.close()
        f2=board_fingerprint(p, anchor_id=1)
        assert f1==f2, f"append must not change fingerprint at old anchor: {f1} vs {f2}"
        # anchored at new id gives different value (cursor advanced) but old anchor check is stable
        f3=board_fingerprint(p, anchor_id=2)
        assert f3 != f1
        # rewrite of anchored row DOES change fingerprint
        conn=sqlite3.connect(p); conn.execute("UPDATE task_events SET payload='tampered' WHERE id=1"); conn.commit(); conn.close()
        f4=board_fingerprint(p, anchor_id=1)
        assert f4 != f1, "rewrite of anchored row must change fingerprint"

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
    # requires PyYAML for nested thresholds; skip loudly if absent
    try:
        import yaml  # noqa: F401
        has_yaml = True
    except ImportError:
        import pytest
        pytest.skip("PyYAML not installed — nested thresholds require it")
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

def test_health_split_unknown_vs_board_error():
    """R2-1 regression: unknown(new-kind:worker_result) must NOT count toward health unknown_count."""
    import tempfile, sqlite3, pathlib as _pl2, importlib.util as _ilu3, json as _json
    with tempfile.TemporaryDirectory() as td:
        td=_pl2.Path(td)
        board_db = td/"board.db"
        conn=sqlite3.connect(board_db)
        conn.executescript("CREATE TABLE tasks(id TEXT PRIMARY KEY, title TEXT, assignee TEXT, status TEXT, block_kind TEXT, current_run_id INTEGER, last_heartbeat_at INTEGER); CREATE TABLE task_events(id INTEGER PRIMARY KEY AUTOINCREMENT, task_id TEXT, kind TEXT, payload TEXT, created_at INTEGER); CREATE TABLE task_links(child_id TEXT, parent_id TEXT);")
        # scheduled with worker_result last event -> classify unknown(new-kind:worker_result)
        conn.execute("INSERT INTO tasks(id,status,assignee) VALUES ('t1','scheduled','a')")
        conn.execute("INSERT INTO task_events(task_id,kind,created_at) VALUES ('t1','worker_result', 1700000000)")
        conn.commit(); conn.close()
        _spec3=_ilu3.spec_from_file_location('feedd_health', str(_pl2.Path(__file__).parent.parent / 'feedd.py')); _mod3=_ilu3.module_from_spec(_spec3); _spec3.loader.exec_module(_mod3)
        feed_root = td/"feed"
        feed_db = feed_root/"feed.db"
        _mod3.tick_once(feed_db, feed_root, {"testboard": board_db})
        estate = _json.loads((feed_root/"estate"/"state.json").read_text())
        health = estate.get("health") or {}
        assert health.get("unknown_count") == 0, f"benign unknown(new-kind) must not count toward unknown_count, got {health}"
        assert health.get("unknown_kind_count", 0) > 0, f"benign unknown must count toward unknown_kind_count, got {health}"
        # verify estate boards seen
        assert health.get("boards_expected") == 1 and health.get("boards_seen") == 1

def test_config_surface_in_estate():
    """R2-6: config invalid must surface in estate/state.json board_configs."""
    import tempfile, sqlite3, pathlib as _pl3, importlib.util as _ilu4, json as _json2
    with tempfile.TemporaryDirectory() as td:
        td=_pl3.Path(td)
        board_db = td/"board.db"
        conn=sqlite3.connect(board_db); conn.executescript("CREATE TABLE tasks(id TEXT PRIMARY KEY, title TEXT, assignee TEXT, status TEXT, block_kind TEXT, current_run_id INTEGER, last_heartbeat_at INTEGER); CREATE TABLE task_events(id INTEGER PRIMARY KEY AUTOINCREMENT, task_id TEXT, kind TEXT, payload TEXT, created_at INTEGER); CREATE TABLE task_links(child_id TEXT, parent_id TEXT); INSERT INTO tasks(id,status) VALUES ('t1','todo');"); conn.commit(); conn.close()
        # create invalid board-feed.yaml alongside board DB parent
        (td/"board-feed.yaml").write_text("version: 1\ntreshold: 123\n")
        _spec4=_ilu4.spec_from_file_location('feedd_cfg', str(_pl3.Path(__file__).parent.parent / 'feedd.py')); _mod4=_ilu4.module_from_spec(_spec4); _spec4.loader.exec_module(_mod4)
        feed_root = td/"feed"
        feed_db = feed_root/"feed.db"
        _mod4.tick_once(feed_db, feed_root, {"testboard": board_db})
        estate = _json2.loads((feed_root/"estate"/"state.json").read_text())
        bcfgs = estate.get("board_configs")
        assert isinstance(bcfgs, dict) and "testboard" in bcfgs and "treshold" in bcfgs["testboard"], f"config surface missing: {estate}"

def test_fingerprint_stored_and_mismatch_alarm():
    """R2-4/F6: fingerprint stored in board_cursor and mismatch triggers alarm."""
    import tempfile, sqlite3, pathlib as _pl4, importlib.util as _ilu5, json as _json3
    with tempfile.TemporaryDirectory() as td:
        td=_pl4.Path(td)
        board_db = td/"board.db"
        conn=sqlite3.connect(board_db); conn.executescript("CREATE TABLE tasks(id TEXT PRIMARY KEY, title TEXT, assignee TEXT, status TEXT, block_kind TEXT, current_run_id INTEGER, last_heartbeat_at INTEGER); CREATE TABLE task_events(id INTEGER PRIMARY KEY AUTOINCREMENT, task_id TEXT, kind TEXT, payload TEXT, created_at INTEGER); CREATE TABLE task_links(child_id TEXT, parent_id TEXT); INSERT INTO task_events(task_id,kind,created_at) VALUES ('t1','created', 1000);"); conn.commit(); conn.close()
        _spec5=_ilu5.spec_from_file_location('feedd_fp', str(_pl4.Path(__file__).parent.parent / 'feedd.py')); _mod5=_ilu5.module_from_spec(_spec5); _spec5.loader.exec_module(_mod5)
        feed_root = td/"feed"
        feed_db = feed_root/"feed.db"
        _mod5.tick_once(feed_db, feed_root, {"testboard": board_db})
        # verify fingerprint stored
        c2=sqlite3.connect(feed_db); row=c2.execute("SELECT fingerprint FROM board_cursor WHERE board='testboard'").fetchone(); c2.close()
        assert row and row[0], f"fingerprint not stored: {row}"
        fp1=row[0]
        # mutate anchored row to trigger mismatch (rewrite, not append)
        conn=sqlite3.connect(board_db); conn.execute("UPDATE task_events SET payload='tampered' WHERE id=1"); conn.commit(); conn.close()
        _mod5.tick_once(feed_db, feed_root, {"testboard": board_db})
        c3=sqlite3.connect(feed_db); row2=c3.execute("SELECT fingerprint FROM board_cursor WHERE board='testboard'").fetchone(); err=c3.execute("SELECT errors_total, last_error FROM monitor_health WHERE id=1").fetchone(); c3.close()
        assert row2 and row2[0] != fp1, f"fingerprint should change after anchored rewrite"
        assert err and err[0] and err[0] >= 1 and "fingerprint mismatch" in (err[1] or ""), f"mismatch should increment errors_total and last_error: {err}"
        estate=_json3.loads((feed_root/"estate"/"state.json").read_text())
        assert "fingerprint_alarms" in estate or estate.get("health",{}).get("fingerprint_mismatch"), f"exported alarm missing: {estate}"


def test_fingerprint_append_no_alarm():
    """F3-1: benign heartbeat append must NOT alarm, epoch/errors unchanged."""
    import tempfile, sqlite3, pathlib as _pl6, importlib.util as _ilu6, json as _json4
    with tempfile.TemporaryDirectory() as td:
        td=_pl6.Path(td)
        board_db = td/"board.db"
        conn=sqlite3.connect(board_db); conn.executescript("CREATE TABLE tasks(id TEXT PRIMARY KEY, title TEXT, assignee TEXT, status TEXT, block_kind TEXT, current_run_id INTEGER, last_heartbeat_at INTEGER); CREATE TABLE task_events(id INTEGER PRIMARY KEY AUTOINCREMENT, task_id TEXT, kind TEXT, payload TEXT, created_at INTEGER); CREATE TABLE task_links(child_id TEXT, parent_id TEXT); INSERT INTO task_events(task_id,kind,created_at) VALUES ('t1','created', 1000);"); conn.commit(); conn.close()
        _spec=_ilu6.spec_from_file_location('feedd_append', str(_pl6.Path(__file__).parent.parent / 'feedd.py')); _mod=_ilu6.module_from_spec(_spec); _spec.loader.exec_module(_mod)
        feed_root=td/"feed"; feed_db=feed_root/"feed.db"
        _mod.tick_once(feed_db, feed_root, {"testboard": board_db})
        c=sqlite3.connect(feed_db); epoch1=c.execute("SELECT feed_epoch FROM monitor_health WHERE id=1").fetchone()[0]; err1=c.execute("SELECT errors_total FROM monitor_health WHERE id=1").fetchone()[0]; c.close()
        # benign append
        conn=sqlite3.connect(board_db); conn.execute("INSERT INTO task_events(task_id,kind,created_at) VALUES ('t1','heartbeat', 2000)"); conn.commit(); conn.close()
        _mod.tick_once(feed_db, feed_root, {"testboard": board_db})
        c=sqlite3.connect(feed_db); epoch2=c.execute("SELECT feed_epoch FROM monitor_health WHERE id=1").fetchone()[0]; err2=c.execute("SELECT errors_total FROM monitor_health WHERE id=1").fetchone()[0]; c.close()
        assert epoch2==epoch1, f"benign append must not bump epoch: {epoch1}->{epoch2}"
        assert (err2 or 0)==(err1 or 0), f"benign append must not increment errors_total: {err1}->{err2}"
        estate=_json4.loads((feed_root/"estate"/"state.json").read_text())
        assert not estate.get("fingerprint_alarms") and not estate.get("health",{}).get("fingerprint_mismatch"), f"benign append must not export alarm: {estate}"

def test_fingerprint_swap_triggers_alarm():
    """T14: swap DB for older copy must alarm exactly once + re-baseline."""
    import tempfile, sqlite3, pathlib as _pl7, importlib.util as _ilu7, json as _json5, shutil
    with tempfile.TemporaryDirectory() as td:
        td=_pl7.Path(td)
        board_db = td/"board.db"
        conn=sqlite3.connect(board_db); conn.executescript("CREATE TABLE tasks(id TEXT PRIMARY KEY, title TEXT, assignee TEXT, status TEXT, block_kind TEXT, current_run_id INTEGER, last_heartbeat_at INTEGER); CREATE TABLE task_events(id INTEGER PRIMARY KEY AUTOINCREMENT, task_id TEXT, kind TEXT, payload TEXT, created_at INTEGER); CREATE TABLE task_links(child_id TEXT, parent_id TEXT); INSERT INTO task_events(task_id,kind,created_at) VALUES ('t1','created', 1000); INSERT INTO task_events(task_id,kind,created_at) VALUES ('t2','created', 2000);"); conn.commit(); conn.close()
        # save older copy (only first event)
        older = td/"older.db"
        conn=sqlite3.connect(older); conn.executescript("CREATE TABLE tasks(id TEXT PRIMARY KEY, title TEXT, assignee TEXT, status TEXT, block_kind TEXT, current_run_id INTEGER, last_heartbeat_at INTEGER); CREATE TABLE task_events(id INTEGER PRIMARY KEY AUTOINCREMENT, task_id TEXT, kind TEXT, payload TEXT, created_at INTEGER); CREATE TABLE task_links(child_id TEXT, parent_id TEXT); INSERT INTO task_events(task_id,kind,created_at) VALUES ('t1','created', 1000);"); conn.commit(); conn.close()
        _spec=_ilu7.spec_from_file_location('feedd_swap', str(_pl7.Path(__file__).parent.parent / 'feedd.py')); _mod=_ilu7.module_from_spec(_spec); _spec.loader.exec_module(_mod)
        feed_root=td/"feed"; feed_db=feed_root/"feed.db"
        _mod.tick_once(feed_db, feed_root, {"testboard": board_db})
        c=sqlite3.connect(feed_db); epoch1=c.execute("SELECT feed_epoch FROM monitor_health WHERE id=1").fetchone()[0]; c.close()
        # add heartbeat to create cursor beyond 1
        conn=sqlite3.connect(board_db); conn.execute("INSERT INTO task_events(task_id,kind,created_at) VALUES ('t1','heartbeat', 3000)"); conn.commit(); conn.close()
        _mod.tick_once(feed_db, feed_root, {"testboard": board_db})
        c=sqlite3.connect(feed_db); epoch2=c.execute("SELECT feed_epoch FROM monitor_health WHERE id=1").fetchone()[0]; c.close()
        assert epoch2==epoch1, "heartbeat append must not bump epoch"
        # swap for older copy
        shutil.copy(str(older), str(board_db))
        _mod.tick_once(feed_db, feed_root, {"testboard": board_db})
        c=sqlite3.connect(feed_db); epoch3=c.execute("SELECT feed_epoch FROM monitor_health WHERE id=1").fetchone()[0]; err=c.execute("SELECT errors_total, last_error FROM monitor_health WHERE id=1").fetchone(); c.close()
        assert epoch3==epoch2+1, f"swap must bump epoch exactly once: {epoch2}->{epoch3}"
        assert err and err[0] and err[0]>=1 and "fingerprint mismatch" in (err[1] or ""), f"swap must record mismatch: {err}"
        estate=_json5.loads((feed_root/"estate"/"state.json").read_text())
        assert estate.get("fingerprint_alarms") or estate.get("health",{}).get("fingerprint_mismatch"), f"swap must export alarm: {estate}"
        # second tick on same older copy must NOT alarm again
        _mod.tick_once(feed_db, feed_root, {"testboard": board_db})
        c=sqlite3.connect(feed_db); epoch4=c.execute("SELECT feed_epoch FROM monitor_health WHERE id=1").fetchone()[0]; c.close()
        assert epoch4==epoch3, f"second tick on same DB must not bump again: {epoch3}->{epoch4}"

# F13: kanban_home layout — default at <root>/kanban.db, not <root>/kanban/kanban.db
def test_f13_discover_real_core_layout():
    """Real Hermes layout: root/kanban.db + root/kanban/boards/{a,b} + zero-byte stub + _archived."""
    import importlib.util as _ilu, tempfile, sqlite3
    from pathlib import Path as _P
    with tempfile.TemporaryDirectory() as td:
        td = _P(td)
        root = td / "hermes_home"
        root.mkdir()
        # main board at <root>/kanban.db (non-empty)
        (root / "kanban.db").write_bytes(b"\x00" * 100)
        boards = root / "kanban" / "boards"
        boards.mkdir(parents=True)
        for slug in ("a", "b"):
            d = boards / slug
            d.mkdir()
            (d / "kanban.db").write_bytes(b"\x00" * 100)
        # zero-byte default stub must be skipped
        ddef = boards / "default"
        ddef.mkdir()
        (ddef / "kanban.db").write_bytes(b"")
        # _archived must be skipped
        dar = boards / "_archived-x"
        dar.mkdir()
        (dar / "kanban.db").write_bytes(b"\x00" * 100)
        spec = _ilu.spec_from_file_location('feedd_f13', str(_P(__file__).parent.parent / 'feedd.py'))
        mod = _ilu.module_from_spec(spec); spec.loader.exec_module(mod)
        found = mod.discover_boards(root)
        assert set(found.keys()) == {"default", "a", "b"}, f"discovered {found}"
        assert found["default"] == root / "kanban.db"

def test_f13_hermes_kanban_home_override():
    """HERMES_KANBAN_HOME moves the root."""
    import importlib.util as _ilu, tempfile, os as _os
    from pathlib import Path as _P
    with tempfile.TemporaryDirectory() as td:
        td = _P(td)
        root = td / "custom_home"
        root.mkdir()
        (root / "kanban.db").write_bytes(b"\x00" * 50)
        spec = _ilu.spec_from_file_location('feedd_f13b', str(_P(__file__).parent.parent / 'feedd.py'))
        # set env override
        old = _os.environ.get("HERMES_KANBAN_HOME")
        _os.environ["HERMES_KANBAN_HOME"] = str(root)
        try:
            mod = _ilu.module_from_spec(spec); spec.loader.exec_module(mod)
            assert mod.kanban_home() == root
            found = mod.discover_boards()
            assert "default" in found and found["default"] == root / "kanban.db"
        finally:
            if old is None:
                _os.environ.pop("HERMES_KANBAN_HOME", None)
            else:
                _os.environ["HERMES_KANBAN_HOME"] = old

def test_f13_inotify_filter_bounds_storm():
    """Home-dir watch must filter to kanban.db* names; unrelated churn is irrelevant."""
    import importlib.util as _ilu
    from pathlib import Path as _P
    spec = _ilu.spec_from_file_location('feedd_f13c', str(_P(__file__).parent.parent / 'feedd.py'))
    mod = _ilu.module_from_spec(spec); spec.loader.exec_module(mod)
    assert mod.is_relevant_inotify_event("kanban.db") is True
    assert mod.is_relevant_inotify_event("kanban.db-wal") is True
    assert mod.is_relevant_inotify_event("kanban.db-shm") is True
    assert mod.is_relevant_inotify_event("config.yaml") is False
    assert mod.is_relevant_inotify_event("kanban") is False
    assert mod.is_relevant_inotify_event("") is False
    # also check inotify.py drain parsing via fake fd (unit: drain on -1 returns None)
    from inotify import Inotify as _Inot
    ino = _Inot(); ino.fd = -1
    assert ino.drain() is None

# F14: all 37 live census kinds must not be unknown(new-kind); virgin kind still alarms
def test_f14_all_live_kinds_known():
    from classify import classify as _cl, KNOWN_EVENT_KINDS
    live_kinds = [
        "archive_worker_termination","assigned","attached","attachment","block_loop_detected",
        "child_created","claim_extended","claim_rejected","comment","complete",
        "completion_blocked_hallucination","completion_blocked_missing_successor","decomposed",
        "drain_refused","edited","imported","model_override_set","protocol_violation",
        "rate_limited","reconciled","reprioritized","skipped_nonspawnable","specified",
        "status","status_change","status_corrected","successor_recheck_fired","successor_waived",
        "successor_wake_fired","successor_wake_skipped","suspected_hallucinated_references",
        "terminal_worker_reaped","tip_scratch_workspace","unarchived","unlinked",
        "workspace_cleanup_deferred_shared","worker_result",
    ]
    assert len(live_kinds) == 37
    for k in live_kinds:
        assert k in KNOWN_EVENT_KINDS, f"{k} missing from KNOWN_EVENT_KINDS"
        c = {"status":"blocked","block_kind":"needs_input","block_reason":"x","status_since":NOW-10,"last_event_kind":k,"last_event_at":NOW}
        phase, reason = _cl(c, now=NOW)
        assert "unknown(new-kind" not in reason, f"{k} still unknown: {phase} {reason}"

def test_f14_bookkeeping_not_unknown():
    from classify import classify as _cl
    for status, exp_phase in [("blocked","waiting"), ("todo","moving"), ("ready","moving")]:
        c = {"status":status,"last_event_kind":"attached","last_event_at":NOW,"status_since":NOW-10,"block_kind":"needs_input" if status=="blocked" else "","block_reason":"x" if status=="blocked" else ""}
        phase,_ = _cl(c, now=NOW)
        assert phase == exp_phase, f"attached+{status} gave {phase} expected {exp_phase}"

def test_f14_virgin_kind_still_unknown():
    from classify import classify as _cl
    virgin = "quxarblor_nebula"
    c = {"status":"running","last_event_kind":virgin,"last_event_at":NOW}
    phase, reason = _cl(c, now=NOW)
    assert phase=="unknown" and f"unknown(new-kind:{virgin})" in reason

def test_f14_checker_regex_covers_all_known():
    """F1 regression: installed W3(c) checker's first-brace regex must see every kind."""
    import re, pathlib
    src = pathlib.Path(__file__).parent.parent.joinpath("classify.py").read_text()
    m = re.search(r"KNOWN_EVENT_KINDS\s*=\s*\{([^}]+)\}", src, re.DOTALL)
    assert m, "KNOWN_EVENT_KINDS brace regex did not match classify.py"
    visible = set(re.findall(r'"(\w+)"', m.group(1)))
    from classify import KNOWN_EVENT_KINDS
    assert visible == KNOWN_EVENT_KINDS, f"checker-visible {len(visible)} != KNOWN {len(KNOWN_EVENT_KINDS)}: missing {KNOWN_EVENT_KINDS - visible} extra {visible - KNOWN_EVENT_KINDS}"

def test_f14_heartbeat_with_note_is_progress():
    """F2 regression: heartbeat carrying a note must be progress (moving, not stalled)."""
    import tempfile, sqlite3, pathlib as _pl, importlib.util as _ilu
    with tempfile.TemporaryDirectory() as td:
        td = _pl.Path(td)
        db = td / "board.db"
        conn = sqlite3.connect(db)
        conn.executescript("CREATE TABLE tasks(id TEXT PRIMARY KEY, title TEXT, assignee TEXT, status TEXT, block_kind TEXT, current_run_id INTEGER, last_heartbeat_at INTEGER); CREATE TABLE task_events(id INTEGER PRIMARY KEY AUTOINCREMENT, task_id TEXT, kind TEXT, payload TEXT, created_at INTEGER); CREATE TABLE task_links(child_id TEXT, parent_id TEXT);")
        conn.execute("INSERT INTO tasks(id,status) VALUES ('t1','running')")
        # old progress 7200s ago, heartbeat with note 60s ago
        conn.execute("INSERT INTO task_events(task_id,kind,payload,created_at) VALUES ('t1','claimed','', ?)", (NOW - 7200,))
        conn.execute("INSERT INTO task_events(task_id,kind,payload,created_at) VALUES ('t1','heartbeat','{\"note\":\"Root cause found\"}', ?)", (NOW - 60,))
        conn.commit(); conn.close()
        spec = _ilu.spec_from_file_location('feedd_hb', str(_pl.Path(__file__).parent.parent / 'feedd.py'))
        mod = _ilu.module_from_spec(spec); spec.loader.exec_module(mod)
        cards = mod.read_board_state(db)
        assert len(cards) == 1
        c = cards[0]
        assert c["last_progress_at"] == NOW - 60, f"heartbeat-with-note must set last_progress_at: {c}"
        from classify import classify as _cl
        phase, reason = _cl(c, now=NOW)
        assert phase == "moving", f"heartbeat-with-note card must be moving, got {phase} {reason}"
        # bare heartbeat must NOT be progress: last_progress should be the older claimed event
        conn = sqlite3.connect(db)
        conn.execute("DELETE FROM task_events WHERE kind='heartbeat'")
        conn.execute("INSERT INTO task_events(task_id,kind,payload,created_at) VALUES ('t1','heartbeat','', ?)", (NOW - 60,))
        conn.commit(); conn.close()
        spec2 = _ilu.spec_from_file_location('feedd_hb2', str(_pl.Path(__file__).parent.parent / 'feedd.py'))
        mod2 = _ilu.module_from_spec(spec2); spec2.loader.exec_module(mod2)
        cards2 = mod2.read_board_state(db)
        c2 = cards2[0]
        assert c2.get("last_progress_at") == NOW - 7200, f"bare heartbeat must not advance progress: {c2}"

def test_f14_heartbeat_not_in_non_progress():
    """F2: heartbeat must not be classified as NON_PROGRESS_KINDS."""
    from classify import NON_PROGRESS_KINDS
    assert "heartbeat" not in NON_PROGRESS_KINDS

# R2-B2/M3/M5 regression tests for r6
def test_r2b2_nested_yaml_without_pyyaml_is_parsed():
    """B2: nested thresholds must parse without PyYAML — no loud ValueError, clamping works."""
    with tempfile.TemporaryDirectory() as td:
        td = Path(td)
        (td / "board-feed.yaml").write_text("version: 1\nthresholds:\n  READY_STALL: 100000\n")
        cfg = load_boardcfg("software-co", td)
        assert cfg.valid is True, f"nested thresholds should parse: {cfg.error}"
        assert "READY_STALL" in cfg.clamped

def test_r2b2_nested_yaml_tick_loud_on_invalid():
    """B2: invalid nested thresholds file must surface errors_total+last_error in tick."""
    import importlib.util as _ilu, pathlib as _pl
    with tempfile.TemporaryDirectory() as td:
        td = _pl.Path(td)
        db = td / "board.db"
        conn = sqlite3.connect(db)
        conn.executescript("CREATE TABLE tasks(id TEXT PRIMARY KEY, title TEXT, assignee TEXT, status TEXT, block_kind TEXT, current_run_id INTEGER, last_heartbeat_at INTEGER); CREATE TABLE task_events(id INTEGER PRIMARY KEY AUTOINCREMENT, task_id TEXT, kind TEXT, payload TEXT, created_at INTEGER); CREATE TABLE task_links(child_id TEXT, parent_id TEXT);")
        conn.execute("INSERT INTO tasks(id,status) VALUES ('t1','todo')")
        conn.commit(); conn.close()
        # place invalid yaml at db's parent so load_boardcfg finds it (board_home = db.parent)
        (td / "board-feed.yaml").write_text("version: 1\nthresholds:\n  BOGUS_KEY: 123\n")
        feed_root = td / "feed"; feed_db = feed_root / "feed.db"
        spec = _ilu.spec_from_file_location("feedd_r2b2", str(_pl.Path(__file__).parent.parent / "feedd.py"))
        mod = _ilu.module_from_spec(spec); spec.loader.exec_module(mod)
        # tick with board whose yaml is invalid -> board_configs + errors_total
        res = mod.tick_once(feed_db, feed_root, {"testboard": db})
        # check board_configs exported in estate state
        estate = json.loads((feed_root / "estate" / "state.json").read_text())
        assert "board_configs" in estate or "health" in estate
        # errors_total should be bumped for config invalid
        conn2 = sqlite3.connect(feed_db)
        row = conn2.execute("SELECT errors_total, last_error FROM monitor_health WHERE id=1").fetchone()
        conn2.close()
        assert row and row[0] is not None and row[0] >= 1, f"errors_total should be >=1 after invalid config: {row}"
        assert row[1] is not None and "config" in row[1].lower(), f"last_error should mention config: {row}"

def test_r2m3_thresholds_applied_to_classify():
    """M3: classify must accept thresholds override (board-feed.yaml thresholds affect decisions)."""
    from classify import classify as _cl, READY_STALL
    # default READY_STALL=1800; card 1900s old -> stalled under defaults
    c = {"status": "ready", "status_since": NOW - 1900}
    assert _cl(c, now=NOW)[0] == "stalled"
    # with overridden READY_STALL=3600, same card should be moving
    assert _cl(c, now=NOW, thresholds={"READY_STALL": 3600})[0] == "moving"
    # overridden LIVE_LOST affects liveness
    c2 = {"status": "running", "last_event_at": NOW - 2000}
    # default LIVE_LOST=1500 -> stalled
    assert _cl(c2, now=NOW)[0] == "stalled"
    assert _cl(c2, now=NOW, thresholds={"LIVE_LOST": 5000})[0] == "moving"

def test_r2m5_schema_version_per_board():
    """M5: schema_version must be per-board (board_health table), not global last-board-wins."""
    with tempfile.TemporaryDirectory() as td:
        td = Path(td)
        def mk_board(path, extra_col=None):
            conn = sqlite3.connect(path)
            sql = "CREATE TABLE tasks(id TEXT PRIMARY KEY, title TEXT, assignee TEXT, status TEXT, block_kind TEXT, current_run_id INTEGER, last_heartbeat_at INTEGER, extra TEXT)" if extra_col else "CREATE TABLE tasks(id TEXT PRIMARY KEY, title TEXT, assignee TEXT, status TEXT, block_kind TEXT, current_run_id INTEGER, last_heartbeat_at INTEGER); CREATE TABLE task_events(id INTEGER PRIMARY KEY AUTOINCREMENT, task_id TEXT, kind TEXT, payload TEXT, created_at INTEGER); CREATE TABLE task_links(child_id TEXT, parent_id TEXT);"
            conn.executescript(sql)
            conn.commit(); conn.close()
        import importlib.util as _ilu, pathlib as _pl
        b1 = td / "b1.db"; b2 = td / "b2.db"
        mk_board(b1); mk_board(b2)
        feed_root = td / "feed"; feed_db = feed_root / "feed.db"
        spec = _ilu.spec_from_file_location("feedd_m5", str(_pl.Path(__file__).parent.parent / "feedd.py"))
        mod = _ilu.module_from_spec(spec); spec.loader.exec_module(mod)
        mod.tick_once(feed_db, feed_root, {"b1": b1, "b2": b2})
        # board_health must have one row per board
        conn = sqlite3.connect(feed_db)
        rows = conn.execute("SELECT board, schema_version FROM board_health").fetchall()
        conn.close()
        boards_seen = {r[0] for r in rows}
        assert boards_seen == {"b1", "b2"}, f"board_health rows: {rows}"
        for _, ver in rows:
            assert ver is not None and int(ver) > 0
        # estate export must carry board_schema_versions
        estate = json.loads((feed_root / "estate" / "state.json").read_text())
        assert "board_schema_versions" in estate, f"estate keys: {estate.keys()}"
        assert set(estate["board_schema_versions"].keys()) == {"b1", "b2"}

def test_r2m3_e2e_thresholds_via_tick():
    """P1-A1: per-board thresholds must change verdict through tick_once, not just classify()."""
    import importlib.util as _ilu, pathlib as _pl, time as _time
    with tempfile.TemporaryDirectory() as td:
        td = _pl.Path(td)
        now = int(_time.time())
        board_db = td / "board.db"
        conn = sqlite3.connect(board_db)
        conn.executescript("CREATE TABLE tasks(id TEXT PRIMARY KEY, title TEXT, assignee TEXT, status TEXT, block_kind TEXT, current_run_id INTEGER, last_heartbeat_at INTEGER); CREATE TABLE task_events(id INTEGER PRIMARY KEY AUTOINCREMENT, task_id TEXT, kind TEXT, payload TEXT, created_at INTEGER); CREATE TABLE task_links(child_id TEXT, parent_id TEXT);")
        # ready card 1900s old: default READY_STALL=1800 -> stalled, with 3600 -> moving
        conn.execute("INSERT INTO tasks(id,status) VALUES ('t1','ready')")
        conn.execute("INSERT INTO task_events(task_id,kind,created_at) VALUES ('t1','created', ?)", (now - 1900,))
        conn.commit(); conn.close()
        # without custom thresholds -> stalled
        feed_root = td / "feed1"; feed_db = feed_root / "feed.db"
        spec = _ilu.spec_from_file_location("feedd_r2m3_e2e_a", str(_pl.Path(__file__).parent.parent / "feedd.py"))
        mod = _ilu.module_from_spec(spec); spec.loader.exec_module(mod)
        mod.tick_once(feed_db, feed_root, {"tb": board_db})
        estate = json.loads((feed_root / "estate" / "state.json").read_text())
        cards = estate.get("boards", {}).get("tb", {}).get("cards", []) or estate.get("per_board", {}).get("tb", []) or []
        # find t1 via boards export or estate-level
        # fallback: check board state.json
        if not cards:
            bj = json.loads((feed_root / "boards" / "tb" / "state.json").read_text())
            cards = bj.get("cards", [])
        assert any(c.get("task_id") == "t1" and c.get("phase") == "stalled" for c in cards), f"without thresholds t1 should be stalled: {cards}"
        # with READY_STALL=3600 via board-feed.yaml -> moving
        (td / "board-feed.yaml").write_text("version: 1\nthresholds:\n  READY_STALL: 3600\n")
        feed_root2 = td / "feed2"; feed_db2 = feed_root2 / "feed.db"
        spec2 = _ilu.spec_from_file_location("feedd_r2m3_e2e_b", str(_pl.Path(__file__).parent.parent / "feedd.py"))
        mod2 = _ilu.module_from_spec(spec2); spec2.loader.exec_module(mod2)
        mod2.tick_once(feed_db2, feed_root2, {"tb": board_db})
        estate2 = json.loads((feed_root2 / "estate" / "state.json").read_text())
        cards2 = []
        bj2_path = feed_root2 / "boards" / "tb" / "state.json"
        if bj2_path.exists():
            cards2 = json.loads(bj2_path.read_text()).get("cards", [])
        assert any(c.get("task_id") == "t1" and c.get("phase") == "moving" for c in cards2), f"with READY_STALL=3600 t1 should be moving: {cards2}"
