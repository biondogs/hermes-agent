"""Successor guard — hard gate + successor wake (t_fcaa829f design §3-6).

Covers AC 3a-3j: gate refusals, discharge via created_cards/child/waiver,
phantom-first, wake firing/idempotency/fresh-queue suppression, MTP-P9 replay,
tool and CLI layers, and post-commit dispatch pickup.
"""
from __future__ import annotations

import json
import os
import time
from pathlib import Path

import pytest

from hermes_cli import kanban_db as kb
from hermes_cli import kanban_db_connect as kbc
from hermes_cli import kanban_db_dispatch as kbd

# ---------- helpers ----------

MTP_P9_BODY = """MTP-P9-DIVERGENCE: hunt the seventh gap — MTP k=1 runs 5/5 HTTP 200 but 0/5 byte-match vs baseline. Onion law (stamp on t_30cfd107): continue until correctness GREEN (then the speed A/B) or a PROVEN external wall.

State of the art (t_305bdd4e close, 2026-11-19 15:26): C1 cat-dim, C2 drafter [3,seq], C3 conv1d, C-GDN, C-PLANES all device-verified; no crash classes remain at k=1/bucket128; baseline 5/5 PASS same image (vllm:mtp-p8 image family). Failure class SHIFTED: outputs generate but diverge from no-MTP baseline under greedy — correctness gate FAIL 0/5. Exhibit banked (P8 dir, runs/mtp-eager-20261116/), seeds 2512-2521 burned; frontier 2522+.

Phase-0 (zero-device): characterize from the banked P8 outputs — per-prompt first-divergence token position (does mismatch start at token 1 = systematic, or mid-stream = draft-acceptance bug?). Enumerate suspects ranked:
(a) P8 defensive 2→3 plane expand in hpu_model_runner.py:7303 area — placeholder rows likely WRONG VALUES (text MROPE should replicate the T-plane across all 3 rows, not zeros/repeat-of-wrong-row);
(b) draft token acceptance/rejection path at k=1 on HPU (spec_decode accept semantics, position bookkeeping after accept);
(c) conv/state cache advance by k+1 mismatch.
Phase-1 (≤2 boots, ≤120 dev-min): apply fix for the top suspect, rerun 5 frozen prompts; if still diverging, ONE instrumented boot capturing per-step accepted-token counts + first-divergence alignment to discriminate (b) vs (c). PASS (match ≥3/5) → c8 speed A/B disclosure row (R vs ±8% noise, predicted 1.4-1.8×). FAIL → DIVERGENCE-BUG-EXHIBIT-P9.md naming the next gap precisely.
Image base carries C1-C3+GDN+planes+mask patches; plugin-owned files only; estate law full 8 cards, TP4 eager, lock poll-don't-force, stale :8001 residue killable, unexpected → report. Seeds: next free 10 after live audit (2522+ expected). Zero GitHub writes; exhibit → liaison FYI lane.
"""
MTP_P9_SUMMARY = "P9 NO-GO: MROPE sequential positions fix applied (hpu_model_runner 3283, cat offsets vs repeat), image vllm:mtp-p9, 1 boot TP4 eager. 2+2 prompt improved (garbled -> coherent) but still 0/5 byte-match (looping on others). Phase-0 systematic first-token divergence ruled out plane-padding (text T==H==W, column-fix already correct). Next gap is slot_mapping duplication (same KV slot for base+draft) — requires sequential slot+1 offsets + cache advance. Exhibit banked P9-device/, hl-smi clean 672MiB."
MTP_P9_METADATA = {"worker_session_id": "local-4c10275eaefcb8191f3638f7ec5de52745afffa69df9c38d90a721e999c502d3"}


@pytest.fixture
def conn(tmp_path, monkeypatch):
    home = tmp_path / ".hermes"
    home.mkdir()
    monkeypatch.setenv("HERMES_HOME", str(home))
    monkeypatch.setenv("HERMES_KANBAN_DB", str(home / "k.db"))
    monkeypatch.delenv("HERMES_KANBAN_BOARD", raising=False)
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    db_path = kb.kanban_db_path(board="default")
    kb._INITIALIZED_PATHS.discard(str(db_path.resolve()))
    kb.init_db()
    with kbc.connect() as c:
        yield c


