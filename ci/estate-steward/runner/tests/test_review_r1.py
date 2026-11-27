"""Tests for the round-1 review findings on card t_d674f83d (items 2 to 15).

Each test goes through the surface the finding was reproduced on (launcher tick,
sender sweep or command line, listener poll, steward-ctl) and fails at d7b484325d.
Item 1 (stopping a real run at the limit) is not here: it waits on a ruling.
"""
import fcntl
import io
import json
import os
import stat
import subprocess
import sys
import time
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from helpers import (RunnerCase, OPERATOR, collector_accepted_at,  # noqa: E402
                     make_steward_home, utc)
import launcher as launcher_mod  # noqa: E402
import listener as listener_mod  # noqa: E402
import runner_common as rc  # noqa: E402
import sender as sender_mod  # noqa: E402

RUNNER = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CTL = os.path.join(RUNNER, "steward-ctl")
NIGHT = "2026-11-27T07:00:00Z"     # 02:00 Eastern (quiet)
DAY = "2026-11-27T13:00:00Z"       # 08:00 Eastern
# what the collector writes when it demotes (control_checks.demotion at 3f881adef7)
COLLECTOR_DEMOTED = {"reason": "guard-refusals", "at": "2026-11-27T16:00:00Z", "trigger": 2,
                     "detail": "3 refused attempts at locked or production actions in 7 days",
                     "prior_mode": "active"}


def write_mode(paths, **fields):
    rc.atomic_write(paths.mode, json.dumps(fields))


def raw_mode(paths):
    with open(paths.mode) as fh:
        return json.load(fh)


def run_ctl(*args):
    p = subprocess.run([sys.executable, CTL] + list(args), capture_output=True, text=True,
                       env=dict(os.environ))
    return p.returncode, p.stdout, p.stderr


