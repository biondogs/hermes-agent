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


if __name__ == "__main__":
    sys.exit(main())
