"""
Feed DB schema v1 (R2 §4) + feed_epoch in monitor_health.
No Hermes imports, stdlib only.
"""
from __future__ import annotations

SCHEMA_VERSION = 1

CREATE_SQL = """
PRAGMA journal_mode=WAL;

CREATE TABLE IF NOT EXISTS board_cursor (
    board TEXT PRIMARY KEY,
    db_path TEXT NOT NULL,
    db_inode INTEGER,
    last_event_id INTEGER NOT NULL DEFAULT 0,
    last_read_at REAL,
    last_event_at INTEGER
);

CREATE TABLE IF NOT EXISTS feed_event (
    board TEXT NOT NULL,
    event_id INTEGER NOT NULL,
    task_id TEXT NOT NULL,
    run_id INTEGER,
    kind TEXT NOT NULL,
    payload TEXT,
    created_at INTEGER NOT NULL,
    captured_at REAL NOT NULL,
    wake TEXT NOT NULL,
    PRIMARY KEY (board, event_id)
);

CREATE TABLE IF NOT EXISTS card_state (
    board TEXT NOT NULL,
    task_id TEXT NOT NULL,
    title TEXT,
    assignee TEXT,
    status TEXT,
    block_kind TEXT,
    current_run_id INTEGER,
    status_since INTEGER,
    last_event_id INTEGER,
    last_event_kind TEXT,
    last_event_at INTEGER,
    last_progress_at INTEGER,
    last_heartbeat_at INTEGER,
    last_note TEXT,
    parents_open INTEGER,
    phase TEXT,
    reason TEXT,
    phase_since REAL,
    updated_at REAL,
    PRIMARY KEY (board, task_id)
);
CREATE INDEX IF NOT EXISTS idx_card_phase ON card_state(phase, board);

CREATE TABLE IF NOT EXISTS phase_transition (
    seq INTEGER PRIMARY KEY AUTOINCREMENT,
    board TEXT NOT NULL,
    task_id TEXT NOT NULL,
    from_phase TEXT,
    to_phase TEXT NOT NULL,
    reason TEXT,
    at REAL NOT NULL,
    cause TEXT
);

CREATE TABLE IF NOT EXISTS monitor_health (
    id INTEGER PRIMARY KEY CHECK (id=1),
    pid INTEGER,
    version TEXT,
    started_at REAL,
    last_tick_at REAL,
    last_wake TEXT,
    boards INTEGER,
    events_total INTEGER,
    wakes_inotify INTEGER,
    wakes_poll INTEGER,
    unevented_changes INTEGER,
    errors_total INTEGER,
    last_error TEXT,
    deadman_last_seen REAL,
    feed_epoch INTEGER NOT NULL DEFAULT 1,
    schema_version INTEGER
);

CREATE TABLE IF NOT EXISTS health_log (
    hour TEXT PRIMARY KEY,
    ticks INTEGER,
    events INTEGER,
    max_lag_s REAL,
    errors INTEGER
);

CREATE TABLE IF NOT EXISTS poison (
    board TEXT NOT NULL,
    event_id INTEGER NOT NULL,
    reason TEXT,
    at REAL NOT NULL,
    PRIMARY KEY (board, event_id)
);

CREATE TABLE IF NOT EXISTS board_health (
    board TEXT PRIMARY KEY,
    schema_version INTEGER
);

-- Ensure monitor_health row exists
INSERT OR IGNORE INTO monitor_health(id, feed_epoch, schema_version) VALUES (1, 1, 1);

CREATE VIEW IF NOT EXISTS v_board_summary AS
SELECT board, phase, COUNT(*) n FROM card_state WHERE phase != 'terminal' GROUP BY board, phase;
"""

BUMP_EPOCH_SQL = "UPDATE monitor_health SET feed_epoch = feed_epoch + 1 WHERE id=1"

def ensure(conn) -> None:
    conn.executescript(CREATE_SQL)
    conn.execute("PRAGMA user_version=1")
    conn.commit()
    # Ensure feed_epoch column exists for older DBs
    cols = {r[1] for r in conn.execute("PRAGMA table_info(monitor_health)").fetchall()}
    if "feed_epoch" not in cols:
        conn.execute("ALTER TABLE monitor_health ADD COLUMN feed_epoch INTEGER NOT NULL DEFAULT 1")
        conn.commit()
    if "schema_version" not in cols:
        conn.execute("ALTER TABLE monitor_health ADD COLUMN schema_version INTEGER")
        conn.commit()
    # F6: ensure board_cursor.fingerprint column exists
    bc_cols = {r[1] for r in conn.execute("PRAGMA table_info(board_cursor)").fetchall()}
    if "fingerprint" not in bc_cols:
        conn.execute("ALTER TABLE board_cursor ADD COLUMN fingerprint TEXT")
        conn.commit()
    # backfill
    row = conn.execute("SELECT feed_epoch FROM monitor_health WHERE id=1").fetchone()
    if row is None:
        conn.execute("INSERT INTO monitor_health(id, feed_epoch) VALUES (1, 1)")
        conn.commit()

def get_epoch(conn) -> int:
    r = conn.execute("SELECT feed_epoch FROM monitor_health WHERE id=1").fetchone()
    return int(r[0]) if r and r[0] is not None else 1

def bump_epoch(conn) -> int:
    conn.execute(BUMP_EPOCH_SQL)
    conn.commit()
    return get_epoch(conn)
