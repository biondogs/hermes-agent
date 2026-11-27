#!/usr/bin/env python3
"""launcher: starts one steward run at a time and stops it at 15 minutes.

A small program with no AI in it (design 3.1, 3.7; card t_d674f83d AC1; run mode
fixed by the orchestrator ruling on t_b0a81554 / spike t_9b395c29):

  * starts one steward run when events are waiting (control/events.jsonl grew since
    the last run that finished ``ok``) or at the top of each hour;
  * run mode: ``HERMES_HOME=<steward home> HERMES_KANBAN_HOME=<estate home>
    hermes -z "<prompt>"`` — never ``hermes -p estate-steward -z``, never
    ``gateway.standalone``;
  * one run at a time: an flock on control/launcher.lock held for the child's life;
  * a run that passes the limit (default 900 s, env STEWARD_RUN_LIMIT_S for tests)
    is stopped: the client (whole process group) and every gateway process of the
    steward's own Hermes home, where the turn really runs (TERM, then KILL after a
    grace period; found strictly by HERMES_HOME = the steward home, no other
    gateway is ever touched). The lock is held until none is left; if some cannot
    be stopped, no new run starts until they are gone. The next run starts a fresh
    daemon;
  * refuses to start (no process, no session, no model request) when the guard
    plugin is not enabled, is disabled, or does not load in the steward home, or
    when control/mode.json is unreadable/malformed;
  * writes control/heartbeat-steward (epoch seconds as text) after every run, and
    appends a run record to control/launcher-runs.jsonl;
  * a headless run that exits 3 (approval prompt reached; "Input required; detached
    without cancelling") is recorded as a failed run;
  * a launch that fails (command missing, not executable) is recorded as
    ``failed-to-launch`` and exits non-zero;
  * only a run that ends ``ok`` marks the waiting events and the hour as swept.
    After any other ending the same trigger stays due and is retried, the first
    retry at the next minute tick (45 s) and then at doubling intervals up to 15 min.

Config: runner.json next to this file (env STEWARD_LAUNCHER_CONFIG to override);
env wins over the file: STEWARD_HERMES_CMD, STEWARD_RUN_LIMIT_S, STEWARD_PROMPT,
STEWARD_HERMES_HOME (the steward home the run launches with).
The bot token is not needed here and is never read. Python 3 stdlib only.
"""
import argparse
import errno
import fcntl
import json
import os
import re
import signal
import subprocess
import sys
import time
from datetime import datetime, timezone

import runner_common as rc

HERE = os.path.dirname(os.path.abspath(__file__))
GUARD_PLUGIN = "steward-tools"
GUARD_HOOK = "pre_tool_call"
DEFAULTS = {
    "hermes_cmd": ["hermes"],
    "steward_home": "",
    "prompt": ("Steward sweep: read control/events.jsonl and out/, work through the "
               "waiting events under your current mode and rung."),
    "run_limit_s": 900,          # design 3.7: the launcher stops a run at 15 minutes
    "kill_grace_s": 5,           # TERM, then KILL after this long
    "stop_settle_s": 30,         # how long to keep trying to stop the home's gateways
    "launch_env": {},            # extra env for the child (never secret material)
    "preflight_python": "",      # interpreter for the guard load check ("" = automatic)
    "preflight_timeout_s": 30,
    "retry_first_s": 45,         # wait after a run that did not end ok ...
    "retry_max_s": 900,          # ... doubling up to this
}


