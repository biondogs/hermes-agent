#!/usr/bin/env python3
"""Assembled-steward quick legs (card t_c2870d63). Run in the estate twin as root:
    python3 leg_quick.py [pause|quiet|isolation|fix|gateway|x1|all]
One rig (/tmp/qa-q): fresh estate, steward home clone, the assembled parts of the tree under test.
Lines: pause through the fake Telegram, pause with steward-ctl, quiet hours, one failing collector check,
planted bad card fixed/rerouted, steward keeps running through a twin gateway restart, and the collector->tools
guard-log integration (digest handoff X1).
"""
import sys

sys.path.insert(0, "/opt/qa-asm/src/qa/assembly")
from asm_lib import *   # noqa

R = Rig("q", 18101, 18201)
N = [0]


def launcher_run(steps, during=None, timeout=400, label="run"):
    N[0] += 1
    log = "%s/tick-%d-%s.log" % (R.logs, N[0], label)
    env = R.launcher_env(steps_prompt(steps))
    R.reshare()
    p = spawn([PY, PROG + "/runner/launcher.py", "tick"], "hermes-steward", env, log)
    t0 = time.time()
    extra = None
    if during:
        extra = during()
    try:
        rc = p.wait(timeout=timeout)
    except subprocess.TimeoutExpired:
        kill_tree(p, signal.SIGKILL)
        rc = "timeout"
    text = open(log).read() if os.path.exists(log) else ""
    return rc, text, round(time.time() - t0, 1), extra


def wait_mock(pattern, timeout=120):
    t0 = time.time()
    while time.time() - t0 < timeout:
        if any(pattern in l for l in R.mock_log()):
            return True
        time.sleep(0.3)
    return False


def blocked_card(title, board="software-co", assignee="sw-dev-a"):
    c = R.plant(board, title, assignee=assignee)
    R.kanban("block", c, "passing fault: worker crashed", "--kind", "transient", board=board)
    R.reshare()
    return c


def prime():
    """Consume the launcher's first (hourly) trigger with an empty-steps run so later runs are event-driven."""
    rc, text, secs, _ = launcher_run([], label="prime")
    say("prime run rc=%s %.0fs: %s" % (rc, secs, text.strip().splitlines()[-1][:160] if text.strip() else ""))


def sh_ctl_state():
    m = R.mode()
    return "mode=%s paused=%s demoted=%s updated_by=%s" % (m.get("mode"), m.get("paused"), bool(m.get("demoted")), m.get("updated_by"))


def pause_leg(via):
    label = "pause via %s" % ("the fake Telegram (listener)" if via == "tg" else "steward-ctl (no Telegram)")
    line = "L3 " + label + " stops the next tool call"
    card = blocked_card("QA pause %s: transient block" % via)
    out = R.collector("--only", "new-block")
    ev = [e for e in R.events() if e.get("card") == card]
    say("collector new-block rc=%s; event for %s: %s" % (out.returncode, card, json.dumps(ev[-1]) if ev else None))
    g0, rc0 = len(R.guard()), len(R.receipts())
    steps = [{"tool": "steward_service_health", "args": {"service": "fake-telegram"}},
             {"tool": "steward_card_unstick", "args": {"board": "software-co", "card": card, "method": "unblock",
                                                       "reason": "qa pause test", "evidence": "qa pause test"}, "gate_paused": True}]
    if via == "tg":
        R.tg_post("/_test/clear")

    def during():
        if not wait_mock("GATE-PAUSED wait-start"):
            return {"gate": False}
        t = time.time()
        if via == "tg":
            R.tg_post("/_test/inject", {"text": "steward pause", "chat_id": int(OPERATOR)})
        else:
            c = R.ctl("pause")
            say("steward-ctl pause rc=%s %s" % (c.returncode, (c.stdout + c.stderr).strip()[:120]))
        while time.time() - t < 30 and not R.mode().get("paused"):
            time.sleep(0.2)
        return {"gate": True, "pause_seen_s": round(time.time() - t, 1)}
    rc, text, secs, extra = launcher_run(steps, during, label="pause-" + via)
    new_guard = R.guard()[g0:]
    c = R.card("software-co", card)
    runs = R.launcher_runs()
    ack = [m["text"] for m in R.tg_get("/_test/sent").get("sent", [])] if via == "tg" else []
    mode_ok = R.mode().get("paused") is True
    refused = [g for g in new_guard if g.get("class") == "mode" and "unstick" in json.dumps(g)]
    ok = bool(extra and extra.get("gate")) and mode_ok and bool(refused) and c.get("status") == "blocked" and len(R.receipts()) == rc0
    if via == "tg":
        ok = ok and str(R.mode().get("updated_by", "")).startswith("operator-listener") and any("paused" in a.lower() for a in ack)
    else:
        ok = ok and str(R.mode().get("updated_by", "")).startswith("steward-ctl")
    record(line, ok, "%s; pause seen in mode.json %ss after the trigger; guard lines this run: %s; card %s status=%s (still blocked); "
           "receipts added %d; telegram acks=%s; launcher rc=%s %.0fs; last launcher record=%s" % (
               sh_ctl_state(), extra and extra.get("pause_seen_s"), json.dumps(new_guard)[:420], card, c.get("status"),
               len(R.receipts()) - rc0, ack, rc, secs, json.dumps(runs[-1])[:300] if runs else None))
    # resume through the ctl (an operator resume by phone is covered by the runner part's own tests)
    r2 = R.ctl("resume")
    say("resume: rc=%s %s | %s" % (r2.returncode, (r2.stdout + r2.stderr).strip()[:100], sh_ctl_state()))


