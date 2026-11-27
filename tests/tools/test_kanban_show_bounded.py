"""LOCAL HOTFIX t_1007be24: bounded kanban_show + seat-aware <persisted-output> recovery text.

Board butlers and other kanban-only seats have no read_file / execute_code. A kanban_show that
spilled past the 100K persist threshold was unreadable for them, and the spill stub told them to
use tools they do not have (g01-butler, t_01c471ae, 2026-11-18: two spills, then an answer from
memory). These tests pin: the de-duplicated worker_context, the newest-N tails with omitted
counts, the self-bound under the threshold, and recovery text that names only tools the seat has.
"""
from __future__ import annotations

import json
from unittest.mock import Mock

import pytest

BUTLER_TOOLS = frozenset({
    "kanban_show", "kanban_list", "kanban_comment", "kanban_create", "kanban_unblock",
    "kanban_block", "kanban_link", "clarify", "memory", "hindsight_recall", "web_search",
    "web_extract", "send_message",
})


@pytest.fixture
def show_env(monkeypatch, tmp_path):
    home = tmp_path / ".hermes"
    home.mkdir()
    monkeypatch.setenv("HERMES_HOME", str(home))
    monkeypatch.setenv("HERMES_PROFILE", "test-worker")
    monkeypatch.delenv("HERMES_SESSION_ID", raising=False)
    from pathlib import Path as _Path
    monkeypatch.setattr(_Path, "home", lambda: tmp_path)

    from hermes_cli import kanban_db as kb
    from hermes_cli import kanban_db_connect as kbc
    kb._INITIALIZED_PATHS.clear()
    kb.init_db()
    conn = kbc.connect()
    try:
        tid = kb.create_task(conn, title="show-test", assignee="test-worker",
                             body="OPENING-POST-MARKER " + "b" * 200)
        kb.claim_task(conn, tid)
        run_id = kb._current_run_id(conn, tid)
    finally:
        conn.close()
    monkeypatch.setenv("HERMES_KANBAN_TASK", tid)
    monkeypatch.setenv("HERMES_KANBAN_RUN_ID", str(run_id))

    def db():
        return kbc.connect()
    return tid, kb, db


def _show(**args):
    from tools import kanban_tools as kt
    out = kt._handle_show(args)
    return out, json.loads(out)


def _add_comments(kb, db, tid, n, size=40, prefix="c"):
    conn = db()
    try:
        for i in range(n):
            kb.add_comment(conn, tid, "operator", f"{prefix}{i:03d} " + "z" * size)
    finally:
        conn.close()


def _add_events(kb, db, tid, n, kind="heartbeat"):
    conn = db()
    try:
        with conn:
            for _ in range(n):
                kb._append_event(conn, tid, kind, None)
    finally:
        conn.close()


# ── kanban_show shape + de-dup ────────────────────────────────────────

def test_default_shape_keeps_every_historical_key(show_env):
    tid, kb, db = show_env
    _add_comments(kb, db, tid, 2)
    _, d = _show()
    for key in ("task", "parents", "unsatisfied_parents", "children", "comments", "events",
                "runs", "worker_context"):
        assert key in d, key
    assert d["task"]["id"] == tid
    assert d["omitted"] == {"comments": 0, "events": 0, "runs": 0}
    assert "hint" not in d  # nothing left out


def test_worker_context_does_not_repeat_body_or_comments(show_env):
    tid, kb, db = show_env
    _add_comments(kb, db, tid, 3, prefix="THREADMARK")
    _, d = _show()
    wc = d["worker_context"]
    assert f"# Kanban task {tid}" in wc
    assert "OPENING-POST-MARKER" not in wc
    assert "THREADMARK" not in wc
    assert "## Comment thread" not in wc
    assert "task.body" in wc and "comments" in wc  # pointer to where they live
    # ...and both are still in the result, once.
    assert d["task"]["body"].startswith("OPENING-POST-MARKER")
    assert [c["body"][:13] for c in d["comments"]] == ["THREADMARK000", "THREADMARK001", "THREADMARK002"]


def test_dispatcher_worker_context_is_unchanged(show_env):
    """The spawn-time prompt (no flag) still carries body and comment thread."""
    tid, kb, db = show_env
    _add_comments(kb, db, tid, 1, prefix="THREADMARK")
    conn = db()
    try:
        wc = kb.build_worker_context(conn, tid)
    finally:
        conn.close()
    assert "## Body" in wc and "OPENING-POST-MARKER" in wc
    assert "## Comment thread" in wc and "THREADMARK" in wc


# ── tails ─────────────────────────────────────────────────────────────

def test_tail_params_keep_newest_in_chronological_order(show_env):
    tid, kb, db = show_env
    _add_comments(kb, db, tid, 6)
    _, d = _show(comments_last=2, runs_last=0)
    assert [c["body"][:4] for c in d["comments"]] == ["c004", "c005"]
    assert d["omitted"]["comments"] == 4
    assert d["runs"] == [] and d["omitted"]["runs"] == 1
    assert "comments_last" in d["hint"]


def test_events_default_cap_is_50_with_omitted_count(show_env):
    tid, kb, db = show_env
    _add_events(kb, db, tid, 80)
    _, d = _show()
    total = d["omitted"]["events"] + len(d["events"])
    assert len(d["events"]) == 50
    assert d["omitted"]["events"] == total - 50 > 0
    _, d = _show(events_last=70)
    assert len(d["events"]) == 70


@pytest.mark.parametrize("bad", [-1, 501, "many"])
def test_tail_params_validated(show_env, bad):
    out, d = _show(comments_last=bad)
    assert "error" in d, out