def load_config():
    cfg = dict(DEFAULTS)
    path = os.environ.get("STEWARD_LAUNCHER_CONFIG", os.path.join(HERE, "runner.json"))
    if path and os.path.exists(path):
        loaded = rc.read_json(path, {}) or {}
        cfg.update({k: v for k, v in loaded.items() if not k.startswith("_")})
    if os.environ.get("STEWARD_HERMES_CMD", "").strip():
        cfg["hermes_cmd"] = rc.shell_split(os.environ["STEWARD_HERMES_CMD"])
    if os.environ.get("STEWARD_RUN_LIMIT_S", "").strip():
        cfg["run_limit_s"] = float(os.environ["STEWARD_RUN_LIMIT_S"])
    if os.environ.get("STEWARD_PROMPT", "").strip():
        cfg["prompt"] = os.environ["STEWARD_PROMPT"]
    if os.environ.get("STEWARD_HERMES_HOME", "").strip():
        cfg["steward_home"] = os.environ["STEWARD_HERMES_HOME"]
    if os.environ.get("STEWARD_RETRY_FIRST_S", "").strip():
        cfg["retry_first_s"] = float(os.environ["STEWARD_RETRY_FIRST_S"])
    if os.environ.get("STEWARD_KILL_GRACE_S", "").strip():
        cfg["kill_grace_s"] = float(os.environ["STEWARD_KILL_GRACE_S"])
    return cfg


def launch_env(paths, cfg):
    env = dict(os.environ)
    env["HERMES_HOME"] = os.path.abspath(os.path.expanduser(cfg["steward_home"]))
    env["HERMES_KANBAN_HOME"] = paths.home                    # contract v2 state root
    env.update({k: str(v) for k, v in (cfg.get("launch_env") or {}).items()})
    return env


# ------------------------------------------------------------------ preconditions
def plugin_lists(text):
    """(enabled, disabled, certain) from the top-level ``plugins:`` block of a
    config.yaml. A small reader for the two shapes Hermes writes (block lists and
    one-line flow lists). ``certain`` is False when the guard plugin's name appears
    in the block somewhere this reader did not attribute to either list: the
    launcher then refuses rather than guess."""
    lists = {"enabled": set(), "disabled": set()}
    block, in_block, key, key_indent = [], False, None, 0

    def flow_items(body):
        return [i.strip().strip("'\"") for i in body.split(",") if i.strip()]

    for raw in text.splitlines():
        line = re.sub(r"(^|\s)#.*$", "", raw).rstrip()
        if not line.strip():
            continue
        indent = len(line) - len(line.lstrip())
        body = line.strip()
        if indent == 0:
            in_block = bool(re.match(r"^plugins\s*:", body))
            key = None
            if in_block:
                block.append(body)
                for m in re.finditer(r"\b(enabled|disabled)\s*:\s*\[([^\]]*)\]", body):
                    lists[m.group(1)].update(flow_items(m.group(2)))
            continue
        if not in_block:
            continue
        block.append(body)
        m = re.match(r"^(enabled|disabled)\s*:\s*(.*)$", body)
        if m:
            key, key_indent = m.group(1), indent
            rest = m.group(2).strip()
            fm = re.match(r"^\[([^\]]*)\]$", rest)
            if fm:
                lists[key].update(flow_items(fm.group(1)))
                key = None
            elif rest:
                key = None                       # a shape this reader does not know
            continue
        if body.startswith("-") and key and indent >= key_indent:
            lists[key].add(body[1:].strip().strip("'\""))
            continue
        key = None
    name = re.escape(GUARD_PLUGIN)
    mentions = len(re.findall(r"(?<![\w-])%s(?![\w-])" % name, "\n".join(block)))
    attributed = (GUARD_PLUGIN in lists["enabled"]) + (GUARD_PLUGIN in lists["disabled"])
    return lists["enabled"], lists["disabled"], mentions == attributed


# Runs in a child interpreter: load the plugin exactly as its files stand in the
# steward home and let it register against a recording stand-in. A syntax error, a
# failed import or a missing guard hook all show here, before any run exists.
PREFLIGHT = r'''
import importlib.util, json, os, sys
d = sys.argv[1]
class Ctx:
    def __init__(self):
        self.hooks, self.tools = [], []
    def register_tool(self, *a, **k):
        self.tools.append(k.get("name") or (a[0] if a else "?"))
    def register_hook(self, name, *a, **k):
        self.hooks.append(name)
    def __getattr__(self, name):
        return lambda *a, **k: None
spec = importlib.util.spec_from_file_location(
    "steward_tools_preflight", os.path.join(d, "__init__.py"), submodule_search_locations=[d])
mod = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = mod
spec.loader.exec_module(mod)
ctx = Ctx()
mod.register(ctx)
print("PREFLIGHT " + json.dumps({"hooks": ctx.hooks, "tools": len(ctx.tools)}))
'''


