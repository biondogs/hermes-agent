"""Planted-record fixtures for the digest tests. Stdlib only."""
import json
import os
import shutil
import sqlite3
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
import common  # noqa: E402

NOW_ISO = "2026-11-28T12:00:00Z"
NOW = common.parse_time(NOW_ISO)


def ago(seconds):
    return common.iso(NOW - seconds)


H = 3600
D = 86400


class Rig(unittest.TestCase):
    """A fresh state root per test: <tmp>/home/steward/{control,ledger,out}."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="digest-test-")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        # the health line reads the launcher journal: never the real one in a test
        os.environ["STEWARD_JOURNALCTL"] = "/nonexistent/journalctl"
        os.environ.pop("OUTSIDE_CHECK_STATE", None)
        self.home = os.path.join(self.tmp, "home")
        self.paths = common.Paths(root=os.path.join(self.home, "steward"), home=self.home)
        for d in (self.paths.control, self.paths.ledger, self.paths.out):
            os.makedirs(d)

    def put(self, path, recs):
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "a", encoding="utf-8") as f:
            for r in recs:
                f.write(json.dumps(r) + "\n")

    def put_json(self, path, obj):
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as f:
            json.dump(obj, f)

    def mode(self, **kw):
        m = {"mode": "active", "shadow": False, "paused": False, "demoted": None,
             "updated_by": "test", "updated_at": NOW_ISO}
        m.update(kw)
        self.put_json(self.paths.mode, m)

    def board(self, slug, cards):
        """cards: [(id, title, status, block_kind)] in a real sqlite file."""
        path = os.path.join(self.home, "kanban.db") if slug == "default" else \
            os.path.join(self.home, "kanban", "boards", slug, "kanban.db")
        os.makedirs(os.path.dirname(path), exist_ok=True)
        con = sqlite3.connect(path)
        con.execute("create table tasks (id text primary key, title text, status text, block_kind text)")
        con.executemany("insert into tasks values (?,?,?,?)", cards)
        con.commit()
        con.close()
