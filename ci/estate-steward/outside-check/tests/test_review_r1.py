"""Review round 1 (card t_3c9ccad8, sw-reviewer comment of 2026-11-27 20:59 EST).

1. A heartbeat file that becomes unusable never makes a part look healthier than
   its last good heartbeat did: no "back" line, no issue close, no direct-mode-off
   and no second alert while the file is unusable.
2. The settings cannot make one invocation hold the crontab lock longer than the
   caps, and the watch is measured on the monotonic clock.
3. The direct-mode command is given the estate home that was read.
Plus the three suggestions taken: --dry-run names the direct-mode commands, a
control folder that was there before and is gone is logged, (README only).

Standard library only; the alert sink is a stand-in or a recorder.
"""
import os
import sys
import threading
import time
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import helpers  # noqa: E402

COLLECTOR = "steward-collector-silent"
STEWARD = "steward-missed-runs"
HOUR = 3600
T0 = 1_800_000_000 // HOUR * HOUR + 600          # ten past an hour

UNUSABLE = ("removed", "emptied", "text", "nan", "dated ahead")


class StepRig(unittest.TestCase):
    """oc_step with the clock given by hand; the sink is a recorder."""

    def setUp(self):
        self.rig = helpers.Rig()
        self.addCleanup(self.rig.close)
        self.m = helpers.load_module(self.rig.home)
        self.calls = []
        self.m.run_sink = lambda args: self.calls.append(list(args))
        self.m.log = lambda msg: None
        self.cfg = dict(self.m.OC_DEFAULTS)
        self.cfg.update(self.rig.direct_cmds())
        self.cfg["direct_retry_s"] = 0
        self.st = {}

    def step(self, now):
        return self.m.oc_step(float(now), self.cfg, self.st, self.rig.hermes)

    def write(self, name, value):
        self.rig.beat(name, text="%d\n" % value)

    def spoil(self, name, how, now):
        path = os.path.join(self.rig.control, "heartbeat-" + name)
        if how == "removed":
            os.remove(path)
        else:
            self.rig.beat(name, text={"emptied": "", "text": "soon", "nan": "nan",
                                      "dated ahead": "%d" % (now + 5000)}[how])

    def tags(self):
        return [(a[a.index("--tag") + 1], "--close" in a) for a in self.calls]

    # ---- item 1, the collector
    def test_collector_unusable_file_during_an_incident_is_not_a_recovery(self):
        for how in UNUSABLE:
            with self.subTest(how=how):
                self.calls[:] = []
                self.st.clear()
                self.write("steward", T0)
                self.write("collector", T0)
                self.step(T0 + 10)
                self.step(T0 + 300)
                self.assertEqual(self.tags(), [(COLLECTOR, False)])
                self.spoil("collector", how, T0 + 310)
                for later in (310, 330, 620, 900, 3000):
                    self.write("steward", T0 + later)          # the steward stays healthy
                    summary, _ = self.step(T0 + later)
                    self.assertEqual(self.tags(), [(COLLECTOR, False)],
                                     "%s at +%d s: %s" % (how, later, summary))
                    self.assertTrue(self.st["collector"].get("down"))
                    self.assertIn("collector SILENT", summary)
                self.write("collector", T0 + 3050)             # a real fresh heartbeat
                self.write("steward", T0 + 3055)
                self.step(T0 + 3055)
                self.assertEqual(self.tags(), [(COLLECTOR, False), (COLLECTOR, True)])
                self.step(T0 + 3075)
                self.assertEqual(len(self.calls), 2)
                self.assertNotIn("down", self.st["collector"])

    def test_healthy_collector_whose_file_goes_unusable_200_s_into_a_silence(self):
        for how in UNUSABLE:
            with self.subTest(how=how):
                self.calls[:] = []
                self.st.clear()
                self.write("steward", T0)
                self.write("collector", T0)
                self.step(T0 + 20)                             # the last good heartbeat is seen
                self.spoil("collector", how, T0 + 200)
                self.step(T0 + 210)
                self.step(T0 + 299)
                self.assertEqual(self.calls, [])
                summary, _ = self.step(T0 + 300)               # 300 s of silence, not 300 s unusable
                self.assertEqual(self.tags(), [(COLLECTOR, False)], summary)
                self.assertEqual(self.st["collector"]["since"], T0)

    def test_the_next_look_is_due_at_the_last_good_heartbeat_plus_the_limit(self):
        self.write("steward", T0)
        self.write("collector", T0)
        self.step(T0 + 20)
        self.spoil("collector", "removed", T0 + 200)
        _, wake = self.step(T0 + 210)
        self.assertEqual(wake, T0 + 300)

    def test_a_time_refused_for_being_ahead_is_not_believed_when_the_clock_reaches_it(self):
        self.write("steward", T0)
        self.write("collector", T0)
        self.step(T0 + 10)
        self.step(T0 + 300)
        self.assertEqual(self.tags(), [(COLLECTOR, False)])
        self.write("collector", T0 + 900)                      # 10 minutes ahead of the clock
        self.write("steward", T0 + 310)
        self.step(T0 + 310)
        for later in (900, 905, 1000):                         # the clock reaches that time
            self.write("steward", T0 + later)
            summary, _ = self.step(T0 + later)
            self.assertEqual(self.tags(), [(COLLECTOR, False)], summary)
            self.assertIn("collector SILENT", summary)
        self.write("collector", T0 + 1010)                     # another time: a real heartbeat
        self.write("steward", T0 + 1012)
        self.step(T0 + 1012)
        self.assertEqual(self.tags(), [(COLLECTOR, False), (COLLECTOR, True)])
        self.assertNotIn("ahead", self.st["collector"])

    def test_collector_incident_is_not_cleared_on_an_unusable_file_when_the_limit_is_raised(self):
        self.write("steward", T0)
        self.write("collector", T0)
        self.step(T0 + 10)
        self.step(T0 + 300)
        self.assertEqual(self.tags(), [(COLLECTOR, False)])
        os.remove(os.path.join(self.rig.control, "heartbeat-collector"))
        self.cfg["collector_silent_s"] = 10000                 # the silence is now under the limit
        self.write("steward", T0 + 320)
        summary, _ = self.step(T0 + 320)
        self.assertEqual(self.tags(), [(COLLECTOR, False)], summary)
        self.assertIn("collector SILENT", summary)
        self.write("collector", T0 + 330)                      # usable, and under the limit
        self.step(T0 + 335)
        self.assertEqual(self.tags(), [(COLLECTOR, False), (COLLECTOR, True)])

    def test_an_incident_recorded_without_a_last_good_heartbeat_counts_from_its_start(self):
        """A state file written before the last good heartbeat was kept."""
        self.write("steward", T0 + 400)
        self.st["collector"] = {"down": True, "since": float(T0), "alerted_at": T0 + 300.0}
        summary, _ = self.step(T0 + 400)                       # no collector file
        self.assertEqual(self.calls, [])
        self.assertIn("collector SILENT", summary)
        self.assertIn("for 6 min", summary)                    # from T0, not from this read

    def test_a_file_never_usable_still_counts_from_first_sight(self):
        self.write("steward", T0)
        self.step(T0)                                          # no collector file at all
        self.step(T0 + 299)
        self.assertEqual(self.calls, [])
        self.step(T0 + 300)
        self.assertEqual(self.tags(), [(COLLECTOR, False)])

    # ---- item 1, the steward
    def test_steward_unusable_file_during_an_incident_is_not_a_recovery(self):
        for how in UNUSABLE:
            with self.subTest(how=how):
                self.calls[:] = []
                self.st.clear()
                if os.path.exists(self.rig.direct_log):
                    os.remove(self.rig.direct_log)
                self.write("collector", T0)
                self.write("steward", T0)
                self.step(T0 + 10)
                down_at = T0 - 600 + 2 * HOUR + 1200           # 2 hourly marks, each by a slot
                self.write("collector", down_at)
                self.step(down_at)
                self.assertEqual(self.tags(), [(STEWARD, False)])
                self.assertEqual([c.split()[0] for c in self.rig.direct_calls()], ["on"])
                self.spoil("steward", how, down_at + 10)
                for later in (10, 300, 1300, 2500, 2 * HOUR + 1300, 5 * HOUR):
                    self.write("collector", down_at + later)
                    summary, _ = self.step(down_at + later)
                    self.assertEqual(self.tags(), [(STEWARD, False)],
                                     "%s at +%d s: %s" % (how, later, summary))
                    self.assertEqual([c.split()[0] for c in self.rig.direct_calls()], ["on"],
                                     "direct_off_cmd was run while nothing recovered")
                    self.assertTrue(self.st["steward"].get("down"))
                    self.assertTrue(self.st["steward"].get("direct_on"))
                    self.assertIn("steward DOWN", summary)
                back = down_at + 5 * HOUR + 60
                self.write("steward", back)                    # a real run ended
                self.write("collector", back)
                self.step(back + 5)
                self.assertEqual(self.tags(), [(STEWARD, False), (STEWARD, True)])
                self.assertEqual([c.split()[0] for c in self.rig.direct_calls()], ["on", "off"])
                self.step(back + 25)
                self.assertEqual(len(self.calls), 2)

    def test_steward_file_removed_does_not_restart_the_count_of_missed_runs(self):
        self.write("collector", T0)
        self.write("steward", T0)                              # last run ended at hh:10
        self.step(T0 + 10)
        os.remove(os.path.join(self.rig.control, "heartbeat-steward"))
        mark2 = T0 - 600 + 2 * HOUR + 1200
        self.write("collector", mark2 - 1)
        self.step(mark2 - 1)
        self.assertEqual(self.calls, [])
        self.write("collector", mark2)
        self.step(mark2)                                       # counted from the last run
        self.assertEqual(self.tags(), [(STEWARD, False)])

    def test_an_open_incident_stays_open_when_the_count_drops_but_the_file_is_unusable(self):
        """Alerted on waiting events; the heartbeat file is removed and the events
        file is emptied: nothing recovered, so no clear and no direct-mode-off."""
        self.cfg["run_slot_s"] = 100
        self.write("collector", T0)
        self.write("steward", T0)
        self.step(T0 + 5)
        events = os.path.join(self.rig.control, "events.jsonl")
        with open(events, "w") as fh:
            fh.write('{"id": "e1", "type": "alert", "at": "%s"}\n' % helpers.iso(T0 + 20))
        os.utime(events, (T0 + 20, T0 + 20))
        self.write("collector", T0 + 220)
        self.step(T0 + 220)
        self.assertEqual(self.tags(), [(STEWARD, False)])
        os.remove(os.path.join(self.rig.control, "heartbeat-steward"))
        open(events, "w").close()
        self.write("collector", T0 + 240)
        summary, _ = self.step(T0 + 240)
        self.assertEqual(self.tags(), [(STEWARD, False)], summary)
        self.assertEqual([c.split()[0] for c in self.rig.direct_calls()], ["on"])
        self.assertIn("steward DOWN", summary)

    def test_direct_mode_off_is_not_retried_while_the_file_is_unusable(self):
        self.cfg["direct_off_cmd"] = self.rig.direct_cmds(fail=True)["direct_off_cmd"]
        self.write("collector", T0)
        self.write("steward", T0)
        self.step(T0 + 10)
        down_at = T0 - 600 + 2 * HOUR + 1200
        self.write("collector", down_at)
        self.step(down_at)
        back = down_at + 60
        self.write("steward", back)
        self.write("collector", back)
        self.step(back + 5)                                    # cleared; the off command failed
        self.assertEqual(self.tags(), [(STEWARD, False), (STEWARD, True)])
        self.assertTrue(self.st["steward"].get("direct_off_pending"))
        self.assertEqual([c.split()[0] for c in self.rig.direct_calls()], ["on", "off"])
        os.remove(os.path.join(self.rig.control, "heartbeat-steward"))
        self.write("collector", back + 400)
        self.step(back + 400)
        self.assertEqual([c.split()[0] for c in self.rig.direct_calls()], ["on", "off"])
        self.write("steward", back + 450)
        self.write("collector", back + 460)
        self.step(back + 460)                                  # usable again: retried
        self.assertEqual([c.split()[0] for c in self.rig.direct_calls()], ["on", "off", "off"])
        self.assertEqual(len(self.calls), 2)

    # ---- item 3
    def test_direct_command_gets_the_estate_home_that_was_read_not_the_environments(self):
        probe = os.path.join(self.rig.home, "env.txt")
        cfg = dict(self.cfg)
        cfg["direct_on_cmd"] = [
            sys.executable, "-c",
            "import os; open(%r, 'w').write(os.environ.get('HERMES_KANBAN_HOME', ''))" % probe]
        old = os.environ.get("HERMES_KANBAN_HOME")
        os.environ["HERMES_KANBAN_HOME"] = "/somewhere/else"
        try:
            done, err = self.m.oc_direct(cfg, "direct_on_cmd", "r", self.rig.hermes)
        finally:
            if old is None:
                os.environ.pop("HERMES_KANBAN_HOME", None)
            else:
                os.environ["HERMES_KANBAN_HOME"] = old
        self.assertEqual((done, err), (True, ""))
        with open(probe) as fh:
            self.assertEqual(fh.read(), self.rig.hermes)


