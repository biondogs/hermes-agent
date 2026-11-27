#!/usr/bin/env python3
"""Two-account checks on the twin (review round 2, items C and H; card t_d674f83d).

Run as root inside the twin container only so that it can act as two accounts:
uid 1000 (the estate account, which runs the runner parts) and uid 1001 (a second
account, standing for the steward's in the approved profile layout).

  U1  after steward-ctl pause / resume, a listener 'steward pause' and a launcher
      heartbeat, all run as uid 1000 under umask 077, uid 1001 can still read
      control/mode.json and control/heartbeat-steward (bits 0644, as the collector
      leaves them)
  U2  a gateway process of the steward home owned by uid 1001: the launcher's stop,
      run as uid 1000, does not report "none left" without saying what it could not
      inspect, does not signal it, and does not raise

No Telegram, no model, no Hermes run: files and stand-in processes only.
"""
import json
import os
import shutil
import stat
import subprocess
import sys
import time

RUNNER = os.environ.get("RUNNER_SRC", "/opt/twin-runner")
RIG = "/tmp/runner-twin-accounts"
ESTATE = os.path.join(RIG, "estate")
HOME2 = os.path.join(RIG, "steward-home")
CONTROL = os.path.join(ESTATE, "steward", "control")
MODE = os.path.join(CONTROL, "mode.json")
HB = os.path.join(CONTROL, "heartbeat-steward")
PY = sys.executable or "/usr/bin/python3"
FAILS = []


def ok(step, detail):
    print("PASS  %s: %s" % (step, detail), flush=True)


def bad(step, detail):
    FAILS.append(step)
    print("FAIL  %s: %s" % (step, detail), flush=True)


def as_uid(uid, argv, env=None, umask=0o022, input_text=None):
    def pre():
        os.setgroups([])
        os.setgid(uid)
        os.setuid(uid)
        os.umask(umask)
    e = {"PATH": "/usr/local/bin:/usr/bin:/bin", "HOME": "/tmp", "USER": "uid%d" % uid,
         "HERMES_KANBAN_HOME": ESTATE}
    e.update(env or {})
    return subprocess.run(argv, capture_output=True, text=True, env=e, preexec_fn=pre,
                          input=input_text, timeout=60, cwd="/tmp")


def bits(path):
    st = os.stat(path)
    return "%04o uid=%d" % (stat.S_IMODE(st.st_mode), st.st_uid)


def read_as_1001(path):
    r = as_uid(1001, ["cat", path])
    return r.returncode, (r.stdout + r.stderr).strip().replace("\n", " ")[:70]