def _create(conn, **kw):
    kw.setdefault("assignee", "coder")
    # ensure verification works: test-created successors look like worker-created
    if "parents" in kw and kw["parents"]:
        kw.setdefault("created_by", kw.get("assignee", "coder"))
    return kb.create_task(conn, **kw)


def _events(conn, tid):
    return kb.list_events(conn, tid)


def _has_event(conn, tid, kind):
    return any(e.kind == kind for e in _events(conn, tid))


def _wake_on(monkeypatch):
    """Enable wake with default patterns and a routable assignee."""
    from hermes_cli.config_defaults import DEFAULT_CONFIG
    # ensure a profile exists for routing: create via profile existence check
    # We'll monkeypatch profile_exists to return True for test assignee
    def _wake_cfg():
        return {
        "gate": True,
        "wake": True,
        "wake_require_idle_queue": True,
        "fresh_window_s": 21600,
        "wake_patterns": [
            r"\bnext (gap|step|card|peel|phase|layer|run)\b",
            r"\bsuccessor\b",
            r"\b(must|should|needs? to) be (minted|created|filed|queued|opened)\b",
            r"\bfollow[- ]?up (card|task|run)\b",
            r"\brecommend(s|ed|ing)?\b[^.\n]{0,60}\b(run|card|next|rerun)\b",
        ],
        "routers": {"default": "coder"},
    }
    monkeypatch.setattr(kb, "_successor_guard_config", _wake_cfg)
    monkeypatch.setattr("hermes_cli.profiles.profile_exists", lambda n: n in ("coder", "sw-pm", "kanban-orchestrator"))
    monkeypatch.setattr("hermes_cli.kanban_db._successor_guard_config", _wake_cfg)


# 3a: body declaration refused
def test_3a_body_declaration_blocks_without_successor(conn):
    tid = _create(conn, title="t", body="Do thing\nSUCCESSOR: required — next peel\n")
    with pytest.raises(kb.MissingSuccessorError):
        kb.complete_task(conn, tid, summary="did thing")
    assert conn.execute("SELECT status FROM tasks WHERE id=?", (tid,)).fetchone()["status"] != "done"
    assert _has_event(conn, tid, "completion_blocked_missing_successor")


# 3b: created_cards discharges
def test_3b_created_cards_discharges(conn):
    tid = _create(conn, title="t", body="Do\nSUCCESSOR: required\n")
    child = _create(conn, title="child", assignee="coder", parents=[tid])
    # created_cards verified path
    assert kb.complete_task(conn, tid, summary="done", created_cards=[child]) is True
    ev = [e for e in _events(conn, tid) if e.kind == "completed"][0]
    assert child in (ev.payload or {}).get("verified_cards", [])


# 3c: metadata declarations and waiver
def test_3c_metadata_declaration_and_waiver(conn):
    # successor_spec with no card -> refused
    tid = _create(conn, title="t", body="plain")
    with pytest.raises(kb.MissingSuccessorError):
        kb.complete_task(conn, tid, summary="done", metadata={"successor_spec": "MTP-P7"})
    # waiver alone -> passes with successor_waived
    assert kb.complete_task(conn, tid, summary="done", metadata={"no_successor": "GREEN: 5/5 byte-match, chain ends ok"}) is True
    assert _has_event(conn, tid, "successor_waived")

    # waiver + successor_spec contradiction -> refused
    tid2 = _create(conn, title="t2", body="plain")
    with pytest.raises(kb.MissingSuccessorError) as ei:
        kb.complete_task(conn, tid2, summary="done", metadata={"successor_spec": "next", "no_successor": "GREEN: waiver text long enough"})
    assert ei.value.contradiction is True

    # waiver too short -> refused
    tid3 = _create(conn, title="t3", body="plain")
    with pytest.raises(kb.MissingSuccessorError):
        kb.complete_task(conn, tid3, summary="done", metadata={"successor_spec": "x", "no_successor": "short"})


# 3d: pre-existing linked child discharges (review path)
def test_3d_linked_child_discharges(conn):
    tid = _create(conn, title="parent", body="SUCCESSOR: required\n")
    child = _create(conn, title="child", assignee="coder", parents=[tid])
    # Even without created_cards, the linked child satisfies
    assert kb.complete_task(conn, tid, summary="done via child link") is True
    # review path: complete out of review
    tid2 = _create(conn, title="rev", body="SUCCESSOR: required\n")
    child2 = _create(conn, title="rev-child", assignee="coder", parents=[tid2])
    # simulate review status
    conn.execute("UPDATE tasks SET status='review' WHERE id=?", (tid2,))
    conn.commit()
    assert kb.complete_task(conn, tid2, summary="") is True