# ============================================================ launcher: items 2, 7
class LauncherGateTest(RunnerCase):
    def setUp(self):
        super().setUp()
        self.steward_home = os.path.join(self.tmp, "steward-home")
        make_steward_home(self.steward_home)
        self.mark = os.path.join(self.tmp, "ran.mark")
        self.stub = os.path.join(self.tmp, "ok.sh")
        with open(self.stub, "w") as fh:
            fh.write("#!/bin/sh\necho ran >> %s\nexit ${STUB_EXIT:-0}\n" % self.mark)
        os.chmod(self.stub, os.stat(self.stub).st_mode | stat.S_IEXEC)
        for k, v in (("STEWARD_HERMES_HOME", self.steward_home), ("STEWARD_RUN_LIMIT_S", "60"),
                     ("STEWARD_RETRY_FIRST_S", "0"), ("STEWARD_HERMES_CMD", "sh " + self.stub)):
            self._setenv(k, v)
        with open(self.paths.events, "a") as fh:
            fh.write('{"id":"e1","type":"alert"}\n')

    def _setenv(self, key, value):
        old = os.environ.get(key)
        os.environ[key] = value
        self.addCleanup(lambda: os.environ.pop(key, None) if old is None
                        else os.environ.__setitem__(key, old))

    def tick(self):
        logs = []
        lc = launcher_mod.Launcher(self.paths, launcher_mod.load_config(), log=logs.append)
        return lc.tick(), lc, logs

    def runs(self):
        return rc.read_jsonl(self.paths.launcher_runs)

    def assert_refused(self, needle):
        code, _, logs = self.tick()
        self.assertEqual(code, 2, logs)
        self.assertFalse(os.path.exists(self.mark), "a run was started")
        self.assertEqual(self.runs()[-1]["outcome"], "refused")
        self.assertIn(needle, " | ".join(self.runs()[-1]["problems"]))

    # -- item 2b: plugins.disabled wins over plugins.enabled
    def test_refuses_when_plugin_is_in_disabled_list(self):
        make_steward_home(self.steward_home, config=(
            "plugins:\n  enabled:\n  - steward-tools\n  disabled:\n  - steward-tools\n"))
        self.assert_refused("plugins.disabled")

    def test_refuses_when_only_disabled_flow_style(self):
        make_steward_home(self.steward_home, config=(
            "plugins: {enabled: [hindsight], disabled: [steward-tools]}\n"))
        self.assert_refused("plugins.disabled")

    def test_refuses_when_enabled_and_disabled_flow_lists(self):
        make_steward_home(self.steward_home, config=(
            "plugins:\n  enabled: [hindsight, steward-tools]\n  disabled: ['steward-tools']\n"))
        self.assert_refused("plugins.disabled")

    def test_refuses_when_listed_under_another_key(self):
        make_steward_home(self.steward_home, config=(
            "plugins:\n  enabled:\n  - hindsight\n  allow_tool_override:\n  - steward-tools\n"))
        self.assert_refused("plugins.enabled")

    def test_starts_when_enabled_in_flow_style(self):
        make_steward_home(self.steward_home, config="plugins:\n  enabled: [steward-tools]\n")
        code, _, logs = self.tick()
        self.assertEqual(code, 0, logs)
        self.assertTrue(os.path.exists(self.mark))

    # -- item 2a: the plugin is there and listed, but cannot load
    def test_refuses_when_guard_plugin_has_a_syntax_error(self):
        make_steward_home(self.steward_home)
        with open(os.path.join(self.steward_home, "plugins", "steward-tools",
                               "__init__.py"), "a") as fh:
            fh.write("\ndef broken(:\n")
        self.assert_refused("does not load")

    def test_refuses_when_a_guard_module_import_fails(self):
        make_steward_home(self.steward_home, init=(
            "import importlib.util, os\n"
            "_p = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'steward_tools_guard.py')\n"
            "_s = importlib.util.spec_from_file_location('steward_tools_guard', _p)\n"
            "guard = importlib.util.module_from_spec(_s)\n_s.loader.exec_module(guard)\n"
            "def register(ctx):\n    ctx.register_hook('pre_tool_call', guard.on_pre_tool_call)\n"))
        with open(os.path.join(self.steward_home, "plugins", "steward-tools",
                               "steward_tools_guard.py"), "w") as fh:
            fh.write("def reviewer_probe_syntax_error(:\n")
        self.assert_refused("does not load")

    def test_refuses_when_plugin_registers_no_guard_hook(self):
        make_steward_home(self.steward_home, init="def register(ctx):\n    pass\n")
        self.assert_refused("pre_tool_call")

    # -- item 7: a failed launch
    def test_failed_launch_is_recorded_and_keeps_the_trigger(self):
        os.environ["STEWARD_HERMES_CMD"] = "/nonexistent/hermes"
        code, lc, logs = self.tick()
        self.assertEqual(code, 1, logs)
        self.assertEqual(self.runs()[-1]["outcome"], "failed-to-launch")
        self.assertIn("/nonexistent/hermes", self.runs()[-1]["error"])
        self.assertFalse(os.path.exists(self.paths.heartbeat_steward))   # not a run
        self.assertEqual(lc.trigger_reason(), "events-waiting")          # not swept
        code2, _, _ = self.tick()                                        # it is retried
        self.assertEqual(code2, 1)
        self.assertEqual([r["outcome"] for r in self.runs()],
                         ["failed-to-launch", "failed-to-launch"])
        os.environ["STEWARD_HERMES_CMD"] = "sh " + self.stub             # repaired
        code3, lc3, _ = self.tick()
        self.assertEqual(code3, 0)
        self.assertEqual(self.runs()[-1]["outcome"], "ok")
        self.assertEqual(self.runs()[-1]["reason"], "events-waiting")    # the same events
        self.assertIsNone(lc3.trigger_reason())

    def test_failed_launch_through_the_command_line_exits_nonzero(self):
        env = dict(os.environ, STEWARD_HERMES_CMD="/nonexistent/hermes")
        p = subprocess.run([sys.executable, os.path.join(RUNNER, "launcher.py"), "tick"],
                           capture_output=True, text=True, env=env)
        self.assertEqual(p.returncode, 1, p.stdout + p.stderr)
        self.assertNotIn("Traceback", p.stderr)
        launcher_mod.use_launcher_dir(self.paths, launcher_mod.load_config())
        self.assertEqual(self.runs()[-1]["outcome"], "failed-to-launch")

    def test_run_that_did_not_end_ok_leaves_the_events_waiting(self):
        self._setenv("STUB_EXIT", "1")
        code, lc, _ = self.tick()
        self.assertEqual(code, 0)
        self.assertEqual(self.runs()[-1]["outcome"], "failed")
        self.assertTrue(os.path.exists(self.paths.heartbeat_steward))    # it was a run
        self.assertEqual(lc.trigger_reason(), "events-waiting")
        os.environ["STUB_EXIT"] = "0"
        code, lc, _ = self.tick()
        self.assertEqual(self.runs()[-1]["outcome"], "ok")
        self.assertIsNone(lc.trigger_reason())

    def test_retry_waits_before_the_next_start(self):
        os.environ["STEWARD_RETRY_FIRST_S"] = "120"
        self._setenv("STUB_EXIT", "1")
        self.tick()
        os.environ["STUB_EXIT"] = "0"
        code, lc, logs = self.tick()
        self.assertEqual(code, 0)
        self.assertEqual(len(self.runs()), 1, "a second run started inside the wait")
        self.assertIn("waiting", " ".join(logs))
        self.assertGreater(lc.retry_wait(), 60)


