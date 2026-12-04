"""ADR 0025 A2: the gargantua02 reproduction. Real rows from the live board
(fixtures/g02_t_2d3eecf1.db, built by fixtures/build_g02_fixture.py from
~/.hermes/kanban/boards/gargantua02/kanban.db read-only) replayed under a fixed
clock. G02-AIRGAP-PACKAGE-BUILD was blocked needs_input on Dec 1 19:22 ET;
kanban-board-architect posted ROUTE READY + UNBLOCK RELAY -> g02-butler at
22:23 ET; nobody acted for 43 hours. One collector run, one hour later, must
see it and say so in one plain sentence to g02-butler."""
import json
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import unittest

from helpers import Home

from steward_collector import common
from steward_collector.checks import stall_checks as sc

COLLECTOR = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "collector.py")

FIXTURE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fixtures", "g02_t_2d3eecf1.db")
CARD = "t_2d3eecf1"
# the clock the card names: 2026-12-01 23:23:30 ET = 2026-12-02 04:23:30Z
NOW_FIX = 1796185410.0
EARLY = 1796182200.0                       # 22:30 ET: only 7 minutes after the clear

SECRET_RE = re.compile(r"(sk-[A-Za-z0-9]{16,}|ghp_[A-Za-z0-9]{20,}|-----BEGIN [A-Z ]*PRIVATE KEY-----)")


