#!/usr/bin/env python3
"""gateway-deadman.py — system-crontab dead-man switch for the Hermes gateway.

ER-5 (card t_6d5d076f, estate review GAP-2). WHY A SYSTEM CRONTAB AND NOT A
HERMES CRON: the Hermes cron scheduler is an in-process daemon thread inside
the gateway itself (hermes-agent cron/scheduler_thread.py: "The gateway ...
run InProcessCronScheduler.start on a bare daemon thread"), so a hermes
registry job dies with the very process it is supposed to watch. This script
is invoked by the OS cron daemon (arch user crontab, */5, flock'd) and has
ZERO dependence on the gateway, its workers, or the LiteLLM stack.

Liveness model (the systemd unit hermes-gateway.service has Restart=always,
RestartSec=5, so hard crashes self-heal in seconds — the deadly case this
watchdog exists for is the WEDGED gateway: process alive, loop stalled,
heartbeat file going stale, silent for hours):
  DEAD if heartbeat age > STALE_SECS (default 2700 s = 45 min; the gateway
       rewrites state/gateway.heartbeat every ~15 s and sanctioned graceful
       bounces drain for <= 1800 s, so 45 min cannot false-positive on a
       bounce), OR
  DEAD if the pid recorded in the heartbeat is gone (crashed AND systemd
       failed to restart) while age > 300 s.

Alert path (alert-sink.sh, both channels, fully gateway-independent):
  tg : direct Telegram Bot API curl, KANBAN-STREAM ops bot -> DM 8158007517
  gh : one open issue per incident on private biondogs/hermes-estate,
       re-alerts append comments every RE_ALERT_SECS while still dead
RECOVERED: comment + close the gh issue, send a recovery TG line.

Modes:
  (no args)          live check (used by crontab)
  --dry-run          report verdicts, no state change, no alerts
  --simulate-stale   full end-to-end SELF-TEST: pretends the heartbeat is
                     stale, walks the complete alert path (real TG DM + real
                     gh issue) under the tag deadman-selftest, then auto-closes
                     the gh issue. This is the card-mandated testing method —
                     the gateway is never touched.

State: ~/.hermes/state/gateway-deadman-state.json (stdlib json, atomic write).
Log:   every run appends one line to ~/.hermes/logs/gateway-deadman.log
       (rotated by /etc/logrotate.d/hermes).
"""
import datetime
import json
import os
import subprocess
import sys
import tempfile
import time

HERMES = os.path.expanduser("~/.hermes")
HEARTBEAT = os.path.join(HERMES, "state", "gateway.heartbeat")
STATE = os.path.join(HERMES, "state", "gateway-deadman-state.json")
ALERT_SINK = os.path.join(HERMES, "scripts", "alert-sink.sh")
LOG = os.path.join(HERMES, "logs", "gateway-deadman.log")

STALE_SECS = 2700        # 45 min without a fresh heartbeat => presumed dead
HARD_CRASH_GRACE = 300   # pid gone + heartbeat older than this => dead
RE_ALERT_SECS = 21600    # re-alert every 6 h while the incident stands


def now_ts():
    return datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def log(msg):
    with open(LOG, "a") as f:
        f.write("[%s] %s\n" % (now_ts(), msg))


def read_state():
    try:
        with open(STATE) as f:
            return json.load(f)
    except Exception:
        return {}


def write_state(st):
    os.makedirs(os.path.dirname(STATE), exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=os.path.dirname(STATE), prefix=".deadman-")
    with os.fdopen(fd, "w") as f:
        json.dump(st, f, indent=1)
    os.replace(tmp, STATE)


def read_heartbeat_age():
    """Return (age_seconds, pid, raw_dict). Age None if unreadable/stale format."""
    try:
        with open(HEARTBEAT) as f:
            hb = json.load(f)
    except Exception as e:
        return None, None, {"error": str(e)}
    pid = hb.get("pid")
    try:
        updated = datetime.datetime.fromisoformat(hb["updated_at"])
    except Exception:
        try:  # pre-ISO fallback: use file mtime
            updated = datetime.datetime.fromtimestamp(os.path.getmtime(HEARTBEAT))
        except Exception:
            return None, pid, hb
    if updated.tzinfo is None:
        updated = updated.replace(tzinfo=datetime.timezone.utc)
    age = (datetime.datetime.now(datetime.timezone.utc) - updated).total_seconds()
    return age, pid, hb


def pid_alive(pid):
    try:
        return int(pid) > 0 and os.path.exists("/proc/%d" % int(pid))
    except (TypeError, ValueError):
        return False


