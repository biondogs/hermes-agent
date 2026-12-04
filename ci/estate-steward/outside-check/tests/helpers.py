"""Test rig: a throwaway home with a stand-in alert sink. Nothing here can reach a
real bot or repository: the sink is twin/alert-sink-stub.py and HOME is a temp dir."""
import datetime
import importlib.util
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time

PART = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
NEW = os.environ.get("OUTSIDE_CHECK_SCRIPT") or os.path.join(PART, "gateway-deadman.py")
BASELINE = os.path.join(PART, "baseline", "gateway-deadman.live.py")
STUB = os.path.join(PART, "twin", "alert-sink-stub.py")


MOCK_JOURNALCTL = """#!/usr/bin/env python3
import json, os, sys
a = sys.argv[1:]
unit = a[a.index("-u") + 1]
path = os.path.join("__HOME__", "journal", unit + ".jsonl")
lines = open(path).read().splitlines() if os.path.exists(path) else []
if "--after-cursor" in a:
    cur = a[a.index("--after-cursor") + 1]
    seen = [i for i, l in enumerate(lines) if json.loads(l)["__CURSOR"] == cur]
    lines = lines[seen[0] + 1:] if seen else lines
else:
    lines = lines[-int(a[a.index("-n") + 1]):]
print("\\n".join(lines))
"""
MOCK_SYSTEMCTL = """#!/usr/bin/env python3
import os
p = os.path.join("__HOME__", "systemctl-active")
print(open(p).read().strip() if os.path.exists(p) else "active")
"""


def iso(ts):
    return datetime.datetime.fromtimestamp(ts, datetime.timezone.utc).strftime(
        "%Y-%m-%dT%H:%M:%SZ")


class Rig:
    """One throwaway home: ~/.hermes/{scripts,state,logs} and, on request, the
    steward control folder under it (the estate home is ~/.hermes, as live)."""

    def __init__(self, script=NEW, steward=True, config=None):
        self.home = tempfile.mkdtemp(prefix="oc-rig-")
        self.hermes = os.path.join(self.home, ".hermes")
        for d in ("scripts", "state", "logs"):
            os.makedirs(os.path.join(self.hermes, d))
        self.script = os.path.join(self.hermes, "scripts", "gateway-deadman.py")
        shutil.copy(script, self.script)
        sink = os.path.join(self.hermes, "scripts", "alert-sink.sh")
        shutil.copy(STUB, sink)
        os.chmod(sink, 0o755)
        self.control = os.path.join(self.hermes, "steward", "control")
        if steward:
            os.makedirs(self.control)
        self.direct_log = os.path.join(self.home, "direct-calls.txt")
        for name, body in (("journalctl", MOCK_JOURNALCTL), ("systemctl", MOCK_SYSTEMCTL)):
            path = os.path.join(self.home, "mock-" + name)
            with open(path, "w") as fh:
                fh.write(body.replace("__HOME__", self.home))
            os.chmod(path, 0o755)
        self.journal_seq = 0
        cfg = {"watch_s": 0,
               "journalctl_cmd": [os.path.join(self.home, "mock-journalctl")],
               "systemctl_cmd": [os.path.join(self.home, "mock-systemctl")]}
        cfg.update(config or {})
        self.set_config(cfg)
        self.gateway_alive()

    def close(self):
        shutil.rmtree(self.home, ignore_errors=True)

    # ---- files
    def set_config(self, cfg):
        with open(os.path.join(self.hermes, "scripts", "outside-check.json"), "w") as fh:
            json.dump(cfg, fh)

    def direct_cmds(self, fail=False):
        """Settings for a direct-mode command that records its arguments (and for the
        stand-in journalctl and systemctl, so a step never reads this machine's journal)."""
        code = ("import sys; open(%r, 'a').write(' '.join(sys.argv[1:]) + '\\n'); "
                "sys.exit(%d)" % (self.direct_log, 3 if fail else 0))
        return {"direct_on_cmd": [sys.executable, "-c", code, "on", "{reason}"],
                "direct_off_cmd": [sys.executable, "-c", code, "off", "{reason}"],
                "journalctl_cmd": [os.path.join(self.home, "mock-journalctl")],
                "systemctl_cmd": [os.path.join(self.home, "mock-systemctl")]}

    def direct_calls(self):
        if not os.path.exists(self.direct_log):
            return []
        with open(self.direct_log) as fh:
            return fh.read().splitlines()

    def gateway_heartbeat(self, age=5, pid=None):
        when = datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(seconds=age)
        with open(os.path.join(self.hermes, "state", "gateway.heartbeat"), "w") as fh:
            json.dump({"pid": os.getpid() if pid is None else pid,
                       "updated_at": when.isoformat()}, fh)

    def gateway_alive(self):
        self.gateway_heartbeat(age=5)

    def journal(self, unit, *messages, at=None):
        """Append journal lines for an estate-steward-<unit>.service (stand-in journalctl)."""
        os.makedirs(os.path.join(self.home, "journal"), exist_ok=True)
        path = os.path.join(self.home, "journal", "estate-steward-%s.service.jsonl" % unit)
        with open(path, "a") as fh:
            for msg in messages:
                self.journal_seq += 1
                fh.write(json.dumps({"__CURSOR": "c%d" % self.journal_seq, "MESSAGE": msg,
                                     "__REALTIME_TIMESTAMP": str(int((at or time.time()) * 1e6))}) + "\n")

    def fail(self, unit, n=1, at=None):
        self.journal(unit, *["Failed with result 'exit-code'."] * n, at=at)

    def success(self, unit, at=None):
        self.journal(unit, "Finished estate-steward-%s.service." % unit, at=at)

    def beat(self, name, age=0, text=None):
        with open(os.path.join(self.control, "heartbeat-" + name), "w") as fh:
            fh.write(text if text is not None else "%d\n" % (time.time() - age))

    def event(self, age=0, at=True):
        ev = {"id": "ev-%d" % (time.time() * 1000), "type": "alert", "board": "b",
              "card": None, "label": "normal"}
        if at:
            ev["at"] = iso(time.time() - age)
        path = os.path.join(self.control, "events.jsonl")
        with open(path, "a") as fh:
            fh.write(json.dumps(ev) + "\n")
        if not at:
            os.utime(path, (time.time() - age, time.time() - age))

    # ---- running
    def run(self, *args, timeout=60, env_extra=None):
        env = {"HOME": self.home, "PATH": os.environ.get("PATH", "/usr/bin:/bin")}
        env.update(env_extra or {})
        return subprocess.run([sys.executable, self.script] + list(args), env=env,
                              capture_output=True, text=True, timeout=timeout)

    def sink(self):
        path = os.path.join(self.hermes, "logs", "alert-sink-stub.jsonl")
        if not os.path.exists(path):
            return []
        with open(path) as fh:
            return [json.loads(line) for line in fh if line.strip()]

    def log(self):
        path = os.path.join(self.hermes, "logs", "gateway-deadman.log")
        if not os.path.exists(path):
            return []
        with open(path) as fh:
            return fh.read().splitlines()

    def state(self, name="outside-check-state.json"):
        path = os.path.join(self.hermes, "state", name)
        if not os.path.exists(path):
            return None
        with open(path) as fh:
            return json.load(fh)


def load_module(home):
    """Import the delivered script as a module with HOME pointing at ``home``."""
    old = os.environ.get("HOME")
    os.environ["HOME"] = home
    try:
        spec = importlib.util.spec_from_file_location("gateway_deadman_under_test", NEW)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
    finally:
        if old is None:
            os.environ.pop("HOME", None)
        else:
            os.environ["HOME"] = old
    return mod
