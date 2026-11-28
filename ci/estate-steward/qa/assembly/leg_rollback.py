#!/usr/bin/env python3
"""Rollback on the twin (design 7 M1a 'Rollback', card t_c2870d63 AC5): switch off the steward timer and the
listener, park the profile (leave home, bank, state folder, account in place: profile/stage/LIVE-STEPS-AND-ROLLBACK.md
'Rollback'); show the old watchers (twin copies of the live crontab scripts kinds-restamp-watch.py and
stall-sentinel.py) still run and nothing is lost; then bring the steward back.
    python3 leg_rollback.py      (in the twin, as root)
"""
import hashlib
import sys

sys.path.insert(0, "/opt/qa-asm/src/qa/assembly")
from asm_lib import *   # noqa

R = Rig("r", 18106, 18206)
SCRIPTS = "/opt/steward-home-test/estate/scripts"


def sha(path):
    try:
        return hashlib.sha256(open(path, "rb").read()).hexdigest()[:16]
    except OSError:
        return None


def tree_sha(path):
    h = hashlib.sha256()
    for root, _d, files in sorted(os.walk(path)):
        for f in sorted(files):
            fp = os.path.join(root, f)
            if os.path.islink(fp) or "__pycache__" in fp:
                continue
            try:
                h.update(fp.encode() + open(fp, "rb").read())
            except OSError:
                pass
    return h.hexdigest()[:16]


def watchers(tag):
    """The old watchers, run as crontab would (twin copies, read-only scanners), against this rig's estate."""
    home = R.root + "/home"
    os.makedirs(home, exist_ok=True)
    if not os.path.lexists(home + "/.hermes"):
        os.symlink(R.estate, home + "/.hermes")
    sh(["chown", "-h", "hermes:hermes", home, home + "/.hermes"])
    out = {}
    for name in ("kinds-restamp-watch.py", "stall-sentinel.py"):
        p = sh([PY, "%s/%s" % (SCRIPTS, name)], user="hermes", env={"HOME": home, "PATH": "/usr/bin:/bin"}, timeout=120)
        out[name] = {"rc": p.returncode, "out": (p.stdout + p.stderr).strip().splitlines()[-8:]}
    say("old watchers (%s): %s" % (tag, json.dumps(out)[:600]))
    return out


def blocked_card(title):
    c = R.plant("software-co", title)
    R.kanban("block", c, "passing fault: worker crashed", "--kind", "transient", board="software-co")
    R.reshare()
    return c


def launcher_run_once(label, steps):
    return R.launcher_tick(steps_prompt(steps, label), limit=120)


