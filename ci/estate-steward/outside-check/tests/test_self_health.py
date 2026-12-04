"""Self-health verdicts of the outside check (ADR 0025 A3, card t_7bd4ad41): unit failures,
launcher refusals and not-ok runs, the listener, the dead fallback, incidents keyed
(part, cause), reminders, quiet hours, the recovery line and the plain-language table.
Standard library only. The journal and systemctl are stand-ins; the sink is the stub."""
import calendar
import json
import os
import re
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import helpers  # noqa: E402

MIN, HOUR = 60, 3600
# 2026-12-03 15:00 ET (20:00 UTC): daytime, not in quiet hours.
NOON = calendar.timegm((2026, 12, 3, 20, 0, 0))
REFUSED = "refused to start a run: %s"


class Base(unittest.TestCase):
    def setUp(self):
        self.rig = helpers.Rig()
        self.addCleanup(self.rig.close)
        self.m = helpers.load_module(self.rig.home)
        self.sent, self.logged = [], []
        self.m.run_sink = lambda args: self.sent.append(list(args))
        self.m.log = self.logged.append
        self.cfg = dict(self.m.OC_DEFAULTS)
        self.cfg.update(self.rig.direct_cmds())
        self.st = {}

    def step(self, now):
        return self.m.oc_health(now, self.cfg, self.st, self.rig.hermes, True)[0]

    def take(self):
        sent, self.sent = self.sent, []
        return sent

    @staticmethod
    def arg(call, name):
        return call[call.index(name) + 1]

    def alerts(self):
        """[(tag, title, body, closes)] of what was sent since the last call."""
        return [(self.arg(c, "--tag"), self.arg(c, "--title"), self.arg(c, "--body"), "--close" in c)
                for c in self.take()]

    def incidents(self):
        return sorted(self.st.get("incidents", {}))


class UnitFailures(Base):
    def test_each_unit_fires_at_its_count_and_not_one_before(self):
        for unit, need in (("launcher", 5), ("collector", 5), ("sender", 5), ("shadow-feed", 5),
                           ("digest", 1)):
            with self.subTest(unit=unit):
                self.setUp()
                if need > 1:
                    self.rig.fail(unit, need - 1, at=NOON)
                    self.step(NOON + MIN)
                    self.assertEqual(self.alerts(), [], "%s at %d" % (unit, need - 1))
                self.rig.fail(unit, 1, at=NOON)
                self.step(NOON + 2 * MIN)
                got = self.alerts()
                self.assertEqual([a[0] for a in got], ["steward-health-%s-unit-failed" % unit])
                self.assertIn("%d time" % need, got[0][2])

    def test_the_count_is_kept_between_reads_through_the_cursor(self):
        self.rig.fail("collector", 3, at=NOON)
        self.step(NOON)
        self.step(NOON + MIN)                       # nothing new: must not count the same lines again
        self.rig.fail("collector", 1, at=NOON)
        self.step(NOON + 2 * MIN)
        self.assertEqual(self.alerts(), [])
        self.rig.fail("collector", 1, at=NOON)
        self.step(NOON + 3 * MIN)
        self.assertEqual(len(self.alerts()), 1)

    def test_a_success_in_between_resets_the_streak(self):
        self.rig.fail("sender", 4, at=NOON)
        self.rig.success("sender", at=NOON)
        self.rig.fail("sender", 4, at=NOON)
        self.step(NOON + MIN)
        self.assertEqual(self.alerts(), [])

    def test_the_first_read_with_no_cursor_reads_the_tail(self):
        self.rig.fail("collector", 5, at=NOON - 10 * MIN)
        self.step(NOON)
        self.assertEqual(len(self.alerts()), 1)
        self.assertEqual(self.st["units"]["collector"]["cursor"], "c5")

    def test_journalctl_absent_changes_nothing_and_does_not_clear(self):
        self.rig.fail("collector", 5, at=NOON)
        self.step(NOON)
        self.take()
        self.cfg["journalctl_cmd"] = ["/nonexistent/journalctl"]
        self.step(NOON + MIN)
        self.assertEqual(self.alerts(), [])
        self.assertEqual(self.incidents(), ["collector|unit-failed"])
        self.assertTrue(any("unreadable" in line for line in self.logged))


