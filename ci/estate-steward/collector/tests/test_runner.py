"""The one-minute run: isolation, time limits, self-reporting, the lock, direct mode."""
import json
import os
import subprocess
import sys
import time
import unittest

from helpers import Home

from steward_collector import common, runner

SCRIPT = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "collector.py")


class RunnerTest(Home):
    def setUp(self):
        super().setUp()
        self.env = dict(os.environ, HERMES_KANBAN_HOME=self.home)
        self.cfg_path = os.path.join(self.tmp, "collector.json")
        self.env["STEWARD_COLLECTOR_CONFIG"] = self.cfg_path
        self.hang = self.script("hang.sh", "#!/bin/sh\nsleep 30\n")
        os.chmod(self.hang, 0o755)
        self.write_cfg({"drift_sources": [{"name": "hang", "argv": [self.hang]}],
                        "check_timeouts": {"drift": 2}, "check_every_min": {},
                        "kanban_cmd": ["true"]})     # never reach for the real kanban command here

    def write_cfg(self, base=None, **kw):
        cfg = dict(json.loads(json.dumps(common.DEFAULT_CONFIG)), **(base or {}))
        cfg.update(kw)
        cfg.setdefault("drift_sources", [])
        common.write_json_atomic(self.cfg_path, cfg)

    def collector(self, *argv, **kw):
        env = dict(self.env, **(kw.pop("env", None) or {}))
        p = subprocess.run([sys.executable, SCRIPT] + list(argv), capture_output=True, text=True,
                           env=env, timeout=kw.get("timeout", 60))
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        return p

    def events(self):
        return common.read_jsonl(self.paths.events)

    def status(self):
        return common.read_json(self.paths.status)

    # -- the timer's interface
    def test_the_timer_interface(self):
        self.write_cfg(drift_sources=[], check_every_min={}, kanban_cmd=["true"])
        p = self.collector()                                       # the unit's ExecStart, quiet off
        self.assertIn("collector", p.stdout)
        self.assertTrue(os.path.exists(self.paths.heartbeat), p.stdout + p.stderr)
        with open(self.paths.heartbeat) as f:
            self.assertGreater(int(f.read().strip()), 1700000000)
        kinds = sorted(e["type"] for e in self.events())
        self.assertIn("hourly", kinds)
        p2 = self.collector("list")
        self.assertEqual(sorted(self.status()["checks_run"]), sorted(p2.stdout.split()))
        self.assertIn("recurring-misfire", p2.stdout)               # every check in the registry ran
        self.assertEqual(self.status()["failing"], [])
        for name, check in self.status()["checks"].items():
            self.assertEqual(check["status"], "ok", name)

    def test_a_hanging_check_is_killed_and_the_others_still_run(self):
        p = self.collector("--only", "drift,hourly", timeout=30)
        st = self.status()
        self.assertEqual(st["checks"]["drift"]["status"], "timeout")
        self.assertIn("2s time limit", st["checks"]["drift"]["detail"])
        self.assertLess(st["checks"]["drift"]["duration_s"], 8)
        self.assertEqual(st["checks"]["hourly"]["status"], "ok")          # the other check ran
        self.assertEqual([e["type"] for e in self.events()], ["alert", "hourly"])
        ev = [e for e in self.events() if e["type"] == "alert"][0]
        self.assertEqual((ev["source"], ev["check"], ev["status"], ev["label"]),
                         ("collector", "drift", "timeout", "normal"))
        self.assertIn("FAILING: drift (timeout)", p.stdout)      # the run line names the failing check
        self.assertIn("killed at its 2s time limit", self.events()[0]["detail"])
        lines = common.read_jsonl(self.paths.check_log)
        self.assertEqual([(l["check"], l["status"], l["consecutive"]) for l in lines], [("drift", "timeout", 1)])

    def test_a_failing_check_is_reported_once_an_hour(self):
        self.collector("--only", "drift,hourly", timeout=30)
        self.assertEqual(len([e for e in self.events() if e["type"] == "alert"]), 1)
        self.collector("--only", "drift,hourly", timeout=30)             # the next minute
        self.assertEqual(len([e for e in self.events() if e["type"] == "alert"]), 1)
        self.assertEqual(self.status()["checks"]["drift"]["consecutive_failures"], 2)
        # an ok check is not reported at all
        self.write_cfg(drift_sources=[], check_timeouts={"drift": 2}, check_every_min={})
        self.collector("--only", "drift", timeout=30)
        self.assertEqual(self.status()["failing"], [])

    def test_a_check_that_cannot_read_its_source_reports_a_problem(self):
        crash = self.script("bad.sh", "#!/bin/sh\necho 'cannot read the estate' >&2\nexit 1\n")
        os.chmod(crash, 0o755)
        self.write_cfg(drift_sources=[{"name": "unreadable", "argv": [crash]}], check_every_min={})
        self.collector("--only", "drift", timeout=30)
        st = self.status()["checks"]["drift"]
        self.assertEqual(st["status"], "problem")        # it ran; what it reads did not
        self.assertIn("unreadable: exit 1", st["detail"])
        self.assertEqual([e["type"] for e in self.events()], ["alert"])

    def test_a_check_problem_is_reported_without_stopping_the_run(self):
        bad = self.script("bad.sh", "#!/bin/sh\necho 'cannot reach the estate' >&2\nexit 3\n")
        os.chmod(bad, 0o755)
        self.write_cfg(drift_sources=[{"name": "estate-drift", "argv": [bad]}], check_every_min={})
        self.collector("--only", "drift,hourly", timeout=30)
        self.assertEqual(self.status()["checks"]["drift"]["status"], "problem")
        self.assertIn("estate-drift: exit 3", self.status()["checks"]["drift"]["detail"])
        self.assertEqual([e["type"] for e in self.events()], ["alert", "hourly"])

    def test_the_previous_run_holds_the_lock(self):
        with common.file_lock(os.path.join(self.paths.control, "collector.lock"), blocking=True) as held:
            self.assertTrue(held)
            p = self.collector()
        self.assertIn("skipped", p.stdout)
        self.assertEqual(self.status(), None)                           # nothing was written

    def test_direct_mode_sends_only_its_three_kinds(self):
        sink = os.path.join(self.tmp, "sent.txt")
        sender = self.script("sender.py", "import sys\nopen(%r,'a').write(sys.stdin.read())\n" % sink)
        self.card("software-co", "t_000000ee", "ready", age=7200, title="feed check")
        self.env["STEWARD_SENDER_CMD"] = "%s %s" % (sys.executable, sender)
        p = self.collector("direct-mode", "on", "--reason", "the steward box is down")
        self.assertIn('"direct_mode": true', p.stdout)
        self.collector("--only", "new-block", timeout=30)      # baseline the board cursor
        self.collector("--only", "card-idle,hourly", timeout=30)
        self.assertEqual(self.events(), [])                             # nothing queued
        # ADR 0025 A3: direct mode phones only alert, new-block and card-stall.
        # An idle card and the hourly beat never reach the phone.
        self.assertFalse(os.path.exists(sink))
        # a new block does phone
        self.card("software-co", "t_000000e1", "blocked", age=60, block_kind="needs_input",
                  title="stuck gate")
        self.event("software-co", "t_000000e1", "blocked",
                   payload={"reason": "need the key", "kind": "needs_input"})
        self.collector("--only", "new-block", timeout=30)
        with open(sink) as f:
            text = f.read()
        self.assertIn("the steward is down", text)
        self.assertIn("stuck gate", text)
        self.assertIn("software-co", text)
        # back to queueing: the next card's event goes to the queue, not to the phone
        self.collector("direct-mode", "off")
        self.card("software-co", "t_000000ef", "review", age=7200)
        self.collector("--only", "card-idle", timeout=30)
        # t_000000e1 (blocked, waiting on input) is idle too; what matters is that
        # both idle events were queued and never phoned.
        idle = [e for e in self.events() if e["type"] == "card-idle"]
        self.assertIn("t_000000ef", [e["card"] for e in idle])
        self.assertNotIn("direct_failed", idle[-1])
        with open(sink) as f:
            self.assertNotIn("feed check", f.read())
        # direct mode again, with a sender that fails: the event is queued, never lost
        del self.env["STEWARD_SENDER_CMD"]         # the config's sender is the one under test
        self.write_cfg(drift_sources=[], check_timeouts={"drift": 2}, check_every_min={},
                       kanban_cmd=["true"], sender_cmd=[sys.executable,
                                                        self.script("sender-fail.py",
                                                                    "import sys\nsys.exit(1)\n")])
        runner.set_direct_mode(self.paths, True, "still down")
        self.card("software-co", "t_000000e0", "blocked", age=60, block_kind="needs_input")
        self.event("software-co", "t_000000e0", "blocked", payload={"kind": "needs_input"})
        self.collector("--only", "new-block", timeout=30)
        queued = self.events()[-1]
        self.assertEqual((queued["card"], queued["direct_failed"]), ("t_000000e0", True))
        self.assertEqual([e["card"] for e in self.events()], ["t_000000e1", "t_000000ef", "t_000000e0"])
        self.assertIn("sender exit 1", self.status()["direct_error"])
        self.assertIn("direct-mode", [l["check"] for l in common.read_jsonl(self.paths.check_log)])

    def test_direct_mode_flag_file_and_env(self):
        os.environ.pop("STEWARD_DIRECT_MODE", None)
        self.assertFalse(runner.direct_mode(self.paths))
        runner.set_direct_mode(self.paths, True, "steward down")
        self.assertTrue(runner.direct_mode(self.paths))
        self.assertEqual(common.read_json(self.paths.direct_flag)["reason"], "steward down")
        runner.set_direct_mode(self.paths, False)
        self.assertFalse(runner.direct_mode(self.paths))
        os.environ["STEWARD_DIRECT_MODE"] = "1"          # the operator's other switch
        try:
            self.assertTrue(runner.direct_mode(self.paths))
        finally:
            del os.environ["STEWARD_DIRECT_MODE"]

    def test_the_loop_option(self):
        self.write_cfg(drift_sources=[], check_every_min={}, kanban_cmd=["true"])
        p = self.collector("--loop", "0.05", timeout=60)
        runs = [json.loads(ln) for ln in p.stdout.strip().splitlines() if ln.startswith("{")]
        self.assertGreaterEqual(len(runs), 2)
        self.assertTrue(all(r["events"] is not None for r in runs))
        self.assertTrue(all(r["skipped"] is None for r in runs))

    def test_no_kanban_home_is_a_refusal_not_a_crash(self):
        env = dict(os.environ)
        env.pop("HERMES_KANBAN_HOME", None)
        env.pop("STEWARD_COLLECTOR_CONFIG", None)
        p = subprocess.run([sys.executable, SCRIPT], capture_output=True, text=True, env=env)
        self.assertEqual(p.returncode, 1)
        self.assertIn("HERMES_KANBAN_HOME", p.stdout + p.stderr)

    def test_the_child_cannot_write_the_board_database(self):
        db = self.db("gaudi")
        self.card("gaudi", "t_000000f0", "ready", age=7200)
        with open(db, "rb") as f:
            before = f.read()
        self.collector("--only", "card-idle", timeout=30)
        with open(db, "rb") as f:
            self.assertEqual(f.read(), before)                          # read-only, byte for byte
        self.assertEqual([e["card"] for e in self.events()], ["t_000000f0"])
        self.assertFalse(os.path.exists(db + "-wal"))


if __name__ == "__main__":
    unittest.main()
