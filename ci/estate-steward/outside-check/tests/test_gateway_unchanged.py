"""Acceptance criterion 4: the gateway dead-man behaves exactly as the live file.

The live file (baseline/gateway-deadman.live.py, sha256 pinned below) and the
delivered file are run side by side through the same situations, each in its own
throwaway home with the stand-in alert sink. Exit code, printed output, sink calls,
the gateway state file and the log must match (numbers such as ages and clock
times are masked; lines of the added part start with "outside-check" and are set
aside). The delivered file must also be the live file plus an added tail.
"""
import hashlib
import json
import os
import re
import subprocess
import sys
import time
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import helpers  # noqa: E402

LIVE_SHA256 = "2d6f917e94b58774f041a6d1c65027955e018c503946a25ca7cdbb448c14df32"
OLD_TAIL = 'if __name__ == "__main__":\n    sys.exit(main())\n'


def mask(text):
    return re.sub(r"\d+(\.\d+)?", "N", text)


def gone_pid():
    p = subprocess.Popen([sys.executable, "-c", "pass"])
    p.wait()
    return p.pid


def observe(rig, proc):
    def mask(text, home=rig.home):
        return re.sub(r"\d+(\.\d+)?", "N", text.replace(home, "<home>"))
    state = rig.state("gateway-deadman-state.json")
    shape = None if state is None else {k: (v if isinstance(v, (str, bool)) else type(v).__name__)
                                        for k, v in state.items()}
    if shape and "incident" in shape:
        shape["incident"] = mask(shape["incident"])
    return {
        "rc": proc.returncode,
        "stdout": [mask(l) for l in proc.stdout.splitlines() if not l.startswith("outside-check")],
        "stderr": proc.stderr,
        "sink": [[mask(a) for a in call["argv"]] for call in rig.sink()],
        "state": shape,
        "log": [mask(l) for l in rig.log() if "outside-check" not in l],
    }


# Each situation: a list of steps; a step prepares the home and names the arguments.
def s_alive(rig):
    rig.gateway_heartbeat(age=20)
    return []


def s_stale(rig):
    rig.gateway_heartbeat(age=3000)
    return []


def s_pid_gone_old(rig, pid):
    rig.gateway_heartbeat(age=400, pid=pid)
    return []


def s_pid_gone_young(rig, pid):
    rig.gateway_heartbeat(age=100, pid=pid)
    return []


def s_garbage(rig):
    with open(os.path.join(rig.hermes, "state", "gateway.heartbeat"), "w") as fh:
        fh.write("{not json")
    return []


def s_missing(rig):
    os.remove(os.path.join(rig.hermes, "state", "gateway.heartbeat"))
    return []


def s_old_alert(rig):
    rig.gateway_heartbeat(age=3000)
    with open(os.path.join(rig.hermes, "state", "gateway-deadman-state.json"), "w") as fh:
        json.dump({"incident": "gateway-down-2026-11-01", "first_seen": time.time() - 30000,
                   "last_alert": time.time() - 22000, "dead": True, "tag": "gateway-deadman"}, fh)
    return []


def s_naive_time(rig):
    with open(os.path.join(rig.hermes, "state", "gateway.heartbeat"), "w") as fh:
        json.dump({"pid": os.getpid(), "updated_at": "2026-01-01T00:00:00"}, fh)
    return []


def s_no_time(rig):
    with open(os.path.join(rig.hermes, "state", "gateway.heartbeat"), "w") as fh:
        json.dump({"pid": os.getpid()}, fh)
    return []


def s_live_state_kept(rig):
    rig.gateway_heartbeat(age=20)
    with open(os.path.join(rig.hermes, "state", "gateway-deadman-state.json"), "w") as fh:
        json.dump({"incident": "gateway-down-2026-11-01", "first_seen": 1.0,
                   "last_alert": time.time() - 30000, "dead": True,
                   "tag": "gateway-deadman"}, fh)
    return ["--simulate-stale"]


