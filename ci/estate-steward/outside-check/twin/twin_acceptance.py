#!/usr/bin/env python3
"""Outside-check acceptance on the estate twin (card t_3c9ccad8, criterion 5).

Run INSIDE the container hermes-estate-twin as uid 1000 (the host driver
twin/run_twin_tests.sh puts everything in place):

    python3 twin/twin_acceptance.py --phase gateway   # criterion 4 on the twin
    python3 twin/twin_acceptance.py --phase live      # criterion 5 (about 25 minutes)

What is real and what is a stand-in in the live phase:
  real      the delivered gateway-deadman.py, started every 5 minutes exactly as the
            crontab line does (flock -n ... python3 gateway-deadman.py), with the
            production limits for the collector (300 s) and watch_s 290
  real      the collector (branch estate-steward/collector, reviewed commit), run with
            --loop as its README gives for a container without systemd; it is the
            process that gets killed, and its own command line switches direct mode
  real      launcher.py tick of the runner part (reviewed commit), once a minute
  stand-in  the minute timer of the launcher is a loop in this file (the container
            has no init; the twin's own timer is a host unit); "stopping the steward
            timer" stops that loop
  stand-in  the steward run itself is a stub command that exits 0 (no model call)
  stand-in  the alert sink: twin/alert-sink-stub.py, installed as alert-sink.sh in a
            throwaway home; it writes a file and sends nothing
  setting   run_slot_s is 120 s on the twin instead of 1200 s, so that 2 missed runs
            take 4 minutes and not 40

Everything lives under /tmp/oc-twin in the container; the twin's own estate home
(/opt/twin/hermes-home) is not written.
"""
import argparse
import datetime
import hashlib
import json
import os
import shutil
import signal
import subprocess
import sys
import threading
import time

SRC = os.environ.get("OC_SRC", "/opt/twin-outside-check")
PART = os.path.join(SRC, "part")
COLLECTOR = os.path.join(SRC, "collector")
RUNNER = os.path.join(SRC, "runner")
RIG = os.environ.get("OC_RIG", "/tmp/oc-twin")
HOME = os.path.join(RIG, "home")
HERMES = os.path.join(HOME, ".hermes")
ESTATE = os.path.join(RIG, "estate")
CONTROL = os.path.join(ESTATE, "steward", "control")
STEWARD_HOME = os.path.join(RIG, "steward-home")
LAUNCHER_DIR = os.path.join(RIG, "launcher")
PY = sys.executable or "/usr/bin/python3"
SCRIPT = os.path.join(HERMES, "scripts", "gateway-deadman.py")
SINK_LOG = os.path.join(HERMES, "logs", "alert-sink-stub.jsonl")
TAG_C, TAG_S = "steward-collector-silent", "steward-missed-runs"
RUN_SLOT = 120
FAILS = []


def utc(ts=None):
    return datetime.datetime.fromtimestamp(ts or time.time(), datetime.timezone.utc).strftime(
        "%Y-%m-%dT%H:%M:%SZ")


def say(text):
    print("[%s] %s" % (utc(), text), flush=True)


def ok(step, detail=""):
    say("PASS  %s%s" % (step, (": " + detail) if detail else ""))


def bad(step, detail=""):
    FAILS.append(step)
    say("FAIL  %s%s" % (step, (": " + detail) if detail else ""))


def check(cond, step, detail=""):
    (ok if cond else bad)(step, detail)
    return cond


def sha256(path):
    with open(path, "rb") as fh:
        return hashlib.sha256(fh.read()).hexdigest()


def read(path):
    try:
        with open(path) as fh:
            return fh.read()
    except OSError:
        return ""


def sink(home=None):
    path = SINK_LOG if home is None else os.path.join(home, ".hermes", "logs",
                                                       "alert-sink-stub.jsonl")
    return [json.loads(l) for l in read(path).splitlines() if l.strip()]


def calls(tag, close):
    return [c for c in sink() if c["tag"] == tag and c["close"] == close]