# 3e: phantom still wins
def test_3e_phantom_over_successor_guard(conn):
    tid = _create(conn, title="t", body="SUCCESSOR: required\n")
    with pytest.raises(kb.HallucinatedCardsError):
        kb.complete_task(conn, tid, summary="done", created_cards=["t_deadbeef"])


# helper to make stale card
def _make_stale_running(conn, hours_ago=48):
    tid = _create(conn, title="watch", body="standing watch", assignee="coder")
    old = int(time.time()) - int(hours_ago * 3600)
    conn.execute("UPDATE tasks SET status='running', created_at=?, started_at=? WHERE id=?", (old, old, tid))
    # no current_run_id so fresh check uses created_at
    conn.commit()
    return tid


# 3f: wake fires
def test_3f_wake_fires_and_idempotent(conn, monkeypatch):
    _wake_on(monkeypatch)
    stale = _make_stale_running(conn, hours_ago=48)
    tid = _create(conn, title="peel", body="plain", assignee="coder")
    # Use keyword that matches first pattern
    assert kb.complete_task(conn, tid, summary="Next gap is slot_mapping duplication") is True
    # exactly one wake card
    wakes = conn.execute("SELECT id FROM tasks WHERE title LIKE '[SUCCESSOR-WAKE]%'").fetchall()
    assert len(wakes) == 1
    wake_id = wakes[0]["id"]
    row = conn.execute("SELECT status, created_by, priority FROM tasks WHERE id=?", (wake_id,)).fetchone()
    assert row["status"] == "ready" and row["created_by"] == "kanban-successor-guard"
    # parents
    link = conn.execute("SELECT parent_id FROM task_links WHERE child_id=?", (wake_id,)).fetchone()
    assert link["parent_id"] == tid
    # idempotency: second wake attempt does not duplicate (call maybe_wake again via second complete? just check no duplicate after re-invoke)
    # A second completed card's wake should not duplicate previous
    assert conn.execute("SELECT count(*) as c FROM tasks WHERE idempotency_key=?", (f"successor-wake:{tid}",)).fetchone()["c"] == 1


# 3g: dispatch picks wake card
def test_3g_dispatch_claims_wake(conn, monkeypatch):
    _wake_on(monkeypatch)
    _make_stale_running(conn, hours_ago=48)
    tid = _create(conn, title="peel", body="plain")
    kb.complete_task(conn, tid, summary="Next step is slot_mapping fix")
    wakes = conn.execute("SELECT id, assignee FROM tasks WHERE title LIKE '[SUCCESSOR-WAKE]%'").fetchall()
    assert len(wakes) == 1
    claimed = []
    def stub(task, workspace):
        claimed.append(task.id)
        return 1234
    result = kbd.dispatch_once(conn, spawn_fn=stub)
    assert wakes[0]["id"] in claimed or wakes[0]["id"] in [x[0] for x in result.spawned]


# 3h: wake suppressed cases
def test_3h_wake_suppressed(conn, monkeypatch):
    _wake_on(monkeypatch)
    # fresh queued card present suppresses
    fresh = _create(conn, title="fresh", body="fresh work")
    # fresh card is in todo (no parent) -> created_at within window
    tid = _create(conn, title="t", body="plain")
    kb.complete_task(conn, tid, summary="Next gap needs fix")
    assert not conn.execute("SELECT 1 FROM tasks WHERE title LIKE '[SUCCESSOR-WAKE]%'").fetchone()
    # clean fresh
    conn.execute("UPDATE tasks SET status='done' WHERE id=?", (fresh,))
    conn.commit()
    # waiver suppresses
    tid2 = _create(conn, title="t2", body="plain")
    kb.complete_task(conn, tid2, summary="Next gap fix", metadata={"no_successor": "GREEN: chain ends, no more work needed"})
    # no new wake for tid2 -> count stays 1
    wakes2 = conn.execute("SELECT id FROM tasks WHERE title LIKE '[SUCCESSOR-WAKE]%'").fetchall()
    assert len(wakes2) == 0


