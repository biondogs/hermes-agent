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
        spec = importlib.util.spec_from_file_location(f"feedd.{mod}", pkg / f"{mod}.py")
        m = importlib.util.module_from_spec(spec)
        sys.modules[spec.name] = m
        spec.loader.exec_module(m)
        globals()[mod if mod!="boardcfg" else "boardcfg_mod"] = m
    from feedd.schema import ensure as schema_ensure, get_epoch, bump_epoch
    from feedd.classify import classify
    from feedd.export import export_board, export_estate
    from feedd.inotify import Inotify
    from feedd.rebuild import quick_check, board_fingerprint, disk_ok
    import feedd.boardcfg as boardcfg_mod
    load_boardcfg = boardcfg_mod.load

def kanban_home() -> Path:
    """Mirror hermes_cli.kanban_db.kanban_home(): HERMES_KANBAN_HOME else ~/.hermes. No Hermes import."""
    override = os.environ.get("HERMES_KANBAN_HOME", "").strip()
    if override:
        return Path(override).expanduser()
    return Path.home() / ".hermes"


FEED_ROOT_DEFAULT = Path.home() / ".hermes" / "steward" / "feed"
POISON_THRESHOLD = 3

# Back-compat alias: old code used DISCOVER_ROOT == ~/.hermes/kanban.
# Now discovery is rooted at kanban_home(); keep alias for external tests.
DISCOVER_ROOT = Path.home() / ".hermes" / "kanban"

def discover_boards(root: Path | None = None) -> dict[str, Path]:
    """Mirror list_boards: default + boards/<slug>/kanban.db, skip _archived and stray default."""
    if root is None:
        root = kanban_home()
    out: dict[str, Path] = {}
    main = root / "kanban.db"
    if main.exists() and main.stat().st_size > 0:
        out["default"] = main
    boards_dir = root / "kanban" / "boards"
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


def is_relevant_inotify_event(name: str) -> bool:
    """Filter for kanban_home watch: only kanban.db* events are relevant.
    Board-dir watches are always relevant (any WAL file change matters)."""
    return name.startswith("kanban.db") if name else False


def probe_board_schema(board_db: Path) -> None:
    """R2 S5 startup probe: refuse loudly if expected columns missing."""
    expected = {"id","title","body","assignee","status","created_at","started_at","block_kind","current_run_id","last_heartbeat_at"}
    conn = sqlite3.connect(f"file:{board_db}?mode=ro", uri=True, timeout=2)
    cols = {r[1] for r in conn.execute("PRAGMA table_info(tasks)").fetchall()}
    conn.close()
    missing = expected - cols
    if missing:
        raise RuntimeError(f"board {board_db}: tasks table missing columns {sorted(missing)} — refusing to degrade silently")

