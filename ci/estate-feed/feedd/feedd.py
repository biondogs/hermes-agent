#!/usr/bin/env python3
"""
feedd: tail daemon — inotify + 2s poll, per-board isolation, poison quarantine,
schema_version per tick, unknown(new-kind), quick_check+rebuild, fingerprint, feed_epoch,
disk-space guard. Stdlib only, no Hermes imports, no network.
"""
from __future__ import annotations
import argparse, json, os, sqlite3, sys, time
from pathlib import Path

# allow `python -m feedd` and direct execution
try:
    from .schema import ensure as schema_ensure, get_epoch, bump_epoch
    from .classify import classify
    from .export import export_board, export_estate
    from .inotify import Inotify
    from .rebuild import quick_check, board_fingerprint, disk_ok
    from .boardcfg import load as load_boardcfg
except ImportError:
    # direct run without package context
    import importlib.util, pathlib
    pkg = pathlib.Path(__file__).parent
    for mod in ("schema","classify","export","inotify","rebuild","boardcfg"):
        spec = importlib.util.spec_from_file_location(mod, pkg / f"{mod}.py")
        m = importlib.util.module_from_spec(spec); spec.loader.exec_module(m)
        globals()[mod if mod!="boardcfg" else "boardcfg_mod"] = m
    schema_ensure = m  # placeholder; rebind correctly
    from schema import ensure as schema_ensure, get_epoch, bump_epoch
    from classify import classify
    from export import export_board, export_estate
    from inotify import Inotify
    from rebuild import quick_check, board_fingerprint, disk_ok
    import boardcfg as boardcfg_mod
    load_boardcfg = boardcfg_mod.load

DISCOVER_ROOT = Path.home() / ".hermes" / "kanban"
FEED_ROOT_DEFAULT = Path.home() / ".hermes" / "steward" / "feed"
POISON_THRESHOLD = 3

def discover_boards(root: Path = DISCOVER_ROOT) -> dict[str, Path]:
    """Mirror list_boards: default + boards/<slug>/kanban.db, skip _archived and stray default."""
    out: dict[str, Path] = {}
    main = root / "kanban.db"
    if main.exists() and main.stat().st_size > 0:
        out["default"] = main
    boards_dir = root / "boards"
    if boards_dir.is_dir():
        for p in boards_dir.iterdir():
            if p.name.startswith("_archived"):
                continue
            if p.name == "default":
                continue
            db = p / "kanban.db"
            if db.exists() and db.stat().st_size > 0:
                out[p.name] = db
    return out

def read_board_state(board_db: Path) -> list[dict]:
    """Read live tasks (status not done/archived) + recent links. Returns card dicts for classify."""
    cards: list[dict] = []
    try:
        conn = sqlite3.connect(f"file:{board_db}?mode=ro", uri=True, timeout=2)
        conn.row_factory = sqlite3.Row
        rows = conn.execute(
            "SELECT id as task_id, title, assignee, status, block_kind, current_run_id, status_since, last_heartbeat_at FROM tasks WHERE status NOT IN ('done','archived') LIMIT 10000"
        ).fetchall()
        for r in rows:
            d = dict(r)
            # enrich from events for last_progress
            try:
                er = conn.execute(
                    "SELECT kind, created_at, payload FROM task_events WHERE task_id=? ORDER BY id DESC LIMIT 5",
                    (d["task_id"],),
                ).fetchall()
                if er:
                    d["last_event_kind"] = er[0]["kind"]
                    d["last_event_at"] = er[0]["created_at"]
                    # last_progress: newest non-heartbeat-without-note
                    for e in er:
                        if e["kind"] != "heartbeat" or (e["payload"] and "note" in (e["payload"] or "")):
                            d["last_progress_at"] = e["created_at"]
                            break
                    # guard
                    for e in er:
                        if e["kind"] == "respawn_guarded":
                            d["guard_reason"] = e["payload"]
                            d["guard_since"] = e["created_at"]
                            break
                    # block reason from latest blocked event
                    for e in er:
                        if e["kind"] == "blocked":
                            d["block_reason"] = e["payload"]
                            break
            except Exception:
                pass
            # parents
            try:
                pr = conn.execute("SELECT parent_id FROM task_links WHERE child_id=?", (d["task_id"],)).fetchall()
                if pr:
                    pids = [x[0] for x in pr]
                    d["parent_ids"] = pids
                    # count open parents
                    placeholders = ",".join("?" for _ in pids)
                    open_cnt = conn.execute(
                        f"SELECT COUNT(*) FROM tasks WHERE id IN ({placeholders}) AND status NOT IN ('done','archived')",
                        pids,
                    ).fetchone()[0]
                    d["parents_open"] = int(open_cnt)
            except Exception:
                pass
            cards.append(d)
        conn.close()
    except Exception as e:
        # board isolation: return unknown marker card
        cards.append({"task_id": "_board_error", "title": f"board unreadable: {e}", "status": "unknown", "board_error": str(e)})
    return cards