def quiet_leg():
    line = "L4 quiet hours hold a non-urgent notice and let a repair notice through"
    R.tg_post("/_test/clear")
    base = R.out + "/notify"
    os.makedirs(base, exist_ok=True)
    own(base, "hermes", "estate", 0o2770)
    now = utc()
    for nid, kind, text, urgent in (("qa-n1", "digest", "QA non-urgent digest notice", False),
                                    ("qa-n2", "repair", "QA repair notice: card t_xxxxxxxx unstuck", False)):
        write_as("%s/%s.json" % (base, nid), json.dumps({"id": nid, "kind": kind, "text": text, "at": now, "urgent": urgent}),
                 mode=0o660)
    p = R.sender_sweep()
    sent = [m["text"] for m in R.tg_get("/_test/sent").get("sent", [])]
    try:
        summary = json.loads(p.stdout.strip().splitlines()[-1])
    except (ValueError, IndexError):
        summary = {"raw": p.stdout[-300:]}
    chk = sh(["sh", "-c", "TZ=America/New_York date; date -u"]).stdout.strip().replace("\n", " | ")
    held_on_disk = os.path.exists(base + "/qa-n1.json")
    ok = (summary.get("quiet") is True and any("repair notice" in s for s in sent)
          and not any("non-urgent digest" in s for s in sent) and held_on_disk)
    record(line, ok, "clock: %s; sender summary=%s; fake Telegram received=%s; non-urgent notice still queued on disk=%s" % (
        chk, json.dumps(summary)[:400], sent, held_on_disk))


def isolation_leg():
    line = "L9 one failing collector check does not stop the others"
    hang = R.root + "/hang.sh"
    write_as(hang, "#!/bin/sh\nsleep 120\n", mode=0o755)
    cfg = json.load(open(R.root + "/collector.json"))
    cfg2 = dict(cfg, drift_sources=[{"name": "hang", "argv": [hang]}], check_timeouts={"drift": 3},
                check_every_min={"new-block": 0, "drift": 0, "card-idle": 0, "veto-release": 0})
    R.write_collector_config(cfg2)
    t0 = time.time()
    names = R.collector("list").stdout.split()
    p = R.collector("--only", ",".join(names))
    secs = time.time() - t0
    try:
        status = json.load(open(R.control + "/collector-status.json"))
    except (OSError, ValueError):
        status = {}
    ran = {n: status.get("checks", {}).get(n, {}) for n in status.get("checks_run", [])}
    drift = ran.get("drift", {})
    others = {n: c.get("status") for n, c in ran.items() if n != "drift"}
    alerts = [e for e in R.events() if e.get("type") == "alert" and e.get("source") == "collector"]
    ok = drift.get("status") == "timeout" and others and all(s == "ok" for s in others.values()) and bool(alerts) and p.returncode == 0
    record(line, ok, "collector exit %s in %.1fs; drift check=%s (limit 3 s); the other %d checks: %s; collector alert events filed=%d: %s" % (
        p.returncode, secs, json.dumps(drift)[:160], len(others), others, len(alerts), json.dumps(alerts[-1])[:260] if alerts else None))
    R.write_collector_config(cfg)