def preflight_python(cfg):
    if cfg.get("preflight_python"):
        return cfg["preflight_python"]
    first = (cfg.get("hermes_cmd") or [""])[0]
    if os.path.basename(first).startswith("python"):
        return first                     # the interpreter the run itself will use
    return sys.executable or "python3"


def guard_load_problems(steward_home, cfg=None, env=None):
    """Reasons the guard plugin is considered not loaded (empty list = fine).

    Three checks, all before anything is launched (design 7 M0 item 2 fallback: 'the
    launcher refuses to start a run if the guard is not loaded'):
      1. the plugin's files are in the steward home;
      2. the home's config.yaml enables it and does not disable it
         (``plugins.disabled`` wins over ``plugins.enabled`` in Hermes);
      3. the plugin actually loads and registers its ``pre_tool_call`` guard hook,
         tried in a child interpreter.
    """
    cfg = cfg or DEFAULTS
    problems = []
    plugin_dir = os.path.join(steward_home, "plugins", GUARD_PLUGIN)
    for name in ("plugin.yaml", "__init__.py", "steward_tools_guard.py"):
        if not os.path.isfile(os.path.join(plugin_dir, name)):
            problems.append("guard plugin file missing: plugins/%s/%s" % (GUARD_PLUGIN, name))
    try:
        with open(os.path.join(steward_home, "config.yaml")) as fh:
            text = fh.read()
    except OSError:
        problems.append("steward home config.yaml unreadable")
        return problems
    enabled, disabled, certain = plugin_lists(text)
    if GUARD_PLUGIN in disabled:
        problems.append("steward home config.yaml lists %s under plugins.disabled "
                        "(disabled wins over enabled)" % GUARD_PLUGIN)
    if GUARD_PLUGIN not in enabled:
        problems.append("steward home config.yaml does not list %s under plugins.enabled"
                        % GUARD_PLUGIN)
    if not certain:
        problems.append("steward home config.yaml: the plugins block names %s in a way "
                        "this launcher cannot read with certainty" % GUARD_PLUGIN)
    if problems:
        return problems
    child_env = dict(env or os.environ)
    child_env["PYTHONDONTWRITEBYTECODE"] = "1"
    try:
        proc = subprocess.run([preflight_python(cfg), "-c", PREFLIGHT, plugin_dir],
                              capture_output=True, text=True, env=child_env,
                              stdin=subprocess.DEVNULL, cwd=plugin_dir,
                              timeout=float(cfg.get("preflight_timeout_s", 30)))
    except subprocess.TimeoutExpired:
        return ["guard plugin does not load: the load check timed out"]
    except OSError as exc:
        return ["guard plugin load check could not run: %s" % exc.strerror]
    report = None
    for line in proc.stdout.splitlines():
        if line.startswith("PREFLIGHT "):
            try:
                report = json.loads(line[len("PREFLIGHT "):])
            except ValueError:
                report = None
    if proc.returncode != 0 or not isinstance(report, dict):
        tail = (proc.stderr.strip().splitlines() or ["no output"])[-1][:200]
        return ["guard plugin does not load: %s" % tail]
    if GUARD_HOOK not in (report.get("hooks") or []):
        return ["guard plugin loads but registers no %s hook" % GUARD_HOOK]
    return []


def mode_read_problem(paths):
    try:
        rc.read_mode(paths)
        return None
    except (OSError, ValueError) as exc:
        return "control/mode.json unreadable or malformed: %s" % exc


