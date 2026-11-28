"""Review round 2 (card t_3c9ccad8, sw-reviewer comment of 2026-11-27 22:13 EST).

1. a. A heartbeat file whose content is not a number is unusable whatever its
      bytes (bytes that are not text included), and the round-1 rules apply to it.
   b. A fault while one part is judged does not stop the other part from being
      judged in the same read, and what a read has sent is in the state file even
      when that read then fails: one alert per incident holds in that case too.
2. An open incident is cleared only by a heartbeat the check had not seen when it
   alerted (the numbers are compared): a change in events.jsonl or in the wall
   clock sends no "back" line, closes no issue and does not run direct_off_cmd.

Standard library only; the alert sink is a stand-in or a recorder.
"""
import json
import os
import sys
import time
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import helpers  # noqa: E402

COLLECTOR = "steward-collector-silent"
STEWARD = "steward-missed-runs"
HOUR = 3600
T0 = 1_800_000_000 // HOUR * HOUR + 600          # ten past an hour

NOT_TEXT = {"bytes ff fe": b"\xff\xfe\n", "digits then byte e9": b"17\xe9\n",
            "a number then byte ff": b"1800000000\xff", "NUL bytes": b"\x00" * 10}


class ByHand(unittest.TestCase):
    """The delivered script as a module; the clock is given by hand and the sink
    is a recorder."""

    def setUp(self):
        self.rig = helpers.Rig()
        self.addCleanup(self.rig.close)
        self.m = helpers.load_module(self.rig.home)
        self.m.OC_CONFIG = os.path.join(self.rig.hermes, "scripts", "outside-check.json")
        self.calls, self.logged = [], []
        self.m.run_sink = lambda args: self.calls.append(list(args))
        self.m.log = self.logged.append
        self.cfg = dict(self.m.OC_DEFAULTS)
        self.cfg.update(self.rig.direct_cmds())
        self.cfg["direct_retry_s"] = 0
        self.st = {}
        self.events = os.path.join(self.rig.control, "events.jsonl")

    def fresh(self):
        self.calls[:] = []
        self.st.clear()
        for path in (self.rig.direct_log, self.events):
            if os.path.exists(path):
                os.remove(path)

    def step(self, now):
        return self.m.oc_step(float(now), self.cfg, self.st, self.rig.hermes)

    def path(self, name):
        return os.path.join(self.rig.control, "heartbeat-" + name)

    def write(self, name, value):
        self.rig.beat(name, text="%d\n" % value)

    def spoil(self, name, data):
        with open(self.path(name), "wb") as fh:
            fh.write(data)

    def event(self, at):
        with open(self.events, "w") as fh:
            fh.write(json.dumps({"id": "e%d" % at, "type": "alert", "board": "b", "card": None,
                                 "label": "normal", "at": helpers.iso(at)}) + "\n")
        os.utime(self.events, (at, at))

    def tags(self):
        return [(a[a.index("--tag") + 1], "--close" in a) for a in self.calls]

    def direct(self):
        return [c.split()[0] for c in self.rig.direct_calls()]


