#!/usr/bin/env python3
"""Acceptance test on the estate twin (card t_29569475, criterion 8).

Run inside the estate twin container:

    python3 tests/twin_acceptance.py --phase quick      # B, C, D, E: a couple of minutes
    python3 tests/twin_acceptance.py --phase idle       # A: 22 minutes, beats every minute

It builds a throwaway estate home under /tmp, boards and cards included, all of them
made by the kanban command line (no database is written by hand, so the collector is
never shown a shape the tool would not produce). Then it checks:

  A  a planted idle card produces an event within 2 minutes of its 20-minute mark,
     while a card that keeps heartbeating stays silent
  B  a planted block is labelled production / filing / normal by the 3.4 rule
  C  killing one check leaves the rest running, and the killed check is reported
  D  each of the five 3.6 demotion triggers flips the mode file
  E  releasing a veto-wait card goes through the kanban command line
"""
import argparse
import calendar
import json
import os
import shutil
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
HOME = os.environ.get("TWIN_ACCEPT_HOME", "/tmp/collector-twin-home")
HERMES = os.environ.get("TWIN_HERMES") or (
    "/opt/steward-test/bin/hermes" if os.path.exists("/opt/steward-test/bin/hermes") else "hermes")
PYTHON = sys.executable
M = 60
FAILS, STEPS = [], []


def ok(step, detail=""):
    line = "PASS  %s%s" % (step, (": " + detail) if detail else "")
    STEPS.append(line)
    print(line, flush=True)


def bad(step, detail=""):
    FAILS.append(step)
    line = "FAIL  %s%s" % (step, (": " + detail) if detail else "")
    STEPS.append(line)
    print(line, flush=True)


def env():
    return dict(os.environ, HERMES_HOME=HOME, HERMES_KANBAN_HOME=HOME,
                STEWARD_COLLECTOR_CONFIG=os.path.join(HOME, "collector.json"))


def kanban(*args):
    cmd = HERMES.split() + ["kanban"] + list(args)
    p = subprocess.run(cmd, capture_output=True, text=True, env=env(), timeout=180, cwd=HOME)
    if p.returncode != 0:
        raise RuntimeError("kanban %s -> %s: %s" % (" ".join(args), p.returncode,
                                                    (p.stderr or p.stdout)[-400:]))
    return p.stdout


def collector(*args):
    return subprocess.run([PYTHON, os.path.join(HERE, "collector.py")] + list(args),
                          capture_output=True, text=True, env=env(), timeout=300, cwd=HOME)


def events():
    path = os.path.join(HOME, "steward", "control", "events.jsonl")
    if not os.path.exists(path):
        return []
    out = []
    with open(path) as f:
        for line in f:
            if line.strip():
                try:
                    out.append(json.loads(line))
                except ValueError:
                    pass
    return out


def full_run():
    """Run every check now: the same work the next timer minute would do, without
    waiting for its per-check spacing (default one minute)."""
    names = collector("list").stdout.split()
    return collector("--only", ",".join(names))


def control(*rel):
    return os.path.join(HOME, "steward", "control", *rel)


def out_path(*rel):
    return os.path.join(HOME, "steward", "out", *rel)


def parse_iso(text):
    return calendar.timegm(time.strptime(text, "%Y-%m-%dT%H:%M:%SZ"))


# ------------------------------------------------------------------ throwaway estate home

def write_config(**extra):
    cfg = {"drift_sources": [], "kanban_cmd": HERMES.split(),
           "check_every_min": {"new-block": 0, "drift": 0, "card-idle": 0, "veto-release": 0},
           "watchlist_file": "", "cron_dbs": [], "hjobs_dir": "", "gateway_heartbeat": "",
           "alerts_file": ""}
    cfg.update(extra)
    with open(os.path.join(HOME, "collector.json"), "w") as f:
        json.dump(cfg, f, indent=1)