# ------------------------------------------------------------------ stopping a turn
# In the ruled run mode the turn does not run in the `hermes -z` client: it runs in
# the steward home's own gateway daemon (own session, parent 1), and a client that
# is killed only detaches. So at the limit the launcher also stops every gateway
# process of the steward's own Hermes home (orchestrator ruling on review item 1,
# card t_d674f83d, option A). A process is such a gateway only if BOTH hold:
#   * its environment has HERMES_HOME equal to the steward home (whole value, the
#     same directory; a longer path or another home never matches), and
#   * it is a Hermes gateway by its command line (a `gateway` argument).
# With them go the processes they started (same HERMES_HOME, found through the
# parent chain). Nothing else is ever signalled: not the estate's main gateway, not
# another home's daemon, not a non-gateway process that happens to share the home.
# Only processes of the launcher's own account can be seen and stopped.
def _read_proc(pid):
    """(ppid, start, state, argv, HERMES_HOME or None) of a process, or None."""
    try:
        with open("/proc/%d/stat" % pid) as fh:
            rest = fh.read().rsplit(")", 1)[1].split()
        state, ppid, start = rest[0], int(rest[1]), rest[19]
    except (OSError, IndexError, ValueError):
        return None
    argv, home = [], None
    try:
        with open("/proc/%d/cmdline" % pid, "rb") as fh:
            argv = [os.fsdecode(a) for a in fh.read().split(b"\0") if a]
    except OSError:
        pass
    try:
        with open("/proc/%d/environ" % pid, "rb") as fh:
            for item in fh.read().split(b"\0"):
                if item.startswith(b"HERMES_HOME="):
                    home = os.fsdecode(item[len(b"HERMES_HOME="):])
                    break
    except OSError:
        pass                              # another account's process: never ours
    return ppid, start, state, argv, home


def _is_gateway_argv(argv):
    return "gateway" in argv[1:] and any("hermes" in a for a in argv)


def _alive(key):
    """key = (pid, start time): still the same process, and not a zombie."""
    info = _read_proc(key[0])
    return bool(info) and info[1] == key[1] and info[2] != "Z"


def home_gateway_tree(steward_home):
    """(gateways, their descendants) as lists of (pid, start time), for the steward
    home given as a real path. The launcher and its own ancestors are left out."""
    table = {}
    for name in os.listdir("/proc"):
        if name.isdigit():
            info = _read_proc(int(name))
            if info and info[2] != "Z":
                table[int(name)] = info
    skip, pid = set(), os.getpid()
    while pid and pid not in skip:
        skip.add(pid)
        pid = table[pid][0] if pid in table else 0

    def ours(p):
        home = table[p][4]
        return p not in skip and home is not None and os.path.realpath(home) == steward_home

    gateways = [p for p in table if ours(p) and _is_gateway_argv(table[p][3])]
    children = {}
    for p, info in table.items():
        children.setdefault(info[0], []).append(p)
    kids, todo = [], list(gateways)
    while todo:
        for c in children.get(todo.pop(), []):
            if c not in gateways and c not in kids and ours(c):
                kids.append(c)
                todo.append(c)
    return ([(p, table[p][1]) for p in gateways], [(p, table[p][1]) for p in kids])


def _signal(keys, sig):
    for key in keys:
        if _alive(key):
            try:
                os.kill(key[0], sig)
            except OSError:
                pass


def _wait_gone(keys, seconds):
    """Wait up to `seconds` for the processes to go; returns those still alive."""
    end = time.monotonic() + seconds
    while True:
        left = [k for k in keys if _alive(k)]
        if not left or time.monotonic() >= end:
            return left
        time.sleep(0.1)