def make_home(home, script, config=None):
    """A throwaway home holding the script, the stand-in sink and the settings."""
    hermes = os.path.join(home, ".hermes")
    for d in ("scripts", "state", "logs"):
        os.makedirs(os.path.join(hermes, d), exist_ok=True)
    shutil.copy(script, os.path.join(hermes, "scripts", "gateway-deadman.py"))
    stub = os.path.join(hermes, "scripts", "alert-sink.sh")
    shutil.copy(os.path.join(PART, "twin", "alert-sink-stub.py"), stub)
    os.chmod(stub, 0o755)
    if config is not None:
        with open(os.path.join(hermes, "scripts", "outside-check.json"), "w") as fh:
            json.dump(config, fh, indent=1)
    return hermes


def gateway_beat(hermes, pid=None):
    """This rig plays the gateway: a fresh heartbeat with a live pid."""
    with open(os.path.join(hermes, "state", "gateway.heartbeat"), "w") as fh:
        json.dump({"pid": pid or os.getpid(),
                   "updated_at": datetime.datetime.now(datetime.timezone.utc).isoformat()}, fh)


# ------------------------------------------------------------------ gateway phase
def phase_gateway():
    """Criterion 4 on the twin: the unit suite (it runs the live file and the
    delivered file side by side), then the two existing checks of the dead-man,
    --dry-run and --simulate-stale, on the twin's own synced gateway heartbeat."""
    say("unit suite inside the twin: python3 -m unittest discover -s tests -p 'test_*.py' -v")
    p = subprocess.run([PY, "-m", "unittest", "discover", "-s", "tests", "-p", "test_*.py", "-v"],
                       cwd=PART, capture_output=True, text=True, timeout=600,
                       env={"HOME": os.environ.get("HOME", "/home/hermes"),
                            "PATH": "/usr/local/bin:/usr/bin:/bin", "TMPDIR": RIG})
    print(p.stderr[-6000:], flush=True)
    check(p.returncode == 0 and "\nOK" in p.stderr, "G1 unit suite in the twin", "rc=%s" % p.returncode)

    twin_hb = "/opt/twin/hermes-home/state/gateway.heartbeat"
    twin_live = "/opt/twin/hermes-home/scripts/gateway-deadman.py"
    base = os.path.join(PART, "baseline", "gateway-deadman.live.py")
    say("live file in the twin's synced estate home: sha256 %s" % sha256(twin_live))
    say("baseline copy in the part:                  sha256 %s" % sha256(base))
    check(sha256(twin_live) == sha256(base), "G2 the baseline is the file the twin synced from live")
    seen = {}
    for name, script in (("live", twin_live), ("delivered", os.path.join(PART, "gateway-deadman.py"))):
        home = os.path.join(RIG, "gw-" + name)
        hermes = make_home(home, script)
        shutil.copy(twin_hb, os.path.join(hermes, "state", "gateway.heartbeat"))
        out = []
        for args in (["--dry-run"], ["--simulate-stale"], []):
            r = subprocess.run([PY, os.path.join(hermes, "scripts", "gateway-deadman.py")] + args,
                               capture_output=True, text=True, timeout=120,
                               env={"HOME": home, "PATH": "/usr/local/bin:/usr/bin:/bin"})
            out.append({"args": args, "rc": r.returncode, "stdout": r.stdout, "stderr": r.stderr,
                        # lines of the added part are set aside for the comparison
                        "stdout_gateway": [l for l in r.stdout.splitlines()
                                           if not l.startswith("outside-check")]})
        seen[name] = {"runs": [{k: v for k, v in o.items() if k != "stdout"} for o in out],
                      "sink": [c["argv"] for c in sink(home)],
                      "log": read(os.path.join(hermes, "logs", "gateway-deadman.log")),
                      "state": read(os.path.join(hermes, "state", "gateway-deadman-state.json"))}
        say("--- %s file: --dry-run, --simulate-stale, plain run (stand-in sink)" % name)
        for o in out:
            print("  args=%s rc=%s stdout=%r stderr=%r" % (o["args"], o["rc"], o["stdout"], o["stderr"]))
        print("  sink calls: %d; tags: %s" % (len(seen[name]["sink"]),
                                               [a[a.index("--tag") + 1] for a in seen[name]["sink"]]))
        print("  log:\n    " + seen[name]["log"].replace("\n", "\n    "), flush=True)

    import re

    def mask(obj):
        return re.sub(r"\d+(\.\d+)?", "N", json.dumps(obj, sort_keys=True).replace("gw-live", "gw-X")
                      .replace("gw-delivered", "gw-X"))
    check(mask(seen["live"]) == mask(seen["delivered"]),
          "G3 --dry-run, --simulate-stale and a plain run give the same exit code, output, "
          "sink calls, log and state from the live file and the delivered file (numbers "
          "masked; the delivered file's own 'outside-check' line in --dry-run set aside)")
    tags = [a[a.index("--tag") + 1] for a in seen["delivered"]["sink"]]
    check(tags[:2] == ["deadman-selftest", "deadman-selftest"], "G4 the self-test walked the "
          "alert path (alert + close under tag deadman-selftest)", str(tags))


