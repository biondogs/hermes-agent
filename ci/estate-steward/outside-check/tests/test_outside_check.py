"""The added checks: the collector's and the steward's heartbeats (card t_3c9ccad8,
acceptance criteria 1 to 3). Standard library only; the alert sink is a stand-in."""
import json
import os
import re
import sys
import time
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import helpers  # noqa: E402

COLLECTOR = "steward-collector-silent"
STEWARD = "steward-missed-runs"
HOUR = 3600


class Rules(unittest.TestCase):
    """The counting rules, with the clock given by hand."""

    @classmethod
    def setUpClass(cls):
        cls.rig = helpers.Rig()
        cls.m = helpers.load_module(cls.rig.home)

    @classmethod
    def tearDownClass(cls):
        cls.rig.close()

    def missed(self, now, last, first_event=None, slot=1200):
        return self.m.oc_missed_runs(now, last, first_event, slot)[0]

    def test_hourly_mark_must_pass_twice(self):
        last = 10 * HOUR + 600                      # last run ended at 10:10
        self.assertEqual(self.missed(11 * HOUR + 1199, last), 0)   # 11:00 run still in its slot
        self.assertEqual(self.missed(11 * HOUR + 1200, last), 1)   # 11:00 run missed
        self.assertEqual(self.missed(12 * HOUR + 1199, last), 1)
        self.assertEqual(self.missed(12 * HOUR + 1200, last), 2)   # 12:00 run missed as well
        self.assertEqual(self.missed(13 * HOUR + 1200, last), 3)

    def test_a_run_just_before_the_hour_is_not_a_miss_at_the_hour(self):
        last = 11 * HOUR - 5
        self.assertEqual(self.missed(11 * HOUR + 600, last), 0)
        self.assertEqual(self.missed(12 * HOUR + 1200, last), 2)

    def test_events_waiting_two_slots(self):
        last = 10 * HOUR + 60
        ev = last + 30
        self.assertEqual(self.missed(ev + 1199, last, ev), 0)
        self.assertEqual(self.missed(ev + 1200, last, ev), 1)
        self.assertEqual(self.missed(ev + 2399, last, ev), 1)
        self.assertEqual(self.missed(ev + 2400, last, ev), 2)

    def test_reason_and_next_change(self):
        last = 10 * HOUR + 60
        ev = last + 30
        n, why, nxt = self.m.oc_missed_runs(ev + 2400, last, ev, 1200)
        self.assertEqual(n, 2)
        self.assertIn("events have been waiting since", why)
        self.assertEqual(nxt, ev + 3600)
        n, why, nxt = self.m.oc_missed_runs(12 * HOUR + 1300, last, None, 1200)
        self.assertEqual(n, 2)
        self.assertIn("hourly mark has passed 2 times", why)
        self.assertEqual(nxt, 13 * HOUR + 1200)
        n, why, nxt = self.m.oc_missed_runs(last + 10, last, None, 1200)
        self.assertEqual((n, why, nxt), (0, "", 11 * HOUR + 1200))

    def test_heartbeat_file_forms(self):
        now = 1_800_000_000.0
        path = os.path.join(self.rig.control, "heartbeat-probe")
        for text, want in (("1799999990\n", 1799999990.0), ("1799999990.5", 1799999990.5),
                           (" 1799999990 ", 1799999990.0), ("%d" % (now + 60), now)):
            with open(path, "w") as fh:
                fh.write(text)
            self.assertEqual(self.m.oc_read_beat(path, now), (want, ""), text)
        for text in ("", "soon", "nan", "inf", "-5", "0", "%d" % (now + 1000)):
            with open(path, "w") as fh:
                fh.write(text)
            beat, why = self.m.oc_read_beat(path, now)
            self.assertIsNone(beat, text)
            self.assertTrue(why)
        os.remove(path)
        self.assertIsNone(self.m.oc_read_beat(path, now)[0])

    def test_unreadable_heartbeat_counts_from_first_sight(self):
        path = os.path.join(self.rig.control, "heartbeat-absent")
        rec = {}
        self.assertEqual(self.m.oc_last(1000.0, path, rec)[0], 1000.0)
        self.assertEqual(self.m.oc_last(1200.0, path, rec)[0], 1000.0)
        with open(path, "w") as fh:
            fh.write("1250")
        self.assertEqual(self.m.oc_last(1300.0, path, rec), (1250.0, ""))
        self.assertEqual(rec, {"last_good": 1250.0, "last_value": 1250.0})   # kept for when the file goes bad
        os.remove(path)

    def test_first_waiting_event(self):
        path = os.path.join(self.rig.control, "events-probe.jsonl")
        now = time.time()
        f = self.m.oc_first_waiting_event
        self.assertIsNone(f(path, now - 100, now, 1 << 20))            # no file
        lines = [{"id": "a", "at": helpers.iso(now - 900)},
                 {"id": "b", "at": helpers.iso(now - 300)},
                 {"id": "c", "at": helpers.iso(now - 200).replace("Z", "+00:00")},
                 "not json",
                 {"id": "d"}]
        with open(path, "w") as fh:
            for line in lines:
                fh.write((json.dumps(line) if isinstance(line, dict) else line) + "\n")
        got = f(path, now - 600, now, 1 << 20)                         # b is the first after
        self.assertAlmostEqual(got, int(now - 300), delta=1.5)
        self.assertIsNone(f(path, now + 50, now + 60, 1 << 20))        # all before the last run
        # nothing dated after the last run, but the file was written after it
        os.utime(path, (now - 50, now - 50))
        self.assertAlmostEqual(f(path, now - 100, now, 1 << 20), now - 50, delta=1.5)
        # only the end of a long file is read; the cut line is dropped
        with open(path, "w") as fh:
            fh.write(json.dumps({"id": "old", "at": helpers.iso(now - 500)}) + "\n")
            fh.write(json.dumps({"id": "new", "at": helpers.iso(now - 100)}) + "\n")
        self.assertAlmostEqual(f(path, now - 600, now, 70), int(now - 100), delta=1.5)
        os.remove(path)

    def test_settings_bad_values_fall_back(self):
        self.rig.set_config({"collector_silent_s": "soon", "run_slot_s": 0, "missed_runs": 0,
                             "direct_on_cmd": "not a list", "watch_s": -1, "poll_s": 7})
        self.m.OC_CONFIG = os.path.join(self.rig.hermes, "scripts", "outside-check.json")
        cfg = self.m.oc_config()
        self.assertEqual(cfg["collector_silent_s"], 300)
        self.assertEqual(cfg["run_slot_s"], 1200)
        self.assertEqual(cfg["missed_runs"], 2)
        self.assertEqual(cfg["direct_on_cmd"], [])
        self.assertEqual(cfg["watch_s"], 290)
        self.assertEqual(cfg["poll_s"], 7)
        self.rig.set_config({"watch_s": 0})