# ==================================================== mode file: items 4, 5, 6, 13
class ModeFileTest(RunnerCase):
    def listener(self):
        return listener_mod.Listener(self.paths)

    def say(self, text, date=None):
        self.tg.inject(text, date=date)
        self.listener().poll_once()
        return self.tg.texts()[-1]

    # -- item 4: one lock file with the collector
    def test_lock_file_is_the_collectors(self):
        self.assertEqual(self.paths.mode_lock, self.paths.mode + ".lock")

    def test_pause_waits_while_the_collectors_lock_is_held(self):
        fd = os.open(self.paths.mode + ".lock", os.O_RDWR | os.O_CREAT, 0o644)
        fcntl.flock(fd, fcntl.LOCK_EX)                     # the collector, mid-update
        try:
            proc = subprocess.Popen([sys.executable, CTL, "pause"], stdout=subprocess.PIPE,
                                    stderr=subprocess.PIPE, env=dict(os.environ))
            time.sleep(1.2)
            self.assertIsNone(proc.poll(), "steward-ctl pause did not wait for the lock")
            self.assertFalse(raw_mode(self.paths)["paused"])
            # the collector writes back what it read before the pause, then lets go
            write_mode(self.paths, **dict(rc.DEFAULT_MODE, updated_by="collector"))
        finally:
            os.close(fd)
        proc.communicate(timeout=20)
        self.assertEqual(proc.returncode, 0)
        self.assertTrue(raw_mode(self.paths)["paused"], "the pause was lost")

    # -- item 5: never invent a permissive mode
    def test_resume_on_a_missing_file_refuses_and_writes_nothing(self):
        os.remove(self.paths.mode)
        code, out, err = run_ctl("resume")
        self.assertEqual(code, 1)
        self.assertIn("not applied", err)
        self.assertFalse(os.path.exists(self.paths.mode))
        ack = self.say("steward resume")
        self.assertIn("not applied", ack)
        ack = self.say("steward promote")
        self.assertIn("not applied", ack)
        self.assertFalse(os.path.exists(self.paths.mode))

    def test_pause_on_a_missing_file_writes_the_failsafe(self):
        os.remove(self.paths.mode)
        code, out, err = run_ctl("pause")
        self.assertEqual(code, 0, err)
        m = raw_mode(self.paths)
        self.assertEqual((m["mode"], m["shadow"], m["paused"]), ("read-only", True, True))
        self.assertIsInstance(m["demoted"], dict)
        rc.validate_mode(m)                                # strict for the guard

    def test_not_strict_file_keeps_its_restrictions_through_pause_and_resume(self):
        write_mode(self.paths, mode="propose-only", shadow=True,
                   demoted={"reason": "guard-refusals", "at": "2026-11-27T16:00:00Z"},
                   updated_by="seed", updated_at="2026-11-27T16:00:00Z")   # no 'paused'
        self.say("steward pause")
        m = raw_mode(self.paths)
        self.assertEqual((m["mode"], m["shadow"], m["paused"]), ("propose-only", True, True))
        self.assertEqual(m["demoted"]["reason"], "guard-refusals")
        self.say("steward resume")
        m = raw_mode(self.paths)
        self.assertEqual((m["mode"], m["shadow"], m["paused"]), ("propose-only", True, False))
        self.assertEqual(m["demoted"]["reason"], "guard-refusals")

    def test_garbage_file_pause_is_failsafe_and_resume_refuses(self):
        with open(self.paths.mode, "w") as fh:
            fh.write("{not json")
        code, _, _ = run_ctl("resume")
        self.assertEqual(code, 1)
        with open(self.paths.mode) as fh:
            self.assertEqual(fh.read(), "{not json")
        self.say("steward pause")
        m = raw_mode(self.paths)
        self.assertNotEqual(m["mode"], "active")
        self.assertTrue(m["shadow"] and m["paused"] and m["demoted"])

    # -- item 6: promote
    def test_promote_restores_prior_mode_and_leaves_the_pause(self):
        write_mode(self.paths, mode="propose-only", shadow=False, paused=True,
                   demoted=dict(COLLECTOR_DEMOTED), updated_by="collector",
                   updated_at="2026-11-27T16:00:00Z")
        ack = self.say("steward promote")
        m = raw_mode(self.paths)
        self.assertEqual(m["mode"], "active")              # back to prior_mode
        self.assertIsNone(m["demoted"])
        self.assertTrue(m["paused"], "promote lifted a pause")
        self.assertIn("paused", ack)

    def test_promote_without_pause_restores_active(self):
        write_mode(self.paths, mode="propose-only", shadow=False, paused=False,
                   demoted=dict(COLLECTOR_DEMOTED), updated_by="collector",
                   updated_at="2026-11-27T16:00:00Z")
        ack = self.say("steward promote")
        m = raw_mode(self.paths)
        self.assertEqual((m["mode"], m["demoted"], m["paused"]), ("active", None, False))
        self.assertIn("mode active", ack)

    def test_promote_when_not_demoted_says_so_and_changes_nothing(self):
        before = raw_mode(self.paths)
        ack = self.say("steward promote")
        self.assertIn("nothing to promote", ack)
        self.assertEqual(raw_mode(self.paths), before)

    # -- item 13: an old queued command does not undo a later stop
    def test_old_queued_resume_does_not_undo_a_later_ctl_pause(self):
        self.tg.inject("steward resume", date=int(time.time()) - 3 * 3600)
        code, _, _ = run_ctl("pause")
        self.assertEqual(code, 0)
        self.listener().poll_once()
        self.assertTrue(raw_mode(self.paths)["paused"], "an old resume undid the pause")
        self.assertIn("not applied", self.tg.texts()[-1])

    def test_old_queued_promote_does_not_undo_a_later_demotion(self):
        self.tg.inject("steward promote", date=int(time.time()) - 3 * 3600)
        write_mode(self.paths, mode="propose-only", shadow=False, paused=False,
                   demoted=dict(COLLECTOR_DEMOTED, at=rc.now_iso()), updated_by="collector",
                   updated_at=rc.now_iso())
        self.listener().poll_once()
        self.assertIsNotNone(raw_mode(self.paths)["demoted"])
        self.assertIn("not applied", self.tg.texts()[-1])

    def test_resume_without_a_send_time_is_not_applied(self):
        run_ctl("pause")
        self.tg.inject("steward resume", date=0)
        self.listener().poll_once()
        self.assertTrue(raw_mode(self.paths)["paused"])

    def test_pause_then_resume_queued_together_ends_resumed(self):
        t = int(time.time())
        self.tg.inject("steward pause", date=t - 600)
        self.tg.inject("steward resume", date=t - 590)
        self.listener().poll_once()
        self.assertFalse(raw_mode(self.paths)["paused"])

    def test_older_phone_pause_does_not_weaken_a_newer_ctl_pause(self):
        t = int(time.time())
        self.tg.inject("steward pause", date=t - 600)
        self.tg.inject("steward resume", date=t - 300)
        run_ctl("pause")                                   # now, newer than both
        self.listener().poll_once()
        self.assertTrue(raw_mode(self.paths)["paused"])

    def test_fresh_resume_after_pause_works(self):
        run_ctl("pause")
        time.sleep(1.1)
        ack = self.say("steward resume")
        self.assertFalse(raw_mode(self.paths)["paused"])
        self.assertIn("resumed", ack)
        code, _, _ = run_ctl("pause")
        code, out, _ = run_ctl("resume")
        self.assertEqual(code, 0)
        self.assertFalse(raw_mode(self.paths)["paused"])