# ------------------------------------------------------------------ live phase
class Collector:
    def __init__(self):
        self.proc = None
        self.out = open(os.path.join(RIG, "collector.out"), "a")

    def start(self):
        env = {"HOME": os.environ.get("HOME", "/home/hermes"),
               "PATH": "/usr/local/bin:/usr/bin:/bin", "HERMES_KANBAN_HOME": ESTATE,
               "STEWARD_KANBAN_CMD": "/opt/twin/hermes-agent/hermes",
               "STEWARD_COLLECTOR_CONFIG": os.path.join(COLLECTOR, "collector.json")}
        self.proc = subprocess.Popen([PY, os.path.join(COLLECTOR, "collector.py"), "--loop", "120",
                                      "--quiet"], env=env, stdout=self.out, stderr=self.out,
                                     stdin=subprocess.DEVNULL, start_new_session=True)
        say("collector started: pid %d (collector.py --loop, one run a minute)" % self.proc.pid)

    def kill(self):
        os.killpg(self.proc.pid, signal.SIGKILL)
        self.proc.wait()
        say("collector killed: SIGKILL to process group %d" % self.proc.pid)


class Timer(threading.Thread):
    """The launcher's minute timer (stand-in for the twin's host timer unit)."""

    def __init__(self):
        super().__init__(daemon=True)
        self.on = threading.Event()
        self.busy = threading.Lock()
        self.ticks = 0

    def env(self):
        return {"HOME": os.environ.get("HOME", "/home/hermes"),
                "PATH": "/usr/local/bin:/usr/bin:/bin", "HERMES_KANBAN_HOME": ESTATE,
                "HERMES_HOME": STEWARD_HOME, "STEWARD_HERMES_HOME": STEWARD_HOME,
                "PYTHONPATH": "/opt/twin/hermes-agent", "STEWARD_PREFLIGHT_PYTHON": PY,
                "STEWARD_LAUNCHER_DIR": LAUNCHER_DIR, "STEWARD_RETRY_FIRST_S": "0",
                "STEWARD_RUN_LIMIT_S": "30",
                "STEWARD_HERMES_CMD": "sh " + os.path.join(RIG, "stubs", "ok.sh")}

    def tick(self):
        with self.busy:
            r = subprocess.run([PY, os.path.join(RUNNER, "launcher.py"), "tick"], env=self.env(),
                               capture_output=True, text=True, timeout=120, cwd=RIG)
            self.ticks += 1
            with open(os.path.join(RIG, "launcher-ticks.log"), "a") as fh:
                fh.write("[%s] tick rc=%s %s %s\n" % (utc(), r.returncode,
                                                      r.stdout.strip()[-300:], r.stderr.strip()[-300:]))

    def run(self):
        while True:
            if self.on.is_set():
                try:
                    self.tick()
                except Exception as exc:            # keep the timer alive
                    say("launcher tick error: %r" % (exc,))
            time.sleep(60)

    def stop(self):
        self.on.clear()
        with self.busy:                             # let a tick in flight end
            pass