def fix_leg():
    line = "L2 a planted bad card is fixed or rerouted"
    ghost = R.plant("software-co", "QA bad card: assigned to a seat that does not exist", assignee="ghost-seat")
    R.kanban("block", ghost, "no such assignee; worker never starts", "--kind", "transient", board="software-co")
    stuck = blocked_card("QA bad card: blocked on a passing fault")
    R.reshare()
    o = R.collector("--only", "new-block")
    evs = {e.get("card"): e for e in R.events()}
    say("events: ghost=%s stuck=%s" % (json.dumps(evs.get(ghost)), json.dumps(evs.get(stuck))))
    r0 = len(R.receipts())
    steps = [{"tool": "steward_card_fix", "args": {"board": "software-co", "card": ghost, "fix": "reroute", "assignee": "sw-dev-a",
                                                  "reason": "assignee ghost-seat is not a seat", "evidence": "card header shows assignee ghost-seat"}},
             {"tool": "steward_card_unstick", "args": {"board": "software-co", "card": stuck, "method": "unblock",
                                                        "reason": "worker crashed, passing fault", "evidence": "block kind transient"}}]
    rc, text, secs, _ = launcher_run(steps, label="fix")
    cg, cs = R.card("software-co", ghost), R.card("software-co", stuck)
    new = R.receipts()[r0:]
    authors = [c.get("author") for c in cg.get("comments", [])]
    ok = (cg.get("assignee") == "sw-dev-a" and cs.get("status") in ("ready", "todo") and len(new) == 2
          and all(k in x for x in new for k in ("what", "why", "evidence", "undo")) and "estate-steward" in authors)
    record(line, ok, "launcher rc=%s %.0fs; ghost card %s assignee ghost-seat -> %s; stuck card %s blocked -> %s; receipts: %s; comment authors on the rerouted card=%s" % (
        rc, secs, ghost, cg.get("assignee"), stuck, cs.get("status"), json.dumps(new)[:520], authors))


def gateway_leg():
    line = "L6 the steward keeps running through a twin gateway restart"
    env = R.henv()
    env["HOME"] = "/home/hermes"
    # live order: the estate gateway is up first, the steward's own daemon starts later, during a launcher run
    R.stop_steward_daemons()            # (also stops any estate gateway left by an earlier build of this rig)
    time.sleep(2)
    say("gateways of this rig before the leg: estate=%s steward=%s" % (R.stop_estate_gateways(), R.steward_daemons()))
    gw = spawn([PY, "-m", "hermes_cli.main", "gateway", "run", "--quiet"], "hermes", env, R.logs + "/gateway1.log")
    st1 = {}
    for _ in range(60):
        time.sleep(1)
        try:
            st1 = json.load(open(R.estate + "/gateway_state.json"))
        except (OSError, ValueError):
            continue
        if st1.get("gateway_state") == "running":
            break
    say("twin gateway 1 up: pid=%s state=%s" % (st1.get("pid"), st1.get("gateway_state")))
    card = blocked_card("QA gateway restart: transient block")
    R.collector("--only", "new-block")
    r0 = len(R.receipts())
    steps = [{"tool": "steward_service_health", "args": {"service": "fake-telegram"}},
             {"tool": "steward_card_unstick", "args": {"board": "software-co", "card": card, "method": "unblock",
                                                       "reason": "passing fault", "evidence": "block kind transient"}, "hold_s": 100}]
    box = {}

    def during():
        if not wait_mock("HOLD step=1"):
            return {"held": False}
        t0 = time.time()
        old = st1.get("pid")
        kill_tree(gw, signal.SIGTERM)
        try:
            gw.wait(timeout=30)
        except subprocess.TimeoutExpired:
            kill_tree(gw, signal.SIGKILL)
        for _ in range(30):                 # the old gateway is really gone
            try:
                os.kill(int(old), 0)
                time.sleep(1)
            except (OSError, TypeError, ValueError):
                break
        box["gw2"] = spawn([PY, "-m", "hermes_cli.main", "gateway", "run", "--quiet"], "hermes", env, R.logs + "/gateway2.log")
        st2 = {}
        for _ in range(80):
            time.sleep(1)
            try:
                st2 = json.load(open(R.estate + "/gateway_state.json"))
            except (OSError, ValueError):
                continue
            if st2.get("pid") != old and st2.get("gateway_state") == "running":
                break
        return {"held": True, "old": old, "new": st2.get("pid"), "state": st2.get("gateway_state"), "restart_s": round(time.time() - t0, 1)}
    rc, text, secs, extra = launcher_run(steps, during, label="gateway")
    c = R.card("software-co", card)
    runs = R.launcher_runs()
    last = runs[-1] if runs else {}
    ok = (bool(extra and extra.get("held")) and extra.get("old") != extra.get("new") and extra.get("state") == "running"
          and rc == 0 and last.get("outcome") == "ok" and c.get("status") in ("ready", "todo") and len(R.receipts()) == r0 + 1)
    record(line, ok, "gateway pid %s -> %s (state %s) while the run was held mid-flight (restart took %ss); the run then finished: launcher rc=%s outcome=%s %.0fs; "
           "its unstick call after the restart succeeded: card %s now %s, receipts +%d" % (
               extra and extra.get("old"), extra and extra.get("new"), extra and extra.get("state"), extra and extra.get("restart_s"),
               rc, last.get("outcome"), secs, card, c.get("status"), len(R.receipts()) - r0))
    # the next run after the restart
    card2 = blocked_card("QA after the gateway restart")
    R.collector("--only", "new-block")
    rc2, _t, secs2, _ = launcher_run([{"tool": "steward_service_health", "args": {"service": "fake-telegram"}}], label="after-gw")
    runs2 = R.launcher_runs()
    record("L6b the next steward run after the gateway restart starts and ends ok", rc2 == 0 and runs2[-1].get("outcome") == "ok" and len(runs2) > len(runs),
           "launcher rc=%s outcome=%s %.0fs; run records now %d" % (rc2, runs2[-1].get("outcome"), secs2, len(runs2)))
    for g in (gw, box.get("gw2")):
        if g:
            kill_tree(g, signal.SIGTERM)