class LauncherVerdicts(Base):
    def test_five_refused_ticks_fire_four_do_not(self):
        self.rig.journal("launcher", *[REFUSED % "boom"] * 4, at=NOON)
        self.step(NOON)
        self.assertEqual(self.alerts(), [])
        self.rig.journal("launcher", REFUSED % "boom", at=NOON)
        self.step(NOON + MIN)
        got = self.alerts()
        self.assertEqual([a[0] for a in got], ["steward-health-launcher-refused-other"])
        self.assertIn("5 checks in a row", got[0][2])

    def test_a_finished_run_resets_the_refused_streak(self):
        self.rig.journal("launcher", *[REFUSED % "x"] * 4, "run finished: ok (exit 0)",
                         *[REFUSED % "x"] * 4, at=NOON)
        self.step(NOON)
        self.assertEqual(self.alerts(), [])

    def test_three_not_ok_runs_fire_two_do_not(self):
        for outcome in ("killed-at-limit (exit 1)", "failed (exit 1)"):
            self.rig.journal("launcher", "run finished: " + outcome, at=NOON)
        self.step(NOON)
        self.assertEqual(self.alerts(), [])
        self.rig.journal("launcher", "run finished: abandoned (the launcher that started it)", at=NOON)
        self.step(NOON + MIN)
        got = self.alerts()
        self.assertEqual([a[0] for a in got], ["steward-health-launcher-not-ok-runs"])
        self.assertIn("runs keep hanging until the 15-minute stop", got[0][2])

    def test_an_ok_run_resets_the_not_ok_streak(self):
        self.rig.journal("launcher", "run finished: failed (exit 1)", "run finished: failed (exit 1)",
                         "run finished: ok (exit 0)", "run finished: failed (exit 1)", at=NOON)
        self.step(NOON)
        self.assertEqual(self.alerts(), [])

    def test_the_specific_cause_replaces_the_generic_unit_failure(self):
        self.rig.journal("launcher", *[REFUSED % "boom", "Failed with result 'exit-code'."] * 5, at=NOON)
        self.step(NOON)
        self.assertEqual(self.incidents(), ["launcher|refused-other"])

    def test_incidents_are_keyed_by_part_and_cause(self):
        self.rig.journal("launcher", *[REFUSED % "cannot resolve the Hermes runtime: x"] * 5, at=NOON)
        self.step(NOON)
        self.rig.journal("launcher", "run finished: ok (exit 0)", *[REFUSED % "control/mode.json unreadable"] * 5,
                         at=NOON)
        self.step(NOON + MIN)
        self.assertEqual(self.incidents(), ["launcher|refused-mode-file"])
        # the first cause ended with the ok run: one recovery line, one new alert
        tags = [(a[0], a[3]) for a in self.alerts()]
        self.assertIn(("steward-health-launcher-refused-runtime", True), tags)
        self.assertIn(("steward-health-launcher-refused-mode-file", False), tags)