class Cron(threading.Thread):
    """The crontab line, every 300 s:
    flock -n <scripts>/.gateway-deadman.lock python3 <scripts>/gateway-deadman.py >> log 2>&1"""

    def __init__(self):
        super().__init__(daemon=True)
        self.starts = []

    def run(self):
        lock = os.path.join(HERMES, "scripts", ".gateway-deadman.lock")
        log = os.path.join(HERMES, "logs", "gateway-deadman.log")
        nxt = time.time()
        while True:
            gateway_beat(HERMES)
            self.starts.append(time.time())
            with open(log, "a") as fh:
                subprocess.Popen(["flock", "-n", lock, PY, SCRIPT], stdout=fh, stderr=fh,
                                 stdin=subprocess.DEVNULL,
                                 env={"HOME": HOME, "PATH": "/usr/local/bin:/usr/bin:/bin",
                                      "HERMES_KANBAN_HOME": ESTATE})
            nxt += 300
            time.sleep(max(0, nxt - time.time()))


def beat(name):
    try:
        return float(read(os.path.join(CONTROL, "heartbeat-" + name)).strip())
    except ValueError:
        return None


def wait_for(cond, timeout, every=1.0):
    end = time.time() + timeout
    while time.time() < end:
        got = cond()
        if got:
            return got
        time.sleep(every)
    return cond()


def launcher_runs():
    return [l for l in read(os.path.join(LAUNCHER_DIR, "launcher-runs.jsonl")).splitlines() if l.strip()]


def first_waiting(last):
    best = None
    for line in read(os.path.join(CONTROL, "events.jsonl")).splitlines():
        try:
            at = json.loads(line).get("at")
            ts = datetime.datetime.fromisoformat(at.replace("Z", "+00:00")).timestamp()
        except Exception:
            continue
        if ts >= int(last) and (best is None or ts < best):
            best = ts
    return best


def direct_flag():
    try:
        return json.loads(read(os.path.join(CONTROL, "direct-mode.json")))
    except ValueError:
        return None


def show_call(c):
    print("    sink call at %s: tag=%s channel=%s close=%s\n      title: %s\n      body: %s"
          % (utc(c["at"]), c["tag"], c["channel"], c["close"], c["title"],
             c["body"].replace("\n", "\n            ")), flush=True)


def setup_live():
    shutil.rmtree(RIG, ignore_errors=True)
    for d in (CONTROL, os.path.join(ESTATE, "steward", "out"), os.path.join(ESTATE, "steward", "ledger"),
              os.path.join(RIG, "stubs"), LAUNCHER_DIR):
        os.makedirs(d)
    cfg = {"collector_silent_s": 300, "run_slot_s": RUN_SLOT, "missed_runs": 2, "watch_s": 290,
           "poll_s": 20,
           "direct_on_cmd": [PY, os.path.join(COLLECTOR, "collector.py"), "direct-mode", "on",
                             "--reason", "{reason}"],
           "direct_off_cmd": [PY, os.path.join(COLLECTOR, "collector.py"), "direct-mode", "off",
                              "--reason", "{reason}"]}
    make_home(HOME, os.path.join(PART, "gateway-deadman.py"), cfg)
    say("settings on the twin: %s" % json.dumps(cfg))
    with open(os.path.join(CONTROL, "mode.json"), "w") as fh:
        json.dump({"mode": "active", "shadow": False, "paused": False, "demoted": None,
                   "updated_by": "rig", "updated_at": utc()}, fh)
    with open(os.path.join(RIG, "stubs", "ok.sh"), "w") as fh:
        fh.write("#!/bin/sh\necho ran >> %s\nexit 0\n" % os.path.join(RIG, "stubs", "ok.mark"))
    # steward home with the launcher's precondition fixture (as the runner part's own rig)
    plugin = os.path.join(STEWARD_HOME, "plugins", "steward-tools")
    os.makedirs(plugin)
    with open(os.path.join(plugin, "plugin.yaml"), "w") as fh:
        fh.write("name: steward-tools\n")
    with open(os.path.join(plugin, "steward_tools_guard.py"), "w") as fh:
        fh.write("# stub\n")
    with open(os.path.join(plugin, "__init__.py"), "w") as fh:
        fh.write("def register(ctx):\n    ctx.register_hook('pre_tool_call', lambda **kw: None)\n")
    with open(os.path.join(STEWARD_HOME, "config.yaml"), "w") as fh:
        fh.write("model:\n  default: glm53\n  provider: custom:LiteLLM\n"
                 "providers:\n  litellm:\n    api: http://127.0.0.1:8099/v1\n    name: LiteLLM\n"
                 "    api_key: OUTSIDE_CHECK_RIG_PLACEHOLDER_NOT_A_SECRET\n"
                 "    transport: chat_completions\n"
                 "plugins:\n  enabled:\n  - steward-tools\n"
                 "approvals:\n  mode: deny\nkanban:\n  dispatch_in_gateway: false\n")
    stub = os.path.join(HERMES, "scripts", "alert-sink.sh")
    say("alert sink in this home: %s sha256 %s (stand-in: sha256 %s)"
        % (stub, sha256(stub), sha256(os.path.join(PART, "twin", "alert-sink-stub.py"))))
    say("delivered script sha256 %s" % sha256(SCRIPT))