# ================================================== sender: items 3, 8, 9, 10, 14, 15
class SenderReviewTest(RunnerCase):
    def sender(self):
        return sender_mod.Sender(self.paths)

    def run_send(self, text, *args):
        old = sys.stdin
        sys.stdin = io.StringIO(text)
        out = io.StringIO()
        old_out, sys.stdout = sys.stdout, out
        try:
            code = sender_mod.main(["send"] + list(args))
        finally:
            sys.stdin, sys.stdout = old, old_out
        return code, json.loads(out.getvalue().strip().splitlines()[-1])

    # -- item 3: the collector's clock reader finds every id
    def test_collector_clock_reader_finds_batch_and_own_message_ids(self):
        self.queue_notice("sv-104", "veto", "restart one healthy service")
        self.queue_notice("sv-105", "veto", "park an idle profile")
        self.queue_notice("sv-900", "veto", "bounce the stuck exporter", urgent=True)
        self.queue_notice("us-7", "unstick", "re-run the failed backup job")
        self.sender().sweep(now_utc=utc(DAY))
        for sv in ("sv-104", "sv-105", "sv-900", "us-7"):
            self.assertIsNotNone(collector_accepted_at(self.paths.sender, sv), sv)

    def test_real_collector_reader_when_its_source_is_at_hand(self):
        src = os.environ.get("COLLECTOR_SRC") or os.path.join(os.path.dirname(RUNNER), "collector")
        if not os.path.isdir(os.path.join(src, "steward_collector")):
            self.skipTest("collector source not at hand (set COLLECTOR_SRC)")
        sys.path.insert(0, src)
        self.addCleanup(sys.path.remove, src)
        from steward_collector import common
        from steward_collector.checks import board_checks
        self.queue_notice("sv-104", "veto", "restart one healthy service")
        self.queue_notice("sv-900", "veto", "bounce the stuck exporter", urgent=True)
        self.sender().sweep(now_utc=utc(DAY))
        cpaths = common.Paths(self.home)
        self.assertIsNotNone(board_checks.accepted_at(cpaths, "sv-104"))
        self.assertIsNotNone(board_checks.accepted_at(cpaths, "sv-900"))

    def test_failed_send_starts_no_clock(self):
        self.queue_notice("sv-1", "veto", "x")
        self.tg.failing = True
        self.sender().sweep(now_utc=utc(DAY))
        self.assertIsNone(collector_accepted_at(self.paths.sender, "sv-1"))

    # -- item 8: accepted once, never again
    def test_accepted_notices_are_never_resent_past_any_window(self):
        total = 2030                                       # more than the old 2000 window
        for i in range(total):
            self.queue_notice("rp-%05d" % i, "repair", "r%d" % i)
        s = self.sender()
        first = s.sweep(now_utc=utc(DAY))
        self.assertEqual(len(first["sent"]), total)
        for _ in range(3):
            again = s.sweep(now_utc=utc(DAY))
            self.assertEqual(again["sent"], [])
        self.assertEqual(len(self.tg.texts()), total)
        accepted = [i for r in self.sender_records() for i in r.get("ids", [])]
        self.assertEqual(len(accepted), len(set(accepted)))

    def test_a_sent_notice_whose_file_comes_back_is_not_sent_again(self):
        self.queue_notice("sv-1", "veto", "once")
        s = self.sender()
        s.sweep(now_utc=utc(DAY))
        self.assertFalse(os.path.exists(os.path.join(self.paths.notify, "sv-1.json")))
        self.assertTrue(os.path.exists(os.path.join(self.paths.notify, "sent", "sv-1.json")))
        self.queue_notice("sv-1", "veto", "once")          # the queue file reappears
        out = s.sweep(now_utc=utc(DAY))
        self.assertEqual(out["sent"], [])
        self.assertEqual(len(self.tg.texts()), 1)

    # -- item 9: Telegram's 4096-character limit
    def test_oversize_veto_batch_is_split_under_the_limit(self):
        for i in range(60):
            self.queue_notice("sv-%03d" % i, "veto", ("change %03d " % i) + "x" * 190)
        self.queue_notice("dg-1", "digest", "the daily digest")
        out = self.sender().sweep(now_utc=utc(DAY))
        self.assertEqual(out["failed"], [])
        self.assertEqual(len(out["sent"]), 61)
        self.assertEqual(self.tg.refused, [])
        batches = [t for t in self.tg.texts() if t.startswith("VETO NOTICES")]
        self.assertGreater(len(batches), 1)
        self.assertTrue(all(len(t) <= 4096 for t in self.tg.texts()))
        for i in range(60):
            sv = "sv-%03d" % i
            self.assertEqual(sum(("%s:" % sv) in t for t in batches), 1, sv)
            self.assertIsNotNone(collector_accepted_at(self.paths.sender, sv))
        self.assertTrue(any("daily digest" in t for t in self.tg.texts()))

    def test_one_oversize_notice_is_cut_to_fit_and_the_queue_moves_on(self):
        self.queue_notice("aa-big", "repair", "y" * 5000)
        self.queue_notice("zz-small", "repair", "small one")
        out = self.sender().sweep(now_utc=utc(DAY))
        self.assertEqual(out["sent"], ["aa-big", "zz-small"])
        self.assertTrue(all(len(t) <= 4096 for t in self.tg.texts()))
        self.assertIn("aa-big", self.tg.texts()[0])
        self.assertIn("cut", self.tg.texts()[0])

    def test_a_notice_the_server_rejects_is_set_aside_with_a_record(self):
        self.tg.poison = ["POISON"]
        self.queue_notice("aa-bad", "repair", "POISON text the server answers 400 for")
        self.queue_notice("zz-good", "repair", "fine")
        s = self.sender()
        out = s.sweep(now_utc=utc(DAY))
        self.assertEqual(out["rejected"], ["aa-bad"])
        self.assertEqual(out["sent"], ["zz-good"])
        self.assertEqual(out["failed"], [])
        rec = [r for r in self.sender_records() if "aa-bad" in r.get("ids", [])][-1]
        self.assertTrue(rec.get("error") and rec.get("set_aside"))
        self.assertNotIn("accepted_at", rec)
        self.assertTrue(os.path.exists(os.path.join(self.paths.notify, "rejected", "aa-bad.json")))
        n = len(self.tg.refused)
        out2 = s.sweep(now_utc=utc(DAY))                   # not tried again
        self.assertEqual((out2["sent"], out2["rejected"], out2["failed"]), ([], [], []))
        self.assertEqual(len(self.tg.refused), n)

    def test_a_rejected_item_in_a_batch_does_not_take_the_batch_down(self):
        self.tg.poison = ["POISON"]
        self.queue_notice("sv-1", "veto", "fine one")
        self.queue_notice("sv-2", "veto", "POISON")
        self.queue_notice("sv-3", "veto", "fine three")
        out = self.sender().sweep(now_utc=utc(DAY))
        self.assertEqual(sorted(out["sent"]), ["sv-1", "sv-3"])
        self.assertEqual(out["rejected"], ["sv-2"])
        self.assertIsNotNone(collector_accepted_at(self.paths.sender, "sv-1"))
        self.assertIsNone(collector_accepted_at(self.paths.sender, "sv-2"))

    def test_bot_or_server_trouble_still_stops_the_sweep_and_retries(self):
        self.queue_notice("rp-1", "repair", "a")
        self.queue_notice("rp-2", "repair", "b")
        s = self.sender()
        for status in (403, 429, 502):
            self.tg.status = status
            out = s.sweep(now_utc=utc(DAY))
            self.assertEqual((out["sent"], out["rejected"], out["failed"]), ([], [], ["rp-1"]))
        self.tg.status = None
        out = s.sweep(now_utc=utc(DAY))
        self.assertEqual(out["sent"], ["rp-1", "rp-2"])

    # -- item 10: own messages show the id
    def test_own_message_notices_show_their_id(self):
        self.queue_notice("sv-900", "veto", "bounce the stuck exporter", urgent=True)
        self.queue_notice("us-901", "unstick", "re-run the failed backup job")
        self.sender().sweep(now_utc=utc(NIGHT))
        texts = self.tg.texts()
        self.assertEqual(len(texts), 2)
        self.assertTrue(any("sv-900" in t and "no sv-900" in t for t in texts), texts)
        self.assertTrue(any("us-901" in t for t in texts), texts)

    # -- item 14: --now and the Eastern hour
    def test_send_cli_now_is_judged_on_the_eastern_hour(self):
        code, out = self.run_send("three in the morning", "--kind", "digest",
                                  "--now", "2026-11-27T08:00:00Z")     # 03:00 Eastern
        self.assertEqual(code, 0)
        self.assertTrue(out.get("held"), out)
        self.assertEqual(self.tg.texts(), [])
        code, out = self.run_send("half past ten at night", "--kind", "digest",
                                  "--now", "2026-11-28T03:30:00Z")     # 22:30 Eastern
        self.assertEqual(code, 0)
        self.assertTrue(out.get("sent"), out)
        self.assertEqual(len(self.tg.texts()), 1)

    # -- item 15: two held messages in one second
    def test_two_held_sends_in_one_second_keep_both(self):
        names = []
        for n in ("held message number 1", "held message number 2"):
            code, out = self.run_send(n, "--kind", "digest", "--now", NIGHT)
            names.append(out["held"])
        self.assertNotEqual(names[0], names[1])
        files = sorted(f for f in os.listdir(self.paths.notify) if f.endswith(".json"))
        self.assertEqual(len(files), 2)
        out = self.sender().sweep(now_utc=utc(DAY))
        self.assertEqual(len(out["sent"]), 2)
        joined = "\n".join(self.tg.texts())
        self.assertIn("number 1", joined)
        self.assertIn("number 2", joined)