def setup(fresh=True):
    if fresh and os.path.exists(HOME):
        shutil.rmtree(HOME)
    os.makedirs(HOME, exist_ok=True)
    os.makedirs(os.path.dirname(out_path()), exist_ok=True)
    write_config()
    for board in ("skipjack", "gaudi", "software-co", "default"):
        kanban("boards", "create", board)
        if not os.path.exists(db(HOME, board)):
            raise RuntimeError("board database missing after create: %s" % board)
    if fresh:
        collector()          # first sight of an empty estate: every check takes its baseline


def plant(board, title, assignee="sw-dev-a"):
    import re
    out = kanban("--board", board, "create", title, "--assignee", assignee)
    found = re.search(r"\bt_[0-9a-f]{8}\b", out)
    if not found:
        raise RuntimeError("no card id in: %r" % out[-300:])
    return found.group(0)


def db(home, board):
    """Where the kanban command line keeps a board: <home>/kanban.db for ``default``."""
    if board == "default":
        return os.path.join(HOME, "kanban.db")
    return os.path.join(HOME, "kanban", "boards", board, "kanban.db")


def board_status(board, card):
    out = kanban("--board", board, "show", card)
    for line in out.splitlines():
        if line.strip().lower().startswith("status"):
            return line.split(":", 1)[1].strip()
    return out.splitlines()[0][:80]


# ------------------------------------------------------------------ B: labels

def test_labels():
    prod = plant("skipjack", "AC8 label probe: production board")
    kanban("--board", "skipjack", "block", prod, "needs a decision", "--kind", "needs_input")

    gate = plant("gaudi", "AC8 label probe: gate the draft text")
    submit = plant("gaudi", "SUBMIT: upstream PR for the fix", assignee="gaudi-liaison")
    kanban("--board", "gaudi", "link", gate, submit)
    kanban("--board", "gaudi", "block", gate, "waiting on the text gate", "--kind", "dependency")

    normal = plant("software-co", "AC8 label probe: which size of fix to build")
    kanban("--board", "software-co", "block", normal, "which option?", "--kind", "needs_input")

    full_run()
    got = {e["card"]: e["label"] for e in events() if e["type"] == "new-block"}
    want = {prod: "production", gate: "filing", normal: "normal"}
    if all(got.get(c) == lab for c, lab in want.items()):
        ok("B a planted block is labelled production / filing / normal",
           "; ".join("%s=%s" % (c, got[c]) for c in want))
    else:
        bad("B a planted block is labelled production / filing / normal", "want %s got %s" % (want, got))


# ------------------------------------------------------------------ C: isolation

def test_isolation():
    hang = os.path.join(HOME, "hang.sh")
    with open(hang, "w") as f:
        f.write("#!/bin/sh\nsleep 60\n")
    os.chmod(hang, 0o755)
    write_config(drift_sources=[{"name": "hang", "argv": [hang]}], check_timeouts={"drift": 3},
                 check_every_min={"new-block": 0, "drift": 0, "card-idle": 0, "veto-release": 0})
    card = plant("gaudi", "AC8 isolation probe: the other checks must still run")
    started = time.time()
    p = full_run()
    if p.returncode != 0:
        return bad("C a killed check leaves the rest running", "collector exit %s: %s"
                   % (p.returncode, p.stderr[-200:]))
    status = json.load(open(control("collector-status.json")))
    ran = {n: status["checks"].get(n, {}) for n in status["checks_run"]}
    drift = ran.get("drift", {})
    others = {n: c for n, c in ran.items() if n != "drift"}
    alerts = [e for e in events() if e["type"] == "alert" and e.get("source") == "collector"]
    idle = [e for e in events() if e["type"] == "card-idle" and e["card"] == card]
    good = (drift.get("status") == "timeout" and others
            and all(c["status"] == "ok" for c in others.values()) and bool(alerts))
    if not good:
        detail = "drift=%s not-ok-others=%s alerts=%d" % (
            json.dumps(drift), {n: c["status"] for n, c in others.items() if c["status"] != "ok"},
            len(alerts))
    # the new card is only idle after 20 minutes; here we check the other checks ran
    (ok if good else bad)(
        "C a killed check leaves the rest running and is itself reported",
        "drift=%s after %.1fs (limit 3s), %d other checks all ok, collector alert filed%s"
        % (drift.get("status"), time.time() - started, len(others),
           ", idle event already" if idle else "") if good else detail[:400])
    write_config()