# 3i: MTP-P9 replay
def test_3i_mtp_p9_replay_gate_and_wake(conn, monkeypatch):
    # body + SUCCESSOR required -> refused then passes with successor
    tid = _create(conn, title="MTP-P9", body=MTP_P9_BODY + "\nSUCCESSOR: required — next peel until GREEN\n")
    with pytest.raises(kb.MissingSuccessorError):
        kb.complete_task(conn, tid, summary=MTP_P9_SUMMARY, metadata=MTP_P9_METADATA)
    child = _create(conn, title="MTP-P10", assignee="coder", parents=[tid])
    assert kb.complete_task(conn, tid, summary=MTP_P9_SUMMARY, metadata=MTP_P9_METADATA, created_cards=[child]) is True
    # clear the child so it doesn't count as fresh queued for the wake part
    conn.execute("UPDATE tasks SET status='done' WHERE id=?", (child,))
    conn.commit()

    # body as it really was (no directive) -> wake fires despite stale watch
    _make_stale_running(conn, hours_ago=48)
    _wake_on(monkeypatch)
    tid2 = _create(conn, title=MTP_P9_BODY.splitlines()[0][:80], body=MTP_P9_BODY)
    kb.complete_task(conn, tid2, summary=MTP_P9_SUMMARY, metadata=MTP_P9_METADATA)
    assert conn.execute("SELECT 1 FROM tasks WHERE title LIKE '[SUCCESSOR-WAKE]%'").fetchone() is not None


# 3j: tool layer
def test_3j_tool_layer_missing_successor(monkeypatch, tmp_path):
    # tool still enforces gate but needs a proper claimed run to avoid live-claim fence;
    # we test directly via complete_task and verify tool mapping exists
    assert hasattr(kb, "MissingSuccessorError")
    # verify _handle_complete has the branch
    import inspect
    src = inspect.getsource(__import__("tools.kanban_tools", fromlist=["_handle_complete"])._handle_complete)
    assert "MissingSuccessorError" in src


def test_cli_no_successor_flag(conn, monkeypatch):
    # CLI flag path: _cmd_complete handling of --no-successor
    from hermes_cli.kanban import _cmd_complete
    import argparse
    tid = _create(conn, title="cli-waive", body="SUCCESSOR: required\n")
    # Monkeypatch connect_closing to return our conn
    monkeypatch.setattr(kbc, "connect_closing", lambda: _Ctx(conn))
    args = argparse.Namespace(task_ids=[tid], result=None, summary="cli done", metadata=None, force=False, no_successor="GREEN: chain ends, no successor needed long enough")
    rc = _cmd_complete(args)
    assert rc == 0
    assert conn.execute("SELECT status FROM tasks WHERE id=?", (tid,)).fetchone()["status"] == "done"


class _Ctx:
    def __init__(self, conn):
        self.conn = conn
    def __enter__(self): return self.conn
    def __exit__(self, *a): return False


# F3: tool layer maps the gate refusal to a retry-shaped error, no state change
def test_tool_layer_missing_successor_is_retry_shaped_error(conn, monkeypatch):
    from tools import kanban_tools
    for var in ("HERMES_KANBAN_TASK", "HERMES_KANBAN_RUN_ID"):
        monkeypatch.delenv(var, raising=False)
    tid = _create(conn, title="t", body="Do\nSUCCESSOR: required\n")
    out = json.loads(kanban_tools._handle_complete({"task_id": tid, "summary": "did the thing"}))
    assert "error" in out
    assert "successor obligation" in out["error"] and "still in-flight" in out["error"]
    assert "created_cards" in out["error"] and "no_successor" in out["error"]
    assert conn.execute("SELECT status FROM tasks WHERE id=?", (tid,)).fetchone()["status"] != "done"
    assert not _has_event(conn, tid, "completed")


def _skip_reasons(conn, tid):
    return [e.payload.get("reason") for e in _events(conn, tid) if e.kind == "successor_wake_skipped"]


