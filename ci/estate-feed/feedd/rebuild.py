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

def board_fingerprint(db_path: Path) -> str:
    """Inode + first event id/time hash (cheap mismatch detection)."""
    try:
        st = db_path.stat()
        inode = st.st_ino
    except Exception:
        inode = 0
    first = ""
    try:
        conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True, timeout=2)
        r = conn.execute("SELECT id, created_at FROM task_events ORDER BY id LIMIT 1").fetchone()
        if r:
            first = f"{r[0]}:{r[1]}"
        r2 = conn.execute("SELECT id FROM task_events ORDER BY id DESC LIMIT 1").fetchone()
        if r2:
            first += f":{r2[0]}"
        conn.close()
    except Exception:
        pass
    return hashlib.sha256(f"{inode}:{first}".encode()).hexdigest()[:16]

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
