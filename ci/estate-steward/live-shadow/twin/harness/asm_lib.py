#!/usr/bin/env python3
"""Library for the assembled-steward twin legs (card t_c2870d63, QA, sw-qa). Runs INSIDE the estate twin
as root. Builds one rig = a fresh estate home (boards made with the kanban command line), the steward's
own Hermes home (a clone of the home the profile part installed), and starts the real parts of the
assembled tree on it: collector, launcher, sender, listener, steward-ctl, the steward tools plugin with
its guard, and the outside check. Stand-ins (stated in every result): the operating-system timer is a
loop (ticker.py; the twin has no init), the model is the twin's scripted mock (steps_mock.py of the
runner part, with an optional per-step hold), the bot is the twin's fake Telegram, the alert sink of the
outside check is the part's stub. Nothing here reaches outside the twin; the token is a fake.
"""
import glob
import grp
import json
import os
import pwd
import re
import shutil
import signal
import subprocess
import sys
import time
import urllib.request

SRC = os.environ.get("QA_SRC", "/opt/qa-asm/src")
PROG = "/opt/qa-asm/prog"
PY = "/usr/bin/python3"
HERMES_SRC = "/opt/twin/hermes-agent"
BOARDS = ["default", "software-co", "skipjack", "gaudi"]
FAKE_TOKEN = "faketoken-qa-asm-not-a-secret"
OPERATOR = "7772026"
INSTALLED_HOME = os.environ.get("LSP_INSTALLED_HOME", "/home/hermes-steward/.hermes")
HS_STUB_PORT = 18888
RESULTS = []


def utc(ts=None):
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() if ts is None else ts))


def say(msg):
    print("[%s] %s" % (utc(), msg), flush=True)


def record(line, ok, detail):
    RESULTS.append({"line": line, "result": "PASS" if ok else "FAIL", "detail": detail, "at": utc()})
    print("RESULT %-4s %s :: %s" % ("PASS" if ok else "FAIL", line, detail), flush=True)


def user_kw(name):
    pw = pwd.getpwnam(name)
    return dict(user=pw.pw_uid, group=pw.pw_gid, extra_groups=[grp.getgrnam("estate").gr_gid]), pw


def sh(cmd, user=None, env=None, cwd="/tmp", timeout=300, check=False):
    e = dict(os.environ)
    e.update(env or {})
    extra = {}
    if user:
        extra, pw = user_kw(user)
        e["HOME"] = pw.pw_dir
    p = subprocess.run(cmd, capture_output=True, text=True, env=e, cwd=cwd, timeout=timeout, **extra)
    if check and p.returncode:
        raise RuntimeError("%s -> %s %s" % (cmd, p.returncode, (p.stderr or p.stdout)[-400:]))
    return p


def spawn(cmd, user, env, log, cwd="/tmp"):
    extra, pw = user_kw(user)
    e = dict(os.environ)
    e["HOME"] = pw.pw_dir
    e.update(env)                      # an explicit HOME in env wins (the outside check keeps its state under ~/.hermes)
    fh = open(log, "a")
    return subprocess.Popen(cmd, stdout=fh, stderr=subprocess.STDOUT, env=e, cwd=cwd, start_new_session=True,
                            stdin=subprocess.DEVNULL, **extra)


def kill_tree(p, sig=signal.SIGTERM):
    try:
        os.killpg(os.getpgid(p.pid), sig)
    except (OSError, ProcessLookupError):
        pass


def procs_with(pattern):
    out = []
    for pid in filter(str.isdigit, os.listdir("/proc")):
        try:
            cmd = open("/proc/%s/cmdline" % pid, "rb").read().replace(b"\0", b" ").decode(errors="replace")
        except OSError:
            continue
        if pattern in cmd and int(pid) != os.getpid():
            out.append((int(pid), cmd.strip()))
    return out


def http(url, payload=None, timeout=10):
    data = json.dumps(payload).encode() if payload is not None else None
    req = urllib.request.Request(url, data=data, headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode() or "{}")


def read_lines(path):
    try:
        with open(path, errors="replace") as fh:
            return [l for l in fh.read().splitlines() if l.strip()]
    except OSError:
        return []


def jl(path):
    out = []
    for l in read_lines(path):
        try:
            out.append(json.loads(l))
        except ValueError:
            pass
    return out


def own(path, user="hermes", group="estate", mode=None):
    pw = pwd.getpwnam(user)
    os.chown(path, pw.pw_uid, grp.getgrnam(group).gr_gid)
    if mode is not None:
        os.chmod(path, mode)


def write_as(path, text, user="hermes", mode=0o640, group="estate"):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w") as fh:
        fh.write(text)
    own(path, user, group, mode)