def main():
    if os.getuid() != 0:
        print("twin_accounts.py must start as root in the twin (it becomes uid 1000/1001)")
        return 2
    print("host=%s started-as-uid=%d python=%s runner=%s" % (
        os.uname().nodename, os.getuid(), sys.version.split()[0], RUNNER), flush=True)
    shutil.rmtree(RIG, ignore_errors=True)
    os.makedirs(CONTROL)
    os.makedirs(HOME2)
    for d in (RIG, ESTATE, os.path.join(ESTATE, "steward"), CONTROL, HOME2):
        os.chown(d, 1000, 1000)
        os.chmod(d, 0o755)

    # the file as the collector leaves it: 0644, owned by the estate account
    with open(MODE, "w") as fh:
        json.dump({"mode": "active", "shadow": False, "paused": False, "demoted": None,
                   "updated_by": "rig-as-collector", "updated_at": "2026-11-27T00:00:00Z"}, fh)
    os.chown(MODE, 1000, 1000)
    os.chmod(MODE, 0o644)
    print("\nU1 control files written by the runner as uid 1000 (umask 077), read by uid 1001")
    print("  start (as the collector leaves it): mode.json %s ; uid 1001 reads it: rc=%s"
          % (bits(MODE), read_as_1001(MODE)[0]))
    call = ("import sys; sys.path.insert(0, %r); import runner_common as rc; "
            "p = rc.Paths(); " % RUNNER)
    steps = [
        ("steward-ctl pause", [PY, RUNNER + "/steward-ctl", "pause"], MODE),
        ("steward-ctl resume", [PY, RUNNER + "/steward-ctl", "resume"], MODE),
        ("the listener's pause (rc.set_pause)",
         [PY, "-c", call + "rc.set_pause(p, 'operator-listener', None)"], MODE),
        ("the listener's resume (rc.clear_pause)",
         [PY, "-c", call + "rc.clear_pause(p, 'operator-listener')"], MODE),
        ("the launcher's heartbeat (rc.write_heartbeat)",
         [PY, "-c", call + "rc.write_heartbeat(p.heartbeat_steward)"], HB),
    ]
    all_ok = True
    for what, argv, path in steps:
        r = as_uid(1000, argv, umask=0o077)
        rd, text = read_as_1001(path)                 # read right after this one write
        mode_bits = stat.S_IMODE(os.stat(path).st_mode) if os.path.exists(path) else None
        good = r.returncode == 0 and rd == 0 and mode_bits == 0o644
        all_ok = all_ok and good
        if path == MODE and rd == 0:
            try:
                text = "paused=%s" % json.loads(as_uid(1001, ["cat", path]).stdout)["paused"]
            except (ValueError, KeyError):
                pass
        print("  %-46s rc=%s -> %s %s ; uid 1001 reads it: rc=%s %s"
              % (what, r.returncode, os.path.basename(path),
                 bits(path) if mode_bits is not None else "MISSING", rd, text), flush=True)
    if all_ok:
        ok("U1", "after pause, resume and the heartbeat as uid 1000 under umask 077, "
                 "mode.json and heartbeat-steward are 0644 and uid 1001 reads both")
    else:
        bad("U1", "see the rows above")

    print("\nU2 a gateway process of the steward home owned by uid 1001; the launcher's "
          "stop as uid 1000")

    def pre1001():
        os.setgroups([])
        os.setgid(1001)
        os.setuid(1001)
    gw = subprocess.Popen([PY, "-c", "import time; time.sleep(120)", "hermes_cli.main",
                           "gateway", "run"], env={"HERMES_HOME": HOME2, "PATH": "/usr/bin:/bin"},
                          preexec_fn=pre1001, stdin=subprocess.DEVNULL, start_new_session=True)
    time.sleep(0.5)
    print("  stand-in gateway pid=%d uid=1001 HERMES_HOME=%s" % (gw.pid, HOME2))
    code = ("import sys, json; sys.path.insert(0, %r); import launcher; "
            "print(json.dumps(launcher.stop_home_gateways(%r, grace=1, settle_s=3)))"
            % (RUNNER, HOME2))
    r = as_uid(1000, [PY, "-c", code])
    print("  launcher.stop_home_gateways() as uid 1000 -> rc=%s %s %s"
          % (r.returncode, r.stdout.strip(), r.stderr.strip()[-200:]))
    try:
        out = json.loads(r.stdout.strip().splitlines()[-1])
    except (ValueError, IndexError):
        out = {}
    alive = gw.poll() is None
    print("  the gateway process afterwards: %s" % ("still running" if alive else "GONE"))
    code = ("import sys, os, signal, subprocess; sys.path.insert(0, %r); import launcher\n"
            "class P:\n    pid = %d\n    def send_signal(self, s):\n"
            "        os.kill(self.pid, s)\n"
            "launcher._signal_client(P(), signal.SIGTERM); print('no exception')"
            % (RUNNER, gw.pid))
    r2 = as_uid(1000, [PY, "-c", code])
    print("  launcher._signal_client on that process group as uid 1000 -> rc=%s %s %s"
          % (r2.returncode, r2.stdout.strip(), r2.stderr.strip()[-200:]))
    if r.returncode == 0 and out.get("stopped") == [] and out.get("left") == [] \
            and gw.pid in (out.get("unreadable") or []) and alive \
            and r2.returncode == 0 and "no exception" in r2.stdout and gw.poll() is None:
        ok("U2", "the stop names pid %d as unreadable (not stopped, not counted as gone), "
                 "leaves it running, and a group it may not signal raises nothing" % gw.pid)
    else:
        bad("U2", "out=%s alive=%s signal_rc=%s" % (out, alive, r2.returncode))
    gw.kill()
    gw.wait()
    shutil.rmtree(RIG, ignore_errors=True)
    print("\n%d FAIL" % len(FAILS))
    return 1 if FAILS else 0


if __name__ == "__main__":
    sys.exit(main())