class NotANumberWhateverTheBytes(ByHand):
    """Item 1a."""

    def test_reading_such_a_file_gives_cannot_be_used_not_an_exception(self):
        for how, data in NOT_TEXT.items():
            with self.subTest(how=how):
                self.spoil("collector", data)
                self.assertEqual(self.m.oc_read_beat_value(self.path("collector"), float(T0)),
                                 (None, "does not hold a number", None))

    def test_a_number_written_as_bytes_is_still_read(self):
        self.spoil("collector", b" %d \r\n" % (T0 - 7))
        self.assertEqual(self.m.oc_read_beat_value(self.path("collector"), float(T0)),
                         (T0 - 7.0, "", T0 - 7.0))

    def test_collector_file_of_such_bytes_during_an_incident_is_not_a_recovery(self):
        for how, data in NOT_TEXT.items():
            with self.subTest(how=how):
                self.fresh()
                self.write("steward", T0)
                self.write("collector", T0)
                self.step(T0 + 10)
                self.step(T0 + 300)
                self.assertEqual(self.tags(), [(COLLECTOR, False)])
                self.spoil("collector", data)
                for later in (310, 330, 620, 3000):
                    self.write("steward", T0 + later)
                    summary, _ = self.step(T0 + later)
                    self.assertEqual(self.tags(), [(COLLECTOR, False)], summary)
                    self.assertIn("collector SILENT", summary)
                    self.assertIn("steward ok", summary)
                self.write("collector", T0 + 3050)
                self.write("steward", T0 + 3055)
                self.step(T0 + 3055)
                self.step(T0 + 3075)
                self.assertEqual(self.tags(), [(COLLECTOR, False), (COLLECTOR, True)])

    def test_healthy_collector_whose_file_takes_such_bytes_200_s_into_a_silence(self):
        for how, data in NOT_TEXT.items():
            with self.subTest(how=how):
                self.fresh()
                self.write("steward", T0)
                self.write("collector", T0)
                self.step(T0 + 20)
                self.spoil("collector", data)
                for later in (210, 299):
                    self.write("steward", T0 + later)
                    self.step(T0 + later)
                self.assertEqual(self.calls, [])
                for later in (300, 600, 3600):
                    self.write("steward", T0 + later)
                    self.step(T0 + later)
                self.assertEqual(self.tags(), [(COLLECTOR, False)])
                self.assertEqual(self.st["collector"]["since"], T0)

    def test_steward_file_of_such_bytes_during_an_incident_is_not_a_recovery(self):
        for how, data in NOT_TEXT.items():
            with self.subTest(how=how):
                self.fresh()
                self.write("collector", T0)
                self.write("steward", T0)
                self.step(T0 + 10)
                down_at = T0 - 600 + 2 * HOUR + 1200           # 2 hourly marks, each by a slot
                self.write("collector", down_at)
                self.step(down_at)
                self.assertEqual(self.tags(), [(STEWARD, False)])
                self.spoil("steward", data)
                for later in (10, 300, 2500, 5 * HOUR):
                    self.write("collector", down_at + later)
                    summary, _ = self.step(down_at + later)
                    self.assertEqual(self.tags(), [(STEWARD, False)], summary)
                    self.assertEqual(self.direct(), ["on"])
                    self.assertIn("steward DOWN", summary)
                    self.assertIn("collector ok", summary)
                back = down_at + 5 * HOUR + 60
                self.write("steward", back)
                self.write("collector", back)
                self.step(back + 5)
                self.step(back + 25)
                self.assertEqual(self.tags(), [(STEWARD, False), (STEWARD, True)])
                self.assertEqual(self.direct(), ["on", "off"])

    def test_healthy_steward_whose_file_takes_such_bytes_keeps_its_count_of_missed_runs(self):
        for how, data in NOT_TEXT.items():
            with self.subTest(how=how):
                self.fresh()
                self.write("collector", T0)
                self.write("steward", T0)                      # last run ended at hh:10
                self.step(T0 + 10)
                self.spoil("steward", data)
                mark2 = T0 - 600 + 2 * HOUR + 1200
                self.write("collector", mark2 - 1)
                self.step(mark2 - 1)
                self.assertEqual(self.calls, [])
                self.write("collector", mark2)
                self.step(mark2)                               # counted from the last run
                self.assertEqual(self.tags(), [(STEWARD, False)])

    def test_a_line_of_200000_opening_brackets_in_the_events_file_is_passed_over(self):
        self.write("collector", T0)
        self.write("steward", T0)
        self.step(T0 + 10)
        with open(self.events, "wb") as fh:
            fh.write(b"[" * 200000 + b"\n")
            fh.write(json.dumps({"id": "e1", "type": "alert", "at": helpers.iso(T0 + 20)}).encode()
                     + b"\n")
        os.utime(self.events, (T0 + 20, T0 + 20))
        t = T0 + 20 + 2400
        self.write("collector", t)
        summary, _ = self.step(t)
        self.assertEqual(self.tags(), [(STEWARD, False)], summary)
        self.assertNotIn("NOT JUDGED", summary)