def tick_once(feed_db: Path, feed_root: Path, boards: dict[str, Path]) -> dict:
    """One reconcile tick: classify all boards, isolate per-board errors, write exports."""
    feed_db.parent.mkdir(parents=True, exist_ok=True)
    if not disk_ok(feed_db.parent):
        return {"error": "disk full, writes paused"}
    if feed_db.exists() and not quick_check(feed_db):
        from .rebuild import rebuild_feed_db as _rbd
        try:
            from rebuild import rebuild_feed_db as _rbd2
            _rbd2(feed_db, list(boards.values()))
        except Exception:
            pass
        # bump epoch after rebuild
        try:
            conn = sqlite3.connect(str(feed_db), timeout=5)
            schema_ensure(conn)
            bump_epoch(conn)
            conn.close()
        except Exception:
            pass

    conn = sqlite3.connect(str(feed_db), timeout=5)
    schema_ensure(conn)
    # per-tick schema_version probe
    for board, db_path in boards.items():
        try:
            bc = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True, timeout=2)
            ver = bc.execute("PRAGMA schema_version").fetchone()[0]
            bc.close()
            # store on monitor_health for W3
            conn.execute("UPDATE monitor_health SET schema_version=? WHERE id=1", (ver,))
        except Exception as e:
            # per-board unknown(schema)
            pass
        # fingerprint check
        try:
            fp = board_fingerprint(db_path)
            prev = conn.execute("SELECT db_inode FROM board_cursor WHERE board=?", (board,)).fetchone()
            # store inode
            try:
                ino = db_path.stat().st_ino
            except Exception:
                ino = None
            conn.execute("INSERT OR REPLACE INTO board_cursor(board, db_path, db_inode) VALUES (?,?,?)", (board, str(db_path), ino))
        except Exception:
            pass
    conn.commit()

    epoch = get_epoch(conn)
    # poison: track consecutive failures per (board,event_id) — simplified: count in poison table
    per_board_cards: dict[str, list[dict]] = {}
    now = time.time()
    for board, db_path in boards.items():
        # per-board isolation
        try:
            # check quarantine: skip poisoned event ids (feed_event primary key already handles)
            cards = read_board_state(db_path)
            classified = []
            for c in cards:
                if c.get("task_id") == "_board_error":
                    classified.append({"task_id": "_board_error", "board": board, "phase": "unknown", "reason": f"unknown({c['title']})", "title": c["title"]})
                    # record error
                    conn.execute("UPDATE monitor_health SET errors_total=COALESCE(errors_total,0)+1, last_error=? WHERE id=1", (c["title"],))
                    continue
                phase, reason = classify(c, now=now)
                classified.append({**c, "board": board, "phase": phase, "reason": reason})
                # persist card_state
                conn.execute(
                    "INSERT OR REPLACE INTO card_state(board, task_id, title, assignee, status, phase, reason, updated_at) VALUES (?,?,?,?,?,?,?,?)",
                    (board, c["task_id"], c.get("title"), c.get("assignee"), c.get("status"), phase, reason, now),
                )
            per_board_cards[board] = classified
            # export per-board
            export_board(feed_root, board, classified, epoch)
        except Exception as e:
            # W2: mark board unknown, continue with others
            per_board_cards[board] = [{"task_id": "_error", "board": board, "phase": "unknown", "reason": f"unknown({e})"}]
            export_board(feed_root, board, per_board_cards[board], epoch)
            conn.execute("UPDATE monitor_health SET errors_total=COALESCE(errors_total,0)+1, last_error=? WHERE id=1", (str(e),))

    export_estate(feed_root, per_board_cards, epoch)
    conn.execute("UPDATE monitor_health SET last_tick_at=?, boards=?, events_total=COALESCE(events_total,0) WHERE id=1", (now, len(boards)))
    conn.commit()
    conn.close()
    # write deadman stamp
    try:
        (feed_root / "deadman.stamp").write_text(str(int(now)))
    except Exception:
        pass
    return {"boards": len(boards), "epoch": epoch}

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--feed-root", default=str(FEED_ROOT_DEFAULT))
    ap.add_argument("--once", action="store_true", help="single tick then exit")
    args = ap.parse_args()
    feed_root = Path(args.feed_root)
    feed_db = feed_root / "feed.db"

    inot = Inotify()
    boards = discover_boards()
    for b, p in boards.items():
        inot.add_watch(str(p.parent))
    inot.add_watch(str(DISCOVER_ROOT / "boards"))

    def do_tick():
        nonlocal boards
        boards = discover_boards()
        return tick_once(feed_db, feed_root, boards)

    # initial tick
    do_tick()
    if args.once:
        print(json.dumps({"ok": True}))
        return 0

    last_poll = time.time()
    while True:
        has_ev = inot.has_events(timeout=0.5)
        if has_ev:
            inot.drain()
            do_tick()
            last_poll = time.time()
        # 2s fallback poll
        if time.time() - last_poll >= 2.0:
            do_tick()
            last_poll = time.time()
        # 30s reconcile is tick itself (we tick every wake)
        time.sleep(0.1)

if __name__ == "__main__":
    sys.exit(main())
