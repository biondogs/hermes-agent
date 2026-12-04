"""T15 feed clear-proof + T16 alert-path canary (F10/F11: real producer shape)."""
import json, os, sys, time, unittest, tempfile, shutil, datetime
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import helpers

def _iso(ts):
    return datetime.datetime.fromtimestamp(ts, datetime.timezone.utc).isoformat()

def write_feed_state(home, generated_at, boards=None, health=None):
    """Write estate state.json in the real producer shape (feedd export.py)."""
    estate = os.path.join(home, ".hermes", "steward", "feed", "estate")
    os.makedirs(estate, exist_ok=True)
    if isinstance(generated_at, (int, float)):
        ga = _iso(float(generated_at))
    else:
        ga = generated_at
    if boards is None:
        boards = {"software-co": {"moving": 0, "waiting": 0, "stalled": 0}}
    doc = {"generated_at": ga, "feed_epoch": 1, "boards": boards, "stalled": [], "waiting": []}
    if health is not None:
        doc["health"] = health
    else:
        doc["health"] = {"boards_expected": len(boards), "boards_seen": len(boards), "unknown_count": 0, "board_error_count": 0, "errors_total": 0, "max_lag_s": 0}
    with open(os.path.join(estate, "state.json"), "w") as f:
        json.dump(doc, f)

def write_blind_feed_state(home, generated_at):
    """Fresh-but-blind: every board unreadable, ticking fresh (F10 repro)."""
    boards = {"software-co": {"moving": 0, "waiting": 0, "stalled": 0}, "gargantua02": {"moving": 0, "waiting": 0, "stalled": 0}}
    health = {"boards_expected": 2, "boards_seen": 2, "unknown_count": 2, "board_error_count": 2, "errors_total": 2, "max_lag_s": 0}
    write_feed_state(home, generated_at, boards=boards, health=health)