class OnePartFailsTheOtherIsStillJudged(ByHand):
    """Item 1b, outside_check run in this process (watch_s 0: one read per call)."""

    def runs(self, n=3):
        for _ in range(n):
            self.m.outside_check([])

    def test_the_steward_half_raises_the_collector_is_alerted_once(self):
        self.rig.beat("collector", age=900)
        self.rig.beat("steward", age=30)

        def boom(*a, **k):
            raise RuntimeError("made to fail by the test")
        self.m.oc_first_waiting_event = boom
        self.runs()
        self.assertEqual(self.tags(), [(COLLECTOR, False)])
        self.assertTrue(self.rig.state()["collector"]["down"])
        said = [l for l in self.logged if "the steward could not be judged" in l]
        self.assertEqual(len(said), 1, self.logged)            # once per process
        self.assertIn("made to fail by the test", said[0])
        self.assertTrue(any("steward NOT JUDGED" in l for l in self.logged), self.logged)

    def test_the_collector_half_raises_the_steward_is_alerted_once(self):
        self.rig.beat("collector", age=5)
        self.rig.beat("steward", age=3 * HOUR + 1300)
        real = self.m.oc_last

        def last(now, path, rec):
            if path.endswith("heartbeat-collector"):
                raise RuntimeError("made to fail by the test")
            return real(now, path, rec)
        self.m.oc_last = last
        self.runs()
        self.assertEqual(self.tags(), [(STEWARD, False)])
        self.assertTrue(self.rig.state()["steward"]["down"])
        self.assertEqual(
            len([l for l in self.logged if "the collector could not be judged" in l]), 1)

    def test_a_sink_fault_for_one_part_does_not_stop_the_other(self):
        self.rig.beat("collector", age=900)
        self.rig.beat("steward", age=3 * HOUR + 1300)

        def sink(args):
            if COLLECTOR in args:
                raise OSError("the sink is gone")
            self.calls.append(list(args))
        self.m.run_sink = sink
        self.runs()
        self.assertEqual(self.tags(), [(STEWARD, False)])
        self.assertNotIn("down", self.rig.state()["collector"])    # not sent: not recorded

    def test_a_sink_fault_on_the_steward_alert_does_not_run_the_direct_command_again(self):
        self.rig.set_config(dict(self.rig.direct_cmds(), watch_s=0, direct_retry_s=0))
        self.rig.beat("collector", age=5)
        self.rig.beat("steward", age=3 * HOUR + 1300)

        def sink(args):
            raise OSError("the sink is gone")
        self.m.run_sink = sink
        self.runs()
        self.assertEqual(self.direct(), ["on"])                # switched once, and kept
        state = self.rig.state()
        self.assertTrue(state["steward"]["direct_on"])
        self.assertNotIn("down", state["steward"])             # the alert was not sent
        self.assertIn("last_good", state["collector"])         # the collector was judged

    def test_what_a_read_has_sent_is_kept_when_the_read_then_fails(self):
        self.rig.beat("collector", age=900)
        self.rig.beat("steward", age=3 * HOUR + 1300)
        real = self.m.oc_step

        def step(*a, **k):
            real(*a, **k)
            raise RuntimeError("the read fails after it has sent")
        self.m.oc_step = step
        self.runs()
        self.assertEqual(sorted(self.tags()), [(COLLECTOR, False), (STEWARD, False)])
        state = self.rig.state()
        self.assertTrue(state["collector"]["down"] and state["steward"]["down"])
        self.assertEqual(len([l for l in self.logged if "outside-check failed" in l]), 3)

    def test_a_dry_run_that_cannot_judge_one_part_says_so_and_writes_nothing(self):
        def boom(*a, **k):
            raise RuntimeError("made to fail by the test")
        self.m.oc_first_waiting_event = boom
        self.rig.beat("collector", age=900)
        self.rig.beat("steward", age=30)
        summary, _ = self.m.oc_step(time.time(), self.cfg, {}, self.rig.hermes, act=False)
        self.assertIn("collector SILENT", summary)
        self.assertIn("steward NOT JUDGED", summary)
        self.assertEqual((self.calls, self.logged), ([], []))


