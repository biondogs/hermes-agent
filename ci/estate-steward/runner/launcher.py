#!/usr/bin/env python3
"""launcher: starts one steward run at a time and stops it at 15 minutes.

A small program with no AI in it (design 3.1, 3.7; card t_d674f83d AC1; run mode
fixed by the orchestrator ruling on t_b0a81554 / spike t_9b395c29):

  * starts one steward run when events are waiting (control/events.jsonl grew since
    the last run that finished ``ok``) or at the top of each hour;
  * run mode: ``HERMES_HOME=<steward home> HERMES_KANBAN_HOME=<estate home>
    hermes -z "<prompt>"`` — never ``hermes -p estate-steward -z``, never
    ``gateway.standalone``;
  * one run at a time: an flock on launcher.lock in the launcher's own folder
    (<steward home>/launcher by default), held for the child's life;
  * a run that passes the limit (default 900 s, env STEWARD_RUN_LIMIT_S for tests)
    is stopped: the client (whole process group) and every gateway process of the
    steward's own Hermes home, where the turn really runs (TERM, then KILL after a
    grace period; found strictly by HERMES_HOME = the steward home, no other
    gateway is ever touched). The lock is held until none is left; if some cannot
    be stopped, no new run starts until they are gone. The next run starts a fresh
    daemon;
  * refuses to start (no process, no session, no model request) when the guard
    plugin is not enabled, is disabled, or does not load in the steward home; when
    Hermes itself, asked in a child process with the run's own environment, does
    not report the plugin loaded with its guard hook; when a gateway daemon of the
    steward home is up that this launcher cannot vouch for (one it did not start
    itself after a passed check, or one started under other plugin files or
    settings); or when control/mode.json is unreadable/malformed;
  * a run that ends before its limit in any way but ok (failed, exit 3, client
    killed from outside) has the gateway processes of the steward's own home
    stopped in the same way, with the lock held; so has a run whose launcher ended
    without recording it, at the next tick;
  * runs under the steward's own account (it must own the daemon it stops). The
    only file it writes under control/ is heartbeat-steward (epoch seconds as
    text), after every run, failed ones included: it means "the launcher is
    alive". Its lock, trigger state, run records (launcher-runs.jsonl) and run
    logs are in its own folder; every run that does not end ok also gets a record
    in the long-job shape the collector's job-failed check reads
    (<launcher folder>/jobs/steward-launcher/<run>/exit);
  * a headless run that exits 3 (approval prompt reached; "Input required; detached
    without cancelling") is recorded as a failed run;
  * a launch that fails (command missing, not executable) is recorded as
    ``failed-to-launch`` and exits non-zero;
  * only a run that ends ``ok`` marks the waiting events and the hour as swept.
    After any other ending the same trigger stays due and is retried, the first
    retry at the next minute tick (45 s) and then at doubling intervals up to 15 min.

Config: runner.json next to this file (env STEWARD_LAUNCHER_CONFIG to override);
env wins over the file: STEWARD_HERMES_CMD, STEWARD_RUN_LIMIT_S, STEWARD_PROMPT,
STEWARD_HERMES_HOME (the steward home the run launches with),
STEWARD_PREFLIGHT_PYTHON (the interpreter Hermes runs under, for the guard check).
The bot token is not needed here and is never read. Python 3 stdlib only.
"""
import argparse
import errno
import fcntl
import hashlib
import json
import os
import re
import shutil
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
    "preflight_python": "auto",  # "auto" = resolve via --print-runtime-command each tick
    "hermes_root": "",           # checkout root for hermes_bootstrap (env STEWARD_HERMES_ROOT)
    "preflight_timeout_s": 60,
    "retry_first_s": 45,         # wait after a run that did not end ok ...
    "retry_max_s": 900,          # ... doubling up to this
    "launcher_dir": "",          # the launcher's own files ("" = <steward home>/launcher)
    "job_records_dir": "",       # failed-run records for the collector ("" = <launcher dir>/jobs)
    "job_keep_s": 3 * 86400,     # failed-run records older than this are removed
}
JOB_OWNER = "steward-launcher"   # <job_records_dir>/steward-launcher/<run>/exit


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
    if "STEWARD_PREFLIGHT_PYTHON" in os.environ:
        # allow explicit "auto" and empty; only ignore unset
        raw = os.environ["STEWARD_PREFLIGHT_PYTHON"]
        if raw.strip() or raw == "":
            # empty string means clear, but treat as not set -> keep file/default
            if raw.strip():
                cfg["preflight_python"] = raw.strip()
    if os.environ.get("STEWARD_HERMES_ROOT", "").strip():
        cfg["hermes_root"] = os.environ["STEWARD_HERMES_ROOT"].strip()
    if os.environ.get("STEWARD_LAUNCHER_DIR", "").strip():
        cfg["launcher_dir"] = os.environ["STEWARD_LAUNCHER_DIR"].strip()
    if os.environ.get("STEWARD_JOB_RECORDS_DIR", "").strip():
        cfg["job_records_dir"] = os.environ["STEWARD_JOB_RECORDS_DIR"].strip()
    return cfg