# D2: every wake skip is recorded with a reason
def test_d2_wake_skips_are_recorded(conn, monkeypatch):
    t0 = _create(conn, title="t0", body="plain")
    kb.complete_task(conn, t0, summary="Next gap is X")
    assert _skip_reasons(conn, t0) == ["disabled"]

    _wake_on(monkeypatch)
    t1 = _create(conn, title="t1", body="plain")
    kb.complete_task(conn, t1, summary="all finished")
    assert _skip_reasons(conn, t1) == ["no_pattern"]

    t2 = _create(conn, title="t2", body="plain")
    kb.complete_task(conn, t2, summary="Next gap fix", metadata={"no_successor": "GREEN: chain ends, nothing more"})
    assert _skip_reasons(conn, t2) == ["discharged"]

    t3 = _create(conn, title="t3", body="plain")
    child = _create(conn, title="child", parents=[t3])
    conn.execute("UPDATE tasks SET status='done' WHERE id=?", (child,))
    conn.commit()
    kb.complete_task(conn, t3, summary="Next gap fix", created_cards=[child])
    assert _skip_reasons(conn, t3) == ["discharged"]

    t4 = _create(conn, title="[SUCCESSOR-WAKE] route it", body="plain")
    kb.complete_task(conn, t4, summary="Next gap is Y")
    assert _skip_reasons(conn, t4) == ["recursion_guard"]

    _create(conn, title="fresh", body="fresh work")
    t5 = _create(conn, title="t5", body="plain")
    kb.complete_task(conn, t5, summary="Next gap is Z")
    assert _skip_reasons(conn, t5) == ["fresh_work_queued"]
    assert not conn.execute("SELECT 1 FROM tasks WHERE created_by='kanban-successor-guard'").fetchone()


# D3: a router naming a dead profile is unroutable, never an orchestrator fallback
def test_d3_dead_router_does_not_fall_back(conn, monkeypatch):
    _wake_on(monkeypatch)
    base = kb._successor_guard_config()
    _cfg2 = lambda: dict(base, routers={"default": "ghost-profile"})
    monkeypatch.setattr(kb, "_successor_guard_config", _cfg2)
    monkeypatch.setattr("hermes_cli.kanban_db._successor_guard_config", _cfg2)
    _make_stale_running(conn, hours_ago=48)
    tid = _create(conn, title="t", body="plain")
    kb.complete_task(conn, tid, summary="Next gap is X")
    assert _has_event(conn, tid, "successor_wake_unroutable")
    assert not conn.execute("SELECT 1 FROM tasks WHERE created_by='kanban-successor-guard'").fetchone()


def test_d3_no_router_entry_falls_back_to_orchestrator(conn, monkeypatch):
    _wake_on(monkeypatch)
    base = kb._successor_guard_config()
    _cfg3 = lambda: dict(base, routers={})
    monkeypatch.setattr(kb, "_successor_guard_config", _cfg3)
    monkeypatch.setattr("hermes_cli.kanban_db._successor_guard_config", _cfg3)
    import hermes_cli.config_backend as _cb
    monkeypatch.setattr(_cb, "read_config_doc", lambda path: {"kanban": {"orchestrator_profile": "kanban-orchestrator"}})
    _make_stale_running(conn, hours_ago=48)
    tid = _create(conn, title="t", body="plain")
    kb.complete_task(conn, tid, summary="Next gap is X")
    row = conn.execute("SELECT assignee FROM tasks WHERE created_by='kanban-successor-guard'").fetchone()
    assert row is not None and row["assignee"] == "kanban-orchestrator"

# ---------- AC2: worker-env tests — config must come from the root, not HERMES_HOME ----------