def test_schema_documents_tail_params():
    from tools.kanban_tools_schemas import KANBAN_SHOW_SCHEMA
    props = KANBAN_SHOW_SCHEMA["parameters"]["properties"]
    for name in ("comments_last", "events_last", "runs_last"):
        assert props[name]["type"] == "integer"
    assert "omitted" in KANBAN_SHOW_SCHEMA["description"]
    assert KANBAN_SHOW_SCHEMA["parameters"]["required"] == []


# ── self-bound ────────────────────────────────────────────────────────

def test_large_card_self_bounds_under_threshold_keeping_newest(show_env):
    from tools import kanban_tools as kt
    tid, kb, db = show_env
    _add_comments(kb, db, tid, 80, size=3_000)          # ~245K of comments
    conn = db()
    try:
        kb.block_task(conn, tid, reason="LATEST-BLOCK-REASON needs a decision", kind="needs_input")
    finally:
        conn.close()
    _add_events(kb, db, tid, 120)                        # pushes the block out of the events tail
    out, d = _show()
    assert len(out) <= kt.KANBAN_SHOW_SELF_BOUND_CHARS < 100_000
    assert d["comments"][-1]["body"].startswith("c079")  # newest comment kept
    assert d["omitted"]["comments"] > 0
    assert d["omitted"]["comments"] + len(d["comments"]) == 80
    assert d["latest_block"]["reason"] == "LATEST-BLOCK-REASON needs a decision"
    assert d["latest_block"]["kind"] == "needs_input"
    assert "fields_trimmed" not in d
    assert "events_last=0" in d["hint"]


def test_explicitly_sized_list_is_trimmed_last(show_env):
    """Asking for comments_last with the others at 0 is the way to read further back."""
    tid, kb, db = show_env
    _add_comments(kb, db, tid, 40, size=1_500)
    _add_events(kb, db, tid, 60)
    _, d_default = _show()
    _, d_sized = _show(comments_last=40, events_last=0, runs_last=0)
    assert len(d_sized["comments"]) == 40
    assert len(d_sized["comments"]) >= len(d_default["comments"])


def test_field_caps_are_the_last_resort(show_env):
    from tools import kanban_tools as kt
    tid, kb, db = show_env
    conn = db()
    try:
        conn.execute("UPDATE tasks SET body = ? WHERE id = ?", ("B" * 300_000, tid))
        conn.commit()
    finally:
        conn.close()
    out, d = _show()
    assert len(out) <= kt.KANBAN_SHOW_SELF_BOUND_CHARS
    assert d["fields_trimmed"] is True
    assert "chars omitted" in d["task"]["body"]


# ── <persisted-output> recovery text ──────────────────────────────────

def _msg(available_tools, tool_name="kanban_show"):
    from tools.tool_result_storage import _build_persisted_message
    return _build_persisted_message(preview="PREVIEW", has_more=True, original_size=120_000,
                                    file_path="/x/spill.txt", tool_name=tool_name,
                                    available_tools=available_tools)


def test_unknown_seat_keeps_historical_wording():
    msg = _msg(None)
    assert "read_file" in msg and "execute_code" in msg
    assert "inspect the current state before retrying" in msg


def test_butler_shaped_seat_names_no_missing_tool():
    msg = _msg(BUTLER_TOOLS)
    for name in ("read_file", "execute_code", "terminal", "search_files"):
        assert name not in msg, name
    assert "comments_last" in msg  # the narrower re-read this seat CAN make
    assert "PREVIEW" in msg and "/x/spill.txt" in msg


def test_partial_seats_name_only_what_they_have():
    only_read = _msg(BUTLER_TOOLS | {"read_file"})
    assert "read_file" in only_read and "execute_code" not in only_read
    only_code = _msg(BUTLER_TOOLS | {"execute_code"})
    assert "execute_code" in only_code and "read_file" not in only_code


def test_maybe_persist_threads_the_seat(monkeypatch, tmp_path):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path / ".hermes"))
    import tools.tool_result_storage as trs
    monkeypatch.setattr(trs, "_spillover_pruned_homes", set())
    out = trs.maybe_persist_tool_result(content="x" * 60_000, tool_name="kanban_list",
                                        tool_use_id="tc_butler", env=None, threshold=30_000,
                                        available_tools=BUTLER_TOOLS)
    assert trs.PERSISTED_OUTPUT_TAG in out
    assert "read_file" not in out and "execute_code" not in out
    assert "kanban_list takes a smaller limit" in out


def test_turn_budget_threads_the_seat(monkeypatch, tmp_path):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path / ".hermes"))
    import tools.tool_result_storage as trs
    from tools.budget_config import BudgetConfig
    monkeypatch.setattr(trs, "_spillover_pruned_homes", set())
    msgs = [{"role": "tool", "tool_call_id": f"t{i}", "content": "y" * 60_000} for i in range(3)]
    trs.enforce_turn_budget(msgs, env=None, config=BudgetConfig(turn_budget=100_000),
                            available_tools=BUTLER_TOOLS)
    spilled = [m["content"] for m in msgs if trs.PERSISTED_OUTPUT_TAG in m["content"]]
    assert spilled
    assert all("read_file" not in s and "execute_code" not in s for s in spilled)


def test_seat_tool_names_from_agent(monkeypatch):
    from agent import tool_executor as te
    assert te._seat_tool_names(Mock()) is None                    # no real name set: unknown
    assert te._seat_tool_names(Mock(valid_tool_names=set())) is None
    assert te._seat_tool_names(Mock(valid_tool_names={"kanban_show"})) == frozenset({"kanban_show"})
    monkeypatch.setattr(te, "_tool_search_scoped_names", lambda agent: frozenset({"read_file"}))
    names = te._seat_tool_names(Mock(valid_tool_names={"kanban_show", "tool_search"}))
    assert names is not None and "read_file" in names  # deferred-but-callable counts