class EndToEnd(unittest.TestCase):
    """The delivered script as the crontab runs it, in a throwaway home."""

    def rig(self, **kw):
        rig = helpers.Rig(**kw)
        self.addCleanup(rig.close)
        return rig

    def run_ok(self, rig, *args, **kw):
        proc = rig.run(*args, **kw)
        self.assertEqual((proc.returncode, proc.stderr), (0, ""))
        return proc

    def tags(self, rig):
        return [(c["tag"], c["close"]) for c in rig.sink()]

    # ---- not installed, healthy
    def test_steward_not_installed_nothing_happens(self):
        rig = self.rig(steward=False)
        self.run_ok(rig)
        self.assertEqual(rig.sink(), [])
        self.assertIsNone(rig.state())
        self.assertFalse(any("outside-check" in l for l in rig.log()))
        self.assertIn("not installed", self.run_ok(rig, "--dry-run").stdout)

    def test_both_healthy_no_alert_one_log_line(self):
        rig = self.rig()
        rig.beat("collector", age=30)
        rig.beat("steward", age=600)
        self.run_ok(rig)
        self.assertEqual(rig.sink(), [])
        lines = [l for l in rig.log() if "outside-check" in l]
        self.assertEqual(len(lines), 1)
        self.assertIn("collector ok", lines[0])
        self.assertIn("steward ok", lines[0])

    # ---- the collector
    def test_collector_silent_one_alert_then_one_clear(self):
        rig = self.rig()
        rig.beat("steward", age=60)
        rig.beat("collector", age=290)
        self.run_ok(rig)
        self.assertEqual(rig.sink(), [])                      # under 5 minutes: nothing
        rig.beat("collector", age=301)
        self.run_ok(rig)
        calls = rig.sink()
        self.assertEqual(self.tags(rig), [(COLLECTOR, False)])
        self.assertEqual(calls[0]["channel"], "both")
        self.assertIn("COLLECTOR SILENT", calls[0]["title"])
        self.assertIn("nothing was restarted", calls[0]["body"])
        rig.beat("collector", age=700)
        self.run_ok(rig)
        self.run_ok(rig)
        self.assertEqual(len(rig.sink()), 1)                  # one alert per incident
        self.assertTrue(rig.state()["collector"]["down"])
        rig.beat("collector", age=2)
        self.run_ok(rig)
        calls = rig.sink()
        self.assertEqual(self.tags(rig), [(COLLECTOR, False), (COLLECTOR, True)])
        self.assertEqual(calls[1]["channel"], "both")         # one call, both channels
        self.assertEqual(calls[1]["body"], calls[1]["close_body"])
        self.assertNotIn("\n", calls[1]["body"])              # one line
        self.run_ok(rig)
        self.assertEqual(len(rig.sink()), 2)
        self.assertNotIn("down", rig.state()["collector"])
        # a second incident alerts again
        rig.beat("collector", age=400)
        self.run_ok(rig)
        self.assertEqual(len(rig.sink()), 3)

    def test_collector_heartbeat_missing_or_garbage_counts_from_first_sight(self):
        rig = self.rig(config={"watch_s": 0, "collector_silent_s": 2})
        rig.beat("steward", age=60)
        self.run_ok(rig)                                      # file missing: clock starts
        self.assertEqual(rig.sink(), [])
        rig.beat("collector", text="garbage")
        time.sleep(2.2)
        self.run_ok(rig)
        self.assertEqual(self.tags(rig), [(COLLECTOR, False)])
        self.assertIn("does not hold a number", rig.sink()[0]["body"])

    def test_the_alert_leaves_inside_one_invocation_when_the_limit_is_reached(self):
        rig = self.rig(config={"watch_s": 12, "poll_s": 20})
        rig.beat("steward", age=60)
        rig.beat("collector", age=296)                        # 4 s short of the limit
        t0 = time.time()
        self.run_ok(rig)
        calls = rig.sink()
        self.assertEqual(self.tags(rig), [(COLLECTOR, False)])
        self.assertLess(calls[0]["at"] - t0, 6.5)             # at the limit, not at the next run
        self.assertGreater(calls[0]["at"] - t0, 3.0)
        self.assertGreaterEqual(time.time() - t0, 11.0)       # it kept watching to the end
        self.assertLess(time.time() - t0, 16.0)

    def test_recovery_is_seen_inside_one_invocation(self):
        rig = self.rig(config={"watch_s": 6, "poll_s": 1})
        rig.beat("steward", age=60)
        rig.beat("collector", age=400)
        import threading
        threading.Timer(2.5, lambda: rig.beat("collector", age=0)).start()
        self.run_ok(rig)
        self.assertEqual(self.tags(rig), [(COLLECTOR, False), (COLLECTOR, True)])

    # ---- the steward
    def steward_rig(self, **cfg):
        rig = self.rig()
        settings = {"watch_s": 0, "direct_retry_s": 0}
        settings.update(rig.direct_cmds())
        settings.update(cfg)
        rig.set_config(settings)
        rig.beat("collector", age=5)
        return rig

    def test_steward_one_missed_hourly_run_is_not_enough(self):
        rig = self.steward_rig()
        now = time.time()
        mark = int(now) // HOUR * HOUR
        # last run just before the last top of the hour: one mark passed, maybe by a slot
        rig.beat("steward", age=now - (mark - 10))
        self.run_ok(rig)
        self.assertEqual(rig.sink(), [])
        self.assertEqual(rig.direct_calls(), [])

    def test_steward_two_missed_hourly_runs_alert_direct_mode_and_clear(self):
        rig = self.steward_rig()
        rig.beat("steward", age=3 * HOUR + 1300)              # at least two marks, each by a slot
        self.run_ok(rig)
        calls = rig.sink()
        self.assertEqual(self.tags(rig), [(STEWARD, False)])
        self.assertEqual(calls[0]["channel"], "both")
        self.assertIn("hourly mark has passed", calls[0]["body"])
        self.assertIn("told to switch to direct mode", calls[0]["body"])
        self.assertIn("no recovery agent was started", calls[0]["body"])
        direct = rig.direct_calls()
        self.assertEqual(len(direct), 1)
        self.assertTrue(direct[0].startswith("on steward missed"))
        self.run_ok(rig)
        self.run_ok(rig)
        self.assertEqual(len(rig.sink()), 1)                  # one alert per incident
        self.assertEqual(len(rig.direct_calls()), 1)          # and one switch
        rig.beat("steward", age=3)
        self.run_ok(rig)
        calls = rig.sink()
        self.assertEqual(self.tags(rig), [(STEWARD, False), (STEWARD, True)])
        self.assertNotIn("\n", calls[1]["body"])
        self.assertIn("Direct mode is switched off again", calls[1]["body"])
        self.assertEqual([c.split()[0] for c in rig.direct_calls()], ["on", "off"])
        self.assertEqual(rig.state()["steward"].get("direct_on"), False)
        self.run_ok(rig)
        self.assertEqual(len(rig.sink()), 2)

    def test_steward_events_waiting_two_slots(self):
        rig = self.steward_rig(run_slot_s=100)
        now = time.time()
        # keep clear of the hourly rule: last run inside this hour or under a slot past it
        rig.beat("steward", age=250)
        rig.event(age=150)                                    # one slot of 100 s passed
        self.run_ok(rig)
        self.assertEqual(rig.sink(), [])
        rig2 = self.steward_rig(run_slot_s=100)
        rig2.beat("steward", age=250)
        rig2.event(age=205)                                   # two slots passed
        self.run_ok(rig2)
        self.assertEqual(self.tags(rig2), [(STEWARD, False)])
        self.assertIn("events have been waiting since", rig2.sink()[0]["body"])
        self.assertEqual(len(rig2.direct_calls()), 1)

    def test_events_from_before_the_last_run_do_not_count(self):
        rig = self.steward_rig(run_slot_s=100)
        rig.event(age=900)
        now = time.time()
        rig.beat("steward", age=250)
        os.utime(os.path.join(rig.control, "events.jsonl"), (now - 900, now - 900))
        self.run_ok(rig)
        self.assertEqual(rig.sink(), [])

    def test_no_direct_command_configured_is_said_in_the_alert(self):
        rig = self.steward_rig(direct_on_cmd=[], direct_off_cmd=[])
        rig.beat("steward", age=3 * HOUR + 1300)
        self.run_ok(rig)
        self.assertIn("NOT switched to direct mode", rig.sink()[0]["body"])
        self.assertIn("no direct_on_cmd is configured", rig.sink()[0]["body"])
        rig.beat("steward", age=1)
        self.run_ok(rig)
        self.assertEqual(self.tags(rig), [(STEWARD, False), (STEWARD, True)])
        self.assertNotIn("Direct mode", rig.sink()[1]["body"])

    def test_failed_direct_command_is_retried_without_a_second_alert(self):
        rig = self.rig()
        settings = {"watch_s": 0, "direct_retry_s": 0}
        settings.update(rig.direct_cmds(fail=True))
        rig.set_config(settings)
        rig.beat("collector", age=5)
        rig.beat("steward", age=3 * HOUR + 1300)
        self.run_ok(rig)
        self.assertIn("NOT switched to direct mode: exit 3", rig.sink()[0]["body"])
        self.run_ok(rig)
        self.assertEqual(len(rig.sink()), 1)
        self.assertEqual(len(rig.direct_calls()), 2)          # tried again
        settings.update(rig.direct_cmds())
        rig.set_config(settings)
        self.run_ok(rig)
        self.assertTrue(rig.state()["steward"]["direct_on"])
        self.assertEqual(len(rig.sink()), 1)
        self.run_ok(rig)
        self.assertEqual(len(rig.direct_calls()), 3)          # on: not called again

    def test_direct_command_gets_the_estate_home(self):
        rig = self.rig()
        probe = os.path.join(rig.home, "env.txt")
        rig.set_config({"watch_s": 0, "direct_on_cmd": [
            sys.executable, "-c",
            "import os; open(%r, 'w').write(os.environ.get('HERMES_KANBAN_HOME', ''))" % probe]})
        rig.beat("collector", age=5)
        rig.beat("steward", age=3 * HOUR + 1300)
        self.run_ok(rig)
        with open(probe) as fh:
            self.assertEqual(fh.read(), rig.hermes)

    def test_state_root_follows_hermes_kanban_home_never_hermes_home(self):
        rig = self.rig(steward=False)
        estate = os.path.join(rig.home, "estate")
        other = os.path.join(rig.home, "steward-home")
        os.makedirs(os.path.join(estate, "steward", "control"))
        os.makedirs(os.path.join(other, "steward", "control"))
        with open(os.path.join(estate, "steward", "control", "heartbeat-collector"), "w") as fh:
            fh.write("%d" % (time.time() - 900))
        with open(os.path.join(estate, "steward", "control", "heartbeat-steward"), "w") as fh:
            fh.write("%d" % time.time())
        for name in ("heartbeat-collector", "heartbeat-steward"):
            with open(os.path.join(other, "steward", "control", name), "w") as fh:
                fh.write("%d" % time.time())
        self.run_ok(rig, env_extra={"HERMES_KANBAN_HOME": estate, "HERMES_HOME": other})
        self.assertEqual(self.tags(rig), [(COLLECTOR, False)])

    # ---- modes of the existing script
    def test_dry_run_reports_and_changes_nothing(self):
        rig = self.steward_rig()
        rig.beat("collector", age=900)
        rig.beat("steward", age=3 * HOUR + 1300)
        proc = self.run_ok(rig, "--dry-run")
        self.assertIn("outside-check dry-run: collector SILENT", proc.stdout)
        self.assertIn("steward DOWN", proc.stdout)
        self.assertEqual(rig.sink(), [])
        self.assertIsNone(rig.state())
        self.assertEqual(rig.direct_calls(), [])
        self.assertEqual(rig.log(), [])

    def test_gateway_self_test_skips_the_added_part(self):
        rig = self.steward_rig()
        rig.beat("collector", age=900)
        rig.beat("steward", age=3 * HOUR + 1300)
        self.run_ok(rig, "--simulate-stale")
        self.assertEqual({c["tag"] for c in rig.sink()}, {"deadman-selftest"})
        self.assertIsNone(rig.state())

    def test_both_down_two_alerts_and_the_gateway_alert_is_its_own(self):
        rig = self.steward_rig()
        rig.beat("collector", age=900)
        rig.beat("steward", age=3 * HOUR + 1300)
        rig.gateway_heartbeat(age=3000)
        self.run_ok(rig)
        self.assertEqual(self.tags(rig), [("gateway-deadman", False), (COLLECTOR, False),
                                          (STEWARD, False)])
        self.assertEqual(rig.state("gateway-deadman-state.json")["tag"], "gateway-deadman")
        self.assertNotIn("collector", rig.state("gateway-deadman-state.json"))


