"""The collector's one-minute run: start every due check in a process of its own,
give each a time limit, write what they found, and report any check that failed.

One check failing, hanging or being killed never stops the others, and is itself
reported (an ``alert`` event with ``source: collector``, the status file and the
check log).
"""
import json
import os
import shlex
import signal
import subprocess
import sys
import tempfile
import time

from . import common
from .checks import Ctx, registry
from .checks.stall_checks import queue_stall_notices, stall_sentence

REPORT_AGAIN_SECONDS = 3600

# ADR 0025 A3: direct mode (the fallback when the steward is down) sends only
# these event types; hourly and job-failed never reach the phone through it.
DIRECT_TYPES = ("alert", "new-block", "card-stall")


def state_path(paths, name):
    return os.path.join(paths.state_dir, "%s.json" % name)


# ---------------------------------------------------------------- one check (child)

def run_check_child(name):
    """Body of ``collector.py --check NAME``: run one check and print its result as
    one JSON object. The parent applies the events and saves the state."""
    paths = common.Paths()
    cfg = common.load_config(paths)
    checks = registry()
    if name not in checks:
        print("unknown check: %s" % name, file=sys.stderr)
        return 2
    state = common.read_json(state_path(paths, name), {})
    state = state if isinstance(state, dict) else {}
    runner_state = common.read_json(state_path(paths, "_runner"), {}) or {}
    state["_seen"] = sorted(set(runner_state.get("seen_ids") or []))[-5000:]
    ctx = Ctx(paths, cfg, time.time(), state)
    result = checks[name](ctx) or {}
    result["state"] = ctx.state
    sys.stdout.write(json.dumps(result))
    sys.stdout.flush()
    return 0


# ---------------------------------------------------------------- direct mode

def direct_mode(paths):
    """True when the collector has been told the steward is down."""
    if os.environ.get("STEWARD_DIRECT_MODE", "").strip().lower() in ("1", "true", "on", "yes"):
        return True
    flag = common.read_json(paths.direct_flag)
    return bool(isinstance(flag, dict) and flag.get("on"))


def set_direct_mode(paths, on, reason="", by="collector-cli"):
    paths.ensure()
    common.write_json_atomic(paths.direct_flag, {"on": bool(on), "reason": reason, "by": by,
                                                 "at": common.iso()})


def describe(ev):
    """One plain line for the phone."""
    t, card, board = ev.get("type"), ev.get("card"), ev.get("board")
    what = '"%s" (%s, board %s)' % (ev.get("title") or "untitled card", card, board) if card else ""
    if t == "card-idle":
        return "Idle card: %s has had nobody acting on it since %s (status %s)." % (
            what, ev.get("idle_since"), ev.get("status"))
    if t == "new-block":
        return "New block (%s): %s. %s" % (ev.get("label"), what, ev.get("reason") or "")
    if t == "job-failed":
        return "Failed %s: %s (%s). %s" % (ev.get("source") or "job", ev.get("job"), ev.get("status"),
                                           ev.get("detail") or "")
    if t == "alert":
        if ev.get("source") == "collector":
            return "Collector check \"%s\" is failing: %s" % (ev.get("check"), ev.get("detail"))
        return "Alert firing: %s (%s). %s" % (ev.get("alertname"), ev.get("severity"), ev.get("detail") or "")
    if t == "drift":
        return "Drift (%s): %s" % (ev.get("source"), ev.get("detail"))
    if t == "gateway-restart":
        return "The gateway restarted at %s." % ev.get("booted_at")
    if t == "card-stall":
        # A4's plain sentence, reused for the phone: no card ids, the butler named.
        return stall_sentence(ev)
    if t == "watchlist":
        return "New watchlist item: %s" % ev.get("detail")
    return "Event %s." % t