class Caps(unittest.TestCase):
    """Item 2: how long one invocation can hold the crontab lock."""

    def setUp(self):
        self.rig = helpers.Rig()
        self.addCleanup(self.rig.close)
        self.m = helpers.load_module(self.rig.home)
        self.m.OC_CONFIG = os.path.join(self.rig.hermes, "scripts", "outside-check.json")
        self.logged = []
        self.m.log = self.logged.append

    def test_settings_above_the_caps_are_cut_and_logged(self):
        self.rig.set_config({"watch_s": 2900, "direct_cmd_timeout_s": 5000,
                             "events_tail_bytes": 10 ** 12, "poll_s": 20})
        cfg = self.m.oc_config()
        self.assertEqual(cfg["watch_s"], 290)
        self.assertEqual(cfg["direct_cmd_timeout_s"], 60)
        self.assertEqual(cfg["events_tail_bytes"], 8 * 1024 * 1024)
        for key in ("watch_s", "direct_cmd_timeout_s", "events_tail_bytes"):
            self.assertTrue(any(key in l and "cut" in l for l in self.logged), (key, self.logged))

    def test_settings_at_or_under_the_caps_are_kept_without_a_word(self):
        self.rig.set_config({"watch_s": 290, "direct_cmd_timeout_s": 60, "poll_s": 5})
        cfg = self.m.oc_config()
        self.assertEqual((cfg["watch_s"], cfg["direct_cmd_timeout_s"]), (290, 60))
        self.rig.set_config({"watch_s": 12.5, "direct_cmd_timeout_s": 1})
        cfg = self.m.oc_config()
        self.assertEqual((cfg["watch_s"], cfg["direct_cmd_timeout_s"]), (12.5, 1))
        self.assertEqual(self.logged, [])

    def test_the_caps_are_what_the_card_review_asked_for(self):
        self.assertLessEqual(self.m.OC_CAPS["watch_s"], 290)
        self.assertLessEqual(self.m.OC_CAPS["direct_cmd_timeout_s"], 60)
        for key, cap in self.m.OC_CAPS.items():
            self.assertLessEqual(self.m.OC_DEFAULTS[key], cap, key)

    def test_the_direct_command_is_stopped_at_the_cap(self):
        self.rig.set_config({"direct_cmd_timeout_s": 5000, "direct_on_cmd": [
            sys.executable, "-c", "import time; time.sleep(40)"]})
        cfg = self.m.oc_config()
        self.m.OC_CAPS = dict(self.m.OC_CAPS)
        cfg["direct_cmd_timeout_s"] = 5000                      # even past oc_config
        self.m.OC_CAPS["direct_cmd_timeout_s"] = 1
        t0 = time.monotonic()
        done, err = self.m.oc_direct(cfg, "direct_on_cmd", "r", self.rig.hermes)
        self.assertFalse(done)
        self.assertIn("TimeoutExpired", err)
        self.assertLess(time.monotonic() - t0, 10)

    def test_a_clock_set_back_does_not_lengthen_the_watch(self):
        """The watch ends watch_s after the start on the monotonic clock, whatever
        the wall clock does in between."""
        self.rig.set_config({"watch_s": 2, "poll_s": 1})
        self.rig.beat("collector", age=5)
        self.rig.beat("steward", age=5)
        self.m.run_sink = lambda args: None
        real = time

        class SetBack:
            """The wall clock was set back 3 hours after the script started."""
            monotonic = staticmethod(real.monotonic)
            sleep = staticmethod(real.sleep)

            @staticmethod
            def time():
                return real.time() - 3 * HOUR

        self.m.OC_STARTED = real.monotonic()
        self.m.time = SetBack
        t0 = real.monotonic()
        worker = threading.Thread(target=self.m.outside_check, args=([],), daemon=True)
        worker.start()
        worker.join(12)
        self.assertFalse(worker.is_alive(), "the watch did not end: it follows the wall clock")
        self.assertGreaterEqual(real.monotonic() - t0, 1.8)

    def test_a_long_watch_setting_ends_at_the_cap_as_the_crontab_runs_it(self):
        """watch_s 2900 with the cap lowered in the copy under test: the process
        ends at the cap."""
        with open(self.rig.script) as fh:
            text = fh.read()
        self.assertIn('OC_CAPS = {"watch_s": 290,', text)
        with open(self.rig.script, "w") as fh:
            fh.write(text.replace('OC_CAPS = {"watch_s": 290,', 'OC_CAPS = {"watch_s": 3,'))
        self.rig.set_config({"watch_s": 2900, "poll_s": 1})
        self.rig.beat("collector", age=5)
        self.rig.beat("steward", age=5)
        t0 = time.monotonic()
        proc = self.rig.run(timeout=30)
        took = time.monotonic() - t0
        self.assertEqual((proc.returncode, proc.stderr), (0, ""))
        self.assertGreaterEqual(took, 2.5)
        self.assertLess(took, 12)
        self.assertTrue(any("watch_s" in l and "cut" in l for l in self.rig.log()))