class ListenerAndFallback(Base):
    def set_listener(self, text):
        with open(os.path.join(self.rig.home, "systemctl-active"), "w") as fh:
            fh.write(text)

    def test_listener_not_active_for_five_minutes_fires(self):
        self.set_listener("inactive")
        self.step(NOON)
        self.step(NOON + 5 * MIN - 1)
        self.assertEqual(self.alerts(), [])
        self.step(NOON + 5 * MIN)
        got = self.alerts()
        self.assertEqual([a[0] for a in got], ["steward-health-listener-inactive"])
        self.assertIn("The steward listener is not running", got[0][2])

    def test_listener_coming_back_resets_the_clock(self):
        self.set_listener("failed")
        self.step(NOON)
        self.set_listener("active")
        self.step(NOON + 4 * MIN)
        self.set_listener("failed")
        self.step(NOON + 8 * MIN)
        self.assertEqual(self.alerts(), [])

    def write_status(self, **status):
        with open(os.path.join(self.rig.control, "collector-status.json"), "w") as fh:
            json.dump(status, fh)

    def test_dead_fallback_needs_direct_mode_and_an_error(self):
        for status in ({"direct_mode": True, "direct_error": ""}, {"direct_mode": False,
                       "direct_error": "no sender"}, {"direct_mode": True}):
            self.write_status(**status)
            self.step(NOON)
            self.assertEqual(self.alerts(), [], status)
        self.write_status(direct_mode=True, direct_error="direct mode is on but no sender command is configured")
        self.step(NOON)
        got = self.alerts()
        self.assertEqual([a[0] for a in got], ["steward-health-fallback-dead"])
        self.assertIn("no sender command is configured", got[0][2])
        self.write_status(direct_mode=True, direct_error="")
        self.step(NOON + MIN)
        self.assertEqual([(a[0], a[3]) for a in self.alerts()], [("steward-health-fallback-dead", True)])

    def test_an_unreadable_status_file_keeps_the_incident(self):
        self.write_status(direct_mode=True, direct_error="no sender")
        self.step(NOON)
        self.take()
        with open(os.path.join(self.rig.control, "collector-status.json"), "w") as fh:
            fh.write("{not json")
        self.step(NOON + MIN)
        self.assertEqual(self.alerts(), [])
        self.assertEqual(self.incidents(), ["fallback|dead"])


class Reminders(Base):
    def open_incident(self, at):
        self.rig.fail("collector", 5, at=at)
        self.step(at)
        self.assertEqual(len(self.alerts()), 1)

    def test_reminders_at_two_hours_then_every_eight(self):
        self.open_incident(NOON)                               # 15:00 ET
        self.step(NOON + 2 * HOUR - 1)
        self.assertEqual(self.alerts(), [])
        self.step(NOON + 2 * HOUR)                             # 17:00 ET
        got = self.alerts()
        self.assertEqual(len(got), 1)
        self.assertIn("STILL OPEN", got[0][1])
        self.step(NOON + 2 * HOUR + 1)
        self.assertEqual(self.alerts(), [], "one reminder per due time")
        self.step(NOON + 10 * HOUR - 1)                        # 01:00 ET minus a second
        self.assertEqual(self.alerts(), [])

    def test_quiet_hours_hold_reminders_until_seven(self):
        self.open_incident(NOON)
        self.step(NOON + 2 * HOUR)
        self.take()
        self.step(NOON + 10 * HOUR)                            # 01:00 ET: due, but quiet
        self.step(NOON + 14 * HOUR)                            # 05:00 ET
        self.assertEqual(self.alerts(), [])
        self.step(NOON + 16 * HOUR)                            # 07:00 ET
        self.assertEqual(len(self.alerts()), 1)
        self.step(NOON + 24 * HOUR - 1)                        # 14:59 ET: 8 h after 07:00 not yet
        self.assertEqual(self.alerts(), [])

    def test_quiet_hours_never_hold_the_first_alert(self):
        night = NOON + 12 * HOUR                               # 03:00 ET
        self.assertTrue(self.m.oc_quiet(night))
        self.open_incident(night)

    def test_quiet_window_edges(self):
        for hour, quiet in ((22, False), (23, True), (3, True), (6, True), (7, False), (15, False)):
            dt = NOON + (hour - 15) * HOUR                     # NOON is 15:00 ET
            self.assertEqual(self.m.oc_quiet(dt), quiet, "%02d:00 ET" % hour)

    def test_at_most_four_reminders_per_utc_day(self):
        now = calendar.timegm((2026, 12, 3, 16, 0, 0))         # 11:00 ET
        at = lambda h: calendar.timegm((2026, 12, 3, h, 0, 0))  # noqa: E731
        inc = {"alerted_at": now - 30 * HOUR, "reminders": [at(1), at(2), at(3)]}
        self.assertTrue(self.m.oc_remind_due(inc, now))
        inc["reminders"] = [at(1), at(2), at(3), at(7)]        # four today, the last 9 h ago
        self.assertFalse(self.m.oc_remind_due(inc, now))
        inc["reminders"] = [at(1) - 86400, at(2), at(3), at(7)]  # one of them was yesterday
        self.assertTrue(self.m.oc_remind_due(inc, now))

    def test_reminders_also_mention_the_cause_and_the_schedule(self):
        self.open_incident(NOON)
        self.step(NOON + 2 * HOUR)
        body = self.alerts()[0][2]
        self.assertIn("remind you every 8 h", body)


