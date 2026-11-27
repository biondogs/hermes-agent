import json
import os
import stat
import sys
import time
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from helpers import RunnerCase  # noqa: E402
import launcher as launcher_mod  # noqa: E402
import runner_common as rc  # noqa: E402

STUB_OK = "#!/bin/sh\necho ran >> %s\nexit 0\n"
STUB_HANG = "#!/bin/sh\necho start >> %s\nsleep 60\necho end >> %s\nexit 0\n"
STUB_APPROVAL = "#!/bin/sh\necho ran >> %s\nexit 3\n"


class LauncherTest(RunnerCase):
    def setUp(self):
        super().setUp()
        self.marker = os.path.join(self.tmp, "marker")
        self.steward_home = os.path.join(self.tmp, "steward-home")
        self._make_guard_loaded()
        os.environ["STEWARD_HERMES_HOME"] = self.steward_home
        os.environ["STEWARD_RUN_LIMIT_S"] = "300"

    def _make_guard_loaded(self):
        plugin = os.path.join(self.steward_home, "plugins", "steward-tools")
        os.makedirs(plugin, exist_ok=True)
        for name in ("plugin.yaml", "steward_tools_guard.py"):
            with open(os.path.join(plugin, name), "w") as fh:
                fh.write("# stub guard file\n")
        with open(os.path.join(self.steward_home, "config.yaml"), "w") as fh:
            fh.write("model:\n  default: glm53\nplugins:\n  enabled:\n  - steward-tools\n")

    def _stub(self, name, template):
        path = os.path.join(self.tmp, name)
        with open(path, "w") as fh:
            fh.write(template % ((path + ".mark",) * template.count("%s")))
        os.chmod(path, os.stat(path).st_mode | stat.S_IEXEC)
        return path

    def cfg(self, cmd, limit=None):
        os.environ["STEWARD_HERMES_CMD"] = cmd
        if limit:
            os.environ["STEWARD_RUN_LIMIT_S"] = str(limit)
        cfg = launcher_mod.load_config()
        return cfg

    def _tick(self, cmd, limit=None):
        cfg = self.cfg(cmd, limit)
        lc = launcher_mod.Launcher(self.paths, cfg, log=lambda *a: None)
        return lc.tick(), lc

    # -- AC1: triggers -------------------------------------------------------
    def test_runs_when_events_waiting(self):
        stub = self._stub("ok.sh", STUB_OK)
        with open(self.paths.events, "a") as fh:
            fh.write('{"id":"e1","type":"new-block"}\n')
        rc_code, _ = self._tick("sh " + stub)
        self.assertEqual(rc_code, 0)
        runs = rc.read_jsonl(self.paths.launcher_runs)
        self.assertEqual(runs[-1]["outcome"], "ok")
        self.assertEqual(runs[-1]["reason"], "events-waiting")

    def test_runs_at_top_of_hour_then_idle(self):
        stub = self._stub("ok.sh", STUB_OK)
        rc_code, lc = self._tick("sh " + stub)
        self.assertEqual(rc_code, 0)
        self.assertEqual(lc.trigger_reason(), None)          # hour swept, no events
        with open(self.paths.events, "a") as fh:
            fh.write('{"id":"e2","type":"hourly"}\n')
        self.assertEqual(lc.trigger_reason(), "events-waiting")

    def test_heartbeat_written_after_every_run(self):
        stub = self._stub("ok.sh", STUB_OK)
        with open(self.paths.events, "a") as fh:
            fh.write("{}\n")
        self._tick("sh " + stub)
        with open(self.paths.heartbeat_steward) as fh:
            hb = fh.read().strip()
        self.assertTrue(hb.isdigit())
        self.assertLess(abs(int(time.time()) - int(hb)), 60)

    # -- AC1: refusals -------------------------------------------------------
    def test_refuses_when_guard_plugin_missing(self):
        os.remove(os.path.join(self.steward_home, "plugins", "steward-tools",
                               "steward_tools_guard.py"))
        stub = self._stub("ok.sh", STUB_OK)
        with open(self.paths.events, "a") as fh:
            fh.write("{}\n")
        rc_code, _ = self._tick("sh " + stub)
        self.assertEqual(rc_code, 2)
        runs = rc.read_jsonl(self.paths.launcher_runs)
        self.assertEqual(runs[-1]["outcome"], "refused")
        self.assertFalse(os.path.exists(stub + ".mark"))     # nothing was started
        self.assertFalse(os.path.exists(self.paths.heartbeat_steward))

    def test_refuses_when_guard_not_enabled_in_config(self):
        with open(os.path.join(self.steward_home, "config.yaml"), "w") as fh:
            fh.write("plugins:\n  enabled:\n  - hindsight\n")
        stub = self._stub("ok.sh", STUB_OK)
        with open(self.paths.events, "a") as fh:
            fh.write("{}\n")
        rc_code, _ = self._tick("sh " + stub)
        self.assertEqual(rc_code, 2)

    def test_refuses_when_mode_unreadable(self):
        with open(self.paths.mode, "w") as fh:
            fh.write("{not json")
        stub = self._stub("ok.sh", STUB_OK)
        with open(self.paths.events, "a") as fh:
            fh.write("{}\n")
        rc_code, _ = self._tick("sh " + stub)
        self.assertEqual(rc_code, 2)
        runs = rc.read_jsonl(self.paths.launcher_runs)
        self.assertTrue(any("mode.json" in p for p in runs[-1]["problems"]))

    # -- AC1: one run at a time (lock) ----------------------------------------
    def test_lock_blocks_second_run(self):
        stub = self._stub("ok.sh", STUB_OK)
        lock = launcher_mod.Lock(self.paths.launcher_lock)
        self.assertTrue(lock.try_acquire())
        with open(self.paths.events, "a") as fh:
            fh.write("{}\n")
        rc_code, _ = self._tick("sh " + stub)
        self.assertEqual(rc_code, 0)
        self.assertFalse(os.path.exists(stub + ".mark"))     # skipped, not started
        lock.release()

    # -- AC1 / 3.7: hung run killed at limit, lock released --------------------
    def test_hung_run_killed_at_limit_and_next_run_starts(self):
        hang = self._stub("hang.sh", STUB_HANG)
        ok = self._stub("ok.sh", STUB_OK)
        with open(self.paths.events, "a") as fh:
            fh.write("{}\n")
        t0 = time.monotonic()
        rc_code, _ = self._tick("sh " + hang, limit=2)
        elapsed = time.monotonic() - t0
        self.assertEqual(rc_code, 0)
        self.assertLess(elapsed, 25)
        runs = rc.read_jsonl(self.paths.launcher_runs)
        self.assertEqual(runs[-1]["outcome"], "killed-at-limit")
        self.assertTrue(runs[-1]["killed"])
        with open(hang + ".mark") as fh:
            marks = fh.read()
        self.assertIn("start", marks)
        self.assertNotIn("end", marks)                       # the process was stopped
        self.assertTrue(os.path.exists(self.paths.heartbeat_steward))
        # lock released: the next run starts normally
        with open(self.paths.events, "a") as fh:
            fh.write("{}\n")
        rc_code2, _ = self._tick("sh " + ok)
        self.assertEqual(rc_code2, 0)
        self.assertTrue(os.path.exists(ok + ".mark"))

    def test_approval_prompt_exit3_is_failed(self):
        stub = self._stub("ap.sh", STUB_APPROVAL)
        with open(self.paths.events, "a") as fh:
            fh.write("{}\n")
        self._tick("sh " + stub)
        runs = rc.read_jsonl(self.paths.launcher_runs)
        self.assertEqual(runs[-1]["outcome"], "failed-approval-prompt")
        self.assertEqual(runs[-1]["exit"], 3)
        # heartbeat still written after the (failed) run
        self.assertTrue(os.path.exists(self.paths.heartbeat_steward))

    def test_launch_env_sets_both_homes(self):
        """The child sees HERMES_HOME=steward home, HERMES_KANBAN_HOME=estate home."""
        probe = os.path.join(self.tmp, "env.sh")
        out = os.path.join(self.tmp, "env.txt")
        with open(probe, "w") as fh:
            fh.write("#!/bin/sh\nprintf '%%s\\n%%s\\n' \"$HERMES_HOME\" "
                     "\"$HERMES_KANBAN_HOME\" > %s\nexit 0\n" % out)
        os.chmod(probe, os.stat(probe).st_mode | stat.S_IEXEC)
        with open(self.paths.events, "a") as fh:
            fh.write("{}\n")
        self._tick("sh " + probe)
        with open(out) as fh:
            lines = fh.read().splitlines()
        self.assertEqual(lines[0], self.steward_home)        # steward's own home
        self.assertEqual(lines[1], self.home)                # estate home = state root


