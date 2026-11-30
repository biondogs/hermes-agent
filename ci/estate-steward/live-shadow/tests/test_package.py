"""Host checks for the live-shadow package (card t_e9fd0702).

Run from ci/estate-steward/live-shadow:
    python3 -m unittest discover -s tests -t .
Standard library only; no model call, no network, no secrets read.
"""
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
PART = os.path.dirname(HERE)
STAGE = os.path.join(PART, "stage")

# the reviewed bytes these stage files must be (source table in
# INSTALL-LIVE-SHADOW.md; measured against the live estate 2026-11-30T22:40Z)
PINNED = {
    "runner/launcher.py": "1a0b7a1942d4bb720e9bd8a48655904ad43c64b9ac9de5e6e79ea76b1b214712",
    "runner/runner_common.py": "0a36fb286851f2933c89fc847c809f3ae45d13217b5bc8d99a2740b6ff4b53ea",
    "runner/sender.py": "7bdd1023c1190ce4bb0a4610c9681c69768bc9720e9eca86160c5773d7d49cce",
    "runner/runner.json": "983e00af8be4ade1adf4025142423281b461df8a948b813580faa58810f774c2",
    "outside-check/gateway-deadman.py": "8e292d2a2ac988311e029dce3212431688410120ce5a5255a0a1d0e85c702f94",
    "outside-check/gateway-deadman.diff": "0aa3aa1aad89a56c30307c5a4298ec0b9fb480dae92946afca3d05233bdf628f",
    "collector/collector.py": "bbf29a23d6d881f86783bf7020c1dbb9cea448e047a454682b11c50582a207f4",
    "digest/digest.py": "eb0f9021451a2c4f696adb80e9a5849804fcf840f2da84ebc3bc1bc9a64d2ebf",
}
# the listener bytes must NOT be shipped (already live; never reinstalled)
FORBIDDEN_STAGE = ["runner/listener.py"]

SEED_LINE = ('{"mode": "propose-only", "shadow": true, "paused": false, "demoted": null, '
             '"updated_by": "go-live", "updated_at": "2026-11-28T18:58:39Z"}\n')


def sha(path):
    with open(path, "rb") as fh:
        return hashlib.sha256(fh.read()).hexdigest()


class TestStageBytes(unittest.TestCase):
    def test_pinned_bytes(self):
        for rel, want in PINNED.items():
            with self.subTest(rel=rel):
                self.assertEqual(sha(os.path.join(STAGE, rel)), want)

    def test_listener_never_shipped(self):
        for rel in FORBIDDEN_STAGE:
            self.assertFalse(os.path.exists(os.path.join(STAGE, rel)),
                             "%s must not be in the package: the live listener "
                             "is untouched" % rel)

    def test_sha256sums_covers_and_matches(self):
        sums = os.path.join(PART, "SHA256SUMS")
        self.assertTrue(os.path.exists(sums), "generate SHA256SUMS over stage/")
        listed = {}
        with open(sums) as fh:
            for line in fh:
                h, _, name = line.partition("  ")
                listed[name.strip().lstrip("*")] = h
        on_disk = set()
        for root, dirs, files in os.walk(STAGE):
            dirs[:] = [d for d in dirs if d != "__pycache__"]
            for f in files:
                if f.endswith(".pyc"):
                    continue
                p = os.path.join(root, f)
                on_disk.add(os.path.relpath(p, STAGE))
        self.assertEqual(set(listed), on_disk, "SHA256SUMS must list exactly the stage files")
        for name, h in listed.items():
            self.assertEqual(sha(os.path.join(STAGE, name)), h, name)


