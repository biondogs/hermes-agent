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

  U3  the launcher under the steward's own account (orchestrator ruling of
      2026-11-27): control/ belongs to uid 1000 and is 0750 for a shared group;
      uid 1001 is given one file there, heartbeat-steward (0664). The launcher,
      run as uid 1001, stops a hung run and a failed run (the daemon is its own
      account's), refreshes the heartbeat in place, keeps its lock, state and run
      records in <steward home>/launcher, and adds nothing else to control/. uid
      1000 reads the failed-run records and `steward-ctl status`, and its pause is
      still read by the launcher.

No Telegram and no model. U1 and U2: files and stand-in processes only. U3: the
guard check asks the twin's real Hermes plugin loader (a minimal guard plugin in
the rig's steward home); the run itself is a stand-in with the shape of the ruled
run mode (a client that starts a daemon in its own session), not `hermes -z`.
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


def as_uid(uid, argv, env=None, umask=0o022, input_text=None, groups=()):
    def pre():
        os.setgroups(list(groups))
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


GID = 2600                      # the shared group ("estate" in the profile layout)


def listing(d):
    out = []
    for name in sorted(os.listdir(d)):
        st = os.stat(os.path.join(d, name))
        out.append("%s %d:%d %04o" % (name, st.st_uid, st.st_gid, stat.S_IMODE(st.st_mode)))
    return out


def alive(pid):
    try:
        with open("/proc/%d/stat" % pid) as fh:
            return fh.read().rsplit(")", 1)[1].split()[0] != "Z"
    except (OSError, IndexError):
        return False


def u3_launcher_as_the_steward_account():
    sys.path.insert(0, os.path.join(RUNNER, "tests"))
    from helpers import make_steward_home
    from test_review_r3 import FAKE_HERMES
    hermes_src = os.environ.get("HERMES_SRC", "/opt/twin/hermes-agent")
    print("\nU3 the launcher as uid 1001 (the steward's account); control/ owned by uid "
          "1000, shared group %d" % GID)
    steward_dir = os.path.join(ESTATE, "steward")
    home3 = os.path.join(RIG, "steward-home-3")
    fake_dir = os.path.join(RIG, "fake")
    home_1001 = os.path.join(RIG, "home-1001")
    events = os.path.join(CONTROL, "events.jsonl")
    for path in (HB, events):
        with open(path, "a"):
            pass
    with open(MODE, "w") as fh:
        json.dump({"mode": "active", "shadow": False, "paused": False, "demoted": None,
                   "updated_by": "rig-as-collector", "updated_at": "2026-11-27T00:00:00Z"}, fh)
    # the profile layout (install_twin.sh step 4): control/ 0750, owner the estate
    # account, group shared; plus the one grant of the ruling: heartbeat-steward 0664
    for path, bits_ in ((ESTATE, 0o750), (steward_dir, 0o750), (CONTROL, 0o750),
                        (MODE, 0o640), (events, 0o644), (HB, 0o664)):
        os.chown(path, 1000, GID)
        os.chmod(path, bits_)
    for name in os.listdir(CONTROL):
        if name not in ("mode.json", "events.jsonl", "heartbeat-steward"):
            os.unlink(os.path.join(CONTROL, name))
    make_steward_home(home3)
    os.makedirs(fake_dir)
    os.makedirs(home_1001)
    fake = os.path.join(fake_dir, "fake_hermes.py")
    with open(fake, "w") as fh:
        fh.write(FAKE_HERMES)
    for top in (home3, fake_dir, home_1001):
        for root, dirs, files in os.walk(top):
            for name in [""] + files:
                os.chown(os.path.join(root, name), 1001, GID)
    os.chmod(home3, 0o2750)                       # as the profile layout: steward-owned
    print("  layout: control/ %s ; steward home %s"
          % (bits(CONTROL), bits(home3)))
    before = listing(CONTROL)
    print("  control/ before: %s" % before)
    hb_inode = os.stat(HB).st_ino

    r = as_uid(1001, ["sh", "-c", "echo x > %s/probe.txt" % CONTROL], groups=[GID])
    r_read = as_uid(1001, ["cat", MODE], groups=[GID])
    print("  uid 1001 creating a file in control/: rc=%s %s ; reading mode.json: rc=%s"
          % (r.returncode, r.stderr.strip()[-60:], r_read.returncode))
    wall = r.returncode != 0 and r_read.returncode == 0

    def event():
        with open(events, "a") as fh:
            fh.write('{"id":"e","type":"alert"}\n')

    def tick(extra):
        event()
        env = {"HOME": home_1001, "PYTHONPATH": hermes_src, "FAKE_DIR": fake_dir,
               "STEWARD_HERMES_HOME": home3, "STEWARD_HERMES_CMD": "%s %s" % (PY, fake),
               "STEWARD_RUN_LIMIT_S": "3", "STEWARD_KILL_GRACE_S": "1",
               "STEWARD_RETRY_FIRST_S": "0"}
        env.update(extra)
        t0 = int(time.time())
        r = as_uid(1001, [PY, RUNNER + "/launcher.py", "tick"], env=env, groups=[GID])
        with open(HB) as fh:
            hb = fh.read().strip()
        rec = {}
        try:
            with open(os.path.join(home3, "launcher", "launcher-runs.jsonl")) as fh:
                rec = json.loads(fh.read().splitlines()[-1])
        except (OSError, ValueError, IndexError):
            pass
        return r, rec, hb.isdigit() and int(hb) >= t0, hb

    def daemons():
        try:
            with open(os.path.join(fake_dir, "daemon.pids")) as fh:
                return [int(l.split()[0]) for l in fh.read().splitlines() if l]
        except OSError:
            return []

    good = wall
    others = set()

    def expected_rc(rec):
        # A stopped run's tick exits 1 when gateway processes of ANOTHER account
        # are up (it cannot tell whose home they serve); it names them in the
        # record and never signals them. In the shared twin that can be the case.
        others.update(rec.get("daemon_unreadable") or [])
        return 1 if rec.get("daemon_unreadable") else 0

    # a hung run, stopped at its limit
    r, rec, fresh, hb = tick({"FAKE_HANG": "1"})
    d = daemons()
    row = (r.returncode == expected_rc(rec) and rec.get("outcome") == "killed-at-limit"
           and len(d) == 1
           and d[0] in (rec.get("daemon_stopped") or []) and rec.get("daemon_left") == []
           and not alive(d[0]) and fresh)
    good = good and row
    print("  hung run as uid 1001  : rc=%s %r ; record outcome=%s daemon_stopped=%s "
          "daemon_left=%s unreadable=%s ; its daemon (pid %s) alive: %s ; heartbeat fresh: %s (%s)"
          % (r.returncode, (r.stdout + r.stderr).strip()[-70:], rec.get("outcome"),
             rec.get("daemon_stopped"), rec.get("daemon_left"), rec.get("daemon_unreadable"),
             d, [alive(p) for p in d], fresh, hb), flush=True)
    # a failed run: its daemon is stopped too
    time.sleep(1.1)
    r, rec, fresh, hb = tick({"FAKE_EXIT": "1"})
    d = daemons()
    row = (r.returncode == expected_rc(rec) and rec.get("outcome") == "failed" and len(d) == 2
           and d[1] in (rec.get("daemon_stopped") or []) and not alive(d[1]) and fresh)
    good = good and row
    print("  failed run as uid 1001: rc=%s %r ; record outcome=%s daemon_stopped=%s "
          "unreadable=%s ; its daemon (pid %s) alive: %s ; heartbeat fresh: %s (%s)"
          % (r.returncode, (r.stdout + r.stderr).strip()[-70:], rec.get("outcome"),
             rec.get("daemon_stopped"), rec.get("daemon_unreadable"), d[1:],
             [alive(p) for p in d[1:]], fresh, hb), flush=True)
    for p in sorted(others):
        try:
            with open("/proc/%d/cmdline" % p, "rb") as fh:
                cmd = fh.read().replace(b"\0", b" ").decode("utf-8", "replace").strip()
            print("  another account's gateway that was up (exit 1 above is by design): pid=%d "
                  "uid=%d alive=%s cmd=%s" % (p, os.stat("/proc/%d" % p).st_uid, alive(p),
                                              cmd[:90]))
        except OSError:
            print("  another account's gateway that was up: pid=%d (gone since)" % p)
    st = os.stat(HB)
    row = st.st_ino == hb_inode and st.st_uid == 1000 and stat.S_IMODE(st.st_mode) == 0o664
    good = good and row
    print("  heartbeat-steward after both: %s, same inode: %s (written in place)"
          % (bits(HB), st.st_ino == hb_inode))
    after = listing(CONTROL)
    row = after == before
    good = good and row
    print("  control/ after : %s%s" % (after, "" if row else "   <-- CHANGED"))
    own = os.path.join(home3, "launcher")
    print("  the launcher's own folder %s: %s" % (own, listing(own)))
    # the estate account reads what the launcher left
    jobs = os.path.join(own, "jobs", "steward-launcher")
    r = as_uid(1000, ["sh", "-c", "for f in %s/*/exit; do cat $f; done" % jobs], groups=[GID])
    row = r.returncode == 0 and sorted(r.stdout.split("\n")[:-1]) == ["-15 killed-at-limit",
                                                                     "1 failed"]
    good = good and row
    print("  uid 1000 reads the failed-run records (%s/*/exit): rc=%s %r"
          % (jobs, r.returncode, r.stdout))
    r = as_uid(1000, [PY, RUNNER + "/steward-ctl", "status"], groups=[GID],
               env={"STEWARD_HERMES_HOME": home3})
    try:
        status = json.loads(r.stdout)
    except ValueError:
        status = {}
    row = (r.returncode == 0 and status.get("run_active") is False
           and [x.get("outcome") for x in status.get("last_runs") or []]
           == ["killed-at-limit", "failed"])
    good = good and row
    print("  steward-ctl status as uid 1000: rc=%s run_active=%s last_runs=%s %s"
          % (r.returncode, status.get("run_active"),
             [x.get("outcome") for x in status.get("last_runs") or []], r.stderr.strip()[-100:]))
    # the estate account's pause is still read by the launcher of the other account
    r = as_uid(1000, [PY, RUNNER + "/steward-ctl", "pause"], groups=[GID])
    r2, rec, fresh, hb = tick({"FAKE_NO_DAEMON": "1"})
    row = r.returncode == 0 and r2.returncode == 0 and rec.get("outcome") == "ok" and fresh
    good = good and row
    print("  steward-ctl pause as uid 1000: rc=%s -> mode.json %s ; next tick as uid 1001: "
          "rc=%s %r outcome=%s heartbeat fresh: %s"
          % (r.returncode, bits(MODE), r2.returncode, (r2.stdout + r2.stderr).strip()[-60:],
             rec.get("outcome"), fresh))
    for p in daemons():
        if alive(p):
            os.kill(p, 9)
    if good:
        ok("U3", "run as uid 1001 the launcher stopped a hung run and a failed run, wrote "
                 "only heartbeat-steward under control/ (in place, bits and owner kept; uid "
                 "1001 cannot create a file there), kept its own files in the steward "
                 "home, and uid 1000 read its records and status%s"
                 % ("; the two stopped runs exited 1 because another account's gateway "
                    "was up in the shared twin (pids %s: named in the records, not "
                    "signalled)" % ",".join(str(p) for p in sorted(others)) if others else ""))
    else:
        bad("U3", "see the rows above")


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
    u3_launcher_as_the_steward_account()
    shutil.rmtree(RIG, ignore_errors=True)
    print("\n%d FAIL" % len(FAILS))
    return 1 if FAILS else 0


if __name__ == "__main__":
    sys.exit(main())