def send_direct(paths, cfg, events):
    """Send events straight to the phone through the sender. Returns (sent, error)."""
    env = os.environ.get("STEWARD_SENDER_CMD", "").strip()
    argv = shlex.split(env) if env else list(cfg.get("sender_cmd") or [])
    if not argv:
        return False, "direct mode is on but no sender command is configured"
    lines = ["Estate collector, direct mode (the steward is down): %d item%s."
             % (len(events), "" if len(events) == 1 else "s")]
    lines += ["- " + describe(ev).strip() for ev in events[:25]]
    if len(events) > 25:
        lines.append("- and %d more (see control/direct-sent.jsonl)" % (len(events) - 25))
    try:
        p = subprocess.run(argv, input="\n".join(lines) + "\n", capture_output=True, text=True,
                           timeout=cfg.get("sender_timeout_s", 30))
    except (OSError, subprocess.TimeoutExpired) as exc:
        return False, "sender: %s: %s" % (type(exc).__name__, exc)
    if p.returncode != 0:
        return False, "sender exit %s: %s" % (p.returncode, (p.stderr or p.stdout)[-200:].strip())
    return True, ""


# ---------------------------------------------------------------- the run (parent)

def run_loop(script, minutes, sleep_s=60):
    """``--loop``: stand in for the operating-system timer where there is none (a
    container without systemd). The timer is the production driver; this is for
    tests and read-only machines."""
    end = time.time() + minutes * 60
    n = 0
    while time.time() < end:
        gap = sleep_s if minutes >= 1 else 1.0     # a short loop is a test, not a timer
        time.sleep(min(gap, max(0.0, end - time.time())))
        status = run_once(script)
        print(json.dumps({"run": n, "at": status.get("at"), "ran": status.get("checks_run"),
                          "events": status.get("events_written"), "failing": status.get("failing"),
                          "skipped": status.get("skipped")}), flush=True)
        n += 1
    return n


def _spawn(script, name, env):
    out = tempfile.TemporaryFile(mode="w+")
    err = tempfile.TemporaryFile(mode="w+")
    proc = subprocess.Popen([sys.executable, script, "--check", name], stdin=subprocess.DEVNULL,
                            stdout=out, stderr=err, env=env, start_new_session=True)
    return {"name": name, "proc": proc, "out": out, "err": err, "start": time.time()}


def _kill(proc):
    try:
        os.killpg(proc.pid, signal.SIGKILL)       # the check and anything it started
    except OSError:
        pass
    try:
        proc.wait(timeout=5)
    except subprocess.TimeoutExpired:
        pass


def _finish(job, timed_out, limit):
    """Turn one finished (or killed) child into {status, detail, result}."""
    job["out"].seek(0)
    job["err"].seek(0)
    out, err = job["out"].read(), job["err"].read()
    job["out"].close()
    job["err"].close()
    dur = round(time.time() - job["start"], 2)
    rc = job["proc"].returncode
    if timed_out:
        return {"status": "timeout", "detail": "killed at its %ss time limit" % limit, "duration_s": dur}
    if rc != 0:
        tail = [ln for ln in err.strip().splitlines() if ln.strip()][-1:] or [""]
        how = "killed by signal %d" % -rc if rc < 0 else "exit %d" % rc
        return {"status": "failed", "detail": ("%s: %s" % (how, tail[0]))[:300], "duration_s": dur}
    try:
        result = json.loads(out)
        if not isinstance(result, dict):
            raise ValueError("not an object")
    except ValueError as exc:
        return {"status": "failed", "detail": "unreadable result: %s" % exc, "duration_s": dur}
    if result.get("problem"):
        return {"status": "problem", "detail": str(result["problem"])[:300], "duration_s": dur, "result": result}
    return {"status": "ok", "detail": "", "duration_s": dur, "result": result}


def run_once(script, only=None):
    """One collector run. Returns the status dict (also written to the status file)."""
    paths = common.Paths()
    paths.ensure()
    cfg = common.load_config(paths)
    with common.file_lock(os.path.join(paths.control, "collector.lock"), blocking=False) as got:
        if not got:
            return {"skipped": "the previous collector run is still going"}
        return _run_locked(paths, cfg, script, only)