class TestEnvAndUnits(unittest.TestCase):
    def test_env_file_holds_references_only(self):
        text = open(os.path.join(STAGE, "env/live.env")).read()
        self.assertNotIn("TOKEN", text)
        self.assertNotIn("SECRET", text)
        self.assertNotIn("KEY", text)
        for line in text.splitlines():
            if not line or line.startswith("#"):
                continue
            k, _, v = line.partition("=")
            self.assertTrue(v.startswith("/"), "%s must hold a path reference" % k)

    def test_units_shape(self):
        u = os.path.join(STAGE, "units")
        want = {"launcher": "hermes-steward", "sender": "arch", "collector": "arch",
                "digest": "arch"}
        for name, user in want.items():
            svc = open(os.path.join(u, "estate-steward-%s.service" % name)).read()
            tim = open(os.path.join(u, "estate-steward-%s.timer" % name)).read()
            self.assertIn("[Service]", svc)
            self.assertIn("User=%s" % user, svc)
            self.assertIn("UMask=0002", svc, "DB wall law: every opener carries umask 002")
            self.assertIn("EnvironmentFile=/etc/estate-steward/live.env", svc)
            self.assertIn("[Timer]", tim)
            self.assertIn("WantedBy=timers.target", tim)
        # the 15-min stop is the launcher's own (config), so the unit only gives
        # room for one tick plus settle; the timer beats every minute.
        laun = open(os.path.join(u, "estate-steward-launcher.service")).read()
        self.assertIn("TimeoutStartSec=1200", laun)
        latim = open(os.path.join(u, "estate-steward-launcher.timer")).read()
        self.assertIn("OnUnitActiveSec=60", latim)
        # the sender is the ONLY unit that loads the token-bearing runtime.env
        for f in os.listdir(u):
            text = open(os.path.join(u, f)).read()
            if "runtime.env" in text:
                self.assertIn("sender", f)
        # no ExecStart path may point at a stage file we do not ship
        ships = {"/opt/estate-steward/runner/", "/opt/estate-steward/collector/",
                 "/opt/estate-steward/digest/"}
        for f in os.listdir(u):
            for line in open(os.path.join(u, f)):
                if line.startswith("ExecStart="):
                    cmd = line.split("=", 1)[1].split()
                    self.assertTrue(any(cmd[1].startswith(p) for p in ships), cmd)
                    # every installed program file exists in the stage
                    prog = cmd[1]
                    for base, sub in (("/opt/estate-steward/runner", "runner"),
                                      ("/opt/estate-steward/collector", "collector"),
                                      ("/opt/estate-steward/digest", "digest")):
                        if prog.startswith(base):
                            rel = prog[len(base) + 1:]
                            self.assertTrue(
                                os.path.exists(os.path.join(STAGE, sub, rel)) or
                                os.path.isdir(os.path.join(STAGE, sub, rel)),
                                "%s is not shipped" % prog)

    def test_outside_check_json_live_paths(self):
        cfg = json.load(open(os.path.join(STAGE, "outside-check/outside-check.json")))
        self.assertEqual(cfg["estate_home"], "/home/arch/.hermes")
        for key in ("direct_on_cmd", "direct_off_cmd"):
            self.assertEqual(cfg[key][:2], ["/usr/bin/python3",
                                            "/opt/estate-steward/collector/collector.py"])
            self.assertIn("{reason}", cfg[key])
        self.assertEqual(cfg["collector_silent_s"], 300)
        self.assertEqual(cfg["missed_runs"], 2)


class TestOutsideCheckDiff(unittest.TestCase):
    def test_diff_applies_to_the_measured_baseline(self):
        if not shutil.which("patch"):
            self.skipTest("patch not available")
        tmp = tempfile.mkdtemp()
        try:
            target = os.path.join(tmp, "gateway-deadman.py")
            shutil.copyfile(os.path.join(HERE, "fixtures", "gateway-deadman.live.py"), target)
            p = subprocess.run(["patch", target,
                                os.path.join(STAGE, "outside-check", "gateway-deadman.diff")],
                               capture_output=True, text=True)
            self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
            self.assertEqual(sha(target), sha(os.path.join(STAGE, "outside-check", "gateway-deadman.py")),
                             "patched baseline must equal the delivered bytes")
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