def stop_home_gateways(steward_home, grace=5.0, settle_s=30.0):
    """Stop every gateway process of the steward's own Hermes home, and what they
    started: TERM, then KILL after `grace`. Returns {"stopped": [pids],
    "left": [pids]}; ``left`` is what is still alive when it gives up (after
    about `settle_s` plus the grace periods)."""
    raw = os.path.expanduser(str(steward_home or ""))
    home = os.path.realpath(os.path.abspath(raw)) if raw else ""
    if not home or home == os.sep:
        return {"stopped": [], "left": []}       # no steward home: nothing is ours
    seen, end = {}, time.monotonic() + settle_s
    while True:
        gateways, kids = home_gateway_tree(home)
        for key in gateways:
            seen[key] = "gateway"
        for key in kids:
            seen.setdefault(key, "child")
        live = [k for k in seen if _alive(k)]
        if not live or time.monotonic() >= end:
            break
        daemons = [k for k in live if seen[k] == "gateway"]
        _signal(daemons, signal.SIGTERM)
        left = _wait_gone(daemons, grace)
        _signal(left, signal.SIGKILL)
        _wait_gone(left, grace)
        # What a daemon started is first left to Hermes's own per-process
        # supervisor, which reaps the daemon's process groups once it is dead.
        rest = _wait_gone([k for k in seen if seen[k] == "child"], grace)
        _signal(rest, signal.SIGTERM)
        rest = _wait_gone(rest, grace)
        _signal(rest, signal.SIGKILL)
        _wait_gone(rest, grace)
    left = sorted(k[0] for k in seen if _alive(k))
    return {"stopped": sorted(k[0] for k in seen if k[0] not in left), "left": left}