class AlertOnly(unittest.TestCase):
    """Criterion 3 and the end of criterion 2, read off the added source."""

    @classmethod
    def setUpClass(cls):
        with open(helpers.NEW) as fh:
            text = fh.read()
        cls.added = text[text.index("# OUTSIDE CHECK"):]

    def test_only_the_sink_and_the_configured_command_are_started(self):
        starts = re.findall(r"subprocess\.\w+\(|os\.(?:system|popen|exec\w*|spawn\w*|fork|kill)\(",
                            self.added)
        # oc_direct, the launcher's last run, the journal reader, the listener's is-active
        self.assertEqual(starts, ["subprocess.run("] * 4)
        self.assertEqual(len(re.findall(r"\boc_direct\(cfg, \"direct_(?:on|off)_cmd\"", self.added)), 4)
        code = "\n".join(l for l in self.added.splitlines() if not l.lstrip().startswith("#"))
        self.assertEqual(re.findall(r"\"(?:is-active|start|stop|restart|reload|kill)\"", code),
                         ['"is-active"'])                     # systemctl is only ever asked, never told
        for word in ("docker", "claude", "hermes gateway", "restart-gateway",
                     "gateway-graceful-bounce", "node-gateway-restart"):
            self.assertNotIn(word, code)

    def test_never_the_stewards_sender(self):
        for word in ("sender.py", "STEWARD_BOT_TOKEN", "STEWARD_TG_API", "api.telegram.org",
                     "sendMessage", "out/notify"):
            self.assertNotIn(word, self.added)

    def test_no_import_beyond_the_live_files(self):
        self.assertEqual(re.findall(r"^\s*(?:import|from)\s+\S+", self.added, re.M),
                         ["import sqlite3", "        from zoneinfo"])            # stdlib, for America/New_York + feed DB


if __name__ == "__main__":
    unittest.main()