class TestT15(unittest.TestCase):
    def setUp(self):
        self.rig = helpers.Rig()
        self.addCleanup(self.rig.close)
        self.m = helpers.load_module(self.rig.home)
        self.sent, self.logged = [], []
        self.m.run_sink = lambda args: self.sent.append(list(args))
        self.m.log = self.logged.append
        self.cfg = dict(self.m.OC_DEFAULTS)
        self.cfg.update(self.rig.direct_cmds())
        self.cfg["feed_stale_s"] = 180
        self.st = {}
        self.home = self.rig.hermes

    def feed_step(self, now):
        return self.m.oc_feed(now, self.cfg, self.st, self.home, True)[0]

    def alerts(self):
        out = [c for c in self.sent]
        self.sent.clear()
        return out

    def test_fresh_but_blind_stays_open(self):
        """F10: fresh-but-blind feed must open and never clear on failing-path heartbeat."""
        now = time.time()
        write_blind_feed_state(self.rig.home, now)
        self.feed_step(now)
        self.assertEqual(len(self.alerts()), 1)
        self.assertIn("feed|lag", self.st.get("incidents", {}))
        write_blind_feed_state(self.rig.home, now + 10)
        self.feed_step(now + 10)
        self.assertEqual(self.alerts(), [])
        self.assertIn("feed|lag", self.st.get("incidents", {}))
        write_blind_feed_state(self.rig.home, now + 20)
        self.feed_step(now + 20)
        self.assertIn("feed|lag", self.st.get("incidents", {}))
        self.assertEqual(self.alerts(), [])

    def test_blind_then_healthy_clears_after_two(self):
        now = time.time()
        write_blind_feed_state(self.rig.home, now)
        self.feed_step(now)
        self.alerts()
        write_feed_state(self.rig.home, now + 10, boards={"software-co": {"moving": 1, "waiting": 0, "stalled": 0}}, health={"boards_expected": 1, "boards_seen": 1, "unknown_count": 0, "board_error_count": 0, "errors_total": 0, "max_lag_s": 0})
        self.feed_step(now + 10)
        self.assertIn("feed|lag", self.st.get("incidents", {}), "needs 2 consecutive clean")
        self.assertEqual(self.alerts(), [])
        self.feed_step(now + 20)
        got = self.alerts()
        self.assertTrue(any("--close" in c for c in got), "should clear on 2nd clean")
        self.assertNotIn("feed|lag", self.st.get("incidents", {}))

    def test_failed_run_stays_open(self):
        now = time.time()
        write_feed_state(self.rig.home, now - 300, boards={"a": {"moving": 0, "waiting": 0, "stalled": 0}}, health={"boards_expected": 1, "boards_seen": 1, "unknown_count": 1, "board_error_count": 0, "errors_total": 1, "max_lag_s": 0})
        self.feed_step(now)
        self.assertEqual(len(self.alerts()), 1)
        write_feed_state(self.rig.home, now, boards={"a": {"moving": 0, "waiting": 0, "stalled": 0}}, health={"boards_expected": 1, "boards_seen": 1, "unknown_count": 0, "board_error_count": 0, "errors_total": 0, "max_lag_s": 0})
        self.feed_step(now + 10)
        self.assertEqual(self.alerts(), [])
        self.assertIn("feed|lag", self.st.get("incidents", {}))
        self.feed_step(now + 20)
        got = self.alerts()
        self.assertTrue(any("--close" in c for c in got))

    def test_restart_while_lag_persists(self):
        now = time.time()
        write_feed_state(self.rig.home, now - 300, boards={"a": {"moving": 0, "waiting": 0, "stalled": 0}}, health={"boards_expected": 1, "boards_seen": 1, "unknown_count": 1, "board_error_count": 0, "errors_total": 1, "max_lag_s": 0})
        self.feed_step(now)
        self.alerts()
        write_feed_state(self.rig.home, now + 5, boards={"a": {"moving": 0, "waiting": 0, "stalled": 0}}, health={"boards_expected": 1, "boards_seen": 1, "unknown_count": 1, "board_error_count": 0, "errors_total": 1, "max_lag_s": 5})
        self.feed_step(now + 10)
        self.assertIn("feed|lag", self.st.get("incidents", {}))
        self.assertEqual(self.alerts(), [])
        write_feed_state(self.rig.home, now + 15, boards={"a": {"moving": 0, "waiting": 0, "stalled": 0}}, health={"boards_expected": 1, "boards_seen": 1, "unknown_count": 0, "board_error_count": 0, "errors_total": 0, "max_lag_s": 0})
        self.feed_step(now + 20)
        self.assertIn("feed|lag", self.st.get("incidents", {}))
        self.feed_step(now + 30)
        self.assertNotIn("feed|lag", self.st.get("incidents", {}))

    def test_healthy_with_benign_unknowns_v2(self):
        """Contract v2: healthy estate with benign unknown(new-kind:*) must be feed ok and clear in 2."""
        now = time.time()
        v2_health = {"boards_expected": 1, "boards_seen": 1, "unknown_count": 0, "unknown_kind_count": 10, "board_error_count": 0, "errors_total": 0, "max_lag_s": 0}
        write_feed_state(self.rig.home, now, boards={"software-co": {"moving": 2, "waiting": 8, "stalled": 3}}, health=v2_health)
        s = self.feed_step(now)
        self.assertIn("feed ok", s, "v2 healthy with benign unknowns must be ok")
        self.assertNotIn("DOWN", s)
        write_blind_feed_state(self.rig.home, now - 300)
        self.feed_step(now - 200)
        self.assertIn("feed|lag", self.st.get("incidents", {}))
        self.alerts()
        write_feed_state(self.rig.home, now + 10, boards={"software-co": {"moving": 2, "waiting": 8, "stalled": 3}}, health=v2_health)
        self.feed_step(now + 10)
        self.assertIn("feed|lag", self.st.get("incidents", {}))
        self.assertEqual(self.alerts(), [])
        self.feed_step(now + 20)
        got = self.alerts()
        self.assertTrue(any("--close" in c for c in got), "v2 healthy must clear after 2 consecutive proofs")
        self.assertNotIn("feed|lag", self.st.get("incidents", {}))

    def test_old_producer_healthy_marked_down(self):
        now = time.time()
        old_health = {"boards_expected": 1, "boards_seen": 1, "unknown_count": 11, "board_error_count": 0, "errors_total": 0, "max_lag_s": 0}
        write_feed_state(self.rig.home, now, boards={"software-co": {"moving": 2, "waiting": 8, "stalled": 3}}, health=old_health)
        s = self.feed_step(now)
        self.assertIn("DOWN", s)
        self.assertIn("unknown", s.lower())

    def test_health_none_never_proofs(self):
        now = time.time()
        write_blind_feed_state(self.rig.home, now - 300)
        self.feed_step(now)
        self.alerts()
        self.assertIn("feed|lag", self.st.get("incidents", {}))
        estate = os.path.join(self.rig.home, ".hermes", "steward", "feed", "estate")
        os.makedirs(estate, exist_ok=True)
        doc = {"generated_at": _iso(now + 10), "feed_epoch": 1, "boards": {"software-co": {"moving": 1, "waiting": 0, "stalled": 0}}, "stalled": [], "waiting": []}
        with open(os.path.join(estate, "state.json"), "w") as f:
            json.dump(doc, f)
        self.feed_step(now + 10)
        self.assertIn("feed|lag", self.st.get("incidents", {}))
        self.feed_step(now + 20)
        self.assertIn("feed|lag", self.st.get("incidents", {}))
        self.assertEqual([c for c in self.alerts() if "--close" in c], [])

    def test_malformed_health_empty_never_clears(self):
        """F3-2: health={} must never clear a live incident (contract v2 requires int boards fields)."""
        now = time.time()
        write_blind_feed_state(self.rig.home, now - 300)
        self.feed_step(now)
        self.alerts()
        self.assertIn("feed|lag", self.st.get("incidents", {}))
        for i in range(3):
            write_feed_state(self.rig.home, now + 10 + i*10, boards={"a": {"moving": 0, "waiting": 0, "stalled": 0}}, health={})
            self.feed_step(now + 10 + i*10)
        self.assertIn("feed|lag", self.st.get("incidents", {}), "health={} must never clear")
        self.assertEqual([c for c in self.alerts() if "--close" in c], [])

    def test_malformed_health_missing_boards_never_clears(self):
        """F3-2: health without boards_expected/seen must never clear."""
        now = time.time()
        write_blind_feed_state(self.rig.home, now - 300)
        self.feed_step(now)
        self.alerts()
        self.assertIn("feed|lag", self.st.get("incidents", {}))
        h = {"unknown_count": 0, "board_error_count": 0}
        for i in range(3):
            write_feed_state(self.rig.home, now + 10 + i*10, boards={"a": {"moving": 0, "waiting": 0, "stalled": 0}}, health=h)
            self.feed_step(now + 10 + i*10)
        self.assertIn("feed|lag", self.st.get("incidents", {}), "health without boards fields must never clear")
        self.assertEqual([c for c in self.alerts() if "--close" in c], [])

    def test_v2_healthy_still_clears_in_two(self):
        """Contract v2 healthy fixture must still clear in 2 consecutive proofs."""
        now = time.time()
        write_blind_feed_state(self.rig.home, now - 300)
        self.feed_step(now)
        self.alerts()
        v2 = {"boards_expected": 1, "boards_seen": 1, "unknown_count": 0, "board_error_count": 0, "errors_total": 0, "max_lag_s": 0}
        write_feed_state(self.rig.home, now + 10, boards={"a": {"moving": 0, "waiting": 0, "stalled": 0}}, health=v2)
        self.feed_step(now + 10)
        self.assertIn("feed|lag", self.st.get("incidents", {}), "needs 2 consecutive")
        self.feed_step(now + 20)
        self.assertNotIn("feed|lag", self.st.get("incidents", {}))
        self.assertTrue(any("--close" in c for c in self.alerts()))

    def test_board_error_leg_first(self):
        now = time.time()
        h = {"boards_expected": 2, "boards_seen": 2, "unknown_count": 11, "board_error_count": 1, "errors_total": 1, "max_lag_s": 0}
        write_feed_state(self.rig.home, now, boards={"a": {"moving": 0, "waiting": 0, "stalled": 0}}, health=h)
        s = self.feed_step(now)
        self.assertIn("board errors", s.lower(), "got %r" % s)

    def test_alternate_no_storm(self):
        now = time.time()
        write_feed_state(self.rig.home, now - 300, boards={"a": {"moving": 0, "waiting": 0, "stalled": 0}}, health={"boards_expected": 1, "boards_seen": 1, "unknown_count": 1, "board_error_count": 0, "errors_total": 1, "max_lag_s": 0})
        self.feed_step(now)
        self.assertEqual(len(self.alerts()), 1)
        for i in range(6):
            if i % 2 == 0:
                write_feed_state(self.rig.home, now + i*10 + 5, boards={"a": {"moving": 0, "waiting": 0, "stalled": 0}}, health={"boards_expected": 1, "boards_seen": 1, "unknown_count": 0, "board_error_count": 0, "errors_total": 0, "max_lag_s": 0})
            else:
                write_feed_state(self.rig.home, now + i*10 + 5, boards={"a": {"moving": 0, "waiting": 0, "stalled": 0}}, health={"boards_expected": 1, "boards_seen": 1, "unknown_count": 1, "board_error_count": 0, "errors_total": 1, "max_lag_s": 3})
            self.feed_step(now + i*10 + 5)
        self.assertEqual(len(self.alerts()), 0)
        self.assertIn("feed|lag", self.st.get("incidents", {}))

class TestT16(unittest.TestCase):
    def test_canary_stub(self):
        rig = helpers.Rig()
        self.addCleanup(rig.close)
        state_path = os.path.join(rig.hermes, "state", "alert-sink-selftest.json")
        os.makedirs(os.path.dirname(state_path), exist_ok=True)
        with open(state_path, "w") as f:
            json.dump({"tg_ok": False, "gh_ok": True, "checked_at": int(time.time())}, f)
        sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "..", "digest"))
        try:
            try:
                import health as dhealth
            except ModuleNotFoundError:
                self.skipTest("digest health not in twin archive")
            class Paths:
                home = rig.hermes
                events = os.path.join(rig.hermes, "steward", "control", "events.jsonl")
                state = rig.hermes
            line = dhealth.alert_path(Paths(), time.time())
            self.assertIn("Telegram FAIL", line)
            self.assertIn("GitHub OK", line)
        finally:
            sys.path.pop(0)

if __name__ == "__main__":
    unittest.main()