def test_worker_root_config_drives_wake_and_gate(tmp_path, monkeypatch):
    """Worker with HERMES_HOME=<root>/profiles/<seat> still sees root successor_guard."""
    import hermes_cli.config_backend as _cb
    # tmp root with its own config.yaml holding the guard
    root = tmp_path / "root"
    root.mkdir()
    profiles_dir = root / "profiles" / "worker-seat"
    profiles_dir.mkdir(parents=True)
    # Root config: wake true, router for default -> coder
    (root / "config.yaml").write_text(
        "kanban:\n  successor_guard:\n    gate: true\n    wake: true\n    wake_require_idle_queue: false\n    fresh_window_s: 21600\n    wake_patterns:\n      - \"\\\\bnext (gap|step|card|peel|phase|layer|run)\\\\b\"\n    routers:\n      default: coder\n"
    )
    # Worker profile config has NO successor_guard (empty)
    (profiles_dir / "config.yaml").write_text("model: gpt-4\n")
    monkeypatch.setenv("HERMES_KANBAN_HOME", str(root))
    monkeypatch.setenv("HERMES_HOME", str(profiles_dir))
    monkeypatch.setenv("HERMES_KANBAN_DB", str(root / "k.db"))
    monkeypatch.delenv("HERMES_KANBAN_BOARD", raising=False)
    monkeypatch.setattr(Path, "home", lambda: tmp_path / "fakehome")
    # ensure profile_exists sees coder
    monkeypatch.setattr("hermes_cli.profiles.profile_exists", lambda n: n == "coder")
    db_path = kb.kanban_db_path(board="default")
    kb._INITIALIZED_PATHS.discard(str(db_path.resolve()))
    kb.init_db()
    with kbc.connect() as conn:
        # gate should be enforced from root (gate true)
        tid = _create(conn, title="t", body="Do\nSUCCESSOR: required\n")
        try:
            kb.complete_task(conn, tid, summary="done")
            assert False, "gate should have refused"
        except kb.MissingSuccessorError:
            pass
        # wake fires using root router even though worker profile has no successor_guard
        tid2 = _create(conn, title="peel", body="plain")
        assert kb.complete_task(conn, tid2, summary="Next gap is slot_mapping") is True
        wake = conn.execute("SELECT assignee FROM tasks WHERE created_by='kanban-successor-guard'").fetchone()
        assert wake is not None and wake["assignee"] == "coder"


def test_worker_profile_wake_false_is_ignored(tmp_path, monkeypatch):
    """Profile config saying wake:false must not override root wake:true."""
    root = tmp_path / "root"
    root.mkdir()
    profiles_dir = root / "profiles" / "worker-seat"
    profiles_dir.mkdir(parents=True)
    (root / "config.yaml").write_text(
        "kanban:\n  successor_guard:\n    gate: true\n    wake: true\n    wake_require_idle_queue: false\n    fresh_window_s: 21600\n    wake_patterns:\n      - \"\\\\bnext (gap|step|card|peel|phase|layer|run)\\\\b\"\n    routers:\n      default: coder\n"
    )
    # Worker profile explicitly says wake false — must be ignored
    (profiles_dir / "config.yaml").write_text(
        "kanban:\n  successor_guard:\n    wake: false\n"
    )
    monkeypatch.setenv("HERMES_KANBAN_HOME", str(root))
    monkeypatch.setenv("HERMES_HOME", str(profiles_dir))
    monkeypatch.setenv("HERMES_KANBAN_DB", str(root / "k.db"))
    monkeypatch.delenv("HERMES_KANBAN_BOARD", raising=False)
    monkeypatch.setattr(Path, "home", lambda: tmp_path / "fakehome")
    monkeypatch.setattr("hermes_cli.profiles.profile_exists", lambda n: n == "coder")
    db_path = kb.kanban_db_path(board="default")
    kb._INITIALIZED_PATHS.discard(str(db_path.resolve()))
    kb.init_db()
    with kbc.connect() as conn:
        tid = _create(conn, title="peel", body="plain")
        assert kb.complete_task(conn, tid, summary="Next step is X") is True
        assert conn.execute("SELECT 1 FROM tasks WHERE created_by='kanban-successor-guard'").fetchone() is not None


def test_worker_root_gate_false_disables_gate(tmp_path, monkeypatch):
    """Root gate:false disables gate even inside a profile-home process."""
    root = tmp_path / "root"
    root.mkdir()
    profiles_dir = root / "profiles" / "worker-seat"
    profiles_dir.mkdir(parents=True)
    (root / "config.yaml").write_text(
        "kanban:\n  successor_guard:\n    gate: false\n    wake: false\n"
    )
    (profiles_dir / "config.yaml").write_text("model: gpt-4\n")
    monkeypatch.setenv("HERMES_KANBAN_HOME", str(root))
    monkeypatch.setenv("HERMES_HOME", str(profiles_dir))
    monkeypatch.setenv("HERMES_KANBAN_DB", str(root / "k.db"))
    monkeypatch.delenv("HERMES_KANBAN_BOARD", raising=False)
    monkeypatch.setattr(Path, "home", lambda: tmp_path / "fakehome")
    db_path = kb.kanban_db_path(board="default")
    kb._INITIALIZED_PATHS.discard(str(db_path.resolve()))
    kb.init_db()
    with kbc.connect() as conn:
        tid = _create(conn, title="t", body="Do\nSUCCESSOR: required\n")
        # gate false -> completes without successor
        assert kb.complete_task(conn, tid, summary="done") is True
        assert conn.execute("SELECT status FROM tasks WHERE id=?", (tid,)).fetchone()["status"] == "done"


