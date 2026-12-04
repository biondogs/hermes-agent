"""Review round 2 (card t_d674f83d, commit 4e98dff44b): one test class per finding.

  A  the launcher starts a run with no guard: (a) Hermes skips the plugin for a
     reason the launcher's own import does not see; (b) a gateway daemon of the
     steward home that the launcher did not start is reused
  B  a refused batch sets aside notices the server never refused
  C  control/mode.json and control/heartbeat-steward are written 0600
  E  `no <id>` for a notice that is not veto-able answers "vetoed"
  F  a reused notice id is dropped without a record
  G  one message that raises stops the listener for everything behind it
  H  the stop reports "none left" for gateway processes it cannot inspect, and a
     process group that cannot be signalled raises

Item D (a run that ends before the limit in any way but ok) needs an orchestrator
ruling and is not covered here.

Every test fails on the programs at 4e98dff44b unless its docstring says control.
Hermes itself is a stand-in here (helpers.FAKE_HERMES_PLUGINS); the real loader
is exercised on the twin (tests/twin).
"""
import json
import os
import signal
import stat
import subprocess
import sys
import time
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from helpers import (RunnerCase, collector_accepted_at, hermes_reports,  # noqa: E402
                     make_steward_home, utc)
from test_review_r1_item1 import FAKE_HERMES, alive  # noqa: E402
import launcher as launcher_mod  # noqa: E402
import listener as listener_mod  # noqa: E402
import runner_common as rc  # noqa: E402
import sender as sender_mod  # noqa: E402

RUNNER = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CTL = os.path.join(RUNNER, "steward-ctl")
NIGHT = "2026-11-27T07:00:00Z"     # 02:00 Eastern (quiet)
DAY = "2026-11-27T13:00:00Z"       # 08:00 Eastern
GOOD_ROW = {"name": "steward-tools", "enabled": True, "error": None, "hooks": 1,
            "hook_names": ["pre_tool_call"]}


class EnvMixin:
    def _set_env(self, patch):
        old = {k: os.environ.get(k) for k in patch}
        for k, v in patch.items():
            if v is None:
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