def launcher_dir(cfg):
    """The launcher's own folder: lock, trigger state, run records, run logs. Not
    under control/ (the launcher's account may not write there). "" when neither
    it nor a steward home is configured."""
    raw = str(cfg.get("launcher_dir") or "").strip()
    if raw:
        return os.path.abspath(os.path.expanduser(raw))
    home = str(cfg.get("steward_home") or "").strip()
    if not home:
        return ""
    return os.path.join(os.path.abspath(os.path.expanduser(home)), "launcher")


def use_launcher_dir(paths, cfg):
    jobs = str(cfg.get("job_records_dir") or "").strip()
    return paths.set_launcher_dir(
        launcher_dir(cfg), os.path.abspath(os.path.expanduser(jobs)) if jobs else None)


def launch_env(paths, cfg):
    env = dict(os.environ)
    env["HERMES_HOME"] = os.path.abspath(os.path.expanduser(cfg["steward_home"]))
    env["HERMES_KANBAN_HOME"] = paths.home                    # contract v2 state root
    env.update({k: str(v) for k, v in (cfg.get("launch_env") or {}).items()})
    return env


def hermes_root_for_cfg(cfg):
    raw = str(cfg.get("hermes_root") or "").strip()
    if raw:
        return os.path.abspath(os.path.expanduser(raw))
    home = os.environ.get("HERMES_KANBAN_HOME", "").strip()
    if home:
        return os.path.join(os.path.abspath(os.path.expanduser(home)), "hermes-agent")
    return ""

def _prelude(hermes_root):
    return (
        "import os, sys; "
        "os.environ.pop('PYTHONHOME', None); "
        "os.environ.pop('PYTHONPATH', None); "
        "os.environ.pop('VIRTUAL_ENV', None); "
        f"sys.path.insert(0, {hermes_root!r}); "
        "import hermes_bootstrap; "
    )

def resolve_hermes_runtime(cfg, env):
    """Return (argv0, None) on success, (None, error) on failure.
    error already starts with 'cannot resolve the Hermes runtime: '.
    """
    raw = str(cfg.get("preflight_python") or "").strip()
    # explicit absolute path wins
    if raw and raw != "auto":
        if not os.path.isabs(raw):
            return None, "cannot resolve the Hermes runtime: STEWARD_PREFLIGHT_PYTHON is not absolute: %r" % raw
        if not os.path.isfile(raw):
            return None, "cannot resolve the Hermes runtime: STEWARD_PREFLIGHT_PYTHON does not exist: %r" % raw
        return raw, None
    # auto: ask hermes
    hermes_cmd = cfg.get("hermes_cmd") or ["hermes"]
    argv = list(hermes_cmd) + ["--print-runtime-command"]
    try:
        proc = subprocess.run(argv, capture_output=True, text=True, env=env,
                              stdin=subprocess.DEVNULL, timeout=30)
    except subprocess.TimeoutExpired:
        return None, "cannot resolve the Hermes runtime: --print-runtime-command timed out"
    except OSError as exc:
        return None, "cannot resolve the Hermes runtime: %s: %s" % (argv[0], exc.strerror or exc)
    if proc.returncode != 0:
        tail = (proc.stderr.strip().splitlines() or proc.stdout.strip().splitlines() or ["exit %d" % proc.returncode])[-1][:200]
        return None, "cannot resolve the Hermes runtime: --print-runtime-command failed: %s" % tail
    try:
        command = json.loads(proc.stdout)
    except ValueError as exc:
        return None, "cannot resolve the Hermes runtime: --print-runtime-command did not return JSON: %s" % exc
    if (not isinstance(command, list) or not command
            or not all(isinstance(part, str) and "\x00" not in part for part in command)
            or not os.path.isabs(command[0]) or not os.path.isfile(command[0])):
        return None, "cannot resolve the Hermes runtime: --print-runtime-command returned an invalid runtime command: %r" % (command,)
    return command[0], None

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


def preflight_python(cfg, env=None):
    """Backwards-compat: explicit path wins, else try auto resolution."""
    raw = str(cfg.get("preflight_python") or "").strip()
    if raw and raw != "auto":
        return raw
    if raw == "auto":
        py, _ = resolve_hermes_runtime(cfg, env or os.environ)
        if py:
            return py
        return None
    first = (cfg.get("hermes_cmd") or [""])[0]
    if os.path.basename(first).startswith("python"):
        return first
    return sys.executable or "python3"