class GatewayUnchanged(unittest.TestCase):
    maxDiff = None

    def both(self, steps, steward=False):
        """Run the same steps on the live file and on the delivered file."""
        seen = []
        for script in (helpers.BASELINE, helpers.NEW):
            rig = helpers.Rig(script=script, steward=(steward and script == helpers.NEW))
            self.addCleanup(rig.close)
            if steward and script == helpers.NEW:
                rig.beat("collector")
                rig.beat("steward")
            trail = []
            for step in steps:
                args = step(rig)
                trail.append(observe(rig, rig.run(*args)))
            seen.append(trail)
        self.assertEqual(seen[0], seen[1])
        return seen[1]

    def test_live_copy_is_the_pinned_file(self):
        with open(helpers.BASELINE, "rb") as fh:
            self.assertEqual(hashlib.sha256(fh.read()).hexdigest(), LIVE_SHA256)

    def test_delivered_file_is_the_live_file_plus_a_tail(self):
        with open(helpers.BASELINE) as fh:
            live = fh.read()
        with open(helpers.NEW) as fh:
            new = fh.read()
        self.assertTrue(live.endswith(OLD_TAIL))
        kept = live[:-len(OLD_TAIL)]
        self.assertTrue(new.startswith(kept), "a line of the live file was changed")
        tail = new[len(kept):]
        self.assertTrue(tail.startswith("# ===="), "the added part must start with its banner")
        # the only replaced lines: the last block now also calls the added part
        self.assertTrue(tail.rstrip().endswith(
            "if __name__ == \"__main__\":\n    try:\n        rc = main()\n    finally:\n"
            "        outside_check(sys.argv[1:])\n    sys.exit(rc)"))

    def test_alive(self):
        out = self.both([s_alive])
        self.assertEqual(out[0]["sink"], [])
        self.assertIn("alive", out[0]["log"][-1])

    def test_stale_then_still_dead_then_recovered(self):
        out = self.both([s_stale, s_stale, s_alive])
        self.assertEqual(len(out[0]["sink"]), 1)            # new incident: one call, both
        self.assertEqual(len(out[1]["sink"]), 1)            # within the window: no re-alert
        self.assertEqual(len(out[2]["sink"]), 3)            # recovery line + close
        self.assertEqual(out[2]["state"], {})

    def test_pid_gone_past_the_grace(self):
        pid = gone_pid()
        out = self.both([lambda rig: s_pid_gone_old(rig, pid)])
        self.assertEqual(len(out[0]["sink"]), 1)

    def test_pid_gone_inside_the_grace(self):
        pid = gone_pid()
        out = self.both([lambda rig: s_pid_gone_young(rig, pid)])
        self.assertEqual(out[0]["sink"], [])

    def test_unreadable_heartbeat(self):
        out = self.both([s_garbage])
        self.assertEqual(len(out[0]["sink"]), 1)

    def test_missing_heartbeat(self):
        out = self.both([s_missing])
        self.assertEqual(len(out[0]["sink"]), 1)

    def test_re_alert_after_six_hours(self):
        out = self.both([s_old_alert])
        self.assertEqual(len(out[0]["sink"]), 1)
        self.assertIn("re-alert", out[0]["log"][-1])

    def test_time_without_zone_and_without_time(self):
        self.both([s_naive_time])
        self.both([s_no_time])

    def test_dry_run_alive_and_stale(self):
        for step in (s_alive, s_stale):
            out = self.both([lambda rig, step=step: step(rig) + ["--dry-run"]])
            self.assertEqual(out[0]["sink"], [])
            self.assertIsNone(out[0]["state"])
            self.assertTrue(out[0]["stdout"][0].startswith("deadman dry-run"))

    def test_self_test_leaves_live_state_alone(self):
        out = self.both([s_live_state_kept])
        self.assertEqual(len(out[0]["sink"]), 2)            # alert + close, tag deadman-selftest
        self.assertEqual(out[0]["state"]["incident"], "gateway-down-N-N-N")

    def test_same_with_the_steward_installed_and_healthy(self):
        # the delivered file with a healthy steward beside it against the live file
        pid = gone_pid()
        for steps in ([s_alive], [s_stale, s_stale, s_alive], [s_garbage], [s_old_alert],
                      [lambda rig: s_pid_gone_old(rig, pid)],
                      [lambda rig: s_stale(rig) + ["--dry-run"]], [s_live_state_kept]):
            self.both(steps, steward=True)

    def test_a_fault_in_the_added_part_does_not_change_the_gateway_result(self):
        rig = helpers.Rig()
        self.addCleanup(rig.close)
        rig.beat("collector")
        rig.beat("steward")
        # the added part's state file is a folder: writing it fails
        os.makedirs(os.path.join(rig.hermes, "state", "outside-check-state.json"))
        rig.beat("collector", age=4000)
        rig.gateway_heartbeat(age=3000)
        proc = rig.run()
        self.assertEqual(proc.returncode, 0)
        self.assertEqual(proc.stderr, "")
        tags = [c["tag"] for c in rig.sink()]
        self.assertEqual(tags[0], "gateway-deadman")
        self.assertTrue(any("outside-check failed" in l for l in rig.log()))


if __name__ == "__main__":
    unittest.main()