class ClearedOnlyByANewHeartbeat(ByHand):
    """Item 2."""

    def steward_alerted_on_waiting_events(self):
        self.fresh()
        self.write("collector", T0)
        self.write("steward", T0)
        self.step(T0 + 10)
        self.event(T0 + 20)
        t = T0 + 20 + 2400                                     # waiting for 2 slots
        self.write("collector", t)
        self.step(t)
        self.assertEqual(self.tags(), [(STEWARD, False)])
        self.assertEqual(self.direct(), ["on"])
        return t

    def test_steward_events_file_or_clock_changes_with_the_heartbeat_unchanged(self):
        for how in ("events file removed", "events file emptied",
                    "events file rotated (only newer events)", "wall clock set back 30 min"):
            with self.subTest(how=how):
                t = self.steward_alerted_on_waiting_events()
                now = t + 20
                if how == "events file removed":
                    os.remove(self.events)
                elif how == "events file emptied":
                    open(self.events, "w").close()
                elif how.startswith("events file rotated"):
                    self.event(t + 10)
                else:
                    now = t - 1800
                for later in (0, 20, 300):
                    self.write("collector", now + later)
                    summary, _ = self.step(now + later)
                    self.assertEqual(self.tags(), [(STEWARD, False)], summary)
                    self.assertEqual(self.direct(), ["on"],
                                     "direct_off_cmd was run with no new heartbeat")
                    self.assertTrue(self.st["steward"]["down"])
                    self.assertTrue(self.st["steward"]["direct_on"])
                    self.assertIn("steward DOWN", summary)
                with open(self.path("steward")) as fh:
                    self.assertEqual(fh.read().strip(), "%d" % T0)   # never written meanwhile
                self.write("steward", now + 320)               # a real run ended
                self.write("collector", now + 325)
                self.step(now + 325)
                self.step(now + 345)
                self.assertEqual(self.tags(), [(STEWARD, False), (STEWARD, True)])
                self.assertEqual(self.direct(), ["on", "off"])
                self.assertNotIn("down", self.st["steward"])
                self.assertNotIn("alerted_on", self.st["steward"])

    def test_collector_clock_set_back_with_the_heartbeat_unchanged(self):
        self.write("collector", T0)
        self.write("steward", T0)
        self.step(T0 + 10)
        self.write("steward", T0 + 300)
        self.step(T0 + 300)
        self.assertEqual(self.tags(), [(COLLECTOR, False)])
        for now in (T0 + 60, T0 + 80, T0 + 200):               # the clock reads 4 minutes earlier
            self.write("steward", now)
            summary, _ = self.step(now)
            self.assertEqual(self.tags(), [(COLLECTOR, False)], summary)
            self.assertIn("collector SILENT", summary)
        self.write("collector", T0 + 210)                      # a real new heartbeat
        self.write("steward", T0 + 212)
        self.step(T0 + 212)
        self.step(T0 + 232)
        self.assertEqual(self.tags(), [(COLLECTOR, False), (COLLECTOR, True)])
        self.assertNotIn("alerted_on", self.st["collector"])

    def test_a_new_heartbeat_holding_an_earlier_time_clears(self):
        """The numbers are compared, not their order: after the clock was set back
        a real new heartbeat holds an earlier time than the one alerted on."""
        self.write("collector", T0)
        self.write("steward", T0)
        self.step(T0 + 10)
        self.write("steward", T0 + 300)
        self.step(T0 + 300)
        self.assertEqual(self.tags(), [(COLLECTOR, False)])
        now = T0 - 1000                                        # the clock was set back
        self.write("steward", now)
        self.step(now)
        self.assertEqual(self.tags(), [(COLLECTOR, False)])
        self.write("collector", now + 5)                       # written by the collector
        self.write("steward", now + 8)
        self.step(now + 8)
        self.assertEqual(self.tags(), [(COLLECTOR, False), (COLLECTOR, True)])

    def test_a_file_put_back_with_the_number_seen_before_the_alert_is_not_a_recovery(self):
        self.write("collector", T0)
        self.write("steward", T0)
        self.step(T0 + 20)
        os.remove(self.path("collector"))
        self.write("steward", T0 + 300)
        self.step(T0 + 300)                                    # alerted while unusable
        self.assertEqual(self.tags(), [(COLLECTOR, False)])
        self.cfg["collector_silent_s"] = 10000                 # the silence is now under the limit
        self.write("collector", T0)                            # the old number again
        self.write("steward", T0 + 320)
        summary, _ = self.step(T0 + 320)
        self.assertEqual(self.tags(), [(COLLECTOR, False)], summary)
        self.assertIn("collector SILENT", summary)
        self.write("collector", T0 + 330)
        self.step(T0 + 335)
        self.assertEqual(self.tags(), [(COLLECTOR, False), (COLLECTOR, True)])

    def test_an_incident_from_an_older_state_file_waits_for_a_new_heartbeat_too(self):
        self.cfg["collector_silent_s"] = 10000
        self.write("collector", T0)
        self.write("steward", T0 + 400)
        self.st["collector"] = {"down": True, "since": float(T0), "alerted_at": T0 + 300.0}
        summary, _ = self.step(T0 + 400)
        self.assertEqual(self.calls, [], summary)
        self.write("collector", T0 + 410)
        self.step(T0 + 415)
        self.assertEqual(self.tags(), [(COLLECTOR, True)])

    def test_the_number_alerted_on_is_kept_in_the_state_until_the_clear(self):
        self.write("collector", T0)
        self.write("steward", T0)
        self.step(T0 + 10)
        self.write("steward", T0 + 300)
        self.step(T0 + 300)
        self.assertEqual(self.st["collector"]["alerted_on"], T0)
        self.assertEqual(self.st["collector"]["last_value"], T0)
        self.write("collector", T0 + 301)
        self.step(T0 + 305)
        self.assertEqual(self.tags(), [(COLLECTOR, False), (COLLECTOR, True)])
        self.assertNotIn("alerted_on", self.st["collector"])
        self.assertEqual(self.st["collector"]["last_value"], T0 + 301)

    def test_an_incident_with_no_heartbeat_ever_seen_clears_on_the_first_one(self):
        self.write("steward", T0)
        self.step(T0)                                          # no collector file at all
        self.write("steward", T0 + 300)
        self.step(T0 + 300)
        self.assertEqual(self.tags(), [(COLLECTOR, False)])
        self.assertIsNone(self.st["collector"].get("alerted_on"))
        self.write("collector", T0 + 400)
        self.write("steward", T0 + 401)
        self.step(T0 + 401)
        self.assertEqual(self.tags(), [(COLLECTOR, False), (COLLECTOR, True)])


