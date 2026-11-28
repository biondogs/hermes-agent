"""Review round 1, item 1 (card t_d674f83d) and the orchestrator ruling on it
(option A): at the limit the launcher stops the `hermes -z` client AND every
gateway process of the steward's own Hermes home (TERM, then KILL after a grace
period), holds the lock until none is left, and never touches any other gateway.

The stand-in below has the shape of the ruled run mode: the client (`-z`) starts a
daemon in its own session (argv `... gateway run`), the daemon does the turn's
work (one beat line every 0.1 s) and keeps a child of its own; the client only
watches. Killing the client alone leaves the turn running, as the review showed on
the twin with the real thing.
"""
import fcntl
import os
import signal
import subprocess
import sys
import threading
import time
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from helpers import RunnerCase, make_steward_home  # noqa: E402
import launcher as launcher_mod  # noqa: E402
import runner_common as rc  # noqa: E402

FAKE_HERMES = r'''
import os, signal, subprocess, sys, time
args = sys.argv[1:]
d = os.environ["FAKE_DIR"]
if args and args[0] == "gateway":
    if os.environ.get("FAKE_IGNORE_TERM"):
        signal.signal(signal.SIGTERM, signal.SIG_IGN)
    kid = subprocess.Popen(["sleep", "300"], start_new_session=True)
    with open(os.path.join(d, "daemon.pids"), "a") as fh:
        fh.write("%d %d\n" % (os.getpid(), kid.pid))
    while True:
        with open(os.path.join(d, "beat"), "a") as fh:
            fh.write("%d\n" % os.getpid())
        time.sleep(0.1)
with open(os.path.join(d, "client.marks"), "a") as fh:
    fh.write("start\n")
n = 0
try:
    with open(os.path.join(d, "daemon.pids")) as fh:
        n = len(fh.read().split())
except OSError:
    pass
subprocess.Popen([sys.executable, os.path.abspath(__file__), "gateway", "run"],
                 start_new_session=True, stdin=subprocess.DEVNULL,
                 stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
for _ in range(100):                      # wait until the daemon is up
    try:
        with open(os.path.join(d, "daemon.pids")) as fh:
            if len(fh.read().split()) > n:
                break
    except OSError:
        pass
    time.sleep(0.05)
if os.environ.get("FAKE_HANG"):
    time.sleep(120)
sys.exit(0)
'''


def alive(pid):
    """True while pid is a live process (a zombie counts as gone)."""
    try:
        with open("/proc/%d/stat" % pid) as fh:
            return fh.read().rsplit(")", 1)[1].split()[0] != "Z"
    except (OSError, IndexError):
        return False