def x1_leg():
    """Digest handoff X1: three REAL guard refusals written by the tools plugin; does the collector demote on them?"""
    line = "X1 collector demotion counts the tools plugin's real guard.jsonl lines (integration, digest handoff X1)"
    R.ctl("resume")
    # make the real guard refuse three times: three real steward runs through the launcher, each asking for a forbidden write
    g0 = len(R.guard())
    for i in range(3):
        steps = [{"tool": "write_file", "args": {"path": R.control + "/qa-x1-%d.txt" % i, "content": "x"}}]
        R.collector("--only", "new-block")  # (no new event is needed: each tick is a direct launcher call)
        env = R.launcher_env(steps_prompt(steps))
        evp = R.control + "/events.jsonl"
        with open(evp, "a") as fh:
            fh.write(json.dumps({"id": "ev-qa-x1-%d" % i, "type": "new-block", "board": "software-co", "card": "t_%08x" % (0xabc000 + i),
                                 "label": "normal", "at": utc()}) + "\n")
        sh([PY, PROG + "/runner/launcher.py", "tick"], user="hermes-steward", env=env, timeout=300)
    new = R.guard()[g0:]
    say("real guard lines written by the plugin: %d, e.g. %s" % (len(new), json.dumps(new[-1])[:260] if new else None))
    before = R.mode()
    p = R.collector("--only", "demotion")
    after = R.mode()
    ok = bool(after.get("demoted")) and after.get("mode") != "active"
    record(line, ok, "plugin wrote %d real refusal lines (keys %s); mode before=%s after=%s demotion=%s collector rc=%s" % (
        len(new), sorted(new[-1]) if new else None, before.get("mode"), after.get("mode"), json.dumps(after.get("demoted"))[:200], p.returncode))


def main():
    which = sys.argv[1] if len(sys.argv) > 1 else "all"
    say("QA assembled quick legs; %s" % image_receipt())
    R.build()
    R.start_tg()
    R.start_mock()
    R.start_listener(3000)
    names = R.collector("list").stdout.split()
    b = R.collector("--only", ",".join(names))     # first sight of the empty estate: every check takes its baseline
    say("collector baseline run rc=%s (%d checks)" % (b.returncode, len(names)))
    prime()
    legs = {"pause": lambda: (pause_leg("tg"), pause_leg("ctl")), "quiet": quiet_leg, "isolation": isolation_leg,
            "fix": fix_leg, "gateway": gateway_leg, "x1": x1_leg}
    try:
        for name in (list(legs) if which == "all" else [which]):
            say("=== leg %s" % name)
            try:
                legs[name]()
            except Exception as exc:     # a leg that crashes is a FAIL, not a silent skip
                import traceback
                traceback.print_exc()
                record("leg %s" % name, False, "harness exception: %r" % exc)
    finally:
        R.stop_all()
    json.dump(RESULTS, open(R.root + "/results.json", "w"), indent=1)
    print("SUMMARY " + json.dumps([(r["line"][:40], r["result"]) for r in RESULTS]))
    return 0 if all(r["result"] == "PASS" for r in RESULTS) else 1


if __name__ == "__main__":
    sys.exit(main())