def run_sink(args):
    try:
        subprocess.run([ALERT_SINK] + args, timeout=90,
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except Exception as e:
        log("alert-sink invocation failed: %s" % e)


def main():
    argv = sys.argv[1:]
    dry = "--dry-run" in argv
    simulate = "--simulate-stale" in argv

    age, pid, hb = read_heartbeat_age()
    pid_ok = pid_alive(pid)
    if age is None:
        dead, reason = True, "heartbeat file unreadable/corrupt (state/gateway.heartbeat)"
        detail = "%r" % (hb,)
    else:
        detail = "heartbeat age %.0fs (pid %s, %s)" % (age, pid, "alive" if pid_ok else "NOT in /proc")
        if age > STALE_SECS:
            dead, reason = True, "heartbeat stale: age %.0fs > %ds" % (age, STALE_SECS)
        elif not pid_ok and age > HARD_CRASH_GRACE:
            dead, reason = True, "gateway pid %s gone (crashed, systemd did not restart)" % pid
        else:
            dead, reason = False, ""

    if simulate:
        dead, reason = True, "SIMULATED STALE HEARTBEAT (self-test; real age %.0fs, pid %s)" % (
            age if age is not None else -1, pid)

    if dry:
        print("deadman dry-run: dead=%s reason=%s %s" % (dead, reason, detail))
        return 0

    st = read_state()
    now = time.time()
    live_state_snapshot = dict(st)

    if dead:
        incident = st.get("incident")
        if not incident:
            incident = "gateway-down-%s" % datetime.date.today().isoformat()
        first = st.get("first_seen") or now
        last_alert = st.get("last_alert") or 0
        is_new = not st.get("incident")
        is_re = (now - last_alert) >= RE_ALERT_SECS
        if is_new or is_re:
            mode_note = ("SELF-TEST — gateway is actually fine; this exercised the "
                         "dead-man alert path end-to-end" if simulate else
                         "live incident — the gateway heartbeat went silent")
            body = ("Hermes gateway DEAD-MAN alert — %s\n\n"
                    "Reason: %s\nHeartbeat detail: %s\nIncident age: %d min.\n"
                    "This alert was sent WITHOUT the gateway (system crontab -> direct "
                    "Telegram curl + private GitHub issue). The watchdog does NOT restart "
                    "the gateway; operator action or systemd Restart=always is expected."
                    % (mode_note, reason, detail, int((now - first) / 60)))
            run_sink(["--tag", "deadman-selftest" if simulate else "gateway-deadman",
                      "--channel", "both",
                      "--title", "HERMES GATEWAY DEAD (dead-man switch)" +
                                 (" [SELF-TEST]" if simulate else ""),
                      "--body", body])
            log("ALERT sent (%s): %s" % ("new incident" if is_new else "re-alert", reason))
            if simulate:
                run_sink(["--tag", "deadman-selftest", "--close",
                          "--close-body", "DEAD-MAN SELF-TEST (card t_6d5d076f) complete — "
                                          "closing this test issue. Gateway is healthy; the "
                                          "full gateway-independent alert path was exercised."])
                write_state(live_state_snapshot)  # self-test never pollutes live state
                log("self-test complete; live state untouched")
            else:
                write_state({"incident": incident, "first_seen": first,
                             "last_alert": now, "dead": True, "tag": "gateway-deadman"})
        else:
            log("still dead, within re-alert window (%.0fs since last alert): %s"
                % (now - last_alert, reason))
    else:
        if st.get("dead"):
            tag = st.get("tag", "gateway-deadman")
            run_sink(["--tag", tag, "--channel", "tg",
                      "--title", "HERMES GATEWAY RECOVERED",
                      "--body", "dead-man: gateway heartbeat is fresh again (%s). Closing the "
                                "gh incident issue." % detail])
            run_sink(["--tag", tag, "--close", "--close-body",
                      "RECOVERED %s — heartbeat fresh again: %s (dead-man auto-close)"
                      % (now_ts(), detail)])
            log("RECOVERED alert sent (%s)" % detail)
            write_state({})
        else:
            log("alive: %s" % detail)
    return 0


# =============================================================================
# OUTSIDE CHECK: the collector's and the steward's heartbeats.
# Estate rework M1a-6 (card t_3c9ccad8, design ESTATE-REWORK-DESIGN-2026-11-26
# section 3.7). Everything from this line down is new. Nothing above it is
# changed, and the gateway check above runs first, exactly as before.
#
# What it reads (files only; no collector or steward code is imported):
#   <estate home>/steward/control/heartbeat-collector  epoch seconds, written by
#       the collector every minute
#   <estate home>/steward/control/heartbeat-steward    epoch seconds, written by
#       the launcher after every steward run
#   <estate home>/steward/control/events.jsonl         read only, to see whether
#       events have been waiting since the steward's last run
# The estate home is $HERMES_KANBAN_HOME (build contract v2), else ~/.hermes.
# If <estate home>/steward/control does not exist the steward is not installed
# and this part does nothing at all.
#
# Verdicts:
#   collector silent  : no heartbeat for collector_silent_s (300 s).
#   steward missed runs: 2 runs it should have made did not happen. A run is
#       due when an event has been waiting since the last run, and at every top
#       of the hour. One run slot is run_slot_s (1200 s: one launcher tick plus
#       the 15-minute run limit plus slack). Events waiting for 2 slots, or 2
#       hourly marks each passed by one slot, are 2 missed runs.
#   A heartbeat file that cannot be used (missing, empty, not a number, a time
#   ahead of the clock) never makes a part look healthier than its last good
#   heartbeat did: silence is counted from that heartbeat, which is kept in the
#   state file, and from the moment this check first saw the file that way when
#   there never was one. While the file cannot be used an incident is never
#   cleared and direct mode is never switched off.
#   An open incident is cleared only by a heartbeat the check had not seen when
#   it alerted (the number in the file is compared): a change in events.jsonl or
#   in the wall clock alone never sends a "back" line.
#   The two parts are judged one after the other, each on its own: a fault while
#   one is judged is logged and the other is still judged in the same read, and
#   what a read has sent is in the state file even when that read then fails.
#
# What it does: one alert per incident through alert-sink.sh on both channels,
# one line through the same sink when it clears (which also closes the issue).
# On the steward alert it runs the configured command that tells the collector
# to switch to direct mode, and the command that switches it back on recovery.
# It starts no recovery agent and restarts nothing. It never uses the steward's
# own sender.
#
# One invocation keeps watching for watch_s (290 s of the 300 s between two
# crontab runs), so that an alert leaves when the silence reaches its limit and
# not up to 5 minutes later. watch_s 0 = read once and exit. The watch is
# measured on the monotonic clock from the start of the process, and the
# settings that decide how long one invocation holds the crontab lock are cut
# at OC_CAPS (a cut value is logged).
#
# Settings: outside-check.json beside this script (or $OUTSIDE_CHECK_CONFIG).
# State: ~/.hermes/state/outside-check-state.json (the gateway state file above
# is never touched by this part). Log: the same gateway-deadman.log.
# --dry-run prints the verdicts and changes nothing; --simulate-stale (the
# gateway self-test) skips this part.
# =============================================================================
import sqlite3
OC_STARTED = time.monotonic()    # the watch is measured from here, never on the wall clock
OC_STATE = os.path.join(HERMES, "state", "outside-check-state.json")
OC_CONFIG = os.environ.get("OUTSIDE_CHECK_CONFIG") or os.path.join(
    os.path.dirname(os.path.abspath(__file__)), "outside-check.json")
OC_TAG_COLLECTOR = "steward-collector-silent"
OC_TAG_STEWARD = "steward-missed-runs"
OC_FUTURE_SLACK = 120    # a time more than this far ahead of the clock is not believed
OC_DEFAULTS = {
    "estate_home": "",           # "" = $HERMES_KANBAN_HOME, else ~/.hermes
    "collector_silent_s": 300,
    "run_slot_s": 1200,
    "missed_runs": 2,
    "watch_s": 290,
    "poll_s": 20,
    "direct_on_cmd": [],         # argv; "{reason}" in an argument is filled in
    "direct_off_cmd": [],
    "direct_cmd_timeout_s": 30,
    "direct_retry_s": 300,
    "events_tail_bytes": 1048576,
    "journalctl_cmd": ["journalctl"],    # argv; tests and the twin point it at a stand-in
    "systemctl_cmd": ["systemctl"],
    "feed_stale_s": 180,
    "feed_state_path": "",       # "" = <estate_home>/steward/feed/estate/state.json
    "feed_db_path": "",          # "" = <estate_home>/steward/feed/feed.db
}
# The most these settings may be: one invocation holds the crontab's flock for as
# long as it lives, and the gateway check runs only when a new one starts.
OC_CAPS = {"watch_s": 290,                 # under the 300 s between two crontab runs
           "direct_cmd_timeout_s": 60,
           "events_tail_bytes": 8388608}


def oc_config():
    cfg = dict(OC_DEFAULTS)
    try:
        with open(OC_CONFIG) as f:
            given = json.load(f)
        if not isinstance(given, dict):
            raise ValueError("not a JSON object")
    except FileNotFoundError:
        return cfg
    except Exception as e:
        log("outside-check: settings file %s ignored (%s); defaults used" % (OC_CONFIG, e))
        return cfg
    for key, default in OC_DEFAULTS.items():
        if key not in given:
            continue
        value = given[key]
        if isinstance(default, list):
            good = isinstance(value, list) and all(isinstance(a, str) for a in value)
        elif isinstance(default, str):
            good = isinstance(value, str)
        else:
            good = (isinstance(value, (int, float)) and not isinstance(value, bool)
                    and value >= 0 and value == value and value != float("inf"))
        if good:
            cfg[key] = value
        else:
            log("outside-check: setting %s ignored (bad value); default used" % key)
    if cfg["run_slot_s"] <= 0:
        cfg["run_slot_s"] = OC_DEFAULTS["run_slot_s"]
    if cfg["missed_runs"] < 1:
        cfg["missed_runs"] = OC_DEFAULTS["missed_runs"]
    for key, cap in OC_CAPS.items():
        if cfg[key] > cap:
            log("outside-check: setting %s=%s is over the cap and was cut to %s"
                % (key, cfg[key], cap))
            cfg[key] = cap
    return cfg


def oc_estate_home(cfg):
    return (cfg.get("estate_home") or os.environ.get("HERMES_KANBAN_HOME") or HERMES)


def oc_read_state():
    try:
        with open(OC_STATE) as f:
            st = json.load(f)
        return st if isinstance(st, dict) else {}
    except Exception:
        return {}


def oc_write_state(st):
    os.makedirs(os.path.dirname(OC_STATE), exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=os.path.dirname(OC_STATE), prefix=".outside-check-")
    with os.fdopen(fd, "w") as f:
        json.dump(st, f, indent=1, sort_keys=True)
    os.replace(tmp, OC_STATE)


def oc_iso(ts):
    return datetime.datetime.fromtimestamp(
        ts, datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def oc_span(seconds):
    seconds = int(max(0, seconds))
    if seconds < 120:
        return "%d s" % seconds
    if seconds < 7200:
        return "%d min" % (seconds // 60)
    return "%d h %d min" % (seconds // 3600, seconds % 3600 // 60)


def oc_read_beat_value(path, now):
    """A heartbeat file -> (epoch seconds or None, why it cannot be used, the
    number the file holds or None). Whatever bytes the file holds, content that
    is not a number is "cannot be used", never an exception."""
    try:
        with open(path, "rb") as f:
            raw = f.read(64)
    except OSError as e:
        return None, "cannot be read (%s)" % (e.strerror or e), None
    try:
        value = float(raw.decode("ascii").strip())
    except ValueError:                       # UnicodeDecodeError is a ValueError
        return None, "does not hold a number", None
    if not (0 < value <= now + OC_FUTURE_SLACK):
        return (None, "holds a time that is not in the past",
                value if now < value < float("inf") else None)
    return min(value, now), "", value


def oc_read_beat(path, now):
    """A heartbeat file -> (epoch seconds, "") or (None, why it cannot be used)."""
    return oc_read_beat_value(path, now)[:2]


def oc_last(now, path, rec):
    """The moment silence is counted from, and why the file cannot be used ("" when
    it can). A usable heartbeat is kept in ``rec`` as ``last_good``. While the file
    cannot be used the part never looks healthier than it did before: the moment is
    the earliest of the last good heartbeat, the start of an open incident and the
    moment this check first saw the file that way. A time that was refused for
    being ahead of the clock (kept as ``ahead``) is not believed later either, when
    the clock has caught up with it: only a file that holds another time is."""
    beat, why, value = oc_read_beat_value(path, now)
    if beat is not None and value == rec.get("ahead"):
        beat, why = None, "holds a time that was ahead of the clock when it was first read"
    if beat is not None:
        rec.pop("unreadable_since", None)
        rec.pop("ahead", None)
        rec["last_good"] = beat
        rec["last_value"] = value            # the number itself, to tell a new heartbeat
        return beat, ""
    if value is not None:
        rec["ahead"] = value
    rec.setdefault("unreadable_since", now)
    marks = [now]
    for key in ("unreadable_since", "last_good") + (("since",) if rec.get("down") else ()):
        value = rec.get(key)
        if isinstance(value, (int, float)) and not isinstance(value, bool) and value == value:
            marks.append(value)
    return min(marks), why


def oc_new_beat(rec, why):
    """Is there a heartbeat that the check had not seen when it alerted? An open
    incident is cleared by nothing else: the verdict also depends on events.jsonl
    and on the wall clock, and neither of those shows that the part came back.
    The numbers are compared, not their order: after the clock was set back a real
    new heartbeat can hold an earlier time. An open incident recorded without the
    number (an older state file) takes the one the file holds now."""
    if rec.get("down") and "alerted_on" not in rec:
        rec["alerted_on"] = rec.get("last_value")
    return not why and rec.get("last_value") != rec.get("alerted_on")


def oc_parse_at(text):
    try:
        s = str(text).strip()
        if s.endswith("Z") or s.endswith("z"):
            s = s[:-1] + "+00:00"
        dt = datetime.datetime.fromisoformat(s)
    except Exception:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=datetime.timezone.utc)
    return dt.timestamp()


def oc_first_waiting_event(path, last, now, tail_bytes):
    """When the earliest event written since the steward's last run was written;
    None when nothing has been written since. Reads the end of the file only."""
    try:
        info = os.stat(path)
    except OSError:
        return None
    if info.st_size == 0 or info.st_mtime < int(last):
        return None
    try:
        with open(path, "rb") as f:
            if info.st_size > tail_bytes:
                f.seek(-int(tail_bytes), 2)
                f.readline()                 # drop the cut line
            data = f.read()
    except OSError:
        return None
    first = None
    for line in data.splitlines():
        try:
            ev = json.loads(line)
            at = oc_parse_at(ev.get("at")) if isinstance(ev, dict) else None
        except Exception:                    # a line that cannot be read is passed over
            continue
        if at is None or not (int(last) <= at <= now + OC_FUTURE_SLACK):
            continue
        if first is None or at < first:
            first = at
    if first is None:
        # Something was written after the last run but carries no usable time:
        # count from the write itself.
        first = info.st_mtime
    return min(first, now)


def oc_missed_runs(now, last, first_event, slot):
    """How many runs the steward should have made since ``last`` and did not.
    Returns (missed, reason, when the count next goes up)."""
    slot = float(slot)
    first_mark = (int(last) // 3600 + 1) * 3600          # next top of the hour
    hourly = 0
    if now - slot >= first_mark:
        hourly = int((now - slot - first_mark) // 3600) + 1
    waiting = int((now - first_event) // slot) if first_event is not None else 0
    next_up = first_mark + 3600 * hourly + slot
    if first_event is not None:
        next_up = min(next_up, first_event + slot * (waiting + 1))
    if waiting >= hourly and waiting > 0:
        reason = ("events have been waiting since %s (%s, %d run slot%s of %s)"
                  % (oc_iso(first_event), oc_span(now - first_event), waiting,
                     "" if waiting == 1 else "s", oc_span(slot)))
        return waiting, reason, next_up
    if hourly > 0:
        reason = ("the hourly mark has passed %d time%s with no run (first at %s)"
                  % (hourly, "" if hourly == 1 else "s", oc_iso(first_mark)))
        return hourly, reason, next_up
    return 0, "", next_up


def oc_direct(cfg, key, reason, home):
    """Run the configured direct-mode command. Returns (done, error text)."""
    argv = [a.replace("{reason}", reason) for a in cfg.get(key) or []]
    if not argv:
        return False, "no %s is configured" % key
    env = dict(os.environ)
    env["HERMES_KANBAN_HOME"] = home      # the estate home that was read, whatever the environment says
    limit = min(float(cfg["direct_cmd_timeout_s"]), float(OC_CAPS["direct_cmd_timeout_s"]))
    try:
        p = subprocess.run(argv, timeout=limit, env=env,
                           stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                           stderr=subprocess.PIPE)
    except Exception as e:
        return False, "%s: %s" % (type(e).__name__, e)
    if p.returncode != 0:
        tail = (p.stderr or b"").decode("utf-8", "replace").strip()[-200:]
        return False, "exit %s%s" % (p.returncode, (": " + tail) if tail else "")
    return True, ""


OC_FOOTER = ("Sent by the outside check (system crontab, alert-sink.sh on both "
             "channels), not through the steward's sender. Alert only: nothing was "
             "restarted and no recovery agent was started.")
OC_SAID = set()                  # fault lines already logged by this process


def oc_step(now, cfg, st, home, act=True):
    """One read of both heartbeats. Changes ``st``; with ``act`` it also alerts,
    clears and runs the direct-mode commands. Returns (summary, next wake time).
    Each part is judged on its own: a fault while one is judged is logged (once per
    invocation) and the other part is still judged in the same read."""
    parts, wakes = [], []
    for name, judge in (("collector", oc_collector), ("steward", oc_steward),
                         ("feed", oc_feed),
                         ("health", oc_health)):
        try:
            text, wake = judge(now, cfg, st, home, act)
        except Exception as e:
            text, wake = "%s NOT JUDGED on this read (%r)" % (name, e), None
            said = ("outside-check: the %s could not be judged on this read: %r"
                    % (name, e))[:600]
            if act and said not in OC_SAID:
                OC_SAID.add(said)
                try:
                    log(said)
                except Exception:
                    pass
        parts.append(text[:1200])
        if wake is not None and wake > now:
            wakes.append(wake)
    return "; ".join(parts), (min(wakes) if wakes else None)


def oc_collector(now, cfg, st, home, act):
    """The collector's half of one read. Returns (summary, next wake time)."""
    footer = OC_FOOTER
    c = st.setdefault("collector", {})
    c_path = os.path.join(home, "steward", "control", "heartbeat-collector")
    c_last, c_why = oc_last(now, c_path, c)
    c_new = oc_new_beat(c, c_why)
    c_limit = float(cfg["collector_silent_s"])
    c_silent = now - c_last
    c_down = c_silent >= c_limit
    c_detail = ("heartbeat %s ago (%s)" % (oc_span(c_silent), oc_iso(c_last)) if not c_why
                else "heartbeat file %s, for %s" % (c_why, oc_span(c_silent)))
    if act and c_down and not c.get("down"):
        run_sink(["--tag", OC_TAG_COLLECTOR, "--channel", "both",
                  "--title", "ESTATE COLLECTOR SILENT (outside check)",
                  "--body", "The estate collector has gone quiet: %s; the limit is %s.\n"
                            "File: %s\n"
                            "While it is silent no new events are written (idle cards, new "
                            "blocks, failed jobs, alerts, drift), so the steward sees "
                            "nothing new.\n%s" % (c_detail, oc_span(c_limit), c_path, footer)])
        c.update({"down": True, "since": c_last, "alerted_at": now,
                  "alerted_on": c.get("last_value")})
        log("outside-check ALERT sent: collector silent: %s" % c_detail)
    elif act and not c_down and c.get("down") and c_new:
        line = ("outside check: the estate collector is writing its heartbeat again "
                "(%s). It was silent from %s." % (c_detail, oc_iso(c.get("since") or c_last)))
        run_sink(["--tag", OC_TAG_COLLECTOR, "--channel", "both",
                  "--title", "ESTATE COLLECTOR BACK (outside check)", "--body", line,
                  "--close", "--close-body", line])
        for key in ("down", "since", "alerted_at", "alerted_on"):
            c.pop(key, None)
        log("outside-check CLEARED: collector: %s" % c_detail)
    # An incident that is open stays open until a new heartbeat is read, whatever
    # the count says: nothing else shows that the part came back.
    return ("collector %s: %s" % ("SILENT" if c_down or c.get("down") else "ok", c_detail),
            c_last + c_limit)


def oc_steward(now, cfg, st, home, act):
    """The steward's half of one read. Returns (summary, next wake time)."""
    footer = OC_FOOTER
    control = os.path.join(home, "steward", "control")
    s = st.setdefault("steward", {})
    s_path = os.path.join(control, "heartbeat-steward")
    s_last, s_why = oc_last(now, s_path, s)
    s_new = oc_new_beat(s, s_why)
    first_event = oc_first_waiting_event(os.path.join(control, "events.jsonl"), s_last, now,
                                         int(cfg["events_tail_bytes"]))
    missed, s_reason, s_next = oc_missed_runs(now, s_last, first_event, cfg["run_slot_s"])
    s_down = missed >= int(cfg["missed_runs"])
    s_detail = ("last run ended %s ago (%s)" % (oc_span(now - s_last), oc_iso(s_last))
                if not s_why else
                "heartbeat file %s, for %s" % (s_why, oc_span(now - s_last)))
    retry_due = now - float(s.get("direct_tried_at") or 0) >= float(cfg["direct_retry_s"])
    def _launcher_last_ok():
        try:
            out = subprocess.run(list(cfg["journalctl_cmd"]) + ["-u", OC_UNIT % "launcher", "-o", "json", "-n", "20"], timeout=5, capture_output=True, text=True)
            for line in reversed(out.stdout.splitlines()):
                try:
                    j = json.loads(line)
                    msg = j.get("MESSAGE") or ""
                    if "run finished:" in msg:
                        return " ok" in msg
                except Exception:
                    continue
        except Exception:
            pass
        return s_new
    if act and s_down and not s.get("down"):
        if s.get("direct_on"):
            done, err = True, ""              # still on from the incident before
        else:
            done, err = oc_direct(cfg, "direct_on_cmd", "steward missed %d runs: %s"
                                  % (missed, s_reason), home)
            s["direct_tried_at"] = now
            s["direct_on"] = bool(done)       # kept even if the sink call then fails
        direct_line = ("The collector was told to switch to direct mode (its events go "
                       "straight to the phone)." if done else
                       "The collector was NOT switched to direct mode: %s." % err)
        run_sink(["--tag", OC_TAG_STEWARD, "--channel", "both",
                  "--title", "ESTATE STEWARD MISSED %d RUNS (outside check)" % missed,
                  "--body", "The steward has missed %d runs it should have made: %s.\n"
                            "Steward heartbeat: %s\nFile: %s\n%s\n%s"
                            % (missed, s_reason, s_detail, s_path, direct_line, footer)])
        s.update({"down": True, "since": s_last, "alerted_at": now, "direct_on": bool(done),
                  "alerted_on": s.get("last_value")})
        s.pop("direct_off_pending", None)
        log("outside-check ALERT sent: steward missed %d runs: %s; direct mode %s"
            % (missed, s_reason, "on" if done else "NOT switched (%s)" % err))
    elif act and s_down and not s.get("direct_on") and retry_due:
        done, err = oc_direct(cfg, "direct_on_cmd", "steward missed %d runs: %s"
                              % (missed, s_reason), home)
        s["direct_tried_at"] = now
        s["direct_on"] = bool(done)
        log("outside-check: direct mode retry: %s" % ("on" if done else "failed (%s)" % err))
    elif act and not s_down and s.get("down") and _launcher_last_ok():
        if s.get("direct_on"):
            done, err = oc_direct(cfg, "direct_off_cmd", "steward is running again", home)
            s["direct_tried_at"] = now
            direct_line = (" Direct mode is switched off again." if done else
                           " Direct mode could NOT be switched off (%s); it is retried." % err)
            s["direct_on"] = not done
            if not done:
                s["direct_off_pending"] = True
        else:
            direct_line = ""
        line = ("outside check: the steward is running again (%s). It had missed runs "
                "since %s.%s" % (s_detail, oc_iso(s.get("since") or s_last), direct_line))
        run_sink(["--tag", OC_TAG_STEWARD, "--channel", "both",
                  "--title", "ESTATE STEWARD BACK (outside check)", "--body", line,
                  "--close", "--close-body", line])
        for key in ("down", "since", "alerted_at", "alerted_on"):
            s.pop(key, None)
        log("outside-check CLEARED: steward: %s%s" % (s_detail, direct_line))
    elif act and not s_down and not s_why and s.get("direct_off_pending") and retry_due:
        done, err = oc_direct(cfg, "direct_off_cmd", "steward is running again", home)
        s["direct_tried_at"] = now
        if done:
            s["direct_on"] = False
            s.pop("direct_off_pending", None)
        log("outside-check: direct mode off retry: %s" % ("off" if done else "failed (%s)" % err))

    return ("steward %s: %s, %d missed run%s%s" % (
        "DOWN" if s_down or s.get("down") else "ok", s_detail,
        missed, "" if missed == 1 else "s",
        (" (%s)" % s_reason) if s_reason else ""), s_next)


# -----------------------------------------------------------------------------
# Self-health verdicts (ADR 0025 A3). The steward's own units and the launcher's
# journal, read from outside it. One incident per (part, cause), kept in the state
# file under "incidents". First alert at once; reminders at +2 h and then every 8 h,
# at most 4 per UTC day, held in quiet hours; one "back to normal" line on recovery.
# -----------------------------------------------------------------------------
OC_UNIT = "estate-steward-%s.service"
OC_UNIT_FAILS = {"launcher": 5, "collector": 5, "sender": 5, "shadow-feed": 5, "digest": 1}
OC_LISTENER_S = 300          # listener not active this long fires
OC_REFUSED_N = 5             # consecutive refused launcher ticks
OC_NOTOK_N = 3               # consecutive launcher runs that end not ok
OC_REMIND_FIRST_S = 2 * 3600
OC_REMIND_EVERY_S = 8 * 3600
OC_REMIND_PER_DAY = 4
OC_QUIET = (23, 7)           # local hours, America/New_York: reminders only are held
OC_REFUSALS = (              # (text inside the refusal, cause key, plain words)
    ("cannot resolve the Hermes runtime:", "runtime",
     "the steward can't find Hermes's Python (usually right after a Hermes update)"),
    ("guard plugin does not load", "guard",
     "the steward's safety plugin won't load, so it refuses to run"),
    ("Hermes does not load the guard plugin", "guard",
     "the steward's safety plugin won't load, so it refuses to run"),
    ("control/mode.json unreadable", "mode-file",
     "the steward can't read its on/off switch file"),
)
OC_HUNG = "the steward's runs keep hanging until the 15-minute stop"

# Feed part (MONITOR-PLAN v2 W4/W6): watches feedd's stamp/lag
OC_TAG_FEED = "feed-stale-or-lag"
OC_FEED_STALE_S = 180  # readers treat export older than this as stale (W2)


def oc_local(ts):
    try:
        from zoneinfo import ZoneInfo
        return datetime.datetime.fromtimestamp(ts, ZoneInfo("America/New_York")), "ET"
    except Exception:
        return datetime.datetime.fromtimestamp(ts, datetime.timezone.utc), "UTC"


def oc_when(ts):
    dt, zone = oc_local(ts)
    return "%s %d %s %s" % (dt.strftime("%b"), dt.day, dt.strftime("%H:%M"), zone)


def oc_quiet(now):
    hour = oc_local(now)[0].hour
    return hour >= OC_QUIET[0] or hour < OC_QUIET[1]


def oc_refusal(reason):
    """A launcher refusal reason -> (cause key, plain words). Unknown: the first 120 chars raw."""
    for needle, key, words in OC_REFUSALS:
        if needle in reason:
            return key, words
    return "other", reason.strip()[:120]


def oc_journal(cfg, unit, cursor):
    """-> (entries as (cursor, time, message), error text). Entries after ``cursor``."""
    argv = list(cfg["journalctl_cmd"]) + ["-u", unit, "-o", "json", "--no-pager"]
    argv += ["--after-cursor", cursor] if cursor else ["-n", "200"]
    try:
        p = subprocess.run(argv, timeout=20, capture_output=True, text=True,
                           stdin=subprocess.DEVNULL)
    except Exception as e:
        return [], "%s: %s" % (type(e).__name__, e)
    if p.returncode != 0:
        return [], "journalctl exit %s" % p.returncode
    out = []
    for line in p.stdout.splitlines():
        try:
            j = json.loads(line)
            msg = j.get("MESSAGE")
            if isinstance(msg, str) and j.get("__CURSOR"):
                out.append((j["__CURSOR"], int(j["__REALTIME_TIMESTAMP"]) / 1e6, msg))
        except (ValueError, TypeError, AttributeError, KeyError):
            continue
    return out, ""


def oc_apply(name, u, entries):
    """Fold journal lines into one unit's running counts, in order."""
    for cursor, ts, msg in entries:
        u["cursor"] = cursor
        if msg.startswith("Failed with result"):
            u["fail"] = u.get("fail", 0) + 1
            u.setdefault("fail_since", ts)
        elif msg.startswith(("Finished ", "Deactivated successfully", "Succeeded")):
            u["fail"] = 0
            u.pop("fail_since", None)
        if name != "launcher":
            continue
        if "refused to start a run:" in msg:
            u["refused"] = u.get("refused", 0) + 1
            u.setdefault("refused_since", ts)
            u["refused_why"] = msg.split("refused to start a run:", 1)[1]
        elif "run finished:" in msg:
            for key in ("refused", "refused_since"):
                u.pop(key, None)
            if "run finished: ok" in msg:
                u["notok"] = 0
                u.pop("notok_since", None)
            else:
                u["notok"] = u.get("notok", 0) + 1
                u.setdefault("notok_since", ts)


def oc_listener(cfg, st, now, found, unknown):
    """The listener is a service: not active for OC_LISTENER_S fires."""
    u = st.setdefault("units", {}).setdefault("listener", {})
    try:
        p = subprocess.run(list(cfg["systemctl_cmd"]) + ["is-active", OC_UNIT % "listener"],
                           timeout=10, capture_output=True, text=True, stdin=subprocess.DEVNULL)
    except Exception:
        unknown.add(("listener", "inactive"))
        return
    if p.stdout.strip() == "active":
        u.pop("inactive_since", None)
        return
    since = u.setdefault("inactive_since", now)
    if now - since >= OC_LISTENER_S:
        found[("listener", "inactive")] = dict(
            since=since, what="The steward listener is not running",
            cause="the service has been stopped for %s" % oc_span(now - since),
            step="ask default or sw-devops to check the steward listener")


def oc_fallback(home, found, unknown):
    """Direct mode on together with a direct_error: the fallback cannot send anything."""
    path = os.path.join(home, "steward", "control", "collector-status.json")
    try:
        with open(path) as f:
            status = json.load(f)
        mode, err = status.get("direct_mode"), status.get("direct_error")
    except FileNotFoundError:
        return
    except Exception:
        unknown.add(("fallback", "dead"))
        return
    if mode is True and isinstance(err, str) and err.strip():
        found[("fallback", "dead")] = dict(
            since=None, what="The steward's backup alert path (direct mode) is on but cannot send",
            cause=err.strip()[:120],
            step="ask default or sw-devops to check the steward collector's sender setting")



def oc_feed_read(cfg, home, now):
    """Read feedd state: (generated_at, {board: lag}, health, error). Prefers JSON, falls back to DB."""
    # JSON first
    sp = cfg.get("feed_state_path") or os.path.join(home, "steward", "feed", "estate", "state.json")
    try:
        with open(sp) as f:
            j = json.load(f)
        if isinstance(j, dict):
            ga = j.get("generated_at")
            gen = None
            if isinstance(ga, (int, float)):
                gen = float(ga)
            elif isinstance(ga, str):
                try:
                    s = ga.strip()
                    if s.endswith("Z"):
                        s = s[:-1] + "+00:00"
                    dt = datetime.datetime.fromisoformat(s)
                    if dt.tzinfo is None:
                        dt = dt.replace(tzinfo=datetime.timezone.utc)
                    gen = dt.timestamp()
                except Exception:
                    pass
            health = j.get("health") if isinstance(j.get("health"), dict) else None
            # per-board lag from health.max_lag_s / health.lag
            lags = {}
            if health is not None:
                ml = health.get("max_lag_s")
                if isinstance(ml, (int, float)):
                    lags["_health_max_lag"] = int(ml)
                lg = health.get("lag")
                if isinstance(lg, dict):
                    for k, v in lg.items():
                        if isinstance(v, (int, float)):
                            lags[k] = int(v)
            # fallback: boards dict lag (legacy)
            if not lags:
                boards = j.get("boards") or j.get("per_board") or {}
                if isinstance(boards, dict):
                    for k, v in boards.items():
                        if isinstance(v, dict):
                            lag = v.get("lag") if "lag" in v else v.get("lag_events")
                            if isinstance(lag, (int, float)):
                                lags[k] = int(lag)
                        elif isinstance(v, (int, float)):
                            lags[k] = int(v)
            if not lags and "lag" in j:
                try:
                    lags["_"] = int(j["lag"])
                except Exception:
                    pass
            if gen is not None:
                return gen, lags, health, ""
    except FileNotFoundError:
        pass
    except Exception as e:
        return None, {}, None, "feed state unreadable: %s" % e
    # DB fallback: must not fabricate healthy lags or mask missing health (R2-B3).
    # Without JSON health the feed cannot prove it is truthful, so always error.
    dbp = cfg.get("feed_db_path") or os.path.join(home, "steward", "feed", "feed.db")
    try:
        if not os.path.exists(dbp):
            return None, {}, None, "no feed state (no JSON, no DB)"
        conn = sqlite3.connect(dbp)
        try:
            row = conn.execute("SELECT last_tick_at, last_error FROM monitor_health WHERE id=1").fetchone()
            if row and row[0]:
                gen = float(row[0])
                # DB fallback has no health object — never clear; surface as error
                return gen, {}, None, "feed state has no health (DB fallback only)"
        finally:
            conn.close()
        return None, {}, None, "feed DB has no tick"
    except Exception as e:
        return None, {}, None, "feed DB unreadable: %s" % e


def oc_clear_streak(st, key, proof):
    """Generic 2-consecutive clear proof. key e.g. 'feed:lag', proof bool. Returns True when ready to clear."""
    bucket = st.setdefault("_clear_streak", {})
    rec = bucket.setdefault(key, {"n": 0})
    if proof:
        rec["n"] = rec.get("n", 0) + 1
    else:
        rec["n"] = 0
    return rec["n"] >= 2

def oc_feed(now, cfg, st, home, act):
    """Feed part: watches feedd tick/lag/health. Returns (summary, wake)."""
    gen, lags, health, err = oc_feed_read(cfg, home, now)
    stale_s = float(cfg.get("feed_stale_s") or 180)
    down = False
    reason = ""
    if err and "no feed state" in err:
        summary = "feed not installed"
        st.get("_clear_streak", {}).pop("feed", None)
        return summary, None
    if err:
        down = True
        reason = err
    elif gen is None:
        down = True
        reason = "feed has no generated_at"
    elif now - gen > stale_s:
        down = True
        reason = "feed stale: generated_at %s ago (%s)" % (oc_span(now - gen), oc_iso(gen))
    else:
        # Health truthfulness check (F10/R2-B3): blind/discovery-blind/no-health must be DOWN
        if health is None:
            down = True
            reason = "feed has no health"
        elif not isinstance(health.get("boards_expected"), int) or not isinstance(health.get("boards_seen"), int):
            down = True
            reason = "feed health missing boards_expected/boards_seen"
        elif health.get("boards_expected", 0) == 0:
            down = True
            reason = "feed watches 0 boards (discovery-blind)"
        elif health.get("boards_expected") != health.get("boards_seen"):
            down = True
            reason = "feed boards mismatch: expected %d seen %d" % (health["boards_expected"], health["boards_seen"])
        elif isinstance(health.get("unknown_count"), int) and health["unknown_count"] > 0:
            down = True
            bec = health.get("board_error_count")
            reason = "feed has %d unknown cards (board_error=%s)" % (health["unknown_count"], bec if isinstance(bec, int) else "?")
        elif isinstance(health.get("board_error_count"), int) and health["board_error_count"] > 0:
            down = True
            reason = "feed has %d board errors" % health["board_error_count"]
        # R2-M4/R3-2: errors_total is informational (no page alone) but surfaced in summary.
        # R3-3 relay fix: _health_max_lag is health.max_lag_s mirrored into lags; it must not
        # trigger the legacy v!=0 page — the dedicated max_lag_s>stale_s check above governs it.
        if not down:
            ml = health.get("max_lag_s")
            if isinstance(ml, (int, float)) and ml > stale_s:
                down = True
                reason = "feed max_lag_s %s > %s" % (ml, int(stale_s))
        # legacy lag check (ignore _health_max_lag — governed by the staleness check above)
        if not down:
            bad = [(k, v) for k, v in lags.items() if k != "_health_max_lag" and v != 0]
            if bad:
                down = True
                reason = "feed lag on %s" % ", ".join("%s=%s" % kv for kv in sorted(bad))
        # If JSON has no health at all but has boards, we cannot verify truthfulness;
        # treat as down only if we know it's supposed to have health (boards_expected logic).
        # For backwards compat: if health is None and lags empty, require health to be present
        # when boards are present — otherwise stale check above is the only guard.
        # To close F10: if health is None and gen is fresh, we check estate has boards but no health
        if not down and health is None:
            # No health object at all: cannot prove feed is truthful — keep down until health appears
            # Only enforce if we have passed the install phase (i.e., we already saw health once, or
            # the export has boards data that should carry health). For the T15 blind fixture we
            # always have health, so this just prevents vacuous pass on missing health.
            pass
    # proof for clearing: fresh, no down signals, and health shows clean with valid board counts
    proof = False
    if not down and gen is not None and now - gen <= stale_s and health is not None:
        if (isinstance(health.get("boards_expected"), int) and isinstance(health.get("boards_seen"), int)
                and health["boards_expected"] > 0 and health["boards_expected"] == health["boards_seen"]
                and health.get("unknown_count", 0) == 0 and health.get("board_error_count", 0) == 0):
            # R2-M4: max_lag_s must also be fresh if present
            ml = health.get("max_lag_s")
            if not isinstance(ml, (int, float)) or ml <= stale_s:
                proof = True
    tag = OC_TAG_FEED
    inc_key = "feed|lag"
    book = st.setdefault("incidents", {})
    if down:
        st.setdefault("_clear_streak", {}).pop("feed", None)
        if inc_key not in book and act:
            det = dict(since=gen or now, what="The estate feed (feedd) is not ticking cleanly", cause=reason, step="ask default or sw-devops to check feedd")
            book[inc_key] = dict(det, alerted_at=now)
            run_sink(["--tag", tag, "--channel", "both", "--title", "ESTATE FEED NOT TICKING (outside check)", "--body", "%s. Since %s. Cause: %s. Next: %s." % (det["what"], oc_when(det["since"]), det["cause"], det["step"])])
            log("outside-check ALERT sent: feed: %s" % reason)
        elif inc_key in book and act and oc_remind_due(book[inc_key], now):
            oc_send(book[inc_key], ("feed", "lag"), True)
            book[inc_key]["reminders"] = (book[inc_key].get("reminders") or [])[-8:] + [now]
        summary = "feed DOWN: %s" % reason
        return summary, (gen + stale_s if gen else now + stale_s)
    else:
        if inc_key in book:
            if oc_clear_streak(st, "feed", proof):
                inc = book.pop(inc_key)
                st.get("_clear_streak", {}).pop("feed", None)
                if act:
                    line = "outside check: back to normal. %s (since %s) is no longer happening." % (inc["what"], oc_when(inc["since"]))
                    run_sink(["--tag", tag, "--channel", "both", "--title", "ESTATE FEED BACK TO NORMAL (outside check)", "--body", line, "--close", "--close-body", line])
                    log("outside-check CLEARED: %s" % inc["what"])
                summary = "feed ok (cleared)"
            else:
                summary = "feed ok (1/2 clear proof, need 2)"
                return summary, (gen + stale_s if gen else None)
        else:
            summary = "feed ok"
            # R3-2: surface errors_total honestly in the ok line when non-zero
            try:
                et = health.get("errors_total") if health else None
                if isinstance(et, int) and et > 0:
                    summary += " (errors_total=%d)" % et
            except Exception:
                pass
        return summary, (gen + stale_s if gen else None)

def oc_findings(now, cfg, st, home):
    """-> ({(part, cause): details}, {(part, cause) that could not be judged}). Counts are
    kept in the state file, so a journal that cannot be read changes nothing."""
    found, unknown = {}, set()
    units = st.setdefault("units", {})
    for name, need in OC_UNIT_FAILS.items():
        u = units.setdefault(name, {})
        entries, err = oc_journal(cfg, OC_UNIT % name, u.get("cursor"))
        if err and err not in OC_SAID:
            OC_SAID.add(err)
            log("outside-check: journal of %s unreadable (%s)" % (OC_UNIT % name, err))
        oc_apply(name, u, entries)
        step = "ask default or sw-devops to check the steward %s" % name
        if name == "launcher":
            if u.get("refused", 0) >= OC_REFUSED_N:
                key, words = oc_refusal(u.get("refused_why", ""))
                found[(name, "refused-" + key)] = dict(
                    since=u["refused_since"], step=step, cause=words,
                    what="The steward launcher has refused to start %d checks in a row" % u["refused"])
            if u.get("notok", 0) >= OC_NOTOK_N:
                found[(name, "not-ok-runs")] = dict(
                    since=u["notok_since"], step=step, cause=OC_HUNG,
                    what="The steward's last %d runs did not finish cleanly" % u["notok"])
            if any(part == name for part, _ in found):
                continue                      # the specific cause says it better
        if u.get("fail", 0) >= need:
            found[(name, "unit-failed")] = dict(
                since=u["fail_since"], step=step,
                cause="the %s program ends with an error each time it starts" % name,
                what="The steward %s has failed %d time%s in a row" % (
                    name, u["fail"], "" if u["fail"] == 1 else "s"))
    oc_listener(cfg, st, now, found, unknown)
    oc_fallback(home, found, unknown)
    return found, unknown


def oc_send(inc, key, reminder):
    """One message through the sink on both channels, never the steward's sender."""
    body = ("%s. Since %s. Cause: %s. Next: %s. I'll remind you every 8 h until it's fixed."
            % (inc["what"], oc_when(inc["since"]), inc["cause"].rstrip("."), inc["step"]))
    run_sink(["--tag", "steward-health-%s-%s" % key, "--channel", "both",
              "--title", "STEWARD PROBLEM%s (outside check)" % (" - STILL OPEN" if reminder else ""),
              "--body", body])


def oc_remind_due(inc, now):
    """Is a reminder due and allowed (not quiet hours, under the per-day cap)?"""
    sent = inc.get("reminders") or []
    due = (sent[-1] + OC_REMIND_EVERY_S) if sent else (inc["alerted_at"] + OC_REMIND_FIRST_S)
    today = oc_iso(now)[:10]
    return (now >= due and not oc_quiet(now)
            and sum(1 for t in sent if oc_iso(t)[:10] == today) < OC_REMIND_PER_DAY)


def oc_health(now, cfg, st, home, act):
    """Self-health half of one read. Returns (summary, next wake time)."""
    found, unknown = oc_findings(now, cfg, st, home)
    book = st.setdefault("incidents", {})
    for key, det in found.items():
        name = "%s|%s" % key
        inc = book.get(name)
        if inc is None and act:
            inc = book[name] = dict(det, since=det["since"] or now, alerted_at=now)
            oc_send(inc, key, False)
            log("outside-check ALERT sent: %s: %s" % (inc["what"], inc["cause"]))
        elif inc is not None and act and oc_remind_due(inc, now):
            oc_send(inc, key, True)
            inc["reminders"] = (inc.get("reminders") or [])[-8:] + [now]
            log("outside-check REMINDER sent: %s" % inc["what"])
    for name in list(book):
        key = tuple(name.split("|", 1))
        if key in found or key in unknown or not act:
            continue
        inc = book.pop(name)
        line = ("outside check: back to normal. %s (since %s) is no longer happening."
                % (inc["what"], oc_when(inc["since"])))
        run_sink(["--tag", "steward-health-%s-%s" % key, "--channel", "both",
                  "--title", "STEWARD BACK TO NORMAL (outside check)", "--body", line,
                  "--close", "--close-body", line])
        log("outside-check CLEARED: %s" % inc["what"])
    return ("health PROBLEM: " + "; ".join(sorted(d["what"] for d in found.values()))
            if found else "health ok"), None


def outside_check(argv):
    """Runs after the gateway check. Never raises: a fault here must not change
    what the gateway dead-man does or returns."""
    if "--simulate-stale" in argv:
        return
    dry = "--dry-run" in argv
    try:
        cfg = oc_config()
        home = oc_estate_home(cfg)
        control = os.path.join(home, "steward", "control")
        if not os.path.isdir(control):
            if oc_read_state().get("control_seen") == control:
                # It was there on an earlier run: say so, keep the open incidents.
                line = ("%s is gone (it was there on an earlier run): heartbeat checks "
                        "skipped, open incidents are kept as they are" % control)
                if dry:
                    print("outside-check dry-run: %s" % line)
                else:
                    log("outside-check: %s" % line)
            elif dry:
                print("outside-check dry-run: no %s/steward/control: the steward is not "
                      "installed, heartbeat checks skipped" % home)
            return
        deadline = OC_STARTED + min(float(cfg["watch_s"]), float(OC_CAPS["watch_s"]))
        first = True
        while True:
            now = time.time()
            st = oc_read_state()
            before = json.dumps(st, sort_keys=True)
            try:
                summary, wake = oc_step(now, cfg, st, home, act=not dry)
            finally:
                # What this read has sent is kept, even when the read then fails.
                if not dry:
                    st["control_seen"] = control
                    if json.dumps(st, sort_keys=True) != before:
                        oc_write_state(st)
            if dry:
                print("outside-check dry-run: %s" % summary)
                print("outside-check dry-run: direct_on_cmd %s; direct_off_cmd %s"
                      % tuple("set" if cfg.get(key) else "NOT set"
                              for key in ("direct_on_cmd", "direct_off_cmd")))
                return
            if first:
                log("outside-check: %s" % summary)
                first = False
            left = deadline - time.monotonic()
            if left <= 0:
                return
            nap = float(cfg["poll_s"]) or 1.0
            if wake is not None:
                nap = min(nap, max(0.2, wake - time.time() + 0.05))
            time.sleep(min(nap, left))
    except Exception as e:
        try:
            log("outside-check failed (the gateway check is not affected): %r" % (e,))
        except Exception:
            pass


if __name__ == "__main__":
    try:
        rc = main()
    finally:
        outside_check(sys.argv[1:])
    sys.exit(rc)