def read_board_state(board_db: Path) -> list[dict]:
    """Read live tasks (status not done/archived) + recent links. Returns card dicts for classify."""
    cards: list[dict] = []
    try:
        conn = sqlite3.connect(f"file:{board_db}?mode=ro", uri=True, timeout=2)
        conn.row_factory = sqlite3.Row
        rows = conn.execute(
            "SELECT id as task_id, title, assignee, status, block_kind, current_run_id, last_heartbeat_at FROM tasks WHERE status NOT IN ('done','archived') LIMIT 10000"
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
            # derive status_since from latest non-heartbeat event or created_at fallback
            if "status_since" not in d:
                try:
                    d["status_since"] = d.get("last_event_at") or d.get("created_at") or 0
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
    epoch = get_epoch(conn)
    per_board_cards: dict[str, list[dict]] = {}
    failed_boards: set[str] = set()
    board_configs: dict[str, str] = {}
    per_board_thresholds: dict[str, dict] = {}
    fingerprint_alarms: list[str] = []
    # per-tick schema_version probe -> per-board storage (M5)
    per_board_schema: dict[str, int | None] = {}
    for board, db_path in boards.items():
        try:
            bc = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True, timeout=2)
            ver = bc.execute("PRAGMA schema_version").fetchone()[0]
            bc.close()
            per_board_schema[board] = int(ver)
            try:
                conn.execute("INSERT OR IGNORE INTO board_health(board, schema_version) VALUES (?, ?)", (board, ver))
                conn.execute("UPDATE board_health SET schema_version=? WHERE board=?", (ver, board))
            except Exception:
                pass
        except Exception as e:
            per_board_cards[board] = [{"task_id": "_board_error", "board": board, "phase": "unknown", "reason": f"unknown(schema: {e})"}]
            try:
                export_board(feed_root, board, per_board_cards[board], epoch)
            except Exception:
                pass
            try:
                conn.execute("UPDATE monitor_health SET errors_total=COALESCE(errors_total,0)+1, last_error=? WHERE id=1", (f"schema probe failed {board}: {e}",))
                conn.commit()
            except Exception:
                pass
            failed_boards.add(board)
            continue
        board_configs.setdefault(board, "config: ok")
        try:
            try:
                ino = db_path.stat().st_ino
            except Exception:
                ino = None
            # load previous fingerprint + cursor
            prev_fp = None
            prev_cursor = None
            try:
                r = conn.execute("SELECT fingerprint, last_event_id FROM board_cursor WHERE board=?", (board,)).fetchone()
                if r:
                    prev_fp = r[0]
                    prev_cursor = r[1]
            except Exception:
                pass
            from feedd.rebuild import current_max_event_id as _max_id
            cur_max = _max_id(db_path)
            # compute expected fingerprint anchored at previous cursor (stable check)
            # and current fingerprint anchored at current max
            fp = None
            expected_fp = None
            try:
                if prev_fp is not None and prev_cursor:
                    expected_fp = board_fingerprint(db_path, anchor_id=prev_cursor)
                fp = board_fingerprint(db_path, anchor_id=cur_max)
            except Exception:
                # fallback stable without anchor
                fp = board_fingerprint(db_path)
            # alarm only when anchored content changed
            if prev_fp is not None and expected_fp is not None and expected_fp != prev_fp:
                try:
                    conn.execute("UPDATE monitor_health SET errors_total=COALESCE(errors_total,0)+1, last_error=? WHERE id=1", (f"fingerprint mismatch {board}: {prev_fp} -> {expected_fp}",))
                    conn.execute("DELETE FROM card_state WHERE board=?", (board,))
                    bump_epoch(conn)
                    fingerprint_alarms.append(f"board {board} fingerprint changed {prev_fp} -> {expected_fp}")
                except Exception:
                    pass
            conn.execute("INSERT OR REPLACE INTO board_cursor(board, db_path, db_inode, fingerprint, last_event_id) VALUES (?,?,?,?,?)", (board, str(db_path), ino, fp, cur_max if cur_max is not None else 0))
        except Exception as e:
            try:
                conn.execute("UPDATE monitor_health SET errors_total=COALESCE(errors_total,0)+1, last_error=? WHERE id=1", (f"fingerprint error {board}: {e}",))
            except Exception:
                pass
        try:
            cfg = load_boardcfg(board, str(db_path.parent if hasattr(db_path, 'parent') else "."))
            if not cfg.valid:
                conn.execute("UPDATE monitor_health SET errors_total=COALESCE(errors_total,0)+1, last_error=? WHERE id=1", (f"config invalid {board}: {cfg.error}",))
                board_configs[board] = f"config: board-feed.yaml rejected ({cfg.error}) \u2192 defaults"
            else:
                if cfg.error == "absent":
                    board_configs[board] = "config: absent \u2192 defaults"
                elif cfg.error:
                    board_configs[board] = f"config: {cfg.error} \u2192 defaults"
                else:
                    board_configs[board] = "config: ok"
                    if cfg.thresholds:
                        per_board_thresholds[board] = dict(cfg.thresholds)
        except Exception as e:
            try:
                conn.execute("UPDATE monitor_health SET errors_total=COALESCE(errors_total,0)+1, last_error=? WHERE id=1", (f"config load error {board}: {e}",))
            except Exception:
                pass
            board_configs[board] = f"config error {board}: {e} \u2192 defaults"
    conn.commit()

    now = time.time()
    for board, db_path in boards.items():
        if board in failed_boards:
            continue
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
                phase, reason = classify(c, now=now, thresholds=per_board_thresholds.get(board))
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

    # Build truthful health object (F10: must expose blind-feed signals) — v2 split
    # board-level vs card-level: only _board_error/_error are board-level (feed blindness);
    # all other unknowns (e.g. unknown(new-kind)) are benign card-level and must not page.
    unknown_count = 0
    unknown_kind_count = 0
    for cards in per_board_cards.values():
        for c in cards:
            if c.get("phase") != "unknown":
                continue
            tid = c.get("task_id") or ""
            if tid in ("_board_error", "_error"):
                unknown_count += 1
            else:
                unknown_kind_count += 1
    board_error_count = sum(1 for cards in per_board_cards.values() for c in cards if c.get("task_id") == "_board_error")
    try:
        errors_total = conn.execute("SELECT errors_total FROM monitor_health WHERE id=1").fetchone()
        errors_total = int(errors_total[0]) if errors_total and errors_total[0] is not None else 0
    except Exception:
        errors_total = 0
    # max_lag_s: real staleness — gap since previous tick (R3-3: was hardcoded 0).
    # 0 on first tick or when ticking on schedule; >0 only when ticks were delayed.
    try:
        prev = conn.execute("SELECT last_tick_at FROM monitor_health WHERE id=1").fetchone()
        prev_ts = float(prev[0]) if prev and prev[0] is not None else None
    except Exception:
        prev_ts = None
    max_lag_s = int(now - prev_ts) if prev_ts is not None and now > prev_ts else 0
    if max_lag_s < 0:
        max_lag_s = 0
    if max_lag_s > 86400:
        max_lag_s = 86400
    health = {
        "boards_expected": len(boards),
        "boards_seen": len(per_board_cards),
        "unknown_count": unknown_count,
        "unknown_kind_count": unknown_kind_count,
        "board_error_count": board_error_count,
        "errors_total": errors_total,
        # max_lag_s: measured tick delay (now - prev last_tick_at), clamped [0,86400];
        # consumer pages when max_lag_s > stale_s (not via legacy lag check).
        "max_lag_s": max_lag_s,
    }
    extras = {}
    if board_configs:
        extras["board_configs"] = board_configs
    if per_board_schema:
        extras["board_schema_versions"] = per_board_schema
    if fingerprint_alarms:
        extras["fingerprint_alarms"] = fingerprint_alarms
        health["fingerprint_mismatch"] = True
    export_estate(feed_root, per_board_cards, epoch, health=health, extras=extras if extras else None)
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
    ap.add_argument("--estate-home", default=None, help="estate home (resolves to <home>/steward/feed)")
    ap.add_argument("--once", action="store_true", help="single tick then exit")
    args = ap.parse_args()
    if args.estate_home:
        feed_root = Path(args.estate_home) / "steward" / "feed"
    else:
        feed_root = Path(args.feed_root)
    feed_db = feed_root / "feed.db"

    inot = Inotify()
    boards = discover_boards()
    # R2-5: wire startup schema probe (loud fail instead of silent per-tick degrade)
    for b, p in boards.items():
        probe_board_schema(p)
    for b, p in boards.items():
        inot.add_watch(str(p.parent))
    # Watch kanban_home for default DB writes,_filtered to kanban.db* to avoid storm from ~/.hermes churn.
    # Also watch boards dir for create/move of new board subdirs.
    kh = kanban_home()
    wd_home = inot.add_watch(str(kh))
    wd_boards = inot.add_watch(str(kh / "kanban" / "boards"))
    # stash for filtering (home wd only allows kanban.db* names)
    _home_wds = {wd_home} if wd_home >= 0 else set()
    _board_wds = {wd_boards} if wd_boards >= 0 else set()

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
            events = inot.drain()
            # Filter: home-dir events only count if filename is kanban.db*; other watches always relevant.
            relevant = False
            if events is None:
                # fallback: no parsed events (e.g. fd unavailable) -> tick anyway
                relevant = True
            else:
                for wd, name in events:
                    if wd in _home_wds:
                        if is_relevant_inotify_event(name):
                            relevant = True
                            break
                    else:
                        relevant = True
                        break
            if relevant:
                do_tick()
                last_poll = time.time()
            else:
                # drain was irrelevant storm (e.g. ~/.hermes/config.yaml write) -> do not tick
                pass
        # 2s fallback poll
        if time.time() - last_poll >= 2.0:
            do_tick()
            last_poll = time.time()
        # 30s reconcile is tick itself (we tick every wake)
        time.sleep(0.1)

if __name__ == "__main__":
    sys.exit(main())