# ============================================================ A(a): ask Hermes
class HermesSaysTest(EnvMixin, RunnerCase):
    """The launcher's own import of the plugin succeeds in every test here; what
    differs is what Hermes reports for the home."""

    def setUp(self):
        super().setUp()
        self.steward_home = os.path.join(self.tmp, "steward-home")
        make_steward_home(self.steward_home)
        self.mark = os.path.join(self.tmp, "ran.mark")
        self.stub = os.path.join(self.tmp, "ok.sh")
        with open(self.stub, "w") as fh:
            fh.write("#!/bin/sh\nif [ \"$1\" = \"--print-runtime-command\" ]; then exit 1; fi\necho ran >> %s\nexit 0\n" % self.mark)
        os.chmod(self.stub, os.stat(self.stub).st_mode | stat.S_IEXEC)
        self._set_env({"STEWARD_HERMES_HOME": self.steward_home, "STEWARD_RUN_LIMIT_S": "60",
                       "STEWARD_RETRY_FIRST_S": "0", "STEWARD_HERMES_CMD": "sh " + self.stub})
        with open(self.paths.events, "a") as fh:
            fh.write('{"id":"e1","type":"alert"}\n')

    def tick(self):
        logs = []
        lc = launcher_mod.Launcher(self.paths, launcher_mod.load_config(), log=logs.append)
        return lc.tick(), logs

    def runs(self):
        return rc.read_jsonl(self.paths.launcher_runs)

    def assert_refused(self, needle):
        code, logs = self.tick()
        self.assertEqual(code, 2, logs)
        self.assertFalse(os.path.exists(self.mark), "a run was started")
        self.assertEqual(self.runs()[-1]["outcome"], "refused")
        self.assertIn(needle, " | ".join(self.runs()[-1]["problems"]))
        self.assertFalse(os.path.exists(self.paths.heartbeat_steward))

    def test_refuses_when_hermes_does_not_find_the_plugin(self):
        """The review's case: plugin.yaml is not valid YAML, Hermes skips the
        plugin, the plugin's Python still imports."""
        with open(os.path.join(self.steward_home, "plugins", "steward-tools",
                               "plugin.yaml"), "a") as fh:
            fh.write("\n: : [unclosed\n\t- x: {\n")
        hermes_reports(self.steward_home, rows=[{"name": "another-plugin", "enabled": True,
                                                 "error": None, "hooks": 2,
                                                 "hook_names": ["pre_tool_call"]}])
        self.assert_refused("Hermes does not load the guard plugin")

    def test_refuses_when_hermes_reports_an_error_for_the_plugin(self):
        hermes_reports(self.steward_home, rows=[dict(GOOD_ROW, enabled=False, hooks=0,
                                                     hook_names=[],
                                                     error="register() raised ValueError")])
        self.assert_refused("register() raised ValueError")

    def test_refuses_when_hermes_reports_it_not_enabled(self):
        hermes_reports(self.steward_home, rows=[dict(GOOD_ROW, enabled=False)])
        self.assert_refused("not enabled")

    def test_refuses_when_hermes_loaded_it_without_the_guard_hook(self):
        hermes_reports(self.steward_home, rows=[dict(GOOD_ROW, hooks=1,
                                                     hook_names=["post_tool_call"])])
        self.assert_refused("registers no pre_tool_call hook")

    def test_refuses_when_hermes_cannot_be_asked(self):
        hermes_reports(self.steward_home, raises="plugin registry is broken")
        self.assert_refused("cannot ask Hermes")

    def test_refuses_when_no_interpreter_is_known_for_the_command(self):
        self._set_env({"STEWARD_PREFLIGHT_PYTHON": None})       # command is `sh <stub>`
        self.assert_refused("cannot resolve the Hermes runtime")

    def test_interpreter_is_read_from_the_hermes_script(self):
        script = os.path.join(self.tmp, "hermes")
        with open(script, "w") as fh:
            fh.write("#!%s\nimport sys\nsys.exit(0)\n" % sys.executable)
        os.chmod(script, 0o755)
        self.assertEqual(launcher_mod.hermes_python({"hermes_cmd": [script]}), sys.executable)
        self.assertEqual(launcher_mod.hermes_python(
            {"hermes_cmd": ["/usr/bin/python3", "-m", "hermes_cli.main"]}), "/usr/bin/python3")
        self.assertIsNone(launcher_mod.hermes_python({"hermes_cmd": ["sh", script]}))

    def test_starts_when_hermes_reports_the_guard_loaded(self):
        """Control."""
        code, logs = self.tick()
        self.assertEqual(code, 0, logs)
        self.assertTrue(os.path.exists(self.mark))
        self.assertEqual(self.runs()[-1]["outcome"], "ok")