def _run_locked(paths, cfg, script, only):
    started = time.time()
    common.write_text_atomic(paths.heartbeat, "%d\n" % started)
    runner = common.read_json(state_path(paths, "_runner"), {}) or {}
    last_run = runner.setdefault("last_run", {})
    streaks = runner.setdefault("failing", {})
    seen_ids = runner.setdefault("seen_ids", [])
    disabled = set(cfg.get("disabled_checks") or [])
    every = cfg.get("check_every_min") or {}
    names = [n for n in registry() if n not in disabled and (only is None or n in only)]
    due = [n for n in names
           if only is not None or started - last_run.get(n, 0) >= every.get(n, 1) * 60 - 10]
    env = dict(os.environ)
    jobs = [_spawn(script, n, env) for n in due]
    limits = {n: (cfg.get("check_timeouts") or {}).get(n, cfg.get("check_timeout_s", 20)) for n in due}
    outcomes, pending = {}, list(jobs)
    while pending:
        for job in list(pending):
            name = job["name"]
            if job["proc"].poll() is not None:
                outcomes[name] = _finish(job, False, limits[name])
                pending.remove(job)
            elif time.time() - job["start"] > limits[name]:
                _kill(job["proc"])
                outcomes[name] = _finish(job, True, limits[name])
                pending.remove(job)
        if pending:
            time.sleep(0.05)

    events, log_lines, checks = [], [], {}
    for name in due:
        oc = outcomes[name]
        result = oc.pop("result", None)
        if result is not None:                 # ok or problem: the check finished
            events.extend(e for e in result.get("events") or [] if isinstance(e, dict))
            last_run[name] = started
        if oc["status"] == "ok":
            streaks.pop(name, None)
        else:
            streak = streaks.setdefault(name, {"since": started, "count": 0, "reported": 0})
            streak["count"] += 1
            log_lines.append({"at": common.iso(started), "check": name, "status": oc["status"],
                              "detail": oc["detail"], "consecutive": streak["count"]})
            if started - streak["reported"] >= REPORT_AGAIN_SECONDS:
                streak["reported"] = started
                events.append(common.make_event(
                    "alert", started, None, None, "normal",
                    key="collector-check:%s:%d" % (name, started), source="collector", check=name,
                    status=oc["status"], detail=oc["detail"], failing_since=common.iso(streak["since"])))
        checks[name] = dict(oc, notes=(result or {}).get("notes", []),
                            consecutive_failures=streaks.get(name, {}).get("count", 0))
        # events first, state second: a crash in between repeats an event, never loses one
        if result is not None and isinstance(result.get("state"), dict):
            st = result["state"]
            st.pop("_seen", None)              # the run's own bookkeeping, not the check's
            checks[name]["_state"] = st

    known = set(seen_ids)
    fresh = [e for e in events if e.get("id") not in known]
    direct = direct_mode(paths)
    direct_error = ""
    if fresh and direct:
        to_phone = [e for e in fresh if e.get("type") in DIRECT_TYPES]
        sent, direct_error = send_direct(paths, cfg, to_phone) if to_phone else (True, "")
        if sent:
            common.append_jsonl(paths.direct_sent, [dict(e, sent_at=common.iso()) for e in fresh])
        else:                                  # never lose an event: queue it instead
            common.append_jsonl(paths.events, [dict(e, direct_failed=True) for e in fresh])
            log_lines.append({"at": common.iso(started), "check": "direct-mode", "status": "failed",
                              "detail": direct_error})
    elif fresh:
        common.append_jsonl(paths.events, fresh)
    # A4 notices: a plain sentence per card-stall event this tick wrote, queued
    # for the sender (this is the non-AI step that runs in the collector process).
    # Skipped when direct mode already phoned the tick: the sender must not sweep
    # a duplicate of what the operator's phone already got.
    notices = [] if (direct and not direct_error) else \
        queue_stall_notices(paths, fresh, started) if fresh else []
    seen_ids.extend(e["id"] for e in fresh)
    runner["seen_ids"] = seen_ids[-5000:]
    for name in due:
        st = checks[name].pop("_state", None)
        if st is not None:
            common.write_json_atomic(state_path(paths, name), st)
    common.write_json_atomic(state_path(paths, "_runner"), runner)
    common.append_jsonl(paths.check_log, log_lines)
    status = {"at": common.iso(started), "duration_s": round(time.time() - started, 2),
              "checks_run": due, "checks_not_due": [n for n in names if n not in due],
              "checks": checks, "events_written": len(fresh), "notices_queued": len(notices),
              "direct_mode": direct,
              "direct_error": direct_error or None,
              "failing": sorted(n for n in due if checks[n]["status"] != "ok")}
    prev = common.read_json(paths.status, {}) or {}
    merged = dict(prev.get("checks") or {})
    merged.update(checks)
    status["checks"] = merged
    common.write_json_atomic(paths.status, status)
    common.write_text_atomic(paths.heartbeat, "%d\n" % time.time())
    return status