# Runs in a child interpreter under the run's own environment (HERMES_HOME = the
# steward home, same working directory): Hermes's own plugin discovery, and what it
# says about the guard plugin. Whatever makes Hermes skip the plugin (a manifest it
# cannot read, a setting, safe mode, anything else) shows here as it would in the
# run, because it is the same code deciding.
ASK_HERMES = r'''
import json, sys
name = sys.argv[1]
from hermes_cli import plugins as P
P.discover_plugins()
m = P.get_plugin_manager()
out = {"found": False}
for row in m.list_plugins():
    if row.get("name") == name:
        out = {"found": True, "enabled": row.get("enabled"), "error": row.get("error"),
               "hooks": row.get("hooks"), "hook_names": None, "deferred": None}
        try:
            for p in m._plugins.values():
                if p.manifest.name == name:
                    out["hook_names"] = [str(h) for h in p.hooks_registered]
                    out["deferred"] = bool(getattr(p, "deferred", False))
        except Exception:
            pass
        break
print("HERMES-PLUGINS " + json.dumps(out))
'''


def hermes_python(cfg, env=None):
    """The interpreter the run's Hermes uses, or None when it cannot be told:
    ``preflight_python`` when set; the command itself when it is a Python; else the
    interpreter named on the first line of the ``hermes`` script."""
    if cfg.get("preflight_python"):
        return cfg["preflight_python"]
    first = (cfg.get("hermes_cmd") or [""])[0]
    if not first:
        return None
    if os.path.basename(first).startswith("python"):
        return first
    path = shutil.which(first, path=(env or os.environ).get("PATH"))
    if not path:
        return None
    try:
        with open(path, "rb") as fh:
            head = fh.readline(512)
    except OSError:
        return None
    if not head.startswith(b"#!"):
        return None
    words = head[2:].decode("utf-8", "replace").split()
    if words and os.path.basename(words[0]) == "env":
        words = [w for w in words[1:] if not w.startswith("-") and "=" not in w]
    if words and os.path.basename(words[0]).startswith("python"):
        return words[0]
    return None


def hermes_guard_problems(steward_home, cfg, env, resolved_python=None, hermes_root=""):
    """Reasons Hermes itself would not have the guard hook loaded in a process
    started with this environment (empty list = Hermes reports it loaded)."""
    if resolved_python is not None:
        python = resolved_python
    else:
        python, err = resolve_hermes_runtime(cfg, env)
        if err:
            return [err]
    home = os.path.abspath(os.path.expanduser(steward_home))
    child_env = dict(env)
    child_env["HERMES_HOME"] = home
    child_env["PYTHONDONTWRITEBYTECODE"] = "1"
    prelude = _prelude(hermes_root) if hermes_root else ""
    code = prelude + ASK_HERMES
    try:
        proc = subprocess.run([python, "-I", "-c", code, GUARD_PLUGIN],
                              capture_output=True, text=True, env=child_env,
                              stdin=subprocess.DEVNULL, cwd=home,
                              timeout=float(cfg.get("preflight_timeout_s", 60)))
    except subprocess.TimeoutExpired:
        return ["cannot ask Hermes whether it loads the guard plugin: the check timed out"]
    except OSError as exc:
        return ["cannot ask Hermes whether it loads the guard plugin: %s: %s"
                % (python, exc.strerror or exc)]
    report = None
    for line in proc.stdout.splitlines():
        if line.startswith("HERMES-PLUGINS "):
            try:
                report = json.loads(line[len("HERMES-PLUGINS "):])
            except ValueError:
                report = None
    if proc.returncode != 0 or not isinstance(report, dict):
        tail = (proc.stderr.strip().splitlines() or ["no output"])[-1][:200]
        return ["cannot ask Hermes whether it loads the guard plugin: %s" % tail]
    if not report.get("found"):
        return ["Hermes does not load the guard plugin: %s is not among the plugins "
                "Hermes finds in the steward home (it skips a plugin whose plugin.yaml "
                "it cannot read)" % GUARD_PLUGIN]
    if report.get("error"):
        return ["Hermes does not load the guard plugin: %s" % str(report["error"])[:200]]
    if report.get("enabled") is not True or report.get("deferred"):
        return ["Hermes does not load the guard plugin: it reports %s as not enabled"
                % GUARD_PLUGIN]
    names = report.get("hook_names")
    if isinstance(names, list):
        hooked = GUARD_HOOK in names
    else:                                # this Hermes does not tell the hook names
        hooked = isinstance(report.get("hooks"), int) and report["hooks"] >= 1
    if not hooked:
        return ["Hermes loads the guard plugin but it registers no %s hook there"
                % GUARD_HOOK]
    return []