# ============================================================ A(b): the daemon
class DaemonTheLauncherCannotVouchForTest(EnvMixin, RunnerCase):
    """Stand-in with the shape of the ruled run mode (see test_review_r1_item1):
    the client starts a gateway daemon of the steward home in its own session."""

    def setUp(self):
        super().setUp()
        self.steward_home = os.path.join(self.tmp, "steward-home")
        make_steward_home(self.steward_home)
        self.fake_dir = os.path.join(self.tmp, "fake")
        os.makedirs(self.fake_dir)
        self.fake = os.path.join(self.fake_dir, "fake_hermes.py")
        with open(self.fake, "w") as fh:
            fh.write(FAKE_HERMES)
        self.strays = []
        self._set_env({"STEWARD_HERMES_HOME": self.steward_home,
                       "STEWARD_HERMES_CMD": "%s %s" % (sys.executable, self.fake),
                       "STEWARD_RUN_LIMIT_S": "20", "STEWARD_RETRY_FIRST_S": "0",
                       "STEWARD_KILL_GRACE_S": "1", "FAKE_DIR": self.fake_dir,
                       "FAKE_HANG": None, "FAKE_IGNORE_TERM": None})
        self.addCleanup(self._reap)

    def _reap(self):
        for p in self.strays:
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
        try:
            with open(os.path.join(self.fake_dir, "daemon.pids")) as fh:
                return [tuple(int(x) for x in l.split()) for l in fh.read().splitlines() if l]
        except OSError:
            return []

    def client_starts(self):
        try:
            with open(os.path.join(self.fake_dir, "client.marks")) as fh:
                return fh.read().count("start")
        except OSError:
            return 0

    def tick(self):
        with open(self.paths.events, "a") as fh:
            fh.write('{"id":"e","type":"alert"}\n')
        logs = []
        lc = launcher_mod.Launcher(self.paths, launcher_mod.load_config(), log=logs.append)
        return lc.tick(), logs

    def last_run(self):
        return rc.read_jsonl(self.paths.launcher_runs)[-1]

    def stray_daemon(self):
        """A gateway daemon of the steward home started by someone else (a direct
        `hermes -z`, say, while the plugin was not enabled)."""
        env = dict(os.environ)
        env["HERMES_HOME"] = self.steward_home
        p = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(300)",
                              "hermes_cli.main", "gateway", "run"],
                             env=env, stdin=subprocess.DEVNULL)
        self.strays.append(p)
        for _ in range(100):
            if launcher_mod.home_gateway_tree(os.path.realpath(self.steward_home))[0]:
                break
            time.sleep(0.05)
        return p

    def test_refuses_while_a_daemon_it_did_not_start_is_up(self):
        stray = self.stray_daemon()
        code, logs = self.tick()
        self.assertEqual(code, 2, logs)
        self.assertEqual(self.client_starts(), 0, "a run was started beside the daemon")
        rec = self.last_run()
        self.assertEqual(rec["outcome"], "refused")
        self.assertIn("did not start (pid %d)" % stray.pid, " | ".join(rec["problems"]))
        self.assertIsNone(stray.poll(), "the launcher stopped a daemon outside the limit")
        self.assertFalse(os.path.exists(self.paths.heartbeat_steward))
        # once that daemon is gone the same trigger gets its run
        stray.kill()
        stray.wait()
        code, logs = self.tick()
        self.assertEqual(code, 0, logs)
        self.assertEqual(self.last_run()["outcome"], "ok")
        self.assertEqual(self.client_starts(), 1)

    def test_later_runs_use_the_daemon_its_own_run_started(self):
        """Control for the rule: a daemon started by one of the launcher's own runs
        is vouched for, and the next run starts with it up."""
        code, logs = self.tick()
        self.assertEqual(code, 0, logs)
        (daemon, _), = self.daemons()
        self.assertTrue(alive(daemon))
        vouched = launcher_mod.Launcher(self.paths, launcher_mod.load_config()).vouched()
        self.assertIn(daemon, [k[0] for k in vouched])
        code, logs = self.tick()
        self.assertEqual(code, 0, logs)
        self.assertEqual(self.last_run()["outcome"], "ok")
        self.assertEqual(self.client_starts(), 2)

    def test_refuses_when_the_guard_files_changed_since_its_daemon_started(self):
        self.assertEqual(self.tick()[0], 0)
        (daemon, _), = self.daemons()
        with open(os.path.join(self.steward_home, "plugins", "steward-tools",
                               "steward_tools_guard.py"), "a") as fh:
            fh.write("# a newer guard the running daemon has not loaded\n")
        code, logs = self.tick()
        self.assertEqual(code, 2, logs)
        self.assertEqual(self.client_starts(), 1)
        self.assertIn("changed since", " | ".join(self.last_run()["problems"]))
        self.assertTrue(alive(daemon))

    def test_refuses_when_the_plugins_settings_changed_since_its_daemon_started(self):
        self.assertEqual(self.tick()[0], 0)
        with open(os.path.join(self.steward_home, "config.yaml"), "w") as fh:
            fh.write("model:\n  default: glm53\nplugins:\n  enabled:\n  - steward-tools\n"
                     "  - another-plugin\n")
        code, logs = self.tick()
        self.assertEqual(code, 2, logs)
        self.assertIn("changed since", " | ".join(self.last_run()["problems"]))

    def test_other_config_changes_do_not_unvouch_the_daemon(self):
        """Control: Hermes rewrites other parts of config.yaml; only the plugins
        lists and the plugin's files count."""
        self.assertEqual(self.tick()[0], 0)
        with open(os.path.join(self.steward_home, "config.yaml"), "a") as fh:
            fh.write("display:\n  compact: true\n")
        code, logs = self.tick()
        self.assertEqual(code, 0, logs)