class AsTheCrontabRunsIt(unittest.TestCase):
    """Both items with the script run as a process (HOME and PATH only)."""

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

    def spoil(self, rig, name, data=b"\xff\xfe\n"):
        with open(os.path.join(rig.control, "heartbeat-" + name), "wb") as fh:
            fh.write(data)

    def inject(self, rig, after, lines):
        with open(rig.script) as fh:
            text = fh.read()
        self.assertEqual(text.count(after), 1, after)
        with open(rig.script, "w") as fh:
            fh.write(text.replace(after, after + lines))

    # ---- item 1a: the reviewer's N3 a, b, c
    def test_dead_collector_whose_own_file_holds_bytes_that_are_not_text(self):
        rig = self.rig(config={"watch_s": 0, "collector_silent_s": 4})
        rig.beat("steward", age=5)
        rig.beat("collector", age=1)
        self.run_ok(rig)
        self.spoil(rig, "collector")
        time.sleep(5)
        for _ in range(3):
            rig.beat("steward", age=1)
            self.run_ok(rig)
            time.sleep(1)
        self.assertEqual(self.tags(rig), [(COLLECTOR, False)])
        self.assertFalse(any("outside-check failed" in l for l in rig.log()), rig.log())

    def test_steward_missed_runs_while_the_collector_file_holds_such_bytes(self):
        rig = self.rig()
        rig.beat("steward", age=3 * HOUR + 1300)
        self.spoil(rig, "collector")
        for _ in range(3):
            self.run_ok(rig)
        self.assertEqual(self.tags(rig), [(STEWARD, False)])

    def test_silent_collector_while_the_steward_file_holds_such_bytes(self):
        rig = self.rig()
        rig.beat("collector", age=900)
        self.spoil(rig, "steward")
        for _ in range(3):
            self.run_ok(rig)
        self.assertEqual(self.tags(rig), [(COLLECTOR, False)])
        self.assertTrue(rig.state()["collector"]["down"])
        out = self.run_ok(rig, "--dry-run").stdout
        self.assertIn("steward ok: heartbeat file does not hold a number", out)

    # ---- item 1b
    def test_silent_collector_and_an_events_file_that_used_to_stop_the_read(self):
        """The reviewer's N9."""
        rig = self.rig()
        rig.beat("collector", age=900)
        rig.beat("steward", age=30)
        with open(os.path.join(rig.control, "events.jsonl"), "wb") as fh:
            fh.write(b"[" * 200000 + b"\n")
        for _ in range(3):
            self.run_ok(rig)
        self.assertEqual(self.tags(rig), [(COLLECTOR, False)])
        self.assertFalse(any("failed" in l or "could not be judged" in l for l in rig.log()),
                         rig.log())

    def test_the_steward_half_made_to_raise_the_collector_is_alerted_once(self):
        rig = self.rig()
        self.inject(rig, "def oc_first_waiting_event(path, last, now, tail_bytes):\n",
                    '    raise RuntimeError("made to fail by the test")\n')
        rig.beat("collector", age=900)
        rig.beat("steward", age=30)
        for _ in range(3):
            self.run_ok(rig)
        self.assertEqual(self.tags(rig), [(COLLECTOR, False)])
        self.assertTrue(rig.state()["collector"]["down"])
        self.assertEqual(
            len([l for l in rig.log() if "the steward could not be judged" in l]), 3)

    def test_the_collector_half_made_to_raise_the_steward_is_alerted_once(self):
        rig = self.rig()
        self.inject(rig, "def oc_read_beat_value(path, now):\n",
                    '    if path.endswith("heartbeat-collector"):\n'
                    '        raise RuntimeError("made to fail by the test")\n')
        rig.beat("collector", age=5)
        rig.beat("steward", age=3 * HOUR + 1300)
        for _ in range(3):
            self.run_ok(rig)
        self.assertEqual(self.tags(rig), [(STEWARD, False)])
        self.assertTrue(rig.state()["steward"]["down"])
        self.assertEqual(
            len([l for l in rig.log() if "the collector could not be judged" in l]), 3)

    # ---- item 2
    def test_steward_alerted_on_waiting_events_then_the_events_file_is_removed(self):
        rig = self.rig()
        settings = {"watch_s": 0, "direct_retry_s": 0, "run_slot_s": 2}
        settings.update(rig.direct_cmds())
        rig.set_config(settings)
        rig.beat("collector", age=1)
        rig.beat("steward", age=30)
        rig.event(age=6)                                       # waiting for 3 slots of 2 s
        self.run_ok(rig)
        self.assertEqual(self.tags(rig), [(STEWARD, False)])
        self.assertEqual([c.split()[0] for c in rig.direct_calls()], ["on"])
        os.remove(os.path.join(rig.control, "events.jsonl"))
        for _ in range(3):
            rig.beat("collector", age=1)
            self.run_ok(rig)
        self.assertEqual(self.tags(rig), [(STEWARD, False)])
        self.assertEqual([c.split()[0] for c in rig.direct_calls()], ["on"])
        self.assertTrue(rig.state()["steward"]["down"])
        self.assertFalse(any("CLEARED" in l for l in rig.log()))
        rig.beat("steward", age=0)                             # a real run ended
        rig.beat("collector", age=0)
        self.run_ok(rig)
        self.run_ok(rig)
        self.assertEqual(self.tags(rig), [(STEWARD, False), (STEWARD, True)])
        self.assertEqual([c.split()[0] for c in rig.direct_calls()], ["on", "off"])


if __name__ == "__main__":
    unittest.main()