class AsTheCrontabRunsIt(unittest.TestCase):
    """Item 1 and the suggestions, with the script run as a process (the last good
    heartbeat is kept in the state file between runs)."""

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

    def test_collector_file_removed_or_emptied_after_the_alert(self):
        for how in ("removed", "emptied"):
            with self.subTest(how=how):
                rig = self.rig()
                rig.beat("steward", age=60)
                rig.beat("collector", age=400)
                self.run_ok(rig)
                self.assertEqual(self.tags(rig), [(COLLECTOR, False)])
                if how == "removed":
                    os.remove(os.path.join(rig.control, "heartbeat-collector"))
                else:
                    rig.beat("collector", text="")
                self.run_ok(rig)
                self.run_ok(rig)
                self.assertEqual(self.tags(rig), [(COLLECTOR, False)])
                self.assertTrue(rig.state()["collector"]["down"])
                self.assertFalse(any("CLEARED" in l for l in rig.log()))
                rig.beat("collector", age=1)
                self.run_ok(rig)
                self.assertEqual(self.tags(rig), [(COLLECTOR, False), (COLLECTOR, True)])

    def test_steward_file_removed_after_the_alert_keeps_direct_mode_on(self):
        rig = self.rig()
        settings = {"watch_s": 0, "direct_retry_s": 0}
        settings.update(rig.direct_cmds())
        rig.set_config(settings)
        rig.beat("collector", age=5)
        rig.beat("steward", age=3 * HOUR + 1300)
        self.run_ok(rig)
        self.assertEqual(self.tags(rig), [(STEWARD, False)])
        os.remove(os.path.join(rig.control, "heartbeat-steward"))
        self.run_ok(rig)
        self.run_ok(rig)
        self.assertEqual(self.tags(rig), [(STEWARD, False)])
        self.assertEqual([c.split()[0] for c in rig.direct_calls()], ["on"])
        self.assertTrue(rig.state()["steward"]["direct_on"])
        rig.beat("steward", age=2)
        self.run_ok(rig)
        self.assertEqual(self.tags(rig), [(STEWARD, False), (STEWARD, True)])
        self.assertEqual([c.split()[0] for c in rig.direct_calls()], ["on", "off"])

    def test_healthy_collector_file_removed_alerts_at_the_limit_from_the_last_heartbeat(self):
        rig = self.rig(config={"watch_s": 0, "collector_silent_s": 6})
        rig.beat("steward", age=60)
        rig.beat("collector", age=0)
        t0 = time.time()
        self.run_ok(rig)                                       # the good heartbeat is seen
        time.sleep(4.0)
        os.remove(os.path.join(rig.control, "heartbeat-collector"))
        self.run_ok(rig)
        self.assertEqual(rig.sink(), [])                       # 4 s of silence
        time.sleep(max(0.0, t0 + 6.3 - time.time()))
        self.run_ok(rig)                                       # 6 s of silence, 2 s unusable
        self.assertEqual(self.tags(rig), [(COLLECTOR, False)])

    # ---- the suggestions taken
    def test_dry_run_says_whether_the_direct_mode_commands_are_set(self):
        rig = self.rig()
        rig.beat("collector", age=5)
        rig.beat("steward", age=5)
        out = self.run_ok(rig, "--dry-run").stdout
        self.assertIn("direct_on_cmd NOT set", out)
        self.assertIn("direct_off_cmd NOT set", out)
        settings = {"watch_s": 0}
        settings.update(rig.direct_cmds())
        settings["direct_off_cmd"] = []
        rig.set_config(settings)
        out = self.run_ok(rig, "--dry-run").stdout
        self.assertIn("direct_on_cmd set", out)
        self.assertIn("direct_off_cmd NOT set", out)
        self.assertEqual(rig.direct_calls(), [])               # named, never run
        for line in out.splitlines()[1:]:
            self.assertTrue(line.startswith("outside-check"), line)

    def test_a_control_folder_that_was_there_and_is_gone_is_logged(self):
        rig = self.rig()
        rig.beat("steward", age=60)
        rig.beat("collector", age=400)
        self.run_ok(rig)
        self.assertEqual(self.tags(rig), [(COLLECTOR, False)])
        gone = rig.control + ".moved"
        os.rename(rig.control, gone)
        self.run_ok(rig)
        lines = [l for l in rig.log() if "is gone" in l]
        self.assertEqual(len(lines), 1, rig.log())
        self.assertIn(rig.control, lines[0])
        self.assertEqual(self.tags(rig), [(COLLECTOR, False)])  # no alert, no clear
        self.assertTrue(rig.state()["collector"]["down"])       # the incident is kept
        self.assertIn("is gone", self.run_ok(rig, "--dry-run").stdout)
        os.rename(gone, rig.control)
        rig.beat("collector", age=1)
        self.run_ok(rig)
        self.assertEqual(self.tags(rig), [(COLLECTOR, False), (COLLECTOR, True)])

    def test_never_installed_is_still_silent(self):
        rig = self.rig(steward=False)
        self.run_ok(rig)
        self.run_ok(rig)
        self.assertEqual(rig.log().count("is gone"), 0)
        self.assertFalse(any("outside-check" in l for l in rig.log()))
        self.assertIsNone(rig.state())


if __name__ == "__main__":
    unittest.main()