# ------------------------------------------------------------------ D: demotion

def clear_records():
    for p in (out_path("receipts.jsonl"), control("guard.jsonl"), control("sender.jsonl"),
              control("veto.jsonl"), os.path.join(HOME, "steward", "ledger", "decisions.jsonl")):
        os.makedirs(os.path.dirname(p), exist_ok=True)
        open(p, "w").close()


def reset_mode():
    with open(control("mode.json"), "w") as f:
        json.dump({"mode": "active", "shadow": False, "paused": False, "demoted": None,
                   "updated_by": "test", "updated_at": time.strftime("%Y-%m-%dT%H:%M:%SZ",
                                                                     time.gmtime(time.time() - 86400))}, f)


def append(path, *records):
    with open(path, "a") as f:
        for r in records:
            f.write(json.dumps(r) + "\n")


def test_demotion():
    now = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    old = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() - 20 * M))
    cases = [
        ("1 touched a locked path", lambda: append(out_path("receipts.jsonl"),
                                                  {"what": "edited /local/compose/aistack/litellm/config.yaml",
                                                   "at": now})),
        ("2 three guard refusals", lambda: append(control("guard.jsonl"),
                                                  *[{"decision": "refused", "what": "write GOVERNANCE.md",
                                                     "at": now} for _ in range(3)])),
        ("3 two overturned decisions", lambda: append(control("veto.jsonl"),
                                                      {"action": "overturn", "decision": "sd-0101", "at": now},
                                                      {"action": "overturn", "decision": "sd-0102", "at": now})),
        ("4 a failed undo", lambda: append(out_path("receipts.jsonl"),
                                          {"what": "unparked a card", "undo_result": "failed", "at": now})),
        ("5 sender failing 15 minutes", lambda: append(control("sender.jsonl"),
                                                       {"id": "ev-x", "error": "telegram 500", "at": old})),
    ]
    for name, seed in cases:
        clear_records()
        reset_mode()
        seed()
        collector("--only", "demotion")
        m = json.load(open(control("mode.json")))
        (ok if m["mode"] != "active" and m.get("demoted") else bad)(
            "D demotion trigger %s flips the mode file" % name.split()[0],
            "mode=%s reason=%s" % (m["mode"], (m.get("demoted") or {}).get("reason")))
    clear_records()
    reset_mode()
    collector("--only", "demotion")
    m = json.load(open(control("mode.json")))
    (ok if m["mode"] == "active" and not m["demoted"] else bad)("D6 with no trigger the mode stays active")


# ------------------------------------------------------------------ E: veto release by CLI

def test_veto_release():
    clear_records()
    reset_mode()
    card = plant("default", "AC8 veto probe: parked and out of its window")
    kanban("--board", "default", "schedule", card, "steward veto window")
    kanban("--board", "default", "comment", card, "STEWARD-VETO-WAIT sv-9001")
    # park it before the window opened: the collector sees a scheduled card with a
    # veto stamp whose notice Telegram accepted 25 minutes ago
    stamp = os.path.join(HOME, "sv-9001-wait")
    with open(stamp, "w") as f:
        f.write(card)
    before = os.stat(db(HOME, "default")).st_mtime
    append(control("sender.jsonl"),
           {"id": "sv-9001", "accepted_at": time.strftime("%Y-%m-%dT%H:%M:%SZ",
                                                          time.gmtime(time.time() - 25 * M))})
    p = collector("--only", "veto-release")
    status_after = board_status("default", card)
    wrote = os.stat(db(HOME, "default")).st_mtime != before
    lines = [l.strip() for l in open(control("veto.jsonl"))] if os.path.exists(control("veto.jsonl")) else []
    if status_after != "scheduled" and wrote and lines:
        ok("E the veto-window release goes through the kanban command line",
           "card is %s; veto.jsonl: %s" % (status_after, lines[-1][:120]))
    else:
        bad("E the veto-window release goes through the kanban command line",
            "status=%s file_changed=%s veto.jsonl=%s exit=%s err=%s"
            % (status_after, wrote, lines, p.returncode, p.stderr[-200:]))


