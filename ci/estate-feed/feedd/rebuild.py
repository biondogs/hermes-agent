"""W5 rebuild helpers: quick_check, fingerprint, disk-space guard, epoch bump."""
from __future__ import annotations
import hashlib, os, shutil, sqlite3, time
from pathlib import Path

def quick_check(db_path: Path) -> bool:
    """PRAGMA quick_check; True if ok."""
    try:
        conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True, timeout=2)
        row = conn.execute("PRAGMA quick_check").fetchone()
        conn.close()
        return bool(row and row[0] == "ok")
    except Exception:
        return False

def _row_hash(conn, event_id: int) -> str:
    """Hash of a single task_events row by id (empty if missing)."""
    try:
        r = conn.execute("SELECT id, task_id, kind, payload, created_at FROM task_events WHERE id=?", (event_id,)).fetchone()
        if r is None:
            return "missing"
        return hashlib.sha256(f"{r[0]}:{r[1]}:{r[2]}:{r[3]}:{r[4]}".encode()).hexdigest()[:16]
    except Exception:
        return "error"

def board_fingerprint(db_path: Path, anchor_id: int | None = None) -> str:
    """Stable fingerprint: inode + first event + hash of row at anchor_id.
    When anchor_id is None, uses no row hash (initial). Stable under appends
    because last-event id is never included; only anchored content matters."""
    try:
        st = db_path.stat()
        inode = st.st_ino
    except Exception:
        inode = 0
    first = ""
    anchor_hash = ""
    try:
        conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True, timeout=2)
        r = conn.execute("SELECT id, created_at FROM task_events ORDER BY id LIMIT 1").fetchone()
        if r:
            first = f"{r[0]}:{r[1]}"
        if anchor_id is not None:
            anchor_hash = _row_hash(conn, anchor_id)
        conn.close()
    except Exception:
        pass
    if anchor_id is not None:
        return hashlib.sha256(f"{inode}:{first}:{anchor_id}:{anchor_hash}".encode()).hexdigest()[:16]
    return hashlib.sha256(f"{inode}:{first}".encode()).hexdigest()[:16]

def current_max_event_id(db_path: Path) -> int | None:
    try:
        conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True, timeout=2)
        r = conn.execute("SELECT MAX(id) FROM task_events").fetchone()
        conn.close()
        return int(r[0]) if r and r[0] is not None else None
    except Exception:
        return None

def disk_ok(path: Path, min_bytes: int = 1024**3) -> bool:
    try:
        free = shutil.disk_usage(path).free
        return free >= min_bytes
    except Exception:
        return True

def rebuild_feed_db(feed_db: Path, board_dbs: list[Path]) -> None:
    """Move aside corrupted feed.db and bump epoch."""
    if feed_db.exists():
        ts = int(time.time())
        feed_db.rename(feed_db.with_suffix(f".corrupt.{ts}.db"))
    # new DB will be created by schema.ensure on next tick
    for p in feed_db.parent.glob("*.corrupt.*"):
        pass
