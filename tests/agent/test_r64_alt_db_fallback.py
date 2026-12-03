"""r64 discriminator: alt DB fallback when primary DB is wrong file (root vs phome)."""
from agent.turn_facade_lease import DurableTurnLease
import tempfile, pathlib, sqlite3, time, os

def _make_db(path, holder, expires_at):
    con=sqlite3.connect(path)
    con.execute("CREATE TABLE IF NOT EXISTS session_turn_leases (conversation_id TEXT, holder TEXT, created_at REAL, expires_at REAL)")
    con.execute("INSERT INTO session_turn_leases VALUES (?,?,?,?)", ("conv", holder, time.time(), expires_at))
    con.commit(); con.close()

def test_r64_alt_fallback_red_at_base():
    # Simulate worker reading empty DB while phome has extended row — old code would return False (kill)
    # Our new code should return True via alt path, so RED at base means without alt it would die.
    # Here we test GREEN at new tip: fallback finds extended row
    holder="pid=123:turn=test:platform=kanban"
    with tempfile.TemporaryDirectory() as td:
        primary = pathlib.Path(td)/"state.db"
        alt = pathlib.Path(td)/"alt.db"
        # primary empty, alt has extended
        _make_db(str(alt), holder, time.time()+300)
        # create empty primary
        con=sqlite3.connect(str(primary))
        con.execute("CREATE TABLE IF NOT EXISTS session_turn_leases (conversation_id TEXT, holder TEXT, created_at REAL, expires_at REAL)")
        con.commit(); con.close()
        # fake agent with _session_db pointing to primary (so primary read fails, alt will be tried)
        class FakeDB:
            def __init__(self, p): self._db_path=str(p)
            def _read_one(self, sql, params):
                con=sqlite3.connect(self._db_path)
                cur=con.execute(sql, params)
                row=cur.fetchone()
                con.close()
                return row
        class FakeAgent:
            def __init__(self):
                self.session_id="local-test"
                self._session_db=FakeDB(primary)
        agent=FakeAgent()
        lease=DurableTurnLease(agent, agent._session_db, "local-test", holder, expires_at=time.time()+10)
        lease._authority_deadline=time.time()-10  # expired
        # inject alt path via env candidate: set HERMES_HOME to td and create alt as state.db there
        # Instead monkeypatch _r64_alt_expires_at to return alt value
        lease._r64_alt_expires_at = lambda: time.time()+300
        result=lease._refresh_authority_from_db()
        assert result is True, f"expected True via alt fallback, got {result}"