# ============================================================ B, F: sender
class SenderR2Test(RunnerCase):
    def sender(self):
        return sender_mod.Sender(self.paths)

    def rejected_files(self):
        d = os.path.join(self.paths.notify, "rejected")
        return sorted(os.listdir(d)) if os.path.isdir(d) else []

    def test_interrupted_resend_of_a_refused_batch_loses_nothing(self):
        """The review's sequence: four veto notices, the server refuses one (400)
        and goes down after the second request."""
        self.tg.poison = ["POISON"]
        self.queue_notice("sv-a", "veto", "first change")
        self.queue_notice("sv-b", "veto", "second change")
        self.queue_notice("sv-c", "veto", "POISON third change")
        self.queue_notice("sv-d", "veto", "fourth change")
        self.tg.down_after = 2
        s = self.sender()
        out1 = s.sweep(now_utc=utc(DAY))
        self.assertEqual(out1["sent"], ["sv-a"])
        self.assertEqual(out1["rejected"], [])
        batch = [r for r in self.sender_records() if len(r.get("ids") or []) == 4][-1]
        self.assertTrue(batch.get("error"))
        self.assertFalse(batch.get("set_aside"), "a refused batch set its notices aside")
        # the server is healthy again
        self.tg.down_after, self.tg.failing = None, False
        out2 = s.sweep(now_utc=utc(DAY))
        self.assertEqual(sorted(out2["sent"]), ["sv-b", "sv-d"])
        self.assertEqual(out2["rejected"], ["sv-c"])
        self.assertEqual(self.rejected_files(), ["sv-c.json"])
        phone = "\n".join(self.tg.texts())
        for nid in ("sv-a", "sv-b", "sv-d"):
            self.assertEqual(phone.count(nid + ":"), 1, "%s not sent exactly once" % nid)
            self.assertIsNotNone(collector_accepted_at(self.paths.sender, nid))
        self.assertIsNone(collector_accepted_at(self.paths.sender, "sv-c"))
        out3 = s.sweep(now_utc=utc(DAY))                        # nothing left, nothing again
        self.assertEqual((out3["sent"], out3["rejected"], out3["failed"]), ([], [], []))

    def test_set_aside_record_of_a_batch_from_the_old_program_sets_nothing_aside(self):
        """A record the program at 4e98dff44b wrote (every id of a refused batch,
        set_aside true) must not make the next sweep file those notices away."""
        self.queue_notice("sv-1", "veto", "one")
        self.queue_notice("sv-2", "veto", "two")
        rc.append_jsonl(self.paths.sender, {"id": "msg-old", "kind": "veto",
                                            "ids": ["sv-1", "sv-2"], "set_aside": True,
                                            "error": "telegram sendMessage: HTTP 400",
                                            "at": "2026-11-27T12:00:00Z"})
        out = self.sender().sweep(now_utc=utc(DAY))
        self.assertEqual(sorted(out["sent"]), ["sv-1", "sv-2"])
        self.assertEqual(self.rejected_files(), [])

    def test_a_reused_notice_id_is_recorded_and_set_aside_not_dropped(self):
        self.queue_notice("dg-1", "digest", "yesterday's digest")
        s = self.sender()
        self.assertEqual(s.sweep(now_utc=utc(DAY))["sent"], ["dg-1"])
        self.queue_notice("dg-1", "digest", "a different text under the same id")
        out = s.sweep(now_utc=utc(DAY))
        self.assertEqual(out["sent"], [])
        self.assertEqual(out.get("duplicate"), ["dg-1"])
        self.assertEqual(len(self.tg.texts()), 1)
        rec = self.sender_records()[-1]
        self.assertEqual(rec.get("ids"), ["dg-1"])
        self.assertTrue(rec.get("duplicate_id") and rec.get("error"))
        self.assertNotIn("accepted_at", rec)
        self.assertEqual(self.rejected_files(), ["dg-1.json"])
        self.assertFalse(os.path.exists(os.path.join(self.paths.notify, "dg-1.json")))

    def test_a_held_send_that_reuses_an_id_is_recorded(self):
        """The review's N9 through the command line."""
        self.queue_notice("al-9", "alert", "the first alert")
        self.assertEqual(self.sender().sweep(now_utc=utc(DAY))["sent"], ["al-9"])
        p = subprocess.run([sys.executable, os.path.join(RUNNER, "sender.py"), "send",
                            "--kind", "alert", "--id", "al-9", "--now", NIGHT],
                           input="another alert under the same id", capture_output=True,
                           text=True, env=dict(os.environ))
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn("held", p.stdout)
        out = self.sender().sweep(now_utc=utc(DAY))
        self.assertEqual(out.get("duplicate"), ["al-9"])
        self.assertTrue(self.sender_records()[-1].get("duplicate_id"))
        self.assertEqual(self.rejected_files(), ["al-9.json"])

    def test_the_leftover_file_of_a_sent_notice_is_filed_without_a_record(self):
        """Control: the same notice (same text) still in the queue after it went
        out is the failed-move case, not a reused id."""
        self.queue_notice("sv-7", "veto", "same text")
        s = self.sender()
        self.assertEqual(s.sweep(now_utc=utc(DAY))["sent"], ["sv-7"])
        n = len(self.sender_records())
        self.queue_notice("sv-7", "veto", "same text")
        out = s.sweep(now_utc=utc(DAY))
        self.assertEqual((out["sent"], out.get("duplicate", [])), ([], []))
        self.assertEqual(len(self.sender_records()), n)
        self.assertEqual(len(self.tg.texts()), 1)


