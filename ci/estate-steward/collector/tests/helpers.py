"""Test helpers: a throwaway estate home with board databases shaped like the real
ones (the columns the collector reads). Test databases are built here with sqlite;
the collector itself only ever opens a board database read-only."""
import json
import os
import shutil
import sqlite3
import sys
import tempfile
import unittest

PART = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, PART)

from steward_collector import common  # noqa: E402
from steward_collector.checks import Ctx  # noqa: E402

SCHEMA = """
create table tasks (id text primary key, title text not null, body text, assignee text,
  status text not null, created_at integer not null, started_at integer, last_heartbeat_at integer,
  block_kind text, completed_at integer, worker_pid integer, worker_started_at text);
create table task_links (parent_id text not null, child_id text not null, primary key (parent_id, child_id));
create table task_comments (id integer primary key autoincrement, task_id text not null,
  author text not null, body text not null, created_at integer not null);
create table task_events (id integer primary key autoincrement, task_id text not null, run_id integer,
  kind text not null, payload text, created_at integer not null);
"""
NOW = 1795800000.0     # a fixed "now" for the checks under test


class Home(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="collector-test-")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.home = os.path.join(self.tmp, "home")
        os.makedirs(self.home)
        self.paths = common.Paths(self.home)
        self.paths.ensure()
        os.makedirs(self.paths.out)
        self.cfg = json.loads(json.dumps(common.DEFAULT_CONFIG))
        self.cfg["drift_sources"] = []
        self.states = {}

    # -- boards
    def db(self, board):
        if board == "default":
            return os.path.join(self.home, "kanban.db")
        return os.path.join(self.home, "kanban", "boards", board, "kanban.db")

    def con(self, board):
        path = self.db(board)
        new = not os.path.exists(path)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        con = sqlite3.connect(path)
        if new:
            con.executescript(SCHEMA)
        return con

    def card(self, board, tid, status, age=3600, title="a card", body="", assignee="sw-dev-a",
             heartbeat_age=None, parents=(), block_kind=None, started_age=None):
        con = self.con(board)
        con.execute("insert into tasks values (?,?,?,?,?,?,?,?,?,?,?,?)",
                    (tid, title, body, assignee, status, NOW - age,
                     None if started_age is None else NOW - started_age,
                     None if heartbeat_age is None else NOW - heartbeat_age, block_kind,
                     None, None, None))
        con.execute("insert into task_events (task_id, kind, created_at) values (?,?,?)",
                    (tid, "created", NOW - age))
        for p in parents:
            con.execute("insert into task_links values (?,?)", (p, tid))
        con.commit()
        con.close()

    def set_done(self, board, tid, done_age=600):
        con = self.con(board)
        con.execute("update tasks set status='done', completed_at=? where id=?",
                    (NOW - done_age, tid))
        con.execute("insert into task_events (task_id, kind, created_at) values (?,?,?)",
                    (tid, "completed", NOW - done_age))
        con.commit()
        con.close()

    def link(self, board, parent, child):
        con = self.con(board)
        con.execute("insert or ignore into task_links values (?,?)", (parent, child))
        con.commit()
        con.close()

    def event(self, board, tid, kind, age=0, payload=None):
        con = self.con(board)
        con.execute("insert into task_events (task_id, kind, payload, created_at) values (?,?,?,?)",
                    (tid, kind, json.dumps(payload) if payload else None, NOW - age))
        con.commit()
        con.close()

    def comment(self, board, tid, body, age=0, author="estate-steward"):
        con = self.con(board)
        con.execute("insert into task_comments (task_id, author, body, created_at) values (?,?,?,?)",
                    (tid, author, body, NOW - age))
        con.commit()
        con.close()

    def set_status(self, board, tid, status):
        con = self.con(board)
        con.execute("update tasks set status=? where id=?", (status, tid))
        con.commit()
        con.close()

    # -- steward files
    def jsonl(self, path, *records):
        common.append_jsonl(path, list(records))

    def mode(self, **kw):
        m = {"mode": "active", "shadow": False, "paused": False, "demoted": None,
             "updated_by": "test", "updated_at": common.iso(NOW - 86400)}
        m.update(kw)
        common.write_json_atomic(self.paths.mode, m)
        return m

    def read_mode(self):
        return common.read_json(self.paths.mode)

    # -- running a check the way the collector does (state kept between runs)
    def run_check(self, fn, now=NOW):
        """Run a check the way the collector's run does: it is handed the event ids
        already written by previous runs, and returns its own state."""
        name = fn.__name__.replace("_", "-")
        state = self.states.setdefault(name, {})
        state["_seen"] = sorted({e["id"] for e in common.read_jsonl(self.paths.events) if e.get("id")})
        ctx = Ctx(self.paths, self.cfg, now, state)
        res = fn(ctx)
        # the run writes the events, then the state: mirror that order
        common.append_jsonl(self.paths.events, res.get("events") or [])
        state.pop("_seen", None)
        self.states[name] = json.loads(json.dumps(state))
        return res

    def written_events(self):
        return common.read_jsonl(self.paths.events)

    def script(self, name, body):
        path = os.path.join(self.tmp, name)
        with open(path, "w") as f:
            f.write(body)
        return path
