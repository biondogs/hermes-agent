"""Review round 2, item D and the two open questions, as ruled by the orchestrator
on 2026-11-27 (card t_d674f83d):

  1. After any run that does not end ``ok`` before its limit (failed, exit 3, the
     client killed from outside) the launcher stops every gateway process of the
     steward's own Hermes home exactly as at the limit, with the lock held. A run
     whose launcher ended without recording it did not end ok either: it is
     stopped at the next tick.
  2. The launcher runs under the steward's own account. The only file it writes
     under control/ is heartbeat-steward, which it is granted as a file (it is not
     given the folder). Its lock, state and run records are in its own folder.
  3. The heartbeat is refreshed after every run, failed ones included: it means
     "the launcher is alive". How runs end is read from the run records: a string
     of failed runs raises the collector's job-failed while the heartbeat is fresh.

The stand-in has the shape of the ruled run mode (as in test_review_r1_item1): the
client starts a daemon in its own session, the daemon does the turn's work (one
beat line every 0.1 s) and keeps a child; the client only watches.
"""
import fcntl
import glob
import json
import os
import signal
import stat
import subprocess
import sys
import threading
import time
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from helpers import RunnerCase, make_steward_home  # noqa: E402
import launcher as launcher_mod  # noqa: E402
import runner_common as rc  # noqa: E402

RUNNER = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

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
with open(os.path.join(d, "client.pids"), "a") as fh:
    fh.write("%d\n" % os.getpid())
if os.environ.get("FAKE_NO_DAEMON"):
    sys.exit(int(os.environ.get("FAKE_EXIT", "0")))
n = 0
try:
    with open(os.path.join(d, "daemon.pids")) as fh:
        n = len(fh.read().splitlines())
except OSError:
    pass