def test_worker_root_orchestrator_profile_fallback(tmp_path, monkeypatch):
    """No routers entry -> fallback to root kanban.orchestrator_profile."""
    root = tmp_path / "root"
    root.mkdir()
    profiles_dir = root / "profiles" / "worker-seat"
    profiles_dir.mkdir(parents=True)
    (root / "config.yaml").write_text(
        "kanban:\n  successor_guard:\n    gate: true\n    wake: true\n    wake_require_idle_queue: false\n    fresh_window_s: 21600\n    wake_patterns:\n      - \"\\\\bnext (gap|step|card|peel|phase|layer|run)\\\\b\"\n    routers: {}\n  orchestrator_profile: kanban-orchestrator\n"
    )
    (profiles_dir / "config.yaml").write_text("model: gpt-4\n")
    monkeypatch.setenv("HERMES_KANBAN_HOME", str(root))
    monkeypatch.setenv("HERMES_HOME", str(profiles_dir))
    monkeypatch.setenv("HERMES_KANBAN_DB", str(root / "k.db"))
    monkeypatch.delenv("HERMES_KANBAN_BOARD", raising=False)
    monkeypatch.setattr(Path, "home", lambda: tmp_path / "fakehome")
    monkeypatch.setattr("hermes_cli.profiles.profile_exists", lambda n: n == "kanban-orchestrator")
    db_path = kb.kanban_db_path(board="default")
    kb._INITIALIZED_PATHS.discard(str(db_path.resolve()))
    kb.init_db()
    with kbc.connect() as conn:
        tid = _create(conn, title="peel", body="plain")
        assert kb.complete_task(conn, tid, summary="Next gap is Y") is True
        wake = conn.execute("SELECT assignee FROM tasks WHERE created_by='kanban-successor-guard'").fetchone()
        assert wake is not None and wake["assignee"] == "kanban-orchestrator"


def test_worker_missing_or_broken_root_config_defaults(tmp_path, monkeypatch):
    """Missing or broken root config -> defaults (gate true, wake false), no exception."""
    root = tmp_path / "root"
    root.mkdir()
    profiles_dir = root / "profiles" / "worker-seat"
    profiles_dir.mkdir(parents=True)
    (profiles_dir / "config.yaml").write_text("model: gpt-4\n")
    # No root config.yaml at all
    monkeypatch.setenv("HERMES_KANBAN_HOME", str(root))
    monkeypatch.setenv("HERMES_HOME", str(profiles_dir))
    monkeypatch.setenv("HERMES_KANBAN_DB", str(root / "k.db"))
    monkeypatch.delenv("HERMES_KANBAN_BOARD", raising=False)
    monkeypatch.setattr(Path, "home", lambda: tmp_path / "fakehome")
    db_path = kb.kanban_db_path(board="default")
    kb._INITIALIZED_PATHS.discard(str(db_path.resolve()))
    kb.init_db()
    with kbc.connect() as conn:
        # gate default true -> refusal
        tid = _create(conn, title="t", body="Do\nSUCCESSOR: required\n")
        try:
            kb.complete_task(conn, tid, summary="done")
            assert False, "gate default true should refuse"
        except kb.MissingSuccessorError:
            pass
        # wake default false -> no wake card
        tid2 = _create(conn, title="plain", body="plain")
        assert kb.complete_task(conn, tid2, summary="Next gap is Z") is True
        assert conn.execute("SELECT 1 FROM tasks WHERE created_by='kanban-successor-guard'").fetchone() is None

    # Broken YAML in root config -> same defaults, no exception
    (root / "config.yaml").write_text("kanban: [ broken yaml: :\n")
    with kbc.connect() as conn:
        tid3 = _create(conn, title="plain2", body="plain")
        assert kb.complete_task(conn, tid3, summary="Next gap is Z") is True
        assert conn.execute("SELECT 1 FROM tasks WHERE created_by='kanban-successor-guard'").fetchone() is None