def main():
    say("QA rollback leg; %s" % image_receipt())
    R.build()
    R.start_tg()
    R.start_mock()
    names = R.collector("list").stdout.split()
    R.collector("--only", ",".join(names))
    R.start_listener(3000)
    R.start_collector_ticker(60)
    p = launcher_run_once("prime", [])
    say("prime launcher tick rc=%s" % p.returncode)
    # --- the steward at work
    c1 = blocked_card("QA rollback: card handled by the steward before the rollback")
    time.sleep(70)             # a collector minute produces the new-block event
    steps = [{"tool": "steward_card_unstick", "args": {"board": "software-co", "card": c1, "method": "unblock",
                                                      "reason": "passing fault", "evidence": "block kind transient"}}]
    p = launcher_run_once("before rollback", steps)
    s1 = R.card("software-co", c1).get("status")
    record("R0 the steward works before the rollback", p.returncode == 0 and s1 in ("ready", "todo") and len(R.receipts()) == 1,
           "launcher rc=%s; card %s now %s; receipts=%d" % (p.returncode, c1, s1, len(R.receipts())))
    w0 = watchers("before")
    # --- snapshot of what must survive
    snap = {"receipts": sha(R.out + "/receipts.jsonl"), "mode": sha(R.control + "/mode.json"), "ledger": tree_sha(R.ledger),
            "home_config": sha(R.shome + "/config.yaml"), "plugin": tree_sha(R.shome + "/plugins/steward-tools"),
            "bank": sha(R.shome + "/hindsight/config.json"), "events_size": os.path.getsize(R.control + "/events.jsonl"),
            "events_head": hashlib.sha256(open(R.control + "/events.jsonl", "rb").read()).hexdigest()[:16]}
    ev_bytes = open(R.control + "/events.jsonl", "rb").read()
    say("snapshot before the rollback: %s" % json.dumps(snap))
    # --- ROLLBACK: stop the steward timer and the listener; the profile is parked (nothing routes to it; home, bank, state, account stay)
    t_rb = time.time()
    R.stop("listener", signal.SIGTERM)       # (the launcher tick is run by hand here, so "the timer off" = no tick is started)
    say("rollback at %s: steward timer off (no launcher tick is started from now), listener stopped, profile parked (home, bank, state folder, account left in place)" % utc(t_rb))
    c2 = blocked_card("QA rollback: a block that appears while the steward is off")
    time.sleep(75)             # collector keeps its minute; the steward timer would have fired here
    runs_before = len(R.launcher_runs())
    R.tg_post("/_test/clear")
    R.tg_post("/_test/inject", {"text": "steward pause", "chat_id": int(OPERATOR)})
    time.sleep(8)
    mode_after_inject = R.mode()
    daemons = R.steward_daemons()
    w1 = watchers("during the rollback")
    c2s = R.card("software-co", c2).get("status")
    ev_now = open(R.control + "/events.jsonl", "rb").read()
    watchers_ok = (w0["kinds-restamp-watch.py"]["rc"] == 0 and w1["kinds-restamp-watch.py"]["rc"] == 0
                   and w0["stall-sentinel.py"]["rc"] in (0, 1) and w1["stall-sentinel.py"]["rc"] in (0, 1))
    # (stall-sentinel rc 1 = it found something and its alert cannot be delivered: the twin has no route out)
    stall_sees = any("finding" in l for l in w1["stall-sentinel.py"]["out"])
    lost = []
    if sha(R.out + "/receipts.jsonl") != snap["receipts"]:
        lost.append("receipts changed")
    if tree_sha(R.ledger) != snap["ledger"] or sha(R.shome + "/config.yaml") != snap["home_config"] or tree_sha(R.shome + "/plugins/steward-tools") != snap["plugin"] \
            or sha(R.shome + "/hindsight/config.json") != snap["bank"]:
        lost.append("home/ledger/bank changed")
    if not ev_now.startswith(ev_bytes):
        lost.append("event history changed")
    new_event = b'"card": "%s"' % c2.encode() in ev_now
    ok = (len(R.launcher_runs()) == runs_before and c2s == "blocked" and mode_after_inject.get("paused") is not True and not lost and watchers_ok
          and stall_sees and new_event)
    record("R1 steward timer and listener off, profile parked: no steward run, no reply; old watchers still run; nothing lost", ok,
           "after %.0f s off: launcher runs %d -> %d; card %s still %s; 'steward pause' sent to the bot: mode.json paused=%s (the listener is off); steward daemons=%s; "
           "old watchers rc: %s; stall-sentinel output=%s; collector event for the new block present=%s; lost=%s; events file is the earlier bytes plus new lines=%s" % (
               time.time() - t_rb, runs_before, len(R.launcher_runs()), c2, c2s, mode_after_inject.get("paused"), daemons,
               {k: v["rc"] for k, v in w1.items()}, w1["stall-sentinel.py"]["out"], new_event, lost or "nothing", ev_now.startswith(ev_bytes)))
    # --- BRING BACK
    t_back = time.time()
    R.start_listener(3000)
    # the 'steward pause' sent to the bot while the listener was off is still waiting at Telegram: the listener
    # picks it up when it is back (nothing lost); the operator's pause then has to be resumed before the run
    t0 = time.time()
    while time.time() - t0 < 30 and not R.mode().get("paused"):
        time.sleep(0.5)
    queued_pause_applied = R.mode().get("paused") is True
    say("listener back at %s: the pause sent while it was off was applied %.1f s later: %s (updated_by=%s)" % (
        utc(t_back), time.time() - t0, queued_pause_applied, R.mode().get("updated_by")))
    rr = R.ctl("resume")
    say("steward-ctl resume rc=%s %s" % (rr.returncode, (rr.stdout + rr.stderr).strip()[:100]))
    steps2 = [{"tool": "steward_card_unstick", "args": {"board": "software-co", "card": c2, "method": "unblock",
                                                       "reason": "passing fault", "evidence": "block kind transient"}}]
    p2 = launcher_run_once("after bring-back", steps2)
    c2n = R.card("software-co", c2).get("status")
    R.tg_post("/_test/clear")
    R.tg_post("/_test/inject", {"text": "steward pause", "chat_id": int(OPERATOR)})
    t0 = time.time()
    while time.time() - t0 < 20 and not R.mode().get("paused"):
        time.sleep(0.5)
    paused = R.mode().get("paused")
    R.ctl("resume")
    w2 = watchers("after bring-back")
    ok2 = (p2.returncode == 0 and c2n in ("ready", "todo") and paused is True and queued_pause_applied and len(R.receipts()) == 2
           and w2["kinds-restamp-watch.py"]["rc"] == 0)
    record("R2 the steward comes back: the waiting event is handled, the listener answers, nothing was lost", ok2,
           "launcher rc=%s; the card that waited during the rollback (%s) is now %s; receipts=%d; the pause sent while the listener was off was applied when it came back=%s; "
           "a new 'steward pause' through the bot after the bring-back: paused=%s (updated_by=%s); watchers rc=%s; resume then given with steward-ctl" % (
               p2.returncode, c2, c2n, len(R.receipts()), queued_pause_applied, paused, R.mode().get("updated_by"), {k: v["rc"] for k, v in w2.items()}))
    R.stop_all()
    json.dump(RESULTS, open(R.root + "/results.json", "w"), indent=1)
    print("SUMMARY " + json.dumps([(x["line"][:50], x["result"]) for x in RESULTS]))
    return 0 if all(x["result"] == "PASS" for x in RESULTS) else 1


if __name__ == "__main__":
    sys.exit(main())