class TestModeWrite(unittest.TestCase):
    """The mode write against the REAL runner_common the package ships."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.home = os.path.join(self.tmp, "estate")
        self.control = os.path.join(self.home, "steward", "control")
        os.makedirs(self.control)
        self.mode = os.path.join(self.control, "mode.json")
        with open(self.mode, "w") as fh:
            fh.write(SEED_LINE)
        self.env = dict(os.environ, HERMES_KANBAN_HOME=self.home,
                        STEWARD_RUNNER_DIR=os.path.join(STAGE, "runner"))
        self.prog = os.path.join(STAGE, "mode", "steward-mode-write.py")

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def run_ctl(self, *args):
        return subprocess.run([sys.executable, "-B", self.prog] + list(args),
                              capture_output=True, text=True, env=self.env, timeout=60)

    def test_live_shadow_writes_adr_line_then_restore_is_byte_exact(self):
        backup = os.path.join(self.tmp, "mode.json.pre-m1a")
        p = self.run_ctl("live-shadow", "--backup-out", backup)
        self.assertEqual(p.returncode, 0, p.stderr)
        raw = json.load(open(self.mode))
        self.assertEqual(raw["mode"], "active")
        self.assertIs(raw["shadow"], True)          # actions stay off
        self.assertIs(raw["paused"], False)
        self.assertIsNone(raw["demoted"])
        self.assertEqual(raw["updated_by"], "m1a-live-shadow")
        self.assertRegex(raw["updated_at"], r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ$")
        self.assertEqual(set(raw), {"mode", "shadow", "paused", "demoted",
                                    "updated_by", "updated_at"})
        self.assertEqual(open(backup).read(), SEED_LINE)   # backup = the seed bytes
        self.assertTrue(os.path.exists(os.path.join(self.control, "mode.json.lock")),
                        "the write must run under the collector's mode lock file")
        r = self.run_ctl("restore", "--from", backup)
        self.assertEqual(r.returncode, 0, r.stderr)
        with open(self.mode, "rb") as fh:
            self.assertEqual(fh.read(), SEED_LINE.encode())  # byte-exact rollback

    def test_restore_refuses_shadow_false_and_garbage(self):
        bad = os.path.join(self.tmp, "bad.json")
        with open(bad, "w") as fh:
            fh.write('{"mode": "active", "shadow": false, "paused": false, "demoted": null, '
                     '"updated_by": "x", "updated_at": "2026-01-01T00:00:00Z"}')
        p = self.run_ctl("restore", "--from", bad)
        self.assertNotEqual(p.returncode, 0)
        self.assertIn("shadow-on", p.stderr + p.stdout)
        with open(bad, "w") as fh:
            fh.write("not json")
        p = self.run_ctl("restore", "--from", bad)
        self.assertNotEqual(p.returncode, 0)
        # the live file was not touched by either refusal
        with open(self.mode, "rb") as fh:
            self.assertEqual(fh.read(), SEED_LINE.encode())

    def test_live_shadow_refuses_malformed_mode_file(self):
        with open(self.mode, "w") as fh:
            fh.write('{"mode": "nope"}')
        p = self.run_ctl("live-shadow", "--backup-out", os.path.join(self.tmp, "b"))
        self.assertNotEqual(p.returncode, 0)
        with open(self.mode) as fh:
            self.assertEqual(fh.read(), '{"mode": "nope"}')

    def test_write_waits_for_the_mode_lock(self):
        """A holder of runner_common._ModeLock must serialize this write —
        the same flock the collector's demotion path takes."""
        holder = subprocess.Popen(
            [sys.executable, "-B", "-c",
             "import sys, time, os; sys.path.insert(0, os.environ['STEWARD_RUNNER_DIR']);"
             "import runner_common as rc; p = rc.Paths();"
             "exec('with rc._ModeLock(p):\\n print(1, flush=True); time.sleep(3)')"],
            env=self.env, stdout=subprocess.PIPE, text=True)
        try:
            self.assertEqual(holder.stdout.readline().strip(), "1")  # lock is held now
            t0 = time.monotonic()
            p = self.run_ctl("live-shadow", "--backup-out", os.path.join(self.tmp, "b"))
            waited = time.monotonic() - t0
            self.assertEqual(p.returncode, 0, p.stderr)
            self.assertGreaterEqual(waited, 1.0,
                                    "the write started while the collector's lock was held")
        finally:
            holder.wait(timeout=15)


if __name__ == "__main__":
    unittest.main()