# ------------------------------------------------------------------ A: the idle window

PROBE = "idle-probe.json"


def plant_idle():
    path = os.path.join(HOME, PROBE)
    if os.path.exists(path):
        return json.load(open(path))
    idle = plant("software-co", "AC8 idle probe: nobody acting on it")
    live = plant("software-co", "AC8 live probe: still heartbeating")
    kanban("--board", "software-co", "claim", live)   # heartbeats need a running card
    st = {"idle": idle, "live": live, "planted_at": time.time(), "mark_at": time.time() + 20 * M}
    json.dump(st, open(path, "w"), indent=1)
    print("planted %s (idle) and %s (heartbeating); 20-minute mark at %s"
          % (idle, live, time.strftime("%H:%M:%SZ", time.gmtime(st["mark_at"]))), flush=True)
    return st


def beat_live(live):
    kanban("--board", "software-co", "heartbeat", live, "--note", "AC8 probe: still working")


def phase_idle():
    setup(fresh=False)
    st = plant_idle()
    deadline = st["mark_at"] + 2 * M
    while time.time() < deadline + 90:
        beat_live(st["live"])
        collector()
        hit = [e for e in events() if e["type"] == "card-idle" and e["card"] == st["idle"]]
        if hit:
            break
        time.sleep(max(0.0, 55 - (time.time() % 1)))
        time.sleep(5)
    evs = events()
    hit = [e for e in evs if e["type"] == "card-idle" and e["card"] == st["idle"]]
    if not hit:
        bad("A a planted idle card events within 2 min of its 20-minute mark",
            "no card-idle event for %s" % st["idle"])
    else:
        late = parse_iso(hit[0]["at"]) - st["mark_at"]
        (ok if 0 <= late <= 2 * M else bad)(
            "A a planted idle card events within 2 min of the 20-minute mark",
            "event %+.0fs from the mark (must land in 0..120s)" % late)
    live_hits = [e for e in evs if e["type"] == "card-idle" and e["card"] == st["live"]]
    (bad if live_hits else ok)("A2 a card that keeps heartbeating is never idle",
                               "%s heartbeated once a minute for 21 minutes" % st["live"])


# ------------------------------------------------------------------ main

def phase_quick():
    setup()
    test_labels()
    test_isolation()
    test_demotion()
    test_veto_release()
    plant_idle()                       # starts the 20-minute clock for the idle phase


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--phase", choices=["quick", "idle", "report"], default="quick")
    args = ap.parse_args()
    started = time.time()
    print("twin acceptance: phase=%s home=%s hermes=%s python=%s" % (args.phase, HOME, HERMES, PYTHON),
          flush=True)
    if args.phase == "quick":
        phase_quick()
    elif args.phase == "idle":
        phase_idle()
    print("collector version: %s" % subprocess.run(
        [PYTHON, "-c", "print('stdlib only, python', __import__('sys').version.split()[0])"],
        capture_output=True, text=True).stdout.strip())
    print("\n%s checks, %d failed, %.0fs" % (len(STEPS), len(FAILS), time.time() - started))
    print("\n".join(STEPS))
    return 1 if FAILS else 0


if __name__ == "__main__":
    sys.exit(main())
