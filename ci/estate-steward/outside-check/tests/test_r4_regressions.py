"""R3-1: regression coverage for the round-3 fix — each test fails on revert of 0af3246ee5.

Shapes required by the card:
  - healthy boards + card-level unknown cards -> feed ok (R2-B1)
  - no-health JSON -> DOWN
  - DB fallback with open incident never clears (R2-B3)
  - boards_expected=0 -> DOWN (discovery-blind)
  - string-typed boards_expected -> DOWN and never clears
  - max_lag_s > stale_s -> DOWN (R3-3 relay)
"""
import datetime
import json
import os
import sqlite3
import sys
import time
import unittest
import tempfile
import shutil

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import helpers


def _iso(ts):
    return datetime.datetime.fromtimestamp(ts, datetime.timezone.utc).isoformat()


def _write_state(home, generated_at, health, boards=None, extra_lag=None):
    estate = os.path.join(home, ".hermes", "steward", "feed", "estate")
    os.makedirs(estate, exist_ok=True)
    ga = _iso(float(generated_at)) if isinstance(generated_at, (int, float)) else generated_at
    if boards is None:
        boards = {"software-co": {"moving": 0}}
    doc = {"generated_at": ga, "feed_epoch": 1, "boards": boards}
    if health is not None:
        doc["health"] = health
    if extra_lag is not None:
        doc["lag"] = extra_lag
    with open(os.path.join(estate, "state.json"), "w") as f:
        json.dump(doc, f)


def _write_db_fallback(home, now):
    feed_root = os.path.join(home, ".hermes", "steward", "feed")
    os.makedirs(feed_root, exist_ok=True)
    dbp = os.path.join(feed_root, "feed.db")
    conn = sqlite3.connect(dbp)
    conn.execute("CREATE TABLE IF NOT EXISTS monitor_health (id INTEGER PRIMARY KEY, last_tick_at REAL, last_error TEXT, boards INTEGER, errors_total INTEGER, events_total INTEGER, schema_version INTEGER)")
    conn.execute("INSERT OR REPLACE INTO monitor_health (id, last_tick_at) VALUES (1, ?)", (now,))
    conn.commit()
    conn.close()


class TestR4Regressions(unittest.TestCase):
    def setUp(self):
        self.rig = helpers.Rig()
        self.addCleanup(self.rig.close)
        self.m = helpers.load_module(self.rig.home)
        self.sent = []
        self.m.run_sink = lambda args: self.sent.append(list(args))
        self.m.log = lambda x: None
        self.cfg = dict(self.m.OC_DEFAULTS)
        self.cfg.update(self.rig.direct_cmds())
        self.cfg["feed_stale_s"] = 180
        self.st = {}
        self.home = self.rig.hermes

    def _step(self, now):
        return self.m.oc_feed(float(now), self.cfg, self.st, self.home, True)

    def _summary(self, now):
        s, _ = self._step(now)
        return s

    # 1. healthy + card-level unknowns -> feed ok (the R2-B1 false-DOWN fix)
    def test_healthy_with_card_level_unknowns_is_ok(self):
        now = time.time()
        health = {"boards_expected": 2, "boards_seen": 2, "unknown_count": 0, "board_error_count": 0,
                  "errors_total": 0, "max_lag_s": 0, "card_unknown_count": 8}
        _write_state(self.rig.home, now, health, boards={"a": {}, "b": {}})
        summary = self._summary(now)
        self.assertIn("feed ok", summary)
        self.assertNotIn("DOWN", summary)

    # 2. no-health JSON -> DOWN
    def test_no_health_json_is_down(self):
        now = time.time()
        _write_state(self.rig.home, now, None, boards={"a": {}})
        summary = self._summary(now)
        self.assertIn("DOWN", summary)
        self.assertIn("no health", summary)

    # 3. DB fallback never clears
    def test_db_fallback_never_clears(self):
        now = time.time()
        # create an open incident first via no-health
        _write_state(self.rig.home, now, None, boards={"a": {}})
        self._step(now)
        self.assertIn("feed|lag", self.st.get("incidents", {}))
        # switch to DB fallback (no JSON)
        estate_state = os.path.join(self.rig.home, ".hermes", "steward", "feed", "estate", "state.json")
        os.remove(estate_state)
        _write_db_fallback(self.rig.home, now + 5)
        summary = self._summary(now + 10)
        self.assertIn("DOWN", summary)
        self.assertIn("feed|lag", self.st.get("incidents", {}))
        # even two clean-looking ticks later it stays open (DB fallback has no health)
        summary2 = self._summary(now + 20)
        self.assertIn("feed|lag", self.st.get("incidents", {}))

    # 4. boards_expected=0 -> DOWN (discovery-blind)
    def test_zero_boards_expected_is_down(self):
        now = time.time()
        health = {"boards_expected": 0, "boards_seen": 0, "unknown_count": 0, "board_error_count": 0,
                  "errors_total": 0, "max_lag_s": 0}
        _write_state(self.rig.home, now, health, boards={})
        summary = self._summary(now)
        self.assertIn("DOWN", summary)
        self.assertIn("0 boards", summary)

    # 5. string-typed boards_expected -> DOWN and never clears
    def test_string_typed_boards_expected_is_down_and_never_clears(self):
        now = time.time()
        health = {"boards_expected": "2", "boards_seen": 2, "unknown_count": 0, "board_error_count": 0,
                  "errors_total": 0, "max_lag_s": 0}
        _write_state(self.rig.home, now, health, boards={"a": {}, "b": {}})
        summary = self._summary(now)
        self.assertIn("DOWN", summary)
        self.assertIn("boards_expected/boards_seen", summary)
        # open incident must not clear on next tick with same bad health
        self.assertIn("feed|lag", self.st.get("incidents", {}))
        summary2 = self._summary(now + 10)
        self.assertIn("feed|lag", self.st.get("incidents", {}))

    # 6. max_lag_s > stale_s -> DOWN
    def test_max_lag_exceeding_stale_is_down(self):
        now = time.time()
        health = {"boards_expected": 1, "boards_seen": 1, "unknown_count": 0, "board_error_count": 0,
                  "errors_total": 0, "max_lag_s": 9999}
        _write_state(self.rig.home, now, health, boards={"a": {}})
        summary = self._summary(now)
        self.assertIn("DOWN", summary)
        self.assertIn("max_lag_s", summary)

    # 7. small max_lag_s does NOT page (R3-3 relay fix)
    def test_small_max_lag_does_not_page(self):
        now = time.time()
        health = {"boards_expected": 1, "boards_seen": 1, "unknown_count": 0, "board_error_count": 0,
                  "errors_total": 0, "max_lag_s": 5}
        _write_state(self.rig.home, now, health, boards={"a": {}})
        summary = self._summary(now)
        self.assertIn("feed ok", summary)
        self.assertNotIn("DOWN", summary)

    # 8. errors_total surfaced in ok line (R3-2)
    def test_errors_total_surfaced_in_ok_line(self):
        now = time.time()
        health = {"boards_expected": 1, "boards_seen": 1, "unknown_count": 0, "board_error_count": 0,
                  "errors_total": 7, "max_lag_s": 0}
        _write_state(self.rig.home, now, health, boards={"a": {}})
        summary = self._summary(now)
        self.assertIn("feed ok", summary)
        self.assertIn("errors_total=7", summary)


if __name__ == "__main__":
    unittest.main()