# ============================================================ C: file bits
class ControlFileBitsTest(RunnerCase):
    """The collector writes control/mode.json 0644 (common.write_json_atomic); the
    guard, running as another account in the approved layout, reads it."""

    def setUp(self):
        super().setUp()
        old = os.umask(0o077)                 # the strictest umask a service may have
        self.addCleanup(os.umask, old)
        os.chmod(self.paths.mode, 0o644)      # as the collector leaves it

    def bits(self, path):
        return stat.S_IMODE(os.stat(path).st_mode)

    def test_pause_resume_promote_keep_the_collectors_bits(self):
        rc.set_pause(self.paths, "test")
        self.assertEqual(self.bits(self.paths.mode), 0o644, "after pause")
        rc.clear_pause(self.paths, "test")
        self.assertEqual(self.bits(self.paths.mode), 0o644, "after resume")
        raw = json.load(open(self.paths.mode))
        raw.update({"mode": "propose-only",
                    "demoted": {"reason": "r", "at": "2026-11-27T00:00:00Z",
                                "prior_mode": "active"}})
        with open(self.paths.mode, "w") as fh:
            json.dump(raw, fh)
        os.chmod(self.paths.mode, 0o644)
        _, lifted = rc.promote(self.paths, "test")
        self.assertTrue(lifted)
        self.assertEqual(self.bits(self.paths.mode), 0o644, "after promote")

    def test_listener_and_ctl_keep_the_bits(self):
        self.tg.inject("steward pause")
        listener_mod.Listener(self.paths).poll_once()
        self.assertTrue(json.load(open(self.paths.mode))["paused"])
        self.assertEqual(self.bits(self.paths.mode), 0o644, "after 'steward pause'")
        p = subprocess.run([sys.executable, CTL, "resume"], capture_output=True, text=True,
                           env=dict(os.environ))
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual(self.bits(self.paths.mode), 0o644, "after steward-ctl resume")

    def test_failsafe_pause_on_a_missing_file_is_readable_too(self):
        os.unlink(self.paths.mode)
        rc.set_pause(self.paths, "test")
        self.assertEqual(self.bits(self.paths.mode), 0o644)

    def test_heartbeat_steward_bits(self):
        rc.write_heartbeat(self.paths.heartbeat_steward)
        self.assertEqual(self.bits(self.paths.heartbeat_steward), 0o644)