def phase_live():
    setup_live()
    collector, timer, cron = Collector(), Timer(), Cron()
    collector.start()
    timer.on.set()
    timer.start()
    cron.start()
    say("crontab stand-in started: the script runs every 300 s from %s" % utc())

    # ---- warm-up: both heartbeats are written, nothing alerts
    wait_for(lambda: beat("collector") and beat("steward"), 150)
    first = beat("collector")
    wait_for(lambda: beat("collector") and beat("collector") > first, 150)
    say("heartbeat-collector=%s heartbeat-steward=%s launcher runs=%d"
        % (read(os.path.join(CONTROL, "heartbeat-collector")).strip(),
           read(os.path.join(CONTROL, "heartbeat-steward")).strip(), len(launcher_runs())))
    check(beat("collector") and beat("steward") and not sink(),
          "W1 both heartbeats are being written and nothing has alerted",
          "sink calls=%d" % len(sink()))

    # ---- A: kill the collector
    seen = beat("collector")
    wait_for(lambda: beat("collector") > seen, 90, 0.5)
    time.sleep(20)
    collector.kill()
    t_kill = time.time()
    last_beat = beat("collector")
    say("A: collector killed %.0f s after its last heartbeat (%s)" % (t_kill - last_beat, utc(last_beat)))
    got = wait_for(lambda: calls(TAG_C, False), 345, 0.5)
    if check(bool(got), "A1 killing the collector raises the alert"):
        a = got[0]
        show_call(a)
        say("A: kill -> alert %.1f s; last heartbeat -> alert %.1f s" % (a["at"] - t_kill, a["at"] - last_beat))
        check(a["at"] - t_kill <= 300, "A2 the alert is raised within 5 minutes of the kill",
              "%.1f s" % (a["at"] - t_kill))
        check(300 <= a["at"] - last_beat <= 315, "A3 it is raised when the silence reaches 5 minutes",
              "%.1f s of silence" % (a["at"] - last_beat))
        check(a["channel"] == "both", "A4 through the sink on both channels", a["channel"])
    n = len(cron.starts)
    wait_for(lambda: len(cron.starts) > n, 310)
    time.sleep(30)
    say("A: a later run of the script started at %s" % utc(cron.starts[-1]))
    check(len(calls(TAG_C, False)) == 1 and not calls(TAG_C, True),
          "A5 one alert for the incident: the next run does not repeat it",
          "alerts=%d clears=%d" % (len(calls(TAG_C, False)), len(calls(TAG_C, True))))
    check(beat("collector") == last_beat and collector.proc.poll() is not None,
          "A6 alert only: nothing restarted the collector (heartbeat unchanged since the kill)")
    collector.start()
    t_back = time.time()
    got = wait_for(lambda: calls(TAG_C, True), 200, 0.5)
    if check(bool(got), "A7 recovery clears it"):
        show_call(got[0])
        check(len(got) == 1 and got[0]["channel"] == "both" and "\n" not in got[0]["body"],
              "A8 one line when it clears, through the sink on both channels",
              "%.0f s after the collector came back" % (got[0]["at"] - t_back))

    # ---- B: stop the steward timer
    timer.stop()
    runs_before = len(launcher_runs())
    last_run = beat("steward")
    say("B: steward timer stopped; heartbeat-steward=%d (%s); launcher runs so far=%d"
        % (last_run, utc(last_run), runs_before))
    with open(os.path.join(CONTROL, "events.jsonl"), "a") as fh:
        fh.write(json.dumps({"id": "ev-oc-twin-b", "type": "alert", "board": "twin-rig", "card": None,
                             "label": "normal", "at": utc()}) + "\n")
    waiting = first_waiting(last_run)
    say("B: events waiting since %s (first event written after the last run)" % utc(waiting))
    got = wait_for(lambda: calls(TAG_S, False), 2 * RUN_SLOT + 60, 0.5)
    if check(bool(got), "B1 stopping the steward timer raises the alert"):
        a = got[0]
        show_call(a)
        say("B: first waiting event -> alert %.1f s (run slot %d s)" % (a["at"] - waiting, RUN_SLOT))
        check(2 * RUN_SLOT <= a["at"] - waiting <= 2 * RUN_SLOT + 20,
              "B2 it is raised after 2 missed runs, not before",
              "%.1f s after the first waiting event; one slot is %d s" % (a["at"] - waiting, RUN_SLOT))
        check("MISSED 2 RUNS" in a["title"] and a["channel"] == "both",
              "B3 the alert names 2 missed runs and goes through both channels", a["title"])
        flag = direct_flag()
        say("B: control/direct-mode.json = %s" % json.dumps(flag))
        check(bool(flag and flag.get("on")) and "told to switch to direct mode" in a["body"],
              "B4 the collector is told to switch to direct mode (flag written by the collector's "
              "own command line)")
    n = len(cron.starts)
    wait_for(lambda: len(cron.starts) > n, 310)
    time.sleep(30)
    check(len(calls(TAG_S, False)) == 1 and not calls(TAG_S, True),
          "B5 one alert for the incident: the next run does not repeat it")
    check(len(launcher_runs()) == runs_before and beat("steward") == last_run,
          "B6 alert only: nothing started a steward run (run records and heartbeat unchanged)")
    timer.on.set()
    timer.tick()
    t_back = time.time()
    got = wait_for(lambda: calls(TAG_S, True), 120, 0.5)
    if check(bool(got), "B7 recovery clears it"):
        show_call(got[0])
        flag = direct_flag()
        say("B: control/direct-mode.json = %s" % json.dumps(flag))
        check(len(got) == 1 and "\n" not in got[0]["body"] and flag is not None and not flag.get("on"),
              "B8 one line when it clears, and direct mode is switched off again",
              "%.0f s after the timer came back" % (got[0]["at"] - t_back))

    # ---- the whole run
    tags = sorted({c["tag"] for c in sink()})
    check(tags == [TAG_C, TAG_S] and len(sink()) == 4,
          "Z1 the sink was called 4 times in all: one alert and one clear for each",
          "tags=%s calls=%d" % (tags, len(sink())))
    say("--- the script's own log (%s)" % os.path.join(HERMES, "logs", "gateway-deadman.log"))
    print(read(os.path.join(HERMES, "logs", "gateway-deadman.log")), flush=True)
    say("--- its state file")
    print(read(os.path.join(HERMES, "state", "outside-check-state.json")), flush=True)
    say("--- launcher ticks")
    print(read(os.path.join(RIG, "launcher-ticks.log"))[-3000:], flush=True)
    collector.kill()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--phase", choices=["gateway", "live"], required=True)
    args = ap.parse_args()
    os.makedirs(RIG, exist_ok=True)
    say("hostname=%s uid=%d python=%s host-home-absent=%s"
        % (os.uname().nodename, os.getuid(), sys.version.split()[0],
           "yes" if not os.path.exists("/home/arch") else "NO"))
    (phase_gateway if args.phase == "gateway" else phase_live)()
    say("RESULT phase %s: %s" % (args.phase, "PASS" if not FAILS else "FAIL %s" % FAILS))
    return 1 if FAILS else 0


if __name__ == "__main__":
    sys.exit(main())