subprocess.Popen([sys.executable, os.path.abspath(__file__), "gateway", "run"],
                 start_new_session=True, stdin=subprocess.DEVNULL,
                 stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
for _ in range(100):                      # wait until the daemon is up
    try:
        with open(os.path.join(d, "daemon.pids")) as fh:
            if len(fh.read().splitlines()) > n:
                break
    except OSError:
        pass
    time.sleep(0.05)
if os.environ.get("FAKE_HANG"):
    time.sleep(120)
sys.exit(int(os.environ.get("FAKE_EXIT", "0")))
'''


def alive(pid):
    """True while pid is a live process (a zombie counts as gone)."""
    try:
        with open("/proc/%d/stat" % pid) as fh:
            return fh.read().rsplit(")", 1)[1].split()[0] != "Z"
    except (OSError, IndexError):
        return False


def launcher_files(paths):
    """The paths object with the launcher's own files resolved. (Before this round
    they were fixed attributes under control/; the tests then run against those.)"""
    if hasattr(launcher_mod, "use_launcher_dir"):
        launcher_mod.use_launcher_dir(paths, launcher_mod.load_config())
    return paths


def collector_hjob_failures(jobs_dir, now=None):
    """The collector's long-job reader, step for step (collector source_checks.
    _hjob_failures at 3f881adef7): <dir>/<owner>/<job>/exit, not older than a day,
    whose text is neither empty nor 0. Returns the keys it would report."""
    now = now or time.time()
    keys = []
    for path in glob.glob(os.path.join(jobs_dir, "*", "*", "exit")) if jobs_dir else []:
        try:
            if now - os.path.getmtime(path) > 86400:
                continue
            with open(path, encoding="utf-8", errors="replace") as fh:
                code = fh.read(32).strip()
        except OSError:
            continue
        if code in ("", "0"):
            continue
        keys.append("hjob:%s:%s" % (os.path.dirname(path), int(os.path.getmtime(path))))
    return sorted(keys)


class Case(RunnerCase):
    def setUp(self):
        super().setUp()
        self.steward_home = os.path.join(self.tmp, "steward-home")
        make_steward_home(self.steward_home)
        self.fake_dir = os.path.join(self.tmp, "fake")
        os.makedirs(self.fake_dir)
        self.fake = os.path.join(self.fake_dir, "fake_hermes.py")
        with open(self.fake, "w") as fh:
            fh.write(FAKE_HERMES)
        self.procs = []
        self._set_env({"STEWARD_HERMES_HOME": self.steward_home,
                       "STEWARD_HERMES_CMD": "%s %s" % (sys.executable, self.fake),
                       "STEWARD_RUN_LIMIT_S": "30", "STEWARD_RETRY_FIRST_S": "0",
                       "STEWARD_KILL_GRACE_S": "1", "FAKE_DIR": self.fake_dir})
        for k in ("FAKE_IGNORE_TERM", "FAKE_HANG", "FAKE_EXIT", "FAKE_NO_DAEMON"):
            self._set_env({k: ""})
        self.addCleanup(self._reap)

    def _set_env(self, patch):
        old = {k: os.environ.get(k) for k in patch}
        for k, v in patch.items():
            if v == "":
                os.environ.pop(k, None)
            else:
                os.environ[k] = v

        def restore():
            for k, v in old.items():
                if v is None:
                    os.environ.pop(k, None)
                else:
                    os.environ[k] = v
        self.addCleanup(restore)

    def _reap(self):
        for p in self.procs:
            if p.poll() is None:
                p.kill()
            p.wait()
        for pid in [p for pair in self.daemons() for p in pair] + self.clients():
            if alive(pid):
                try:
                    os.kill(pid, signal.SIGKILL)
                except OSError:
                    pass

    def _lines(self, name):
        try:
            with open(os.path.join(self.fake_dir, name)) as fh:
                return [l for l in fh.read().splitlines() if l]
        except OSError:
            return []

    def daemons(self):
        """[(daemon pid, its child's pid)] in start order."""
        return [tuple(int(x) for x in l.split()) for l in self._lines("daemon.pids")]

    def clients(self):
        return [int(l) for l in self._lines("client.pids")]

    def beats(self):
        return len(self._lines("beat"))

    def event(self):
        with open(self.paths.events, "a") as fh:
            fh.write('{"id":"e","type":"alert"}\n')

    def tick(self, event=True):
        if event:
            self.event()
        logs = []
        lc = launcher_mod.Launcher(self.paths, launcher_mod.load_config(), log=logs.append)
        return lc.tick(), logs

    def runs(self):
        return [r for r in rc.read_jsonl(launcher_files(self.paths).launcher_runs)
                if r.get("outcome") != "refused"]

    def state(self):
        return rc.read_json(launcher_files(self.paths).launcher_state, {})

    def assert_turn_stopped(self, daemon, kid):
        self.assertFalse(alive(daemon), "the daemon that runs the turn is still alive")
        self.assertFalse(alive(kid), "the daemon's own child is still alive")
        before = self.beats()
        time.sleep(0.5)
        self.assertEqual(self.beats(), before, "the turn went on working after the run ended")


# ------------------------------------------------------------------ ruling 1
class RunThatDoesNotEndOkTest(Case):
    def test_failed_run_stops_the_daemon_that_runs_the_turn(self):
        self._set_env({"FAKE_EXIT": "1"})
        code, logs = self.tick()
        self.assertEqual(code, 0, logs)
        rec = self.runs()[-1]
        self.assertEqual(rec["outcome"], "failed")
        (daemon, kid), = self.daemons()
        self.assert_turn_stopped(daemon, kid)
        self.assertIn(daemon, rec.get("daemon_stopped") or [])
        self.assertEqual(rec.get("daemon_left"), [])
        self.assertFalse(self.state().get("stop_pending"))
        self.assertEqual(self.state().get("vouched"), [])

    def test_approval_prompt_exit_stops_the_daemon(self):
        self._set_env({"FAKE_EXIT": "3"})          # "detached without cancelling"
        code, logs = self.tick()
        self.assertEqual(code, 0, logs)
        rec = self.runs()[-1]
        self.assertEqual(rec["outcome"], "failed-approval-prompt")
        (daemon, kid), = self.daemons()
        self.assert_turn_stopped(daemon, kid)
        self.assertIn(daemon, rec.get("daemon_stopped") or [])

    def test_client_killed_from_outside_stops_the_daemon(self):
        """The reviewer's phase F: the client is killed while the turn works on."""
        self._set_env({"FAKE_HANG": "1"})

        def kill_client():
            for _ in range(200):
                if self.daemons() and self.clients():
                    break
                time.sleep(0.05)
            time.sleep(0.3)
            os.kill(self.clients()[0], signal.SIGKILL)
        t = threading.Thread(target=kill_client, daemon=True)
        t.start()
        started = time.monotonic()
        code, logs = self.tick()
        t.join()
        self.assertLess(time.monotonic() - started, 20, "the run went to its limit")
        self.assertEqual(code, 0, logs)
        rec = self.runs()[-1]
        self.assertEqual((rec["outcome"], rec["exit"]), ("failed", -9))
        (daemon, kid), = self.daemons()
        self.assert_turn_stopped(daemon, kid)
        self.assertIn(daemon, rec.get("daemon_stopped") or [])

    def test_lock_is_held_until_the_daemon_of_a_failed_run_is_gone(self):
        self._set_env({"FAKE_EXIT": "1", "FAKE_IGNORE_TERM": "1"})   # the stop takes time
        lock_path = launcher_files(self.paths).launcher_lock
        os.makedirs(os.path.dirname(lock_path), exist_ok=True)
        seen = {"free_while_alive": 0, "samples_alive": 0}
        done = threading.Event()

        def watch():
            while not done.is_set():
                if not self.daemons():
                    # no daemon yet: the launcher may be taking the lock right now,
                    # and a probe at that instant would make it walk away
                    time.sleep(0.02)
                    continue
                with open(lock_path, "a+") as fh:
                    try:
                        fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
                        free = True
                        fcntl.flock(fh, fcntl.LOCK_UN)
                    except OSError:
                        free = False
                # lock looked at first: a daemon alive now was alive then too
                if [d for d, _ in self.daemons() if alive(d)]:
                    seen["samples_alive"] += 1
                    if free:
                        seen["free_while_alive"] += 1
                time.sleep(0.02)
        t = threading.Thread(target=watch, daemon=True)
        t.start()
        try:
            code, logs = self.tick()
        finally:
            done.set()
            t.join()
        self.assertEqual(code, 0, logs)
        self.assertGreater(seen["samples_alive"], 10)
        self.assertEqual(seen["free_while_alive"], 0,
                         "the lock was free while the failed run's turn was alive")
        (daemon, kid), = self.daemons()
        self.assertFalse(alive(daemon))

    def test_no_second_run_beside_the_turn_and_the_next_run_gets_a_fresh_daemon(self):
        self._set_env({"FAKE_EXIT": "1"})
        self.tick()
        (first, _), = self.daemons()
        self._set_env({"FAKE_EXIT": ""})
        code, logs = self.tick()
        self.assertEqual(code, 0, logs)
        self.assertEqual(self.runs()[-1]["outcome"], "ok")
        self.assertEqual(len(self.daemons()), 2, "the next run did not start its own daemon")
        self.assertFalse(alive(first), "the failed run's daemon lived beside the next run")
        self.assertTrue(alive(self.daemons()[1][0]))      # a run that ends ok keeps its daemon

    def test_a_daemon_that_cannot_be_stopped_blocks_the_next_run(self):
        self._set_env({"FAKE_EXIT": "1"})
        real = launcher_mod.stop_home_gateways
        launcher_mod.stop_home_gateways = \
            lambda *a, **k: {"stopped": [], "left": [4242], "unreadable": []}
        self.addCleanup(setattr, launcher_mod, "stop_home_gateways", real)
        code, logs = self.tick()
        self.assertEqual(code, 1, logs)
        self.assertEqual(self.runs()[-1].get("daemon_left"), [4242])
        self.assertTrue(self.state().get("stop_pending"))
        clients = len(self.clients())
        code, logs = self.tick()
        self.assertEqual(code, 1, logs)
        self.assertEqual(len(self.clients()), clients, "a run started beside what was left")

    def test_other_homes_are_never_touched_after_a_failed_run(self):
        self._set_env({"FAKE_EXIT": "1"})
        decoys = []
        for home, tail in ((os.path.join(self.tmp, "other-home"), ["hermes_cli.main", "gateway", "run"]),
                           (self.steward_home + "-2", ["hermes_cli.main", "gateway", "run"]),
                           (self.steward_home, ["hermes_cli.main", "chat"])):
            env = dict(os.environ)
            env["HERMES_HOME"] = home
            p = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(300)"] + tail,
                                 env=env, stdin=subprocess.DEVNULL)
            self.procs.append(p)
            decoys.append(p)
        time.sleep(0.3)
        self.tick()
        (daemon, _), = self.daemons()
        self.assertFalse(alive(daemon))
        for p in decoys:
            self.assertIsNone(p.poll(), "a process outside the steward home's gateways was stopped")

    def test_control_a_run_that_ends_ok_keeps_its_daemon(self):
        """Control (passes before the fix too)."""
        code, logs = self.tick()
        self.assertEqual(code, 0, logs)
        (daemon, _), = self.daemons()
        self.assertTrue(alive(daemon))
        self.assertNotIn("daemon_stopped", self.runs()[-1])


class LauncherThatDiedMidRunTest(Case):
    def test_run_left_by_a_dead_launcher_is_stopped_at_the_next_tick(self):
        self._set_env({"FAKE_HANG": "1"})
        self.event()
        p = subprocess.Popen([sys.executable, os.path.join(RUNNER, "launcher.py"), "tick"],
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        self.procs.append(p)
        for _ in range(400):
            if self.daemons() and self.clients():
                break
            time.sleep(0.05)
        (daemon, kid), = self.daemons()
        client = self.clients()[0]
        time.sleep(0.3)
        p.kill()                                   # the launcher itself dies
        p.wait()
        self.assertTrue(alive(client) and alive(daemon))      # the run goes on, lock free
        self._set_env({"FAKE_HANG": ""})
        code, logs = self.tick()
        self.assertEqual(len(self.clients()), 1, "a second run was started beside it: %s" % logs)
        self.assertEqual(code, 1, logs)
        self.assertFalse(alive(client), "the client of the unrecorded run is still alive")
        self.assert_turn_stopped(daemon, kid)
        rec = self.runs()[-1]
        self.assertEqual(rec["outcome"], "abandoned")
        self.assertIn(daemon, rec["daemon_stopped"])
        self.assertTrue(os.path.exists(self.paths.heartbeat_steward))
        # and the same trigger then gets a normal run
        code, logs = self.tick()
        self.assertEqual(code, 0, logs)
        self.assertEqual(self.runs()[-1]["outcome"], "ok")
        self.assertEqual(len(self.clients()), 2)


# ------------------------------------------------------------------ ruling 2
class OnlyTheHeartbeatUnderControlTest(Case):
    def control_listing(self):
        return sorted(os.listdir(self.paths.control))

    def test_the_launcher_adds_nothing_but_the_heartbeat_to_control(self):
        self.event()
        before = self.control_listing()
        self._set_env({"FAKE_NO_DAEMON": "1"})
        self.assertEqual(self.tick()[0], 0)                    # ok
        self._set_env({"FAKE_EXIT": "1"})
        self.assertEqual(self.tick()[0], 0)                    # failed
        self._set_env({"STEWARD_HERMES_CMD": "/nonexistent/hermes"})
        self.assertEqual(self.tick()[0], 1)                    # failed-to-launch
        os.unlink(os.path.join(self.steward_home, "config.yaml"))
        self.assertEqual(self.tick()[0], 2)                    # refused
        self.assertEqual(self.control_listing(), sorted(before + ["heartbeat-steward"]))
        outcomes = [r["outcome"] for r in rc.read_jsonl(launcher_files(self.paths).launcher_runs)]
        self.assertEqual(outcomes, ["ok", "failed", "failed-to-launch", "refused"])

    def test_its_own_files_are_in_its_own_folder(self):
        self._set_env({"FAKE_NO_DAEMON": "1"})
        self.tick()
        own = os.path.join(self.steward_home, "launcher")
        for name in ("launcher.lock", "launcher-state.json", "launcher-runs.jsonl"):
            self.assertTrue(os.path.isfile(os.path.join(own, name)), name)

    @unittest.skipIf(os.geteuid() == 0, "root is not stopped by folder bits")
    def test_runs_with_control_not_writable_and_the_heartbeat_granted(self):
        """The two-account layout seen from the launcher's side: it may not write
        the folder, it may write the one file."""
        hb = self.paths.heartbeat_steward
        with open(hb, "w") as fh:
            fh.write("1")
        os.chmod(hb, 0o664)
        inode = os.stat(hb).st_ino
        self.event()
        os.chmod(self.paths.control, 0o555)
        self.addCleanup(os.chmod, self.paths.control, 0o755)
        self._set_env({"FAKE_NO_DAEMON": "1", "FAKE_EXIT": "1"})
        t0 = int(time.time())
        code, logs = self.tick(event=False)                    # a failed run
        self.assertEqual(code, 0, logs)
        self.assertEqual(self.runs()[-1]["outcome"], "failed")
        with open(hb) as fh:
            self.assertGreaterEqual(int(fh.read().strip()), t0)
        self._set_env({"FAKE_EXIT": ""})
        t0 = int(time.time())
        code, logs = self.tick(event=False)                    # the same trigger, ok now
        self.assertEqual(code, 0, logs)
        self.assertEqual(self.runs()[-1]["outcome"], "ok")
        with open(hb) as fh:
            self.assertGreaterEqual(int(fh.read().strip()), t0)
        self.assertEqual(os.stat(hb).st_ino, inode)            # written in place
        self.assertEqual(stat.S_IMODE(os.stat(hb).st_mode), 0o664)

    @unittest.skipIf(os.geteuid() == 0, "root is not stopped by folder bits")
    def test_heartbeat_it_may_not_write_is_reported_not_raised(self):
        self.event()
        os.chmod(self.paths.control, 0o555)                    # and no heartbeat file granted
        self.addCleanup(os.chmod, self.paths.control, 0o755)
        self._set_env({"FAKE_NO_DAEMON": "1"})
        code, logs = self.tick(event=False)                    # must not raise
        self.assertEqual(code, 1, logs)
        self.assertIn("heartbeat-steward", " ".join(logs))
        self.assertEqual(self.runs()[-1]["outcome"], "ok")

    def test_heartbeat_keeps_the_collectors_bits_when_the_launcher_creates_it(self):
        old = os.umask(0o077)
        self.addCleanup(os.umask, old)
        self._set_env({"FAKE_NO_DAEMON": "1"})
        self.tick()
        self.assertEqual(stat.S_IMODE(os.stat(self.paths.heartbeat_steward).st_mode), 0o644)

    @unittest.skipIf(os.geteuid() == 0, "root is not stopped by folder bits")
    def test_status_from_an_account_that_may_not_write_the_launcher_folder(self):
        self._set_env({"FAKE_NO_DAEMON": "1"})
        self.tick()
        own = os.path.join(self.steward_home, "launcher")
        os.chmod(own, 0o555)
        self.addCleanup(os.chmod, own, 0o755)
        os.chmod(self.paths.control, 0o555)
        self.addCleanup(os.chmod, self.paths.control, 0o755)
        for argv in ([os.path.join(RUNNER, "steward-ctl"), "status"],
                     [os.path.join(RUNNER, "launcher.py"), "status"]):
            p = subprocess.run([sys.executable] + argv, capture_output=True, text=True)
            self.assertEqual(p.returncode, 0, p.stderr)
            out = json.loads(p.stdout)
            self.assertIs(out.get("run_active", out.get("lock_active")), False)
            self.assertEqual(out["last_runs"][-1]["outcome"], "ok")


# ------------------------------------------------------------------ ruling 3
class FailedRunsTest(Case):
    def setUp(self):
        super().setUp()
        self._set_env({"FAKE_NO_DAEMON": "1", "FAKE_EXIT": "1"})

    def jobs_dir(self):
        return getattr(launcher_files(self.paths), "launcher_jobs", None)

    def hb(self):
        with open(self.paths.heartbeat_steward) as fh:
            return int(fh.read().strip())

    def test_each_failed_run_leaves_a_record_the_collector_reads_and_a_fresh_heartbeat(self):
        for n in (1, 2, 3):
            t0 = int(time.time())
            code, logs = self.tick()
            self.assertEqual(code, 0, logs)
            self.assertEqual(self.runs()[-1]["outcome"], "failed")
            self.assertGreaterEqual(self.hb(), t0, "the heartbeat went stale on a failed run")
            self.assertEqual(len(collector_hjob_failures(self.jobs_dir())), n)

    def test_real_collector_raises_job_failed_for_a_string_of_failed_runs(self):
        src = os.environ.get("COLLECTOR_SRC") or os.path.join(os.path.dirname(RUNNER), "collector")
        if not os.path.isdir(os.path.join(src, "steward_collector")):
            self.skipTest("collector source not at hand (set COLLECTOR_SRC)")
        sys.path.insert(0, src)
        self.addCleanup(sys.path.remove, src)
        from steward_collector import common
        from steward_collector.checks import Ctx, source_checks
        cpaths = common.Paths(self.home)
        cfg = {"cron_dbs": [], "hjobs_dir": self.jobs_dir() or os.path.join(self.tmp, "none")}
        state = {}

        def collect():
            return source_checks.job_failed(Ctx(cpaths, cfg, time.time(), state))["events"]
        self._set_env({"FAKE_EXIT": ""})
        self.tick()                                    # one ok run
        self.assertEqual(collect(), [])                # (the collector's first pass primes)
        self.assertEqual(collect(), [], "a run that ended ok raised job-failed")
        self._set_env({"FAKE_EXIT": "1"})
        raised = []
        for _ in range(3):
            t0 = int(time.time())
            self.tick()
            raised += collect()
            self.assertGreaterEqual(self.hb(), t0)     # alive, and saying so
        self.assertEqual([e["type"] for e in raised], ["job-failed"] * 3)
        self.assertEqual(len({e["id"] for e in raised}), 3)
        self.assertTrue(all(e.get("source") == "long-job" for e in raised))
        self.assertIn("failed", raised[0].get("status", ""))
        self.assertEqual(collect(), [], "the same failed runs were raised twice")

    def test_every_ending_that_is_not_ok_gets_a_record(self):
        self._set_env({"FAKE_EXIT": "3"})
        self.tick()
        self._set_env({"FAKE_NO_DAEMON": "", "FAKE_EXIT": "", "FAKE_HANG": "1",
                       "STEWARD_RUN_LIMIT_S": "1"})
        self.tick()
        self._set_env({"STEWARD_HERMES_CMD": "/nonexistent/hermes"})
        self.assertEqual(self.tick()[0], 1)
        outcomes = [r["outcome"] for r in self.runs()]
        self.assertEqual(outcomes, ["failed-approval-prompt", "killed-at-limit", "failed-to-launch"])
        texts = []
        for key in collector_hjob_failures(self.jobs_dir()):
            with open(os.path.join(key.split(":")[1], "exit")) as fh:
                texts.append(fh.read().strip())
        self.assertEqual(sorted(texts), sorted(["3 failed-approval-prompt",
                                                "-15 killed-at-limit", "- failed-to-launch"]))

    def test_control_a_run_that_ends_ok_leaves_no_failed_run_record(self):
        """Control (passes before the fix too: nothing was written then)."""
        self._set_env({"FAKE_EXIT": ""})
        self.tick()
        self.assertEqual(collector_hjob_failures(self.jobs_dir()), [])

    def test_old_failed_run_records_are_removed(self):
        self.tick()
        (key,) = collector_hjob_failures(self.jobs_dir())
        old = key.split(":")[1]
        os.utime(old, (time.time() - 4 * 86400, time.time() - 4 * 86400))
        self.tick()
        self.assertFalse(os.path.exists(old))
        self.assertEqual(len(os.listdir(os.path.dirname(old))), 1)


if __name__ == "__main__":
    unittest.main()
