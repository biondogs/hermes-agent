"""Shared helpers for the r20 drill harness. No hard-coded verdict."""
from __future__ import annotations
import os, json, time, sqlite3
from pathlib import Path
MARKER="HARNESS-r20"
TIP_REF="a7b7f72cb1c33fed5cebd8dd558e05c22825a24a"
def abort(msg: str):
    print(f"[{MARKER}] ABORT: {msg}", flush=True)
    raise SystemExit(2)
def proc_live(pid: int) -> bool:
    if not pid or pid <= 0:
        return False
    p=Path(f"/proc/{pid}")
    if not p.exists():
        return False
    try:
        st=(p/"status").read_text(errors="ignore")
        return "State:\tR" in st or "State:\tS" in st or "State:\tD" in st
    except Exception:
        return False
def sock_inode(p: Path):
    try: return p.stat().st_ino if p.exists() else None
    except Exception: return None
def kanban_db_path() -> Path:
    env_db=os.environ.get("HERMES_KANBAN_DB")
    if env_db: return Path(env_db)
    board=os.environ.get("HERMES_KANBAN_BOARD","software-co")
    root=Path(os.environ.get("HERMES_REAL_HOME", str(Path.home())))/".hermes"
    cand=root/"kanban"/"boards"/board/"kanban.db"
    return cand if cand.exists() else root/"kanban.db"
def read_task_rows(db: Path, task_id: str) -> dict:
    if not db.exists(): abort(f"kanban DB missing at {db}")
    con=sqlite3.connect(str(db)); con.row_factory=sqlite3.Row
    r=con.execute("SELECT * FROM tasks WHERE id=?", (task_id,)).fetchone()
    runs=list(con.execute("SELECT * FROM task_runs WHERE task_id=? ORDER BY id",(task_id,)).fetchall())
    con.close()
    if r is None: abort(f"task {task_id} not in {db}")
    return {"task": dict(r), "runs": [dict(x) for x in runs]}
def require_external_log_contains(log_path: Path, needle: str, label: str) -> str:
    if not log_path.exists(): abort(f"{label}: log missing at {log_path}")
    txt=log_path.read_text(errors="ignore")
    if needle not in txt: abort(f"{label}: needle {needle!r} not in {log_path}")
    return "\n".join(l for l in txt.splitlines() if needle in l)
def measured_wall(label: str, fn, limit_s: float=2.0):
    import time as _t
    t0=_t.monotonic(); fn(); dt=_t.monotonic()-t0
    if dt>limit_s: abort(f"wall {label} {dt:.3f}s > {limit_s}s")
    return dt