class Rig:
    def __init__(self, name, mock_port, tg_port, run_limit_s=None, hold_mock=True):
        self.name = name
        self.root = "/tmp/qa-" + name
        self.estate = self.root + "/estate"
        self.st = self.estate + "/steward"
        self.control, self.out, self.ledger = self.st + "/control", self.st + "/out", self.st + "/ledger"
        self.shome = "/home/hermes-steward/qa-%s-home" % name
        self.logs = self.root + "/logs"
        self.mock_port, self.tg_port = mock_port, tg_port
        self.tg = "http://127.0.0.1:%d" % tg_port
        self.run_limit_s = run_limit_s
        self.procs = {}
        self.hold_mock = hold_mock

    # ---------------------------------------------------------------- env
    def henv(self, home=None):
        return {"HERMES_HOME": home or self.estate, "HERMES_KANBAN_HOME": self.estate,
                "PYTHONPATH": HERMES_SRC, "PATH": "/usr/bin:/bin"}

    def collector_env(self):
        e = self.henv()
        e.update({"STEWARD_KANBAN_CMD": PY + " -m hermes_cli.main",
                  "STEWARD_COLLECTOR_CONFIG": self.root + "/collector.json",
                  "STEWARD_BOT_TOKEN": FAKE_TOKEN, "STEWARD_OPERATOR_CHAT_ID": OPERATOR, "STEWARD_TG_API": self.tg})
        return e

    def runner_env(self):
        e = self.henv()
        e.update({"STEWARD_BOT_TOKEN": FAKE_TOKEN, "STEWARD_OPERATOR_CHAT_ID": OPERATOR, "STEWARD_TG_API": self.tg})
        return e

    def launcher_env(self, prompt=None, limit=None):
        e = {"HERMES_KANBAN_HOME": self.estate, "PYTHONPATH": HERMES_SRC, "PATH": "/usr/local/bin:/usr/bin:/bin",
             "STEWARD_HERMES_HOME": self.shome, "STEWARD_HERMES_CMD": PY + " -m hermes_cli.main",
             "STEWARD_PREFLIGHT_PYTHON": PY}
        if prompt:
            e["STEWARD_PROMPT"] = prompt
        lim = limit or self.run_limit_s
        if lim:
            e["STEWARD_RUN_LIMIT_S"] = str(lim)
        return e

    # ---------------------------------------------------------------- build
    def teardown(self):
        self.stop_steward_daemons()
        for pat in (self.root, self.shome):
            for pid, _cmd in procs_with(pat):
                try:
                    os.kill(pid, signal.SIGKILL)
                except OSError:
                    pass
        time.sleep(1)
        shutil.rmtree(self.root, ignore_errors=True)
        shutil.rmtree(self.shome, ignore_errors=True)

    def build(self):
        self.teardown()
        os.makedirs(self.logs, exist_ok=True)
        os.chmod(self.logs, 0o777)
        os.chmod(self.root, 0o755)
        os.makedirs(self.estate)
        own(self.estate, "hermes", "estate", 0o2775)
        for b in BOARDS:
            self.kanban("boards", "create", b)
        self.reshare()
        for d, mode in ((self.st, 0o2755), (self.control, 0o750), (self.ledger, 0o750), (self.out, 0o2770)):
            os.makedirs(d, exist_ok=True)
            own(d, "hermes", "estate", mode)
        write_as(self.control + "/mode.json", json.dumps(
            {"mode": "active", "shadow": False, "paused": False, "demoted": None, "updated_by": "qa-asm-rig",
             "updated_at": utc(time.time() - 86400)}) + "\n", mode=0o644)
        write_as(self.control + "/heartbeat-steward", "%d\n" % int(time.time()), mode=0o664)
        cfg = {"drift_sources": [], "kanban_cmd": [PY, "-m", "hermes_cli.main"], "watchlist_file": "", "cron_dbs": [],
               "hjobs_dir": self.estate + "/hjobs", "gateway_heartbeat": "", "alerts_file": ""}
        self.write_collector_config(cfg)
        # the steward home: a clone of the home the profile part installed (same plugin, config, hindsight config)
        ign = shutil.ignore_patterns("sessions", "state.db*", "logs", "launcher", "steward", "memories", "gateway*",
                                     "*.lock", "__pycache__", ".hermes_history", "cache", "checkpoints", "kanban")
        shutil.copytree(INSTALLED_HOME, self.shome, symlinks=True, ignore=ign)
        sh(["chown", "-R", "hermes:estate", self.shome])
        cfgp = self.shome + "/config.yaml"
        text = open(cfgp).read()
        text = re.sub(r"api: http://[^\s]+/v1", "api: http://127.0.0.1:%d/v1" % self.mock_port, text)
        open(cfgp, "w").write(text)
        envp = self.shome + "/.env"      # the installed home's non-secret .env pins the estate path: point it at this rig
        etext = open(envp).read()
        etext = re.sub(r"(?m)^HERMES_KANBAN_HOME=.*$", "HERMES_KANBAN_HOME=" + self.estate, etext)
        open(envp, "w").write(etext)
        sh(["chgrp", "-R", "estate", self.shome])
        sh(["chmod", "-R", "g-w", self.shome + "/plugins", cfgp])
        sh(["chown", "hermes-steward:estate", self.shome])
        os.chmod(self.shome, 0o2750)
        os.makedirs(self.estate + "/hjobs", exist_ok=True)
        own(self.estate + "/hjobs", "hermes", "estate", 0o2775)
        for prof in ("sw-dev-a", "sw-dev-b", "sw-qa", "sw-reviewer", "sw-devops", "distiller", "default", "sj-ops"):
            os.makedirs(self.estate + "/profiles/" + prof, exist_ok=True)   # the tools check an assignee against these
        sh(["chown", "-R", "hermes:estate", self.estate + "/profiles"])
        link = self.estate + "/hjobs/steward-launcher"
        os.symlink(self.shome + "/launcher/jobs/steward-launcher", link)
        self.ensure_stub()

    def write_collector_config(self, cfg):
        write_as(self.root + "/collector.json", json.dumps(cfg, indent=1), mode=0o644)

    def reshare(self):
        sh(["sh", "-c", "find %s -type d -exec chmod g+ws {} + 2>/dev/null; find %s/kanban* -name 'kanban.db*' "
            "-exec chmod g+w {} + 2>/dev/null; chgrp -R estate %s 2>/dev/null; true" % (
                self.estate + "/kanban", self.estate, self.estate)])
        sh(["sh", "-c", "chmod g+w %s/kanban.db* 2>/dev/null; true" % self.estate])

    def ensure_stub(self):
        import socket
        s = socket.socket()
        s.settimeout(1)
        up = s.connect_ex(("127.0.0.1", HS_STUB_PORT)) == 0
        s.close()
        if not up:
            spawn([PY, SRC + "/qa/assembly/hindsight_body_stub.py", "--port", str(HS_STUB_PORT), "--log", "/tmp/qa-hs-asm.jsonl"],
                  "hermes", {}, "/tmp/qa-hs-asm.out")

    # ---------------------------------------------------------------- servers
    def start_mock(self, gate_timeout=170):
        log = self.logs + "/mock.log"
        self.procs["mock"] = spawn([PY, SRC + "/qa/assembly/steps_mock_hold.py", "--port", str(self.mock_port), "--mode-file",
                                    self.control + "/mode.json", "--log", log, "--gate-timeout", str(gate_timeout)],
                                   "hermes", {}, self.logs + "/mock.out")
        self.wait_http("http://127.0.0.1:%d/health" % self.mock_port)
        return log

    def start_tg(self):
        self.procs["tg"] = spawn([PY, SRC + "/twin-tools/fake_telegram.py"], "hermes", {"FAKE_TELEGRAM_PORT": str(self.tg_port)},
                                 self.logs + "/tg.out")
        self.wait_http(self.tg + "/health")

    def wait_http(self, url, n=40):
        for _ in range(n):
            try:
                urllib.request.urlopen(url, timeout=2).read()
                return True
            except Exception:
                time.sleep(0.5)
        raise RuntimeError("no answer from " + url)

    def tg_get(self, path):
        return http(self.tg + path)

    def tg_post(self, path, payload=None):
        return http(self.tg + path, payload or {})

    # ---------------------------------------------------------------- parts
    def kanban(self, *args, board=None, check=True):
        cmd = [PY, "-m", "hermes_cli.main", "kanban"] + (["--board", board] if board else []) + list(args)
        return sh(cmd, user="hermes", env=self.henv(), check=check, timeout=180)

    def plant(self, board, title, assignee="sw-dev-a", body=None, parent=None):
        args = ["create", title, "--assignee", assignee]
        if body:
            args += ["--body", body]
        if parent:
            args += ["--parent", parent]
        out = self.kanban(*args, board=board).stdout
        m = re.search(r"\bt_[0-9a-f]{8}\b", out)
        if not m:
            raise RuntimeError("no card id in %r" % out[-300:])
        self.reshare()
        return m.group(0)

    def card(self, board, card):
        p = self.kanban("show", card, "--json", board=board, check=False)
        try:
            d = json.loads(p.stdout)
        except ValueError:
            return {}
        t = d.get("task", d)
        return {"status": t.get("status"), "assignee": t.get("assignee"), "comments": d.get("comments") or [],
                "events": d.get("events") or [], "created_at": t.get("created_at")}

    def collector(self, *args, timeout=300):
        return sh([PY, PROG + "/collector/collector.py"] + list(args), user="hermes", env=self.collector_env(), timeout=timeout)

    def start_collector_ticker(self, every=60):
        self.procs["collector"] = spawn([PY, SRC + "/qa/assembly/ticker.py", "--every", str(every), "--log", self.logs + "/collector-ticker.log",
                                         "--", PY, PROG + "/collector/collector.py", "--quiet"], "hermes", self.collector_env(),
                                        self.logs + "/collector-ticker.out")

    def start_launcher_ticker(self, prompt=None, every=60, limit=None):
        self.reshare()
        self.procs["launcher"] = spawn([PY, SRC + "/qa/assembly/ticker.py", "--every", str(every), "--timeout", "7200", "--log",
                                        self.logs + "/launcher-ticker.log", "--", PY, PROG + "/runner/launcher.py", "tick"],
                                       "hermes-steward", self.launcher_env(prompt, limit), self.logs + "/launcher-ticker.out")

    def launcher_tick(self, prompt=None, limit=None, timeout=1200):
        self.reshare()
        return sh([PY, PROG + "/runner/launcher.py", "tick"], user="hermes-steward", env=self.launcher_env(prompt, limit), timeout=timeout)

    def start_sender_ticker(self, every=60):
        self.procs["sender"] = spawn([PY, SRC + "/qa/assembly/ticker.py", "--every", str(every), "--log", self.logs + "/sender-ticker.log",
                                      "--", PY, PROG + "/runner/sender.py", "sweep"], "hermes", self.runner_env(), self.logs + "/sender-ticker.out")

    def sender_sweep(self):
        return sh([PY, PROG + "/runner/sender.py", "sweep"], user="hermes", env=self.runner_env(), timeout=120)

    def start_listener(self, max_seconds=3000):
        self.procs["listener"] = spawn([PY, PROG + "/runner/listener.py", "--max-seconds", str(max_seconds), "--poll-s", "1"], "hermes",
                                       self.runner_env(), self.logs + "/listener.log")

    def ctl(self, *args):
        return sh([PY, PROG + "/runner/steward-ctl"] + list(args), user="hermes", env=self.runner_env(), timeout=60)

    def stop(self, name, sig=signal.SIGTERM):
        p = self.procs.pop(name, None)
        if p:
            kill_tree(p, sig)
            try:
                p.wait(timeout=10)
            except subprocess.TimeoutExpired:
                kill_tree(p, signal.SIGKILL)

    def stop_all(self):
        for n in list(self.procs):
            self.stop(n)
        self.stop_steward_daemons()

    def steward_daemons(self):
        p = sh([PY, SRC + "/qa/assembly/killdaemons.py", self.shome, "list"], user="hermes-steward")
        out = []
        for line in p.stdout.splitlines():
            pid, _, cmd = line.partition(" ")
            if pid.isdigit():
                out.append((int(pid), cmd))
        return out

    def stop_estate_gateways(self):
        """A twin estate gateway of this rig (run as the estate account, which owns it)."""
        return sh([PY, SRC + "/qa/assembly/killdaemons.py", self.estate], user="hermes").stdout.strip()

    def stop_steward_daemons(self):
        sh([PY, SRC + "/qa/assembly/killdaemons.py", self.shome], user="hermes-steward")
        self.stop_estate_gateways()

    # ---------------------------------------------------------------- state readers
    def mode(self):
        try:
            return json.load(open(self.control + "/mode.json"))
        except (OSError, ValueError):
            return {}

    def events(self):
        return jl(self.control + "/events.jsonl")

    def guard(self):
        return jl(self.out + "/guard.jsonl")

    def receipts(self):
        return jl(self.out + "/receipts.jsonl")

    def launcher_runs(self):
        return jl(self.shome + "/launcher/launcher-runs.jsonl")

    def mock_log(self):
        return read_lines(self.logs + "/mock.log")


def steps_prompt(steps, text="Steward rig run. Keep answers short."):
    return "%s\nSTEWARD-RIG-STEPS: %s" % (text, json.dumps(steps))


def image_receipt():
    p = sh(["sh", "-c", "echo hostname=$(hostname) python=$(python3 -V 2>&1); cd %s && git rev-parse --short=12 HEAD" % HERMES_SRC])
    return p.stdout.strip().replace("\n", " hermes-agent-head=")