class RecoveryAndText(Base):
    def test_one_back_to_normal_line_and_the_incident_is_gone(self):
        self.rig.fail("collector", 5, at=NOON)
        self.step(NOON)
        self.take()
        self.rig.success("collector", at=NOON)
        self.step(NOON + MIN)
        got = self.alerts()
        self.assertEqual(len(got), 1)
        tag, title, body, closes = got[0]
        self.assertEqual(tag, "steward-health-collector-unit-failed")
        self.assertTrue(closes)
        self.assertIn("back to normal", body)
        self.assertEqual(self.incidents(), [])
        self.step(NOON + 2 * MIN)
        self.assertEqual(self.alerts(), [], "the line is sent once")

    def test_delivery_is_the_sink_on_both_channels_only(self):
        self.rig.fail("digest", 1, at=NOON)
        self.step(NOON)
        for call in self.sent:
            self.assertEqual(self.arg(call, "--channel"), "both")

    def test_refusal_table(self):
        cases = (
            ("cannot resolve the Hermes runtime: no file", "runtime",
             "the steward can't find Hermes's Python (usually right after a Hermes update)"),
            ("guard plugin does not load: x", "guard",
             "the steward's safety plugin won't load, so it refuses to run"),
            ("Hermes does not load the guard plugin: ToolRegistry.register() ...", "guard",
             "the steward's safety plugin won't load, so it refuses to run"),
            ("control/mode.json unreadable or malformed: [Errno 13]", "mode-file",
             "the steward can't read its on/off switch file"),
        )
        for reason, key, words in cases:
            self.assertEqual(self.m.oc_refusal(" " + reason), (key, words))
        key, words = self.m.oc_refusal(" " + "z" * 300)
        self.assertEqual((key, words), ("other", "z" * 120))
        self.assertEqual(self.m.OC_HUNG, "the steward's runs keep hanging until the 15-minute stop")

    def test_every_alert_says_what_since_when_cause_next_and_the_reminder(self):
        self.rig.journal("launcher", *[REFUSED % "cannot resolve the Hermes runtime: x"] * 5, at=NOON)
        self.step(NOON + 3 * MIN)
        body = self.alerts()[0][2]
        self.assertIn("The steward launcher has refused to start 5 checks in a row", body)
        self.assertIn("Since Dec 3 15:00 ET", body)                       # local time of the first refusal
        self.assertIn("Cause: the steward can't find Hermes's Python", body)
        self.assertIn("Next: ask default or sw-devops to check the steward launcher", body)
        self.assertIn("I'll remind you every 8 h until it's fixed", body)
        for bad in (r"\bt_[0-9a-f]{6,}", r"\bG-\d", r"\bADR\b", r"\brule \d", r"§"):
            self.assertIsNone(re.search(bad, body), "%s in %s" % (bad, body))


class AsTheCrontabRunsIt(unittest.TestCase):
    def test_one_alert_then_no_repeat_and_state_is_kept(self):
        rig = helpers.Rig()
        self.addCleanup(rig.close)
        rig.beat("collector")
        rig.beat("steward")
        rig.fail("collector", 5)
        self.assertEqual(rig.run().returncode, 0)
        sunk = [(r["tag"], r["channel"]) for r in rig.sink()]
        self.assertEqual(sunk, [("steward-health-collector-unit-failed", "both")])
        self.assertIn("collector|unit-failed", rig.state()["incidents"])
        rig.run()
        self.assertEqual(len(rig.sink()), 1)
        rig.success("collector")
        rig.run()
        self.assertEqual([r["close"] for r in rig.sink()], [False, True])


if __name__ == "__main__":
    unittest.main()