class CtlTest(RunnerCase):
    CTL = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                       "steward-ctl")

    def run_ctl(self, *args):
        import subprocess
        p = subprocess.run([sys.executable, self.CTL] + list(args),
                           capture_output=True, text=True, env=dict(os.environ))
        return p.returncode, p.stdout

    def test_pause_resume_status(self):
        rc_code, out = self.run_ctl("pause")
        self.assertEqual(rc_code, 0)
        mode = rc.read_mode(self.paths)
        self.assertTrue(mode["paused"])
        self.assertTrue(mode["updated_by"].startswith("steward-ctl"))
        rc_code, out = self.run_ctl("status")
        self.assertEqual(rc_code, 0)
        self.assertTrue(json.loads(out)["mode"]["paused"])
        rc_code, out = self.run_ctl("resume")
        self.assertEqual(rc_code, 0)
        self.assertFalse(rc.read_mode(self.paths)["paused"])

    def test_pause_visible_to_guard_reader(self):
        """steward-ctl pause writes the same file the guard reads: an update through
        ctl is seen by a mode reader within the same second (no Telegram involved)."""
        self.run_ctl("pause")
        mode = rc.read_mode(self.paths)
        self.assertTrue(mode["paused"])                      # effective read-only


if __name__ == "__main__":
    unittest.main()