# ========================================================== listener: items 11, 12
class ListenerReviewTest(RunnerCase):
    def listener(self):
        return listener_mod.Listener(self.paths)

    def say(self, text, date=None):
        self.tg.inject(text, date=date)
        self.listener().poll_once()
        return self.tg.texts()[-1]

    def send_veto_notices(self, *ids):
        for nid in ids:
            self.queue_notice(nid, "veto", "item " + nid)
        sender_mod.Sender(self.paths).sweep(now_utc=utc(DAY))

    def collector_verdict(self, sv):
        """The collector's veto reader for one item (board_checks.veto_verdict)."""
        for rec in rc.read_jsonl(self.paths.veto):
            if rec.get("action") == "veto" and (rec.get("id") or rec.get("item")) == sv:
                return "vetoed"
        return "clear"

    # -- item 11: the shape check runs first, on the whole text
    def test_token_shaped_text_is_stored_nowhere_whatever_it_is_dressed_as(self):
        probes = {
            "no+sk": "no sk-" + "RUNNERPROBENOTASECRET0123456789",
            "overturn+ghp": "overturn ghp_" + "RUNNERPROBENOTASECRET0123456",
            "no+hex32": "no 0123456789abcdef0123456789abcdef",
            "tg-bot-token": "1234567890:" + "AAF" + "runnerProbeNotASecret_0123456789-ab",
            "hf-token": "hf_" + "RunnerProbeNotASecret0123456789abcd",
            "sentence+tg": "the bot is 987654321:" + "AAG" + "runnerProbeNotASecret_0123456789xy ok?",
            "pause+sk": "steward pause sk-" + "RUNNERPROBENOTASECRET9876543210",
        }
        for name, text in probes.items():
            ack = self.say(text)
            self.assertIn("not stored", ack, name)
            secret = text.split()[-1] if name != "sentence+tg" else text.split()[3]
            self.assertNotIn(secret, self.state_files_text(), name)
        self.assertEqual(rc.read_jsonl(self.paths.veto), [])
        self.assertEqual(rc.read_jsonl(self.paths.overturns), [])
        self.assertEqual(rc.read_jsonl(self.paths.notes), [])
        self.assertFalse(rc.read_mode(self.paths)["paused"])

    # -- item 12: the reply says what took effect
    def test_veto_id_matches_without_case_or_trailing_punctuation(self):
        for typed in ("no SV-104", "no sv-104.", "No  Sv-104 !", "/no sv-104"):
            for p in (self.paths.veto, self.paths.sender):
                if os.path.exists(p):
                    os.remove(p)
            self.send_veto_notices("sv-104")
            ack = self.say(typed)
            self.assertEqual(self.collector_verdict("sv-104"), "vetoed", typed)
            self.assertIn("vetoed sv-104", ack, typed)

    def test_veto_for_an_id_that_was_never_sent_says_so(self):
        self.send_veto_notices("sv-104")
        ack = self.say("no sv104")
        self.assertIn("matches no veto item", ack)
        self.assertIn("nothing was stopped", ack)
        self.assertIn("sv-104", ack)                       # the one that is pending
        self.assertEqual(self.collector_verdict("sv-104"), "clear")
        rec = rc.read_jsonl(self.paths.veto)[-1]           # recorded all the same
        self.assertEqual((rec["id"], rec["action"], rec["matched"]), ("sv104", "veto", False))

    def test_veto_after_the_release_says_too_late(self):
        self.send_veto_notices("sv-104")
        rc.append_jsonl(self.paths.veto, {"id": "sv-104", "action": "released",
                                          "at": "2026-11-27T13:25:00Z", "by": "collector"})
        ack = self.say("no sv-104")
        self.assertIn("too late", ack)

    def test_commands_tolerate_what_a_phone_types(self):
        for typed in ("steward pause.", "steward  pause", "Steward Pause!", "/steward pause",
                      "steward pause now", " STEWARD   PAUSE ;"):
            write_mode(self.paths, **rc.DEFAULT_MODE)
            ack = self.say(typed)
            self.assertTrue(rc.read_mode(self.paths)["paused"], typed)
            self.assertIn("paused", ack, typed)
        time.sleep(1.1)
        ack = self.say("Steward  Resume.")
        self.assertFalse(rc.read_mode(self.paths)["paused"])
        self.say("Steward Hold!")
        self.assertEqual(rc.read_jsonl(self.paths.veto)[-1]["action"], "hold")
        self.say("Overturn sd-0421.")
        self.assertEqual(rc.read_jsonl(self.paths.overturns)[-1]["target"], "sd-0421")

    def test_unknown_steward_word_is_noted_and_says_nothing_changed(self):
        before = raw_mode(self.paths)
        ack = self.say("steward frobnicate")
        self.assertIn("not a steward command", ack)
        self.assertIn("nothing was changed", ack)
        self.assertEqual(raw_mode(self.paths), before)
        self.assertEqual(len(rc.read_jsonl(self.paths.notes)), 1)

    def test_other_chat_still_ignored(self):
        self.tg.inject("steward pause", chat_id=OPERATOR + 1)
        self.assertEqual(self.listener().poll_once(), 0)
        self.assertFalse(rc.read_mode(self.paths)["paused"])
        self.assertEqual(self.tg.texts(), [])


if __name__ == "__main__":
    unittest.main()