def guard_fingerprint(steward_home):
    """Digest of what decides whether, and which, guard a new Hermes process of
    this home loads: every file of the plugin and the plugins lists of the home's
    config.yaml. A daemon is vouched for under the fingerprint it was started with."""
    home = os.path.abspath(os.path.expanduser(steward_home))
    plugin_dir = os.path.join(home, "plugins", GUARD_PLUGIN)
    digest = hashlib.sha256()
    for root, dirs, files in os.walk(plugin_dir):
        dirs[:] = sorted(d for d in dirs if d != "__pycache__")
        for name in sorted(files):
            if name.endswith(".pyc"):
                continue
            path = os.path.join(root, name)
            digest.update(os.path.relpath(path, plugin_dir).encode() + b"\0")
            try:
                with open(path, "rb") as fh:
                    digest.update(fh.read())
            except OSError:
                digest.update(b"<unreadable>")
            digest.update(b"\0")
    try:
        with open(os.path.join(home, "config.yaml")) as fh:
            enabled, disabled, certain = plugin_lists(fh.read())
        digest.update(json.dumps([sorted(enabled), sorted(disabled), certain]).encode())
    except OSError:
        digest.update(b"<no config>")
    return digest.hexdigest()[:32]


def guard_load_problems(steward_home, cfg=None, env=None):
    """Reasons the guard plugin is considered not loaded (empty list = fine).

    Four checks, all before anything is launched (design 7 M0 item 2 fallback: 'the
    launcher refuses to start a run if the guard is not loaded'):
      1. the plugin's files are in the steward home;
      2. the home's config.yaml enables it and does not disable it
         (``plugins.disabled`` wins over ``plugins.enabled`` in Hermes);
      3. the plugin actually loads and registers its ``pre_tool_call`` guard hook,
         tried in a child interpreter;
      4. Hermes itself, asked in a child process under the run's environment,
         reports the plugin loaded, enabled, without error and with that hook
         (review round 2, item A: only this agrees with Hermes for every reason
         Hermes skips a plugin).
    The daemon that is already up is a separate check (Launcher.daemon_problems).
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
    # resolve hermes_root and interpreter (once per tick)
    hermes_root = hermes_root_for_cfg(cfg)
    if not hermes_root or not os.path.isfile(os.path.join(hermes_root, "hermes_bootstrap.py")):
        return ["cannot resolve the Hermes runtime: hermes_bootstrap.py not found under hermes_root %r" % hermes_root]
    child_env = dict(env or os.environ)
    child_env["PYTHONDONTWRITEBYTECODE"] = "1"
    python, err = resolve_hermes_runtime(cfg, child_env)
    if err:
        return [err]
    prelude = _prelude(hermes_root)
    try:
        proc = subprocess.run([python, "-I", "-c", prelude + PREFLIGHT, plugin_dir],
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
    return hermes_guard_problems(steward_home, cfg, child_env, resolved_python=python, hermes_root=hermes_root)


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
# Only processes of the launcher's own account can be inspected and stopped. A
# gateway process whose environment cannot be read (another account's) may or may
# not belong to the steward home: it is never signalled and never counted as gone;
# it is reported as ``unreadable``.
def _environ_home(pid):
    """(HERMES_HOME or None, True when the environment could be read)."""
    try:
        with open("/proc/%d/environ" % pid, "rb") as fh:
            for item in fh.read().split(b"\0"):
                if item.startswith(b"HERMES_HOME="):
                    return os.fsdecode(item[len(b"HERMES_HOME="):]), True
        return None, True
    except PermissionError:
        return None, False                # another account's process
    except OSError:
        return None, True                 # gone while we looked


def _read_proc(pid):
    """(ppid, start, state, argv, HERMES_HOME or None, environment readable) of a
    process, or None."""
    try:
        with open("/proc/%d/stat" % pid) as fh:
            rest = fh.read().rsplit(")", 1)[1].split()
        state, ppid, start = rest[0], int(rest[1]), rest[19]
    except (OSError, IndexError, ValueError):
        return None
    argv = []
    try:
        with open("/proc/%d/cmdline" % pid, "rb") as fh:
            argv = [os.fsdecode(a) for a in fh.read().split(b"\0") if a]
    except OSError:
        pass
    home, readable = _environ_home(pid)
    return ppid, start, state, argv, home, readable


def _is_gateway_argv(argv):
    return "gateway" in argv[1:] and any("hermes" in a for a in argv)


def _alive(key):
    """key = (pid, start time): still the same process, and not a zombie."""
    info = _read_proc(key[0])
    return bool(info) and info[1] == key[1] and info[2] != "Z"


def _proc_table():
    """({pid: _read_proc info} of live processes, the launcher's own ancestry)."""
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
    return table, skip


def unreadable_gateways(scan=None):
    """Pids of Hermes gateway processes whose environment this account may not
    read: it cannot be told whether they belong to the steward home."""
    table, skip = scan or _proc_table()
    return sorted(p for p, info in table.items()
                  if p not in skip and not info[5] and _is_gateway_argv(info[3]))


def home_gateway_tree(steward_home, scan=None):
    """(gateways, their descendants) as lists of (pid, start time), for the steward
    home given as a real path. The launcher and its own ancestors are left out."""
    table, skip = scan or _proc_table()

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


def real_home(steward_home):
    raw = os.path.expanduser(str(steward_home or ""))
    home = os.path.realpath(os.path.abspath(raw)) if raw else ""
    return "" if home == os.sep else home


def stop_home_gateways(steward_home, grace=5.0, settle_s=30.0):
    """Stop every gateway process of the steward's own Hermes home, and what they
    started: TERM, then KILL after `grace`. Returns {"stopped": [pids],
    "left": [pids], "unreadable": [pids]}; ``left`` is what is still alive when it
    gives up (after about `settle_s` plus the grace periods); ``unreadable`` are
    gateway processes of other accounts that could not be inspected, so "none
    left" is only known for this account's processes when that list is empty."""
    home = real_home(steward_home)
    if not home:                                  # no steward home: nothing is ours
        return {"stopped": [], "left": [], "unreadable": []}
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
    return {"stopped": sorted(k[0] for k in seen if k[0] not in left), "left": left,
            "unreadable": unreadable_gateways()}


def _signal_client(proc, sig):
    """Signal the client's whole process group; when the group cannot be
    signalled, the client itself. Never raises."""
    try:
        os.killpg(os.getpgid(proc.pid), sig)
    except ProcessLookupError:
        pass
    except OSError:
        try:
            proc.send_signal(sig)
        except OSError:
            pass


def stop_left_client(key, grace):
    """Stop the client of a run whose launcher ended without recording it. key =
    (pid, start time) as saved when the client was started; nothing is signalled
    unless that same process is still there. The client leads its own process
    group (it was started in a new session). True when it is gone."""
    def send(sig):
        if not _alive(key):
            return
        try:
            os.killpg(key[0], sig)
        except OSError:
            try:
                os.kill(key[0], sig)
            except OSError:
                pass
    send(signal.SIGTERM)
    if _wait_gone([key], grace):
        send(signal.SIGKILL)
        _wait_gone([key], grace)
    return not _alive(key)


# ------------------------------------------------------------------ lock / state
class Lock:
    """flock held for the life of the run. A second launcher takes it non-blocking
    and walks away: one run at a time."""

    def __init__(self, path):
        self.path = path
        self.fh = None

    def held(self):
        """Whether another process holds the lock, without writing anything (the
        file is opened for reading, so another account can ask). None when it
        cannot be told."""
        try:
            fh = open(self.path)
        except FileNotFoundError:
            return False
        except (OSError, TypeError):
            return None
        try:
            fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
            fcntl.flock(fh, fcntl.LOCK_UN)
            return False
        except OSError as exc:
            return True if exc.errno in (errno.EAGAIN, errno.EACCES) else None
        finally:
            fh.close()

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
        self.paths = use_launcher_dir(paths, cfg)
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

    # -- the daemon that will execute the turn --------------------------------
    # A run attaches to the steward home's gateway daemon when one is up, and the
    # daemon keeps the plugins it loaded when it started. The checks above speak for
    # a process started now; for a daemon that is already up the launcher can only
    # vouch when it saw it start: during one of its own runs, right after those
    # checks passed, under the same plugin files and plugins settings. Any other
    # daemon of the home means no run (it exits by itself after its idle time).
    def vouched(self):
        out = {}
        for v in self.state().get("vouched") or []:
            if isinstance(v, dict) and "pid" in v and "start" in v:
                out[(v["pid"], str(v["start"]))] = v.get("fp")
        return out

    def daemon_problems(self, fingerprint):
        home = real_home(launch_env(self.paths, self.cfg)["HERMES_HOME"])
        if not home:
            return ["no steward home is configured"]
        vouched, problems = self.vouched(), []
        for key in home_gateway_tree(home)[0]:
            if key not in vouched:
                problems.append(
                    "a gateway daemon of the steward home is running that this launcher "
                    "did not start (pid %d): it cannot vouch that this daemon has the "
                    "guard loaded. No run until it has exited (it exits by itself after "
                    "its idle time)" % key[0])
            elif vouched[key] != fingerprint:
                problems.append(
                    "the guard plugin's files or the plugins settings changed since the "
                    "steward home's gateway daemon (pid %d) was started: it still runs "
                    "what it loaded then. No run until it has exited (it exits by itself "
                    "after its idle time)" % key[0])
        return problems

    def _vouch_after_run(self, fingerprint, stopped):
        """The vouched list after a run: daemons already vouched that are still up,
        plus those that appeared during this run (started after its checks passed).
        A run whose daemon was stopped (at the limit, or because it did not end
        ok) leaves none."""
        if stopped or not fingerprint:
            return []
        home = real_home(launch_env(self.paths, self.cfg)["HERMES_HOME"])
        vouched = self.vouched()
        return [{"pid": key[0], "start": key[1], "fp": vouched.get(key, fingerprint)}
                for key in (home_gateway_tree(home)[0] if home else [])]

    def _settle(self, outcome, offset, hour, started, reason, stop_pending=False,
                vouched=None):
        """Write the trigger state after an attempt. Only ``ok`` marks the events
        and the hour as swept; anything else leaves the trigger due and backs off.
        ``stop_pending``: a run that was stopped left gateway processes alive.
        ``vouched``: the new vouched-daemon list (None = leave it as it is)."""
        st = self.state()
        st.pop("in_flight", None)                 # the run is recorded now
        st.update({"last_run_started": started, "last_reason": reason,
                   "last_outcome": outcome, "stop_pending": bool(stop_pending)})
        if vouched is not None:
            st["vouched"] = vouched
        if outcome == "ok":
            st.update({"events_offset": offset, "last_hourly": hour,
                       "fail_streak": 0, "retry_after": 0})
        else:
            streak = int(st.get("fail_streak", 0) or 0) + 1
            wait = min(float(self.cfg.get("retry_first_s", 60)) * (2 ** (streak - 1)),
                       float(self.cfg.get("retry_max_s", 900)))
            st.update({"fail_streak": streak, "retry_after": int(time.time() + wait)})
        rc.atomic_write(self.paths.launcher_state, json.dumps(st))

    def _job_record(self, record):
        """A run that did not end ok, written where the collector's job-failed
        check finds it (its long-job shape: <dir>/<owner>/<job>/exit holding
        something other than 0), one folder per run. The heartbeat says the
        launcher is alive; this says how its runs end. Never raises."""
        if record.get("outcome") == "ok" or not self.paths.launcher_jobs:
            return
        base = os.path.join(self.paths.launcher_jobs, JOB_OWNER)
        try:
            os.makedirs(base, exist_ok=True)
            stamp = time.strftime("%Y%m%dT%H%M%SZ", time.gmtime())
            job, n = os.path.join(base, stamp), 1
            while os.path.exists(job):
                n += 1
                job = os.path.join(base, "%s-%d" % (stamp, n))
            os.mkdir(job)
            code = record.get("exit")
            rc.atomic_write(os.path.join(job, "record.json"), json.dumps(record))
            rc.atomic_write(os.path.join(job, "exit"), "%s %s\n" % (
                code if isinstance(code, int) and code != 0 else "-", record["outcome"]))
            for d in (self.paths.launcher_jobs, base, job):
                os.chmod(d, 0o755)                # the collector's account reads them
            keep = float(self.cfg.get("job_keep_s", 3 * 86400))
            for name in os.listdir(base):
                old = os.path.join(base, name)
                if old != job and time.time() - os.path.getmtime(old) > keep:
                    shutil.rmtree(old, ignore_errors=True)
        except OSError as exc:
            self.log("could not write the failed-run record under %s: %s"
                     % (base, exc.strerror or exc))

    def _stop_after(self, env):
        return stop_home_gateways(env["HERMES_HOME"], float(self.cfg["kill_grace_s"]),
                                  float(self.cfg.get("stop_settle_s", 30)))

    @staticmethod
    def _stop_fields(record, stop):
        # the home's gateway processes stopped with the run, and any still alive
        record["daemon_stopped"] = stop["stopped"]
        record["daemon_left"] = stop["left"]
        if stop.get("unreadable"):
            # gateway processes of other accounts: not inspected, not stopped.
            # "daemon_left: []" speaks for this account's processes only.
            record["daemon_unreadable"] = stop["unreadable"]

    def close_abandoned(self, flight, reason):
        """A run whose launcher ended without recording it (killed, crashed, the
        machine went down): its client may still be up and its turn may still be
        running in the steward home's daemon, with no limit on it any more. It did
        not end ok, so it is stopped like any such run (orchestrator ruling of
        2026-11-27, item D): the client if it is still that process, then every
        gateway process of the steward's own home. Called under the lock."""
        env = launch_env(self.paths, self.cfg)
        client_gone = True
        try:
            key = (int(flight["pid"]), str(flight["start"]))
        except (KeyError, TypeError, ValueError):
            key = None
        if key:
            client_gone = stop_left_client(key, float(self.cfg["kill_grace_s"]))
        stop = self._stop_after(env)
        if key and not client_gone:
            stop["left"] = sorted(set(stop["left"]) | {key[0]})
        record = {"started_at": flight.get("started_at"), "ended_at": rc.now_iso(),
                  "reason": flight.get("reason") or reason, "exit": None,
                  "outcome": "abandoned", "killed": True,
                  "error": "the launcher that started this run ended without recording it",
                  "log": flight.get("log")}
        self._stop_fields(record, stop)
        rc.append_jsonl(self.paths.launcher_runs, record)
        self._job_record(record)
        self._settle("abandoned", 0, None, flight.get("started_at"), record["reason"],
                     stop_pending=bool(stop["left"]), vouched=[])
        return record

    def run_once(self, reason, fingerprint=None):
        """Supervise one steward run to completion / kill. Returns the run record
        (``outcome`` failed-to-launch when no process could be started).
        ``fingerprint``: the guard fingerprint the checks before this run passed
        under; a daemon this run starts is vouched for under it."""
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
                self._job_record(record)
                self._settle(record["outcome"], offset, hour, started, reason)
                return record
            # Marked before anything else: if this launcher dies now, the next
            # tick finds the mark and stops what this run left (close_abandoned).
            info = _read_proc(proc.pid)
            st = self.state()
            st["in_flight"] = {"pid": proc.pid, "start": info[1] if info else "",
                               "started_at": started, "reason": reason, "log": log_path}
            try:
                rc.atomic_write(self.paths.launcher_state, json.dumps(st))
            except OSError:
                pass
            deadline = time.monotonic() + limit
            while True:
                try:
                    rc_code = proc.wait(timeout=0.5)
                    break
                except subprocess.TimeoutExpired:
                    if time.monotonic() >= deadline:
                        killed = True
                        _signal_client(proc, signal.SIGTERM)
                        try:
                            rc_code = proc.wait(timeout=grace)
                        except subprocess.TimeoutExpired:
                            _signal_client(proc, signal.SIGKILL)
                            proc.kill()
                            rc_code = proc.wait()
                        # The client only watched the turn; the turn itself runs in
                        # the home's own gateway daemon. With the client gone nothing
                        # can start another daemon, so stop what is there now. The
                        # lock stays held throughout.
                        stop = stop_home_gateways(env["HERMES_HOME"], grace, settle)
                        break
            if not killed and rc_code != 0:
                # The client ended before the limit, but not with ok: it failed,
                # met an approval prompt (exit 3, "detached without cancelling") or
                # was killed from outside. The turn may still be running in the
                # home's daemon. It is stopped exactly as at the limit, with the
                # lock held (orchestrator ruling of 2026-11-27, review round 2
                # item D: "at the limit and after any run that does not end ok").
                stop = stop_home_gateways(env["HERMES_HOME"], grace, settle)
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
            self._stop_fields(record, stop)
        rc.append_jsonl(self.paths.launcher_runs, record)
        self._job_record(record)
        self._settle(outcome, offset, hour, started, reason,
                     stop_pending=bool(stop and stop["left"]),
                     vouched=self._vouch_after_run(fingerprint, stop is not None))
        return record

    def tick(self):
        """One timer minute: run if due, under the lock, with the watchdog."""
        if not self.paths.launcher_dir:
            self.log("refused to start a run: no steward home is configured "
                     "(steward_home in runner.json or STEWARD_HERMES_HOME)")
            return 2
        os.makedirs(self.paths.launcher_run_dir, exist_ok=True)
        reason = self.trigger_reason()
        # a run that was never recorded is dealt with whatever else is due
        unrecorded = isinstance(self.state().get("in_flight"), dict)
        if reason is None and not unrecorded:
            self.log("idle: no events waiting and the hour already swept")
            return 0
        wait = 0 if unrecorded else self.retry_wait()
        if wait:
            self.log("due (%s) but waiting %d s before retrying: the last %d run(s) did "
                     "not end ok" % (reason, wait, int(self.state().get("fail_streak", 0))))
            return 0
        lock = Lock(self.paths.launcher_lock)
        if not lock.try_acquire():
            self.log("another run is active (lock held by pid %s): skipping" % lock.pid())
            return 0
        lock.write_pid()
        self._ran = False
        try:
            code = self._tick_locked(reason)
            # heartbeat after every run, the failed ones included: it means "the
            # launcher is alive", not "runs succeed" (orchestrator ruling of
            # 2026-11-27; how runs end is in the run records and the failed-run
            # records the collector reads). A refusal or a failed launch is not a
            # run.
            if self._ran:
                try:
                    rc.write_heartbeat(self.paths.heartbeat_steward)
                except OSError as exc:
                    self.log("could not write control/heartbeat-steward: %s (this "
                             "account must be granted that one file; it is not given "
                             "the folder)" % (exc.strerror or exc))
                    code = code or 1
            return code
        finally:
            lock.release()        # the lock goes with the run

    def _tick_locked(self, reason):
        flight = self.state().get("in_flight")
        if isinstance(flight, dict):
            # The lock is free but a run was never recorded: its launcher ended
            # under it. Stop what it left before anything else; the trigger
            # stays due and the next tick starts a run.
            record = self.close_abandoned(flight, reason)
            self._ran = True
            self.log("run finished: abandoned (the launcher that started it at %s "
                     "ended without recording it); stopped what it left: %s"
                     % (record.get("started_at"),
                        ", ".join(str(p) for p in record["daemon_stopped"]) or "nothing"))
            if record["daemon_left"]:
                self.log("processes of that run are still alive (pids %s): no new "
                         "run until they are gone"
                         % ", ".join(str(p) for p in record["daemon_left"]))
            return 1
        if self.state().get("stop_pending"):
            # A run that was stopped (at its limit, or because it did not end
            # ok) still had gateway processes alive when the launcher gave up.
            # No new run beside them: try again first.
            stop = stop_home_gateways(launch_env(self.paths, self.cfg)["HERMES_HOME"],
                                      float(self.cfg["kill_grace_s"]),
                                      float(self.cfg.get("stop_settle_s", 30)))
            if stop["left"]:
                why = ("a run that was stopped still has gateway processes of the "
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
        fingerprint = guard_fingerprint(self.cfg["steward_home"])
        problems = guard_load_problems(self.cfg["steward_home"], self.cfg,
                                       launch_env(self.paths, self.cfg))
        if not problems:
            if guard_fingerprint(self.cfg["steward_home"]) != fingerprint:
                problems.append("the guard plugin's files or the plugins settings "
                                "changed while they were being checked")
            problems.extend(self.daemon_problems(fingerprint))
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
        record = self.run_once(reason, fingerprint)
        if record["outcome"] == "failed-to-launch":
            self.log("failed to launch a run: %s (trigger kept, will retry)"
                     % record["error"])
            return 1
        self._ran = True
        self.log("run finished: %s (exit %s)" % (record["outcome"], record["exit"]))
        if record.get("daemon_left"):
            self.log("the run was stopped (%s) but gateway processes of the "
                     "steward home are still alive (pids %s): no new run until they "
                     "are gone" % (record["outcome"],
                                   ", ".join(str(p) for p in record["daemon_left"])))
            return 1
        if record.get("daemon_unreadable"):
            self.log("the run was stopped (%s); gateway processes of other "
                     "accounts could not be inspected (pids %s), so it is not known "
                     "whether one of them belongs to the steward home"
                     % (record["outcome"],
                        ", ".join(str(p) for p in record["daemon_unreadable"])))
            return 1
        return 0


def main(argv=None):
    # DB wall law (t_9a198935): anything this launcher starts opens board DBs
    # as the steward account. WAL-mode opens create -wal/-shm whose group and
    # write bits come from the opener's umask; at 022 they strand the board
    # from the primary user (incident 2026-11-28). The dirs are setgid via
    # db-share-recipe.sh; 002 here supplies the group-write half.
    os.umask(0o002)
    ap = argparse.ArgumentParser(prog="launcher",
                                 description="one steward run at a time, stopped at 15 minutes")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("tick", help="run one timer minute: start a run if due")
    sub.add_parser("status", help="lock, last run and heartbeat state")
    args = ap.parse_args(argv)

    cfg = load_config()
    paths = use_launcher_dir(rc.Paths(), cfg)

    if args.cmd == "status":
        active = Lock(paths.launcher_lock).held() if paths.launcher_lock else None
        raw_hb = ""
        try:
            with open(paths.heartbeat_steward) as fh:
                raw_hb = fh.read().strip()
        except OSError:
            pass
        age = int(time.time()) - int(raw_hb) if raw_hb.isdigit() else None
        runs = rc.read_jsonl(paths.launcher_runs, limit=3) if paths.launcher_runs else []
        launcher = Launcher(paths, cfg)
        print(json.dumps({"lock_active": active, "steward_home": cfg["steward_home"],
                          "launcher_dir": paths.launcher_dir,
                          "run_limit_s": cfg["run_limit_s"],
                          "heartbeat_steward_age_s": age,
                          "due": launcher.trigger_reason(),
                          "retry_wait_s": int(launcher.retry_wait()),
                          "stop_pending": bool(launcher.state().get("stop_pending")),
                          "vouched_daemons": launcher.state().get("vouched") or [],
                          "last_runs": runs}, indent=2))
        return 0

    launcher = Launcher(paths, cfg)
    return launcher.tick()


if __name__ == "__main__":
    sys.exit(main())