# ------------------------------------------------------------------ lock / state
class Lock:
    """flock held for the life of the run. A second launcher takes it non-blocking
    and walks away: one run at a time."""

    def __init__(self, path):
        self.path = path
        self.fh = None

    def try_acquire(self):
        os.makedirs(os.path.dirname(self.path), exist_ok=True)
        self.fh = open(self.path, "a+")
        try:
            fcntl.flock(self.fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return True
        except OSError as exc:
            if exc.errno in (errno.EAGAIN, errno.EACCES):
                return False
            raise

    def pid(self):
        fh = self.fh
        if not fh:
            return ""
        try:
            fh.seek(0)
            return fh.read().strip()
        except (OSError, ValueError):
            return ""

    def write_pid(self):
        fh = self.fh
        if not fh:
            return
        fh.seek(0)
        fh.truncate()
        fh.write(str(os.getpid()))
        fh.flush()

    def release(self):
        if self.fh:
            try:
                fcntl.flock(self.fh, fcntl.LOCK_UN)
            finally:
                self.fh.close()
                self.fh = None


def hour_key(utc_dt=None):
    return (utc_dt or datetime.now(timezone.utc)).strftime("%Y-%m-%dT%H")


# ------------------------------------------------------------------ the run
class Launcher:
    def __init__(self, paths, cfg, log=print):
        self.paths = paths
        self.cfg = cfg
        self.log = log

    def state(self):
        st = rc.read_json(self.paths.launcher_state, {})
        return st if isinstance(st, dict) else {}

    def _events_size(self):
        try:
            return os.path.getsize(self.paths.events)
        except OSError:
            return 0

    def trigger_reason(self, now=None):
        """None, or why a run is due: events waiting / top of the hour."""
        now = now or datetime.now(timezone.utc)
        st = self.state()
        size = self._events_size()
        offset = int(st.get("events_offset", 0) or 0)
        if size > offset or (0 < size < offset):       # grew, or was rotated
            return "events-waiting"
        if hour_key(now) != st.get("last_hourly"):
            return "hourly"
        return None

    def retry_wait(self):
        """Seconds still to wait after a run that did not end ok (0 = go)."""
        left = float(self.state().get("retry_after", 0) or 0) - time.time()
        return left if left > 0 else 0

    def _settle(self, outcome, offset, hour, started, reason, stop_pending=False):
        """Write the trigger state after an attempt. Only ``ok`` marks the events
        and the hour as swept; anything else leaves the trigger due and backs off.
        ``stop_pending``: a run killed at its limit left gateway processes alive."""
        st = self.state()
        st.update({"last_run_started": started, "last_reason": reason,
                   "last_outcome": outcome, "stop_pending": bool(stop_pending)})
        if outcome == "ok":
            st.update({"events_offset": offset, "last_hourly": hour,
                       "fail_streak": 0, "retry_after": 0})
        else:
            streak = int(st.get("fail_streak", 0) or 0) + 1
            wait = min(float(self.cfg.get("retry_first_s", 60)) * (2 ** (streak - 1)),
                       float(self.cfg.get("retry_max_s", 900)))
            st.update({"fail_streak": streak, "retry_after": int(time.time() + wait)})
        rc.atomic_write(self.paths.launcher_state, json.dumps(st))

    def run_once(self, reason):
        """Supervise one steward run to completion / kill. Returns the run record
        (``outcome`` failed-to-launch when no process could be started)."""
        started = rc.now_iso()
        # events that arrive during the run belong to the next one
        offset, hour = self._events_size(), hour_key()
        argv = list(self.cfg["hermes_cmd"]) + ["-z", self.cfg["prompt"]]
        env = launch_env(self.paths, self.cfg)
        os.makedirs(self.paths.launcher_run_dir, exist_ok=True)
        log_path = os.path.join(self.paths.launcher_run_dir,
                                time.strftime("%Y%m%dT%H%M%SZ", time.gmtime()) + ".log")
        limit = float(self.cfg["run_limit_s"])
        grace = float(self.cfg["kill_grace_s"])
        settle = float(self.cfg.get("stop_settle_s", 30))
        killed, stop = False, None
        with open(log_path, "w") as logfh:
            logfh.write("# launcher run start=%s reason=%s limit_s=%s\n" %
                        (started, reason, limit))
            logfh.flush()
            try:
                proc = subprocess.Popen(argv, stdout=logfh, stderr=subprocess.STDOUT,
                                        stdin=subprocess.DEVNULL, env=env,
                                        start_new_session=True, cwd=env["HERMES_HOME"])
            except OSError as exc:
                record = {"started_at": started, "ended_at": rc.now_iso(), "reason": reason,
                          "exit": None, "outcome": "failed-to-launch", "killed": False,
                          "error": "%s: %s" % (argv[0], exc.strerror or exc),
                          "run_limit_s": limit, "log": log_path}
                rc.append_jsonl(self.paths.launcher_runs, record)
                self._settle(record["outcome"], offset, hour, started, reason)
                return record
            deadline = time.monotonic() + limit
            while True:
                try:
                    rc_code = proc.wait(timeout=0.5)
                    break
                except subprocess.TimeoutExpired:
                    if time.monotonic() >= deadline:
                        killed = True
                        try:
                            os.killpg(os.getpgid(proc.pid), signal.SIGTERM)
                        except ProcessLookupError:
                            pass
                        try:
                            rc_code = proc.wait(timeout=grace)
                        except subprocess.TimeoutExpired:
                            try:
                                os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
                            except ProcessLookupError:
                                pass
                            rc_code = proc.wait()
                        # The client only watched the turn; the turn itself runs in
                        # the home's own gateway daemon. With the client gone nothing
                        # can start another daemon, so stop what is there now. The
                        # lock stays held throughout.
                        stop = stop_home_gateways(env["HERMES_HOME"], grace, settle)
                        break
        if killed:
            outcome = "killed-at-limit"
        elif rc_code == 3:
            outcome = "failed-approval-prompt"      # ruling t_b0a81554: exit 3 = failed
        elif rc_code == 0:
            outcome = "ok"
        else:
            outcome = "failed"
        record = {"started_at": started, "ended_at": rc.now_iso(), "reason": reason,
                  "exit": rc_code, "outcome": outcome, "killed": killed,
                  "run_limit_s": limit, "log": log_path}
        if stop is not None:
            # the home's gateway processes stopped with the run, and any still alive
            record["daemon_stopped"] = stop["stopped"]
            record["daemon_left"] = stop["left"]
        rc.append_jsonl(self.paths.launcher_runs, record)
        self._settle(outcome, offset, hour, started, reason,
                     stop_pending=bool(stop and stop["left"]))
        return record

    def tick(self):
        """One timer minute: run if due, under the lock, with the watchdog."""
        self.paths.ensure()
        reason = self.trigger_reason()
        if reason is None:
            self.log("idle: no events waiting and the hour already swept")
            return 0
        wait = self.retry_wait()
        if wait:
            self.log("due (%s) but waiting %d s before retrying: the last %d run(s) did "
                     "not end ok" % (reason, wait, int(self.state().get("fail_streak", 0))))
            return 0
        lock = Lock(self.paths.launcher_lock)
        if not lock.try_acquire():
            self.log("another run is active (lock held by pid %s): skipping" % lock.pid())
            return 0
        lock.write_pid()
        ran = False
        try:
            if self.state().get("stop_pending"):
                # A run killed at its limit still had gateway processes alive when
                # the launcher gave up. No new run beside them: try again first.
                stop = stop_home_gateways(launch_env(self.paths, self.cfg)["HERMES_HOME"],
                                          float(self.cfg["kill_grace_s"]),
                                          float(self.cfg.get("stop_settle_s", 30)))
                if stop["left"]:
                    why = ("a run killed at its limit still has gateway processes of the "
                           "steward home alive (pids %s)"
                           % ", ".join(str(p) for p in stop["left"]))
                    rc.append_jsonl(self.paths.launcher_runs,
                                    {"at": rc.now_iso(), "reason": reason,
                                     "outcome": "refused", "problems": [why]})
                    self.log("refused to start a run: %s" % why)
                    return 1
                st = self.state()
                st["stop_pending"] = False
                rc.atomic_write(self.paths.launcher_state, json.dumps(st))
            problems = guard_load_problems(self.cfg["steward_home"], self.cfg,
                                           launch_env(self.paths, self.cfg))
            mode_problem = mode_read_problem(self.paths)
            if mode_problem:
                problems.append(mode_problem)
            if problems:
                rc.append_jsonl(self.paths.launcher_runs,
                                {"at": rc.now_iso(), "reason": reason,
                                 "outcome": "refused", "problems": problems})
                for p in problems:
                    self.log("refused to start a run: %s" % p)
                return 2
            record = self.run_once(reason)
            if record["outcome"] == "failed-to-launch":
                self.log("failed to launch a run: %s (trigger kept, will retry)"
                         % record["error"])
                return 1
            ran = True
            self.log("run finished: %s (exit %s)" % (record["outcome"], record["exit"]))
            if record.get("daemon_left"):
                self.log("the run was killed at its limit but gateway processes of the "
                         "steward home are still alive (pids %s): no new run until they "
                         "are gone" % ", ".join(str(p) for p in record["daemon_left"]))
                return 1
            return 0
        finally:
            # heartbeat after every run (design 3.7: the steward writes one after
            # every run; the launcher is its hands); a refusal or a failed launch is
            # not a run. The lock goes with the run: it is released here.
            if ran:
                rc.write_heartbeat(self.paths.heartbeat_steward)
            lock.release()


def main(argv=None):
    ap = argparse.ArgumentParser(prog="launcher",
                                 description="one steward run at a time, stopped at 15 minutes")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("tick", help="run one timer minute: start a run if due")
    sub.add_parser("status", help="lock, last run and heartbeat state")
    args = ap.parse_args(argv)

    paths = rc.Paths()
    cfg = load_config()

    if args.cmd == "status":
        lock = Lock(paths.launcher_lock)
        active = not lock.try_acquire()
        raw_hb = ""
        try:
            with open(paths.heartbeat_steward) as fh:
                raw_hb = fh.read().strip()
        except OSError:
            pass
        age = int(time.time()) - int(raw_hb) if raw_hb.isdigit() else None
        runs = rc.read_jsonl(paths.launcher_runs, limit=3)
        launcher = Launcher(paths, cfg)
        print(json.dumps({"lock_active": active, "steward_home": cfg["steward_home"],
                          "run_limit_s": cfg["run_limit_s"],
                          "heartbeat_steward_age_s": age,
                          "due": launcher.trigger_reason(),
                          "retry_wait_s": int(launcher.retry_wait()),
                          "stop_pending": bool(launcher.state().get("stop_pending")),
                          "last_runs": runs}, indent=2))
        return 0

    launcher = Launcher(paths, cfg)
    return launcher.tick()


if __name__ == "__main__":
    sys.exit(main())