# ============================================================ E, G: listener
class ListenerR2Test(RunnerCase):
    def listener(self):
        return listener_mod.Listener(self.paths)

    def say(self, text):
        self.tg.inject(text)
        self.listener().poll_once()
        return self.tg.texts()[-1]

    def sweep(self):
        return sender_mod.Sender(self.paths).sweep(now_utc=utc(DAY))

    def test_no_for_a_notice_that_is_not_vetoable_does_not_say_vetoed(self):
        self.queue_notice("rp-7", "repair", "restarted the exporter")
        self.queue_notice("sv-1", "veto", "a waiting change")
        self.assertEqual(sorted(self.sweep()["sent"]), ["rp-7", "sv-1"])
        reply = self.say("no rp-7")
        self.assertNotIn("vetoed", reply)
        self.assertIn("not a veto item", reply)
        self.assertIn("nothing was stopped", reply)
        self.assertIn("vetoed sv-1", self.say("no sv-1"))          # control

    def test_own_message_vetoable_notice_is_still_a_veto_item(self):
        """Control for the new key: an unstick notice marked veto goes out in its
        own message and can be vetoed."""
        rc.atomic_write(os.path.join(self.paths.notify, "us-3.json"),
                        json.dumps({"id": "us-3", "kind": "unstick", "veto": True,
                                    "text": "re-run the failed job", "at": rc.now_iso()}))
        self.assertEqual(self.sweep()["sent"], ["us-3"])
        self.assertIn("vetoed us-3", self.say("no us-3"))

    def test_a_line_that_is_not_an_object_does_not_stop_the_listener(self):
        """The review's N10."""
        self.queue_notice("sv-1", "veto", "a waiting change")
        self.sweep()
        with open(self.paths.sender, "a") as fh:
            fh.write('[1, 2, 3]\n"text"\n42\n')
        self.tg.inject("no sv-1")
        self.tg.inject("steward pause")
        handled = self.listener().poll_once()
        self.assertEqual(handled, 2)
        self.assertTrue(json.load(open(self.paths.mode))["paused"])
        self.assertTrue(any("vetoed sv-1" in t for t in self.tg.texts()))

    def test_a_message_that_raises_is_answered_and_the_next_one_is_handled(self):
        lst = self.listener()

        def boom(typed):
            raise RuntimeError("secret-looking detail that must not be echoed")
        lst._veto = boom
        first = self.tg.inject("no sv-1")
        last = self.tg.inject("steward pause")
        handled = lst.poll_once()                      # must not raise
        self.assertEqual(handled, 2)
        self.assertTrue(json.load(open(self.paths.mode))["paused"], "the pause was lost")
        texts = self.tg.texts()
        self.assertTrue(any("could not be handled" in t for t in texts), texts)
        self.assertFalse(any("secret-looking" in t for t in texts))
        self.assertGreater(last, first)
        self.assertEqual(lst._offset(), last)
        self.assertEqual(lst.poll_once(), 0, "a handled message was read again")


