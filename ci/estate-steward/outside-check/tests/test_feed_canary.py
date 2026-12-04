"""T15 feed clear-proof + T16 alert-path canary (stubbed sinks)."""
import json, os, sys, time, unittest, tempfile, shutil
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import helpers

def write_feed_state(home, generated_at, lags=None):
    estate = os.path.join(home, ".hermes", "steward", "feed", "estate")
    os.makedirs(estate, exist_ok=True)
    doc = {"generated_at": generated_at, "feed_epoch": 1, "boards": {k: {"lag": v} for k, v in (lags or {}).items()}}
    # if no lags, use empty boards with lag 0 implicit
    if not lags:
        doc["boards"] = {"software-co": {"lag": 0}}
    with open(os.path.join(estate, "state.json"), "w") as f:
        json.dump(doc, f)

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
        # ensure feed not installed initially ignored; we will write feed state

    def feed_step(self, now):
        return self.m.oc_feed(now, self.cfg, self.st, self.home, True)[0]

    def alerts(self):
        out = [c for c in self.sent]
        self.sent.clear()
        return out

    def test_failed_run_stays_open(self):
        # Replay 2026-12-03 18:25:39 failed run: simulate as feed down due to stale
        # Incident should fire and NOT clear on a single good tick
        now = time.time()
        # make feed stale -> down
        write_feed_state(self.rig.home, now - 300, {"a": 1})
        self.feed_step(now)
        self.assertEqual(len(self.alerts()), 1)
        # one good tick: still open (needs 2)
        write_feed_state(self.rig.home, now, {"a": 0})
        self.feed_step(now + 10)
        self.assertEqual(self.alerts(), [])
        self.assertIn("feed|lag", self.st.get("incidents", {}))
        # second good tick: clears
        self.feed_step(now + 20)
        got = self.alerts()
        self.assertTrue(any("--close" in c for c in got))

    def test_restart_while_lag_persists(self):
        now = time.time()
        write_feed_state(self.rig.home, now - 300, {"a": 5})
        self.feed_step(now)
        self.alerts()
        # restart feedd but lag persists (simulate gen fresh but lag still non-zero)
        write_feed_state(self.rig.home, now + 5, {"a": 3})
        self.feed_step(now + 10)
        self.assertIn("feed|lag", self.st.get("incidents", {}))
        self.assertEqual(self.alerts(), [])
        # now lag 0 fresh - need 2
        write_feed_state(self.rig.home, now + 15, {"a": 0})
        self.feed_step(now + 20)
        self.assertIn("feed|lag", self.st.get("incidents", {}))
        self.feed_step(now + 30)
        self.assertNotIn("feed|lag", self.st.get("incidents", {}))

    def test_alternate_no_storm(self):
        now = time.time()
        # create incident
        write_feed_state(self.rig.home, now - 300, {"a": 1})
        self.feed_step(now)
        alerts = self.alerts()
        self.assertEqual(len(alerts), 1)
        # alternate good/bad each tick: should keep single incident, no new alerts
        for i in range(6):
            if i % 2 == 0:
                write_feed_state(self.rig.home, now + i*10 + 5, {"a": 0})
            else:
                write_feed_state(self.rig.home, now + i*10 + 5, {"a": 1})
            self.feed_step(now + i*10 + 5)
        # only the initial alert, no storm of re-alerts (reminders are time-gated)
        self.assertEqual(len(self.alerts()), 0)
        self.assertIn("feed|lag", self.st.get("incidents", {}))

class TestT16(unittest.TestCase):
    def test_canary_stub(self):
        # Minimal T16: canary selftest logic - fake TG fail triggers GH path
        # We simulate via writing selftest json and checking digest line
        rig = helpers.Rig()
        self.addCleanup(rig.close)
        # write selftest state with tg fail
        state_path = os.path.join(rig.hermes, "state", "alert-sink-selftest.json")
        with open(state_path, "w") as f:
            json.dump({"tg_ok": False, "gh_ok": True, "checked_at": int(time.time())}, f)
        # digest health should reflect fail
        sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "..", "digest"))
        try:
            import health as dhealth
            class Paths:
                home = rig.hermes
                events = os.path.join(rig.hermes, "steward", "control", "events.jsonl")
                state = rig.hermes
            # ensure no incidents
            line = dhealth.alert_path(Paths(), time.time())
            self.assertIn("Telegram FAIL", line)
            self.assertIn("GitHub OK", line)
        finally:
            sys.path.pop(0)

if __name__ == "__main__":
    unittest.main()