class LimitStopsTheTurnTest(RunnerCase):
    def setUp(self):
        super().setUp()
        self.steward_home = os.path.join(self.tmp, "steward-home")
        make_steward_home(self.steward_home)
        self.fake_dir = os.path.join(self.tmp, "fake")
        os.makedirs(self.fake_dir)
        self.fake = os.path.join(self.fake_dir, "fake_hermes.py")
        with open(self.fake, "w") as fh:
            fh.write(FAKE_HERMES)
        self.decoys = []
        self._set_env({"STEWARD_HERMES_HOME": self.steward_home,
                       "STEWARD_HERMES_CMD": "%s %s" % (sys.executable, self.fake),
                       "STEWARD_RUN_LIMIT_S": "2", "STEWARD_RETRY_FIRST_S": "0",
                       "STEWARD_KILL_GRACE_S": "1", "FAKE_DIR": self.fake_dir,
                       "FAKE_HANG": "1"})
        os.environ.pop("FAKE_IGNORE_TERM", None)
        self.addCleanup(self._reap)

    def _set_env(self, patch):
        old = {k: os.environ.get(k) for k in patch}
        os.environ.update(patch)

        def restore():
            for k, v in old.items():
                if v is None:
                    os.environ.pop(k, None)
                else:
                    os.environ[k] = v
        self.addCleanup(restore)

    def _reap(self):
        for p in self.decoys:
            if p.poll() is None:
                p.kill()
            p.wait()
        for pids in self.daemons():
            for pid in pids:
                if alive(pid):
                    try:
                        os.kill(pid, signal.SIGKILL)
                    except OSError:
                        pass

    def daemons(self):
        """[(daemon pid, its child's pid)] in start order."""
        try:
            with open(os.path.join(self.fake_dir, "daemon.pids")) as fh:
                return [tuple(int(x) for x in l.split()) for l in fh.read().splitlines() if l]
        except OSError:
            return []

    def beats(self):
        try:
            with open(os.path.join(self.fake_dir, "beat")) as fh:
                return len(fh.read().splitlines())
        except OSError:
            return 0

    def event(self):
        with open(self.paths.events, "a") as fh:
            fh.write('{"id":"e","type":"alert"}\n')

    def tick(self):
        self.event()
        lc = launcher_mod.Launcher(self.paths, launcher_mod.load_config(), log=lambda *a: None)
        return lc.tick()

    def last_run(self):
        return rc.read_jsonl(self.paths.launcher_runs)[-1]

    def decoy(self, home, argv_tail):
        """A process that is NOT the steward home's gateway."""
        env = dict(os.environ)
        env["HERMES_HOME"] = home
        p = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(300)"] + argv_tail,
                             env=env, stdin=subprocess.DEVNULL)
        self.decoys.append(p)
        return p

    # -- the finding ---------------------------------------------------------
    def test_limit_stops_the_daemon_that_runs_the_turn_and_its_children(self):
        rc_code = self.tick()
        self.assertEqual(rc_code, 0)
        rec = self.last_run()
        self.assertEqual(rec["outcome"], "killed-at-limit")
        (daemon, kid), = self.daemons()
        self.assertFalse(alive(daemon), "the daemon that runs the turn is still alive")
        self.assertFalse(alive(kid), "the daemon's own child is still alive")
        before = self.beats()
        time.sleep(0.5)
        self.assertEqual(self.beats(), before, "the turn went on working after the limit")
        self.assertIn(daemon, rec["daemon_stopped"])
        self.assertEqual(rec["daemon_left"], [])
        self.assertTrue(os.path.exists(self.paths.heartbeat_steward))

    def test_a_daemon_that_ignores_term_is_killed(self):
        self._set_env({"FAKE_IGNORE_TERM": "1"})
        self.assertEqual(self.tick(), 0)
        (daemon, kid), = self.daemons()
        self.assertFalse(alive(daemon))
        self.assertFalse(alive(kid))
        self.assertEqual(self.last_run()["daemon_left"], [])

    def test_lock_is_held_until_the_daemon_is_gone(self):
        self._set_env({"FAKE_IGNORE_TERM": "1"})     # the stop takes a grace period
        seen = {"free_while_alive": 0, "samples_alive": 0}
        done = threading.Event()
        # the launcher's lock is in its own folder now (not under control/)
        launcher_mod.use_launcher_dir(self.paths, launcher_mod.load_config())
        os.makedirs(self.paths.launcher_dir, exist_ok=True)

        def watch():
            while not done.is_set():
                if not self.daemons():
                    # no daemon yet: the launcher may be taking the lock right now,
                    # and a probe at that instant would make it walk away
                    time.sleep(0.02)
                    continue
                with open(self.paths.launcher_lock, "a+") as fh:
                    try:
                        fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
                        free = True
                        fcntl.flock(fh, fcntl.LOCK_UN)
                    except OSError:
                        free = False
                # lock looked at first: a daemon alive now was alive then too
                up = [d for d, _ in self.daemons() if alive(d)]
                if up:
                    seen["samples_alive"] += 1
                    if free:
                        seen["free_while_alive"] += 1
                time.sleep(0.02)

        t = threading.Thread(target=watch, daemon=True)
        t.start()
        try:
            self.assertEqual(self.tick(), 0)
            time.sleep(0.5)                      # the lock is free again from here on
        finally:
            done.set()
            t.join(5)
        self.assertGreater(seen["samples_alive"], 10)
        self.assertEqual(seen["free_while_alive"], 0,
                         "the lock was free while the killed run's daemon was alive")

    def test_other_gateways_and_other_processes_are_never_touched(self):
        other = self.decoy(os.path.join(self.tmp, "estate-main-home"),
                           ["hermes_cli.main", "gateway", "run"])
        prefix = self.decoy(self.steward_home + "2", ["hermes_cli.main", "gateway", "run"])
        not_gateway = self.decoy(self.steward_home, ["hermes_cli.main", "chat"])
        self.assertEqual(self.tick(), 0)
        (daemon, _), = self.daemons()
        self.assertFalse(alive(daemon))
        self.assertIsNone(other.poll(), "a gateway of another Hermes home was stopped")
        self.assertIsNone(prefix.poll(), "a gateway of a home with a longer path was stopped")
        self.assertIsNone(not_gateway.poll(), "a process that is not a gateway was stopped")
        stopped = self.last_run()["daemon_stopped"]
        for p in (other, prefix, not_gateway):
            self.assertNotIn(p.pid, stopped)

    def test_the_next_run_starts_normally_with_a_fresh_daemon(self):
        self.assertEqual(self.tick(), 0)
        self._set_env({"FAKE_HANG": ""})
        self.assertEqual(self.tick(), 0)
        self.assertEqual(self.last_run()["outcome"], "ok")
        first, second = self.daemons()
        self.assertFalse(alive(first[0]))
        self.assertTrue(alive(second[0]), "the next run's own daemon is not running")

    def test_a_run_that_ends_by_itself_leaves_its_daemon_alone(self):
        """Control (passes before the fix too): only the limit stops the daemon;
        later runs attach to it (ruling t_b0a81554)."""
        self._set_env({"FAKE_HANG": ""})
        self.assertEqual(self.tick(), 0)
        rec = self.last_run()
        self.assertEqual(rec["outcome"], "ok")
        (daemon, _), = self.daemons()
        self.assertTrue(alive(daemon))
        self.assertNotIn("daemon_stopped", rec)

    def test_no_new_run_while_a_killed_runs_daemon_could_not_be_stopped(self):
        real = launcher_mod.stop_home_gateways
        calls = []

        def stuck(home, grace=5.0, settle_s=30.0):
            calls.append(home)
            return {"stopped": [], "left": [424242]}
        launcher_mod.stop_home_gateways = stuck
        self.addCleanup(setattr, launcher_mod, "stop_home_gateways", real)
        self.assertEqual(self.tick(), 1)
        rec = self.last_run()
        self.assertEqual(rec["outcome"], "killed-at-limit")
        self.assertEqual(rec["daemon_left"], [424242])
        marks = os.path.join(self.fake_dir, "client.marks")
        with open(marks) as fh:
            started = fh.read().count("start")
        # next minute: still not stopped -> refuses, nothing is started
        self.assertEqual(self.tick(), 1)
        rec = self.last_run()
        self.assertEqual(rec["outcome"], "refused")
        self.assertIn("424242", " ".join(rec["problems"]))
        with open(marks) as fh:
            self.assertEqual(fh.read().count("start"), started)
        # once nothing is left the same trigger gets its run
        launcher_mod.stop_home_gateways = real
        self._set_env({"FAKE_HANG": ""})
        self.assertEqual(self.tick(), 0)
        self.assertEqual(self.last_run()["outcome"], "ok")


if __name__ == "__main__":
    unittest.main()
