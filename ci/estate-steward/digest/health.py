"""The digest's health line (ADR 0025 A5): the first line of every daily digest.

    Steward health: OK - launcher last good run 07:12, runs since last digest 41 ok / 0 not ok,
        stalls found 3, fixed 0, handed off 3 (shadow: nothing acts).
    Steward health: DOWN since Dec 2 14:22 - <cause>. Next: <step>.

Sources: the launcher journal (read with journalctl; STEWARD_JOURNALCTL overrides the
command), the outside check's state file (open incidents), control/events.jsonl
(``card-stall`` events) and out/receipts.jsonl. "Fixed" counts executed receipts only.
Python 3 standard library only.
"""
import json
import os
import shlex
import subprocess
from datetime import datetime, timezone

import common
import records

try:
    from zoneinfo import ZoneInfo
    ET = ZoneInfo("America/New_York")
except Exception:                       # no tz database here: say UTC rather than guess
    ET = timezone.utc
LAUNCHER_UNIT = "estate-steward-launcher.service"


def _local(t, fmt):
    return datetime.fromtimestamp(t, ET).strftime(fmt)


def _journal_lines(start):
    """[(time, message)] of the launcher journal since ``start``; None when unreadable."""
    cmd = shlex.split(os.environ.get("STEWARD_JOURNALCTL") or "journalctl")
    cmd += ["-u", LAUNCHER_UNIT, "-o", "json", "--no-pager", "--since", "@%d" % start]
    try:
        out = subprocess.run(cmd, capture_output=True, text=True, timeout=20)
    except (OSError, subprocess.SubprocessError, ValueError):
        return None
    if out.returncode != 0:
        return None
    lines = []
    for raw in out.stdout.splitlines():
        try:
            j = json.loads(raw)
            msg = j.get("MESSAGE")
            t = int(j.get("__REALTIME_TIMESTAMP")) / 1e6
        except (ValueError, TypeError, AttributeError):
            continue
        if isinstance(msg, str):
            lines.append((t, msg))
    return lines


def launcher_runs(start):
    """(last good run time or None, ok count, not-ok count); None when the journal is unreadable."""
    lines = _journal_lines(start)
    if lines is None:
        return None
    last_ok, ok, bad = None, 0, 0
    for t, msg in lines:
        if "run finished:" not in msg:
            continue
        if "run finished: ok" in msg:
            ok, last_ok = ok + 1, t
        else:
            bad += 1
    return last_ok, ok, bad


def open_incidents(paths):
    """[(since, cause, next step)] open in the outside check's state, oldest first."""
    state_file = os.environ.get("OUTSIDE_CHECK_STATE") or os.path.join(
        paths.home, "state", "outside-check-state.json")
    incidents = (common.read_json(state_file, {}) or {}).get("incidents")
    out = []
    for inc in (incidents.values() if isinstance(incidents, dict) else []):
        if isinstance(inc, dict) and isinstance(inc.get("since"), (int, float)):
            out.append((inc["since"], str(inc.get("cause") or "cause unknown"),
                        str(inc.get("step") or "ask default or sw-devops to look at the steward")))
    return sorted(out)


def stall_counts(paths, start, end):
    """(stalls found, fixed): distinct card-stall episodes; fixed = executed receipts about a stall."""
    found = set()
    for _, ev in common.in_window(common.read_jsonl(paths.events), start, end):
        if ev.get("type") == "card-stall":
            found.add((ev.get("board"), ev.get("card"), ev.get("class")))
    fixed = [r for r in records.receipts(paths, start, end)
             if not (r["after_check_failed"] or r["undo_failed"] or r["incomplete"] or r["rollback"])
             and "stall" in ("%s %s" % (r["rec"].get("what"), r["rec"].get("why"))).lower()]
    return len(found), len(fixed)


def alert_path(paths, now):
    """Alert-path canary status line segment: reads alert-sink-selftest.json."""
    import json as _json, os as _os, time as _time
    from datetime import datetime as _dt, timezone as _tz
    try:
        from zoneinfo import ZoneInfo as _ZI
        _ET2 = _ZI("America/New_York")
    except Exception:
        _ET2 = _tz.utc
    sf = _os.environ.get("ALERT_SINK_SELFTEST_STATE") or _os.path.join(paths.home, "state", "alert-sink-selftest.json")
    try:
        with open(sf) as fh:
            j = _json.load(fh)
        tg_ok = bool(j.get("tg_ok"))
        gh_ok = bool(j.get("gh_ok"))
        checked = j.get("checked_at") or j.get("ts")
        if isinstance(checked, (int, float)):
            when = _dt.fromtimestamp(float(checked), _ET2).strftime("%H:%M")
        else:
            when = str(checked)[:5] if checked else "?"
        if tg_ok and gh_ok:
            return "alert path: Telegram OK \u00b7 GitHub OK (checked %s)" % when
        parts = []
        parts.append("Telegram %s" % ("OK" if tg_ok else "FAIL"))
        parts.append("GitHub %s" % ("OK" if gh_ok else "FAIL"))
        return "alert path: %s (checked %s)" % (" \u00b7 ".join(parts), when)
    except FileNotFoundError:
        return "alert path: not checked yet"
    except Exception:
        return "alert path: unknown"


def health_line(paths, now, shadow):
    incidents = open_incidents(paths)
    if incidents:
        since, cause, step = incidents[0]
        more = " (and %d more problem%s)" % (len(incidents) - 1, "" if len(incidents) == 2 else "s") \
            if len(incidents) > 1 else ""
        ap = alert_path(paths, now)
        return "Steward health: DOWN since %s ET - %s%s. Next: %s. %s" % (
            _local(since, "%b %-d %H:%M"), cause.rstrip("."), more, step.rstrip("."), ap)
    start = now - common.DAY
    runs = launcher_runs(start)
    if runs is None:
        launcher = "launcher journal not readable here"
    else:
        last_ok, ok, bad = runs
        launcher = "launcher last good run %s, runs since last digest %d ok / %d not ok" % (
            _local(last_ok, "%H:%M") if last_ok else "none in the last day", ok, bad)
    found, fixed = stall_counts(paths, start, now + 1)
    ap = alert_path(paths, now)
    return "Steward health: OK - %s, stalls found %d, fixed %d, handed off %d%s. %s" % (
        launcher, found, fixed, max(found - fixed, 0), " (shadow: nothing acts)" if shadow else "", ap)
