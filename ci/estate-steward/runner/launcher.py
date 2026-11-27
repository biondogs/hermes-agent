#!/usr/bin/env python3
"""launcher: starts one steward run at a time and stops it at 15 minutes.

A small program with no AI in it (design 3.1, 3.7; card t_d674f83d AC1; run mode
fixed by the orchestrator ruling on t_b0a81554 / spike t_9b395c29):

  * starts one steward run when events are waiting (control/events.jsonl grew since
    the last run) or at the top of each hour;
  * run mode: ``HERMES_HOME=<steward home> HERMES_KANBAN_HOME=<estate home>
    hermes -z "<prompt>"`` — never ``hermes -p estate-steward -z``, never
    ``gateway.standalone``;
  * one run at a time: an flock on control/launcher.lock held for the child's life;
  * a run that passes the limit (default 900 s, env STEWARD_RUN_LIMIT_S for tests)
    is killed (whole process group) and the lock is released;
  * refuses to start when the guard plugin is not loaded in the steward home or
    control/mode.json is unreadable/malformed (the guard fails closed too — this is
    the launcher's own gate from design 7, M0 spike item 2 fallback);
  * writes control/heartbeat-steward (epoch seconds as text) after every run, and
    appends a run record to control/launcher-runs.jsonl.
  * a headless run that exits 3 (approval prompt reached; "Input required; detached
    without cancelling") is recorded as a failed run.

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
DEFAULTS = {
    "hermes_cmd": ["hermes"],
    "steward_home": "",
    "prompt": ("Steward sweep: read control/events.jsonl and out/, work through the "
               "waiting events under your current mode and rung."),
    "run_limit_s": 900,          # design 3.7: the launcher stops a run at 15 minutes
    "kill_grace_s": 5,
    "launch_env": {},            # extra env for the child (never secret material)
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
    return cfg


# ------------------------------------------------------------------ preconditions
def guard_load_problems(steward_home):
    """Reasons the guard plugin is considered not loaded (empty list = fine).

    Checked statically before launching: the guard ships as the steward-tools plugin
    (tools card, contract's part list); its entry point and its hook file must exist
    in the steward home's plugin dir, and the home's config.yaml must list
    steward-tools among the plugins to load. This is the launcher-side half of
    design 7 M0 item 2's fallback: 'the launcher refuses to start a run if the
    guard is not loaded'."""
    problems = []
    plugin_dir = os.path.join(steward_home, "plugins", "steward-tools")
    for name in ("plugin.yaml", "steward_tools_guard.py"):
        if not os.path.isfile(os.path.join(plugin_dir, name)):
            problems.append("guard plugin file missing: plugins/steward-tools/%s" % name)
    cfg_path = os.path.join(steward_home, "config.yaml")
    try:
        with open(cfg_path) as fh:
            text = fh.read()
    except OSError:
        problems.append("steward home config.yaml unreadable")
        return problems
    enabled = re.search(r"(?ms)^plugins:\s*\n(?:^[ \t].*\n?)*", text)
    block = enabled.group(0) if enabled else ""
    if not re.search(r"(?m)^\s*-\s*steward-tools\s*(#.*)?$", block):
        problems.append("steward home config.yaml does not list steward-tools under plugins")
    return problems


def mode_read_problem(paths):
    try:
        rc.read_mode(paths)
        return None
    except (OSError, ValueError) as exc:
        return "control/mode.json unreadable or malformed: %s" % exc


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
        return rc.read_json(self.paths.launcher_state, {}) or {}

    def trigger_reason(self, now=None):
        """None, or why a run is due: events waiting / top of the hour."""
        now = now or datetime.now(timezone.utc)
        st = self.state()
        try:
            size = os.path.getsize(self.paths.events)
        except OSError:
            size = 0
        if size > int(st.get("events_offset", 0)):
            return "events-waiting"
        if hour_key(now) != st.get("last_hourly"):
            return "hourly"
        return None

    def run_once(self, reason):
        """Refuse or supervise one steward run to completion / kill. Returns the
        run record."""
        started = rc.now_iso()
        # watermark first: events that arrive during the run belong to the next one
        try:
            offset = os.path.getsize(self.paths.events)
        except OSError:
            offset = 0
        rc.atomic_write(self.paths.launcher_state, json.dumps({
            "events_offset": offset, "last_hourly": hour_key(),
            "last_run_started": started, "last_reason": reason}))

        argv = list(self.cfg["hermes_cmd"]) + ["-z", self.cfg["prompt"]]
        env = dict(os.environ)
        env["HERMES_HOME"] = os.path.abspath(os.path.expanduser(self.cfg["steward_home"]))
        env["HERMES_KANBAN_HOME"] = self.paths.home          # contract v2 state root
        env.update({k: str(v) for k, v in (self.cfg.get("launch_env") or {}).items()})
        os.makedirs(self.paths.launcher_run_dir, exist_ok=True)
        log_path = os.path.join(self.paths.launcher_run_dir,
                                time.strftime("%Y%m%dT%H%M%SZ", time.gmtime()) + ".log")
        limit = float(self.cfg["run_limit_s"])
        grace = float(self.cfg["kill_grace_s"])
        killed = False
        with open(log_path, "w") as logfh:
            logfh.write("# launcher run start=%s reason=%s limit_s=%s\n" %
                        (started, reason, limit))
            logfh.flush()
            proc = subprocess.Popen(argv, stdout=logfh, stderr=subprocess.STDOUT,
                                    stdin=subprocess.DEVNULL, env=env,
                                    start_new_session=True, cwd=env["HERMES_HOME"])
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
        rc.append_jsonl(self.paths.launcher_runs, record)
        return record

    def tick(self):
        """One timer minute: run if due, under the lock, with the watchdog."""
        self.paths.ensure()
        reason = self.trigger_reason()
        if reason is None:
            self.log("idle: no events waiting and the hour already swept")
            return 0
        lock = Lock(self.paths.launcher_lock)
        if not lock.try_acquire():
            self.log("another run is active (lock held by pid %s): skipping" % lock.pid())
            return 0
        lock.write_pid()
        ran = False
        try:
            problems = guard_load_problems(self.cfg["steward_home"])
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
            ran = True
            self.log("run finished: %s (exit %s)" % (record["outcome"], record["exit"]))
            return 0
        finally:
            # heartbeat after every run (design 3.7: the steward writes one after
            # every run; the launcher is its hands); a refusal is not a run. The
            # lock goes with the run: killed or finished, it is released here.
            if ran:
                rc.write_heartbeat(self.paths.heartbeat_steward)
            lock.release()


def main(argv=None):
    ap = argparse.ArgumentParser(prog="launcher",
                                 description="one steward run at a time, stopped at 15 minutes")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("tick", help="run one timer minute: start a run if due")
    stp = sub.add_parser("status", help="lock, last run and heartbeat state")
    args = ap.parse_args(argv)

    paths = rc.Paths()
    cfg = load_config()

    if args.cmd == "status":
        lock = Lock(paths.launcher_lock)
        active = not lock.try_acquire()
        hb = rc.read_json(paths.heartbeat_steward, None)
        raw_hb = ""
        try:
            with open(paths.heartbeat_steward) as fh:
                raw_hb = fh.read().strip()
        except OSError:
            pass
        age = int(time.time()) - int(raw_hb) if raw_hb.isdigit() else None
        runs = rc.read_jsonl(paths.launcher_runs, limit=3)
        print(json.dumps({"lock_active": active, "steward_home": cfg["steward_home"],
                          "run_limit_s": cfg["run_limit_s"],
                          "heartbeat_steward_age_s": age,
                          "last_runs": runs}, indent=2))
        return 0

    launcher = Launcher(paths, cfg)
    return launcher.tick()


if __name__ == "__main__":
    sys.exit(main())