class G02ReproductionTest(Home):
    """The incident, as a test."""

    def setUp(self):
        super().setUp()
        dst = self.db("gargantua02")
        os.makedirs(os.path.dirname(dst), exist_ok=True)
        shutil.copyfile(FIXTURE, dst)

    def stalls(self, now):
        res = self.run_check(sc.card_stall, now)
        return [e for e in res["events"] if e["card"] == CARD], res

    def test_the_fixture_is_the_real_incident(self):
        con = sqlite3.connect("file:%s?mode=ro" % FIXTURE, uri=True)
        con.row_factory = sqlite3.Row
        card = con.execute("select * from tasks where id=?", (CARD,)).fetchone()
        self.assertEqual(card["assignee"], "g02-ops")
        self.assertIn("AIRGAP", card["title"])
        # the clearing comment exists, and nothing secret is in the file
        cmt = con.execute("select author, body, created_at from task_comments "
                          "where task_id=? and body like '%ROUTE READY%' order by created_at",
                          (CARD,)).fetchall()
        self.assertTrue(cmt, "the fixture lost the ROUTE READY comment")
        self.assertNotEqual(cmt[0]["author"], card["assignee"])
        with open(FIXTURE, "rb") as f:
            self.assertIsNone(SECRET_RE.search(f.read().decode("utf-8", "replace")))
        con.close()

    def test_at_2230_nothing_is_said_yet(self):
        got, _ = self.stalls(EARLY)                        # 7 min after ROUTE READY: inside 60
        self.assertEqual(got, [])

    def test_at_2323_the_detector_names_the_cleared_blocker(self):
        got, res = self.stalls(NOW_FIX)
        self.assertEqual(len(got), 1, res["notes"])
        ev = got[0]
        self.assertEqual(ev["type"], "card-stall")
        self.assertEqual(ev["class"], "blocker-cleared")
        self.assertEqual((ev["board"], ev["stage"], ev["threshold_s"]),
                         ("gargantua02", 1, 3600))
        self.assertEqual(ev["since"], common.iso(1796181783))       # the 22:23 ET comment
        texts = " | ".join(e["text"] for e in ev["evidence"])
        self.assertIn("ROUTE READY", texts)
        self.assertIn("kanban-board-architect", texts)

    def test_one_notice_names_the_butler_and_nothing_else(self):
        got, _ = self.stalls(NOW_FIX)
        notices = sc.queue_stall_notices(self.paths, got, NOW_FIX)
        self.assertEqual(len(notices), 1)
        notify = os.path.join(self.paths.out, "notify")
        files = [f for f in os.listdir(notify) if f.endswith(".json")]
        self.assertEqual(len(files), 1)
        item = common.read_json(os.path.join(notify, files[0]))
        self.assertEqual(item["kind"], "alert")
        text = item["text"]
        self.assertIn("gargantua02", text)
        self.assertIn("g02-butler", text)
        self.assertIn("blocker cleared", text)
        self.assertIn("route ready 22:23", text)
        self.assertNotIn(CARD, text)                                   # no card ids
        self.assertLessEqual(len(text.split("'")[1]), 60)              # title <= 60 chars
        print("\nNOTICE: %s" % text)

    def test_the_same_episode_is_not_said_twice(self):
        self.stalls(NOW_FIX)
        again, _ = self.stalls(NOW_FIX + 120)
        self.assertEqual(again, [])

    def test_direct_mode_phones_the_stall_and_loses_nothing(self):
        """A3 + A4 together: with the steward down, the stall sentence goes to
        the sender on stdin; the event is not lost either way."""
        sink = os.path.join(self.tmp, "sent.txt")
        sender = self.script("sender.py", "import sys\nopen(%r,'a').write(sys.stdin.read())\n" % sink)
        cfg = json.loads(json.dumps(common.DEFAULT_CONFIG))
        cfg.update({"drift_sources": [], "check_every_min": {}, "kanban_cmd": ["true"],
                    "sender_cmd": [sys.executable, sender]})
        cfg_path = os.path.join(self.tmp, "collector.json")
        common.write_json_atomic(cfg_path, cfg)
        env = dict(os.environ, HERMES_KANBAN_HOME=self.home, STEWARD_COLLECTOR_CONFIG=cfg_path,
                   STEWARD_DIRECT_MODE="1")
        p = subprocess.run([sys.executable, COLLECTOR, "run", "--only", "card-stall"],
                           capture_output=True, text=True, env=env, timeout=60)
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        with open(sink) as f:
            text = f.read()
        self.assertIn("blocker cleared", text)
        self.assertNotIn(CARD, text)
        sent = common.read_jsonl(self.paths.direct_sent)
        self.assertEqual([(e["type"], e["card"]) for e in sent], [("card-stall", CARD)])
        # the phone got it, so the sender queue must not hold a duplicate
        notify = os.path.join(self.paths.out, "notify")
        self.assertFalse(os.path.isdir(notify) and
                         [f for f in os.listdir(notify) if f.endswith(".json")])

    def test_a_real_collector_run_writes_the_event_and_queues_the_notice(self):
        """End to end through collector.py: the event lands in control/events.jsonl
        and one notice file lands in out/notify/ for the sender to sweep."""
        cfg = json.loads(json.dumps(common.DEFAULT_CONFIG))
        cfg.update({"drift_sources": [], "check_every_min": {}, "kanban_cmd": ["true"]})
        cfg_path = os.path.join(self.tmp, "collector.json")
        common.write_json_atomic(cfg_path, cfg)
        env = dict(os.environ, HERMES_KANBAN_HOME=self.home, STEWARD_COLLECTOR_CONFIG=cfg_path)
        p = subprocess.run([sys.executable, COLLECTOR, "run", "--only", "card-stall"],
                           capture_output=True, text=True, env=env, timeout=60)
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        stalls = [e for e in common.read_jsonl(self.paths.events) if e["type"] == "card-stall"]
        self.assertEqual([(e["card"], e["class"]) for e in stalls],
                         [(CARD, "blocker-cleared")])
        notify = os.path.join(self.paths.out, "notify")
        files = [f for f in os.listdir(notify) if f.endswith(".json")] if os.path.isdir(notify) else []
        self.assertEqual(len(files), 1, "expected exactly one queued notice")
        item = common.read_json(os.path.join(notify, files[0]))
        self.assertIn("g02-butler", item["text"])
        self.assertEqual(common.read_json(self.paths.status)["notices_queued"], 1)


if __name__ == "__main__":
    unittest.main()
