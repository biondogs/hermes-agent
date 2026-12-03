"""r64 discriminator: alt DB fallback when primary DB is wrong file (root vs phome)."""
import pathlib
import sqlite3
import tempfile
import time

from agent.turn_facade_lease import DurableTurnLease

DDL_SESSIONS = """
CREATE TABLE IF NOT EXISTS sessions (
    id TEXT PRIMARY KEY,
    runtime_revision INTEGER NOT NULL DEFAULT 0,
    runtime_generation INTEGER NOT NULL DEFAULT 0,
    source TEXT NOT NULL DEFAULT '',
    parent_session_id TEXT,
    model_config TEXT,
    end_reason TEXT
);
"""

DDL_LEASES = """
CREATE TABLE IF NOT EXISTS session_turn_leases (
    conversation_id TEXT PRIMARY KEY,
    holder TEXT NOT NULL,
    acquired_at REAL NOT NULL,
    expires_at REAL NOT NULL
);
"""


def _seed_db(path: pathlib.Path, holder, expires_at, session_id="probe-s1"):
    path.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(str(path))
    con.executescript(DDL_SESSIONS)
    con.executescript(DDL_LEASES)
    if holder is not None and expires_at is not None:
        con.execute(
            "INSERT INTO session_turn_leases (conversation_id, holder, acquired_at, expires_at) VALUES (?,?,?,?)",
            (session_id, holder, time.time(), expires_at),
        )
        con.execute(
            "INSERT OR IGNORE INTO sessions (id, source, parent_session_id) VALUES (?,?,?)",
            (session_id, "test", None),
        )
    else:
        con.execute(
            "INSERT OR IGNORE INTO sessions (id, source, parent_session_id) VALUES (?,?,?)",
            (session_id, "test", None),
        )
    con.commit()
    con.close()


class _FakeDB:
    def __init__(self, p):
        self._db_path = str(p)

    def _read_one(self, sql, params):
        con = sqlite3.connect(self._db_path)
        cur = con.execute(sql, params)
        row = cur.fetchone()
        con.close()
        return row


class _FakeAgent:
    def __init__(self, primary):
        self.session_id = "probe-s1"
        self._session_db = _FakeDB(primary)


def _make_lease_with_alt(holder, alt_dir, profile_name):
    planted = time.time() + 300.0
    root = pathlib.Path(alt_dir)
    primary = root / "state.db"
    _seed_db(primary, None, None, session_id="probe-s1")
    phome = root / "profiles" / profile_name / "state.db"
    _seed_db(phome, holder, planted, session_id="probe-s1")
    agent = _FakeAgent(primary)
    lease = DurableTurnLease(agent, agent._session_db, "probe-s1", holder, expires_at=time.time() + 10)
    lease._authority_deadline = time.time() - 10
    lease.db = agent._session_db
    lease.persistence = None
    return lease


def test_r64_alt_fallback_via_real_resolver(monkeypatch):
    """Real resolver finds extended row in profile-home DB."""
    holder = "pid=4242:turn=probe-r65:platform=kanban"
    with tempfile.TemporaryDirectory() as td:
        monkeypatch.setenv("HERMES_HOME", td)
        lease = _make_lease_with_alt(holder, td, "rigdrill-kanban-card-runner-profile-with-long-home-0123456789ab")
        result = lease._refresh_authority_from_db()
        assert result is True, f"expected True via real alt fallback, got {result!r}"


def test_r64_alt_fallback_live_profile_generalization(monkeypatch):
    """Cross-home generalization: NON-rig profile name must also be found (F2)."""
    holder = "pid=4242:turn=probe-r65:platform=kanban"
    with tempfile.TemporaryDirectory() as td:
        monkeypatch.setenv("HERMES_HOME", td)
        lease = _make_lease_with_alt(holder, td, "my-live-estate-profile-xyz")
        result = lease._refresh_authority_from_db()
        assert result is True, f"expected True via real alt fallback for live profile, got {result!r}"