# ============================================================ H: the stop's report
class StopReportTest(EnvMixin, RunnerCase):
    def setUp(self):
        super().setUp()
        self.steward_home = os.path.join(self.tmp, "steward-home")
        make_steward_home(self.steward_home)
        self.procs = []
        self.addCleanup(self._reap)

    def _reap(self):
        for p in self.procs:
            if p.poll() is None:
                p.kill()
            p.wait()

    def gateway(self, home):
        env = dict(os.environ)
        env["HERMES_HOME"] = home
        p = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(300)",
                              "hermes_cli.main", "gateway", "run"],
                             env=env, stdin=subprocess.DEVNULL)
        self.procs.append(p)
        time.sleep(0.3)
        return p

    def test_gateway_it_cannot_inspect_is_reported_not_counted_as_gone(self):
        other = self.gateway(self.steward_home)
        real = launcher_mod._environ_home

        def as_another_account(pid):                 # /proc/<pid>/environ: EACCES
            return (None, False) if pid == other.pid else real(pid)
        launcher_mod._environ_home = as_another_account
        self.addCleanup(setattr, launcher_mod, "_environ_home", real)
        out = launcher_mod.stop_home_gateways(self.steward_home, grace=0.5, settle_s=2)
        self.assertEqual(out["stopped"], [])
        self.assertEqual(out["left"], [])
        self.assertIn(other.pid, out["unreadable"])
        self.assertIsNone(other.poll(), "a process it could not inspect was signalled")

    def test_killed_run_record_names_the_processes_it_could_not_inspect(self):
        other = self.gateway(self.steward_home)
        real = launcher_mod._environ_home
        launcher_mod._environ_home = \
            lambda pid: (None, False) if pid == other.pid else real(pid)
        self.addCleanup(setattr, launcher_mod, "_environ_home", real)
        hang = os.path.join(self.tmp, "hang.sh")
        with open(hang, "w") as fh:
            fh.write("#!/bin/sh\nsleep 60\n")
        self._set_env({"STEWARD_HERMES_HOME": self.steward_home, "STEWARD_RUN_LIMIT_S": "1",
                       "STEWARD_RETRY_FIRST_S": "0", "STEWARD_KILL_GRACE_S": "1",
                       "STEWARD_HERMES_CMD": "sh " + hang})
        with open(self.paths.events, "a") as fh:
            fh.write('{"id":"e1","type":"alert"}\n')
        logs = []
        code = launcher_mod.Launcher(self.paths, launcher_mod.load_config(),
                                     log=logs.append).tick()
        rec = rc.read_jsonl(self.paths.launcher_runs)[-1]
        self.assertEqual(rec["outcome"], "killed-at-limit")
        self.assertIn(other.pid, rec.get("daemon_unreadable") or [])
        self.assertEqual(code, 1, logs)
        self.assertIn("could not be inspected", " ".join(logs))

    def test_a_group_that_cannot_be_signalled_does_not_raise(self):
        hang = os.path.join(self.tmp, "hang.sh")
        with open(hang, "w") as fh:
            fh.write("#!/bin/sh\nexec sleep 60\n")
        self._set_env({"STEWARD_HERMES_HOME": self.steward_home, "STEWARD_RUN_LIMIT_S": "1",
                       "STEWARD_RETRY_FIRST_S": "0", "STEWARD_KILL_GRACE_S": "1",
                       "STEWARD_HERMES_CMD": "sh " + hang})
        with open(self.paths.events, "a") as fh:
            fh.write('{"id":"e1","type":"alert"}\n')
        real = os.killpg

        def denied(pgid, sig):
            raise PermissionError(1, "Operation not permitted")
        os.killpg = denied
        self.addCleanup(setattr, os, "killpg", real)
        code = launcher_mod.Launcher(self.paths, launcher_mod.load_config(),
                                     log=lambda *a: None).tick()      # must not raise
        self.assertEqual(code, 0)
        rec = rc.read_jsonl(self.paths.launcher_runs)[-1]
        self.assertEqual(rec["outcome"], "killed-at-limit")


if __name__ == "__main__":
    unittest.main()
