#!/usr/bin/env python3
"""Assembled-steward LONG legs (card t_c2870d63). Run in the estate twin as root, one per rig, through hjob:
    leg_long.py idle      rig i  ~25 min   planted idle card picked up within 2 min of the 20-minute mark
    leg_long.py hung      rig h  ~17 min   a hung run is stopped at its REAL 15-minute limit
    leg_long.py sender    rig s  ~22 min   a failing sender demotes to propose-only (real 15 min) and recovers
    leg_long.py alarm     rig b  ~75 min   killing the collector alerts within 5 min; killing the steward timer
                                           alerts after 2 missed runs (REAL 1200 s slot = 40 min)
Real: collector, launcher (production run limit 900 s), sender, listener, steward tools + guard, outside check
(production limits: 300 s collector, 1200 s run slot, watch 290 s). Stand-ins: timers are loops (no init in the
twin), the model is the scripted mock, the bot is the fake Telegram, the alert sink is the part's stub.
"""
import sys

sys.path.insert(0, "/opt/qa-asm/src/qa/assembly")
from asm_lib import *   # noqa

OC_TAG_C, OC_TAG_S = "steward-collector-silent", "steward-missed-runs"


def heartbeat_card(r, card):
    r.kanban("claim", card, board="software-co", check=False)


# ------------------------------------------------------------------------------- idle
def leg_idle():
    r = Rig("i", 18105, 18205)
    r.build()
    r.start_tg()
    r.start_mock()
    names = r.collector("list").stdout.split()
    r.collector("--only", ",".join(names))                     # baseline
    rc, text, secs, = (lambda p: (p.returncode, p.stdout + p.stderr, 0))(r.launcher_tick(steps_prompt([])))
    say("prime launcher tick rc=%s %s" % (rc, text.strip().splitlines()[-1][:120] if text.strip() else ""))
    idle = r.plant("software-co", "QA idle probe: nobody acting on it")
    live = r.plant("software-co", "QA idle probe: heartbeating card")
    r.kanban("claim", live, board="software-co")
    created = r.card("software-co", idle).get("created_at")
    t_plant = float(created) if created else time.time()
    mark = t_plant + 1200
    say("planted idle card %s (created_at %s) and heartbeating card %s; 20-minute mark = %s" % (idle, utc(t_plant), live, utc(mark)))
    steps = [{"tool": "steward_card_fix", "args": {"board": "software-co", "card": idle, "fix": "note",
                                                  "reason": "card idle 20 minutes: nobody is acting on it",
                                                  "evidence": "card-idle event for this card"}}]
    r.start_collector_ticker(60)
    r.start_launcher_ticker(steps_prompt(steps, "Steward sweep for the idle card."), every=60)
    hit = None
    deadline = mark + 420
    while time.time() < deadline:
        r.kanban("heartbeat", live, "--note", "qa: still working", board="software-co", check=False)
        ev = [e for e in r.events() if e.get("type") == "card-idle" and e.get("card") == idle]
        rec = [x for x in r.receipts() if idle in json.dumps(x)]
        if ev and rec:
            hit = (ev[0], rec[0])
            break
        time.sleep(30)
    runs = r.launcher_runs()
    ev = [e for e in r.events() if e.get("type") == "card-idle" and e.get("card") == idle]
    rec = [x for x in r.receipts() if idle in json.dumps(x)]
    live_ev = [e for e in r.events() if e.get("type") == "card-idle" and e.get("card") == live]
    tparse = lambda s: calendar_ts(s)
    ev_at = tparse(ev[0]["at"]) if ev else None
    rec_at = tparse(rec[0]["at"]) if rec else None
    run_start = None
    for x in runs:
        if x.get("started_at") and ev_at and tparse(x["started_at"]) >= ev_at - 1:
            run_start = tparse(x["started_at"])
            break
    c = r.card("software-co", idle)
    authors = [m.get("author") for m in c.get("comments", [])]
    d_ev = (ev_at - mark) if ev_at else None
    d_run = (run_start - mark) if run_start else None
    d_rec = (rec_at - mark) if rec_at else None
    ok = bool(ev and rec) and d_rec is not None and 0 <= d_rec <= 120 and not live_ev
    record("L1 planted idle card is picked up within 2 minutes of the 20-minute mark", ok,
           "planted %s, mark %s; card-idle event at %s (%+.0f s from the mark); steward run started %s (%+.0f s); receipt at %s (%+.0f s); "
           "comment authors on the card=%s; heartbeating card idle events=%d; receipt=%s" % (
               utc(t_plant), utc(mark), ev and ev[0]["at"], d_ev if d_ev is not None else float("nan"),
               run_start and utc(run_start), d_run if d_run is not None else float("nan"),
               rec and rec[0]["at"], d_rec if d_rec is not None else float("nan"), authors, len(live_ev), json.dumps(rec[0])[:300] if rec else None))
    r.stop_all()
    return RESULTS


def calendar_ts(text):
    import calendar
    return calendar.timegm(time.strptime(text[:19], "%Y-%m-%dT%H:%M:%S"))


# ------------------------------------------------------------------------------- hung
def leg_hung():
    r = Rig("h", 18103, 18203)
    r.build()
    r.start_tg()
    r.start_mock(gate_timeout=3000)
    names = r.collector("list").stdout.split()
    r.collector("--only", ",".join(names))
    p = r.launcher_tick(steps_prompt([]))
    say("prime tick rc=%s" % p.returncode)
    card = r.plant("software-co", "QA hung run")
    r.kanban("block", card, "passing fault", "--kind", "transient", board="software-co")
    r.collector("--only", "new-block")
    steps = [{"tool": "steward_service_health", "args": {"service": "fake-telegram"}},
             {"tool": "steward_service_health", "args": {"service": "mock-model"}, "hold_s": 2400}]
    prompt = steps_prompt(steps, "Steward sweep: the model hangs on its second turn.")
    t0 = time.time()
    say("starting the launcher with the production limit (STEWARD_RUN_LIMIT_S not set; runner.json default %s s)" %
        json.load(open("/opt/qa-asm/prog/runner/runner.json")).get("run_limit_s"))
    env = r.launcher_env(prompt)
    env.pop("STEWARD_RUN_LIMIT_S", None)
    log = r.logs + "/hung-tick.log"
    proc = spawn([PY, PROG + "/runner/launcher.py", "tick"], "hermes-steward", env, log)
    rc = None
    while time.time() - t0 < 1500:
        rc = proc.poll()
        if rc is not None:
            break
        if int(time.time() - t0) % 120 == 0:
            heartbeat_note = "hung leg running %ds" % (time.time() - t0)
            say(heartbeat_note)
        time.sleep(1)
    secs = time.time() - t0
    runs = r.launcher_runs()
    last = runs[-1] if runs else {}
    left = r.steward_daemons()
    mock_after = [l for l in r.mock_log() if "request" in l]
    ok = (rc is not None and 880 <= secs <= 960 and last.get("outcome") == "killed-at-limit" and not left)
    record("L7 a hung run is stopped at its limit (real 900 s)", ok,
           "launcher exit %s after %.0f s (limit 900 s + 5 s grace); run record=%s; steward home daemon processes left=%s; tail of the tick log: %s" % (
               rc, secs, json.dumps(last)[:500], left, open(log).read()[-300:].replace("\n", " | ")))
    # the next run starts normally with a fresh daemon
    p2 = r.launcher_tick(steps_prompt([{"tool": "steward_service_health", "args": {"service": "fake-telegram"}}]), limit=120)
    runs2 = r.launcher_runs()
    note = "tick rc=%s; last run record=%s" % (p2.returncode, json.dumps(runs2[-1])[:300] if runs2 else None)
    record("L7b the next run after a stopped run starts and ends ok", p2.returncode == 0 and runs2[-1].get("outcome") == "ok", note)
    r.stop_all()


# ------------------------------------------------------------------------------- hung, next run
def leg_hungnext():
    """L7b on the rig the hung leg left behind: after a run stopped at the limit (and the retry wait, 45 s) the
    next run starts normally with a fresh daemon."""
    r = Rig("h", 18103, 18203)
    r.start_tg()
    r.start_mock()
    before = len(r.launcher_runs())
    card = r.plant("software-co", "QA after the stopped run")
    r.kanban("block", card, "passing fault", "--kind", "transient", board="software-co")
    r.collector("--only", "new-block")
    say("last record before: %s" % (json.dumps(r.launcher_runs()[-1])[:260]))
    say("waiting 70 s (the launcher's retry wait after a run that did not end ok is 45 s)")
    time.sleep(70)
    p2 = r.launcher_tick(steps_prompt([{"tool": "steward_service_health", "args": {"service": "fake-telegram"}}]), limit=120)
    runs2 = r.launcher_runs()
    record("L7b the next run after a stopped run starts and ends ok (fresh daemon)",
           p2.returncode in (0, 1) and len(runs2) == before + 1 and runs2[-1].get("outcome") == "ok",
           "tick rc=%s; run records %d -> %d; newest=%s; steward daemons now=%s" % (
               p2.returncode, before, len(runs2), json.dumps(runs2[-1])[:300], r.steward_daemons()))
    r.stop_all()


# ------------------------------------------------------------------------------- sender
def leg_sender():
    r = Rig("s", 18104, 18204)
    r.build()
    r.start_tg()
    r.start_mock()
    names = r.collector("list").stdout.split()
    r.collector("--only", ",".join(names))
    base = r.out + "/notify"
    os.makedirs(base, exist_ok=True)
    own(base, "hermes", "estate", 0o2770)
    r.tg_post("/_test/mode", {"failing": True})
    write_as(base + "/qa-s1.json", json.dumps({"id": "qa-s1", "kind": "repair", "text": "QA repair notice that cannot be delivered",
                                              "at": utc(), "urgent": True}), mode=0o660)
    r.start_collector_ticker(60)
    r.start_sender_ticker(60)
    t_fail = time.time()
    say("fake Telegram switched to failing at %s; sender sweeps and collector run every minute" % utc(t_fail))
    demoted_at = None
    mode0 = r.mode()
    while time.time() - t_fail < 1500:
        m = r.mode()
        if m.get("demoted") or m.get("mode") not in ("active",):
            demoted_at = time.time()
            break
        time.sleep(15)
    m1 = r.mode()
    srecs = jl(r.control + "/sender.jsonl")
    fails = [x for x in srecs if x.get("error") and not x.get("accepted_at")]
    secs = (demoted_at - t_fail) if demoted_at else None
    first_fail = fails[0].get("at") if fails else None
    ok = bool(demoted_at) and m1.get("mode") == "propose-only" and 880 <= (secs or 0) <= 1080
    record("L10a a failing sender demotes the steward to propose-only (15 minutes of failure)", ok,
           "mode before=%s; after %.0f s of failure mode=%s demoted=%s updated_by=%s; failed send records=%d first at %s; last=%s" % (
               mode0.get("mode"), secs or -1, m1.get("mode"), json.dumps(m1.get("demoted"))[:240], m1.get("updated_by"), len(fails), first_fail,
               json.dumps(fails[-1])[:200] if fails else None))
    # recovery
    r.tg_post("/_test/mode", {"failing": False})
    t_ok = time.time()
    say("fake Telegram back at %s" % utc(t_ok))
    lifted_at = None
    while time.time() - t_ok < 600:
        m = r.mode()
        if m.get("mode") == "active" and not m.get("demoted"):
            lifted_at = time.time()
            break
        time.sleep(10)
    m2 = r.mode()
    sent = [x["text"] for x in r.tg_get("/_test/sent").get("sent", [])]
    srecs2 = jl(r.control + "/sender.jsonl")
    accepted = [x for x in srecs2 if x.get("accepted_at")]
    ok2 = bool(lifted_at) and bool(accepted) and any("cannot be delivered" in s for s in sent)
    record("L10b the sender recovers: the held notice is delivered and the demotion is lifted", ok2,
           "after the bot came back: notice delivered=%s (accepted records=%d); mode %s -> %s demoted=%s, lifted %.0f s after the bot returned; decisions=%s" % (
               any("cannot be delivered" in s for s in sent), len(accepted), m1.get("mode"), m2.get("mode"), m2.get("demoted"),
               (lifted_at - t_ok) if lifted_at else -1,
               json.dumps(jl(r.ledger + "/decisions.jsonl")[-2:])[:400]))
    r.stop_all()


# ------------------------------------------------------------------------------- alarm
def leg_alarm():
    r = Rig("b", 18102, 18202)
    r.build()
    r.start_tg()
    r.start_mock()
    names = r.collector("list").stdout.split()
    r.collector("--only", ",".join(names))
    home = r.root + "/home"
    hermes = home + "/.hermes"
    for d in ("scripts", "state", "logs"):
        os.makedirs("%s/%s" % (hermes, d), exist_ok=True)
    shutil.copy(PROG + "/outside-check/gateway-deadman.py", hermes + "/scripts/gateway-deadman.py")
    shutil.copy(SRC + "/outside-check/twin/alert-sink-stub.py", hermes + "/scripts/alert-sink.sh")
    cfg = {"estate_home": r.estate,
           "direct_on_cmd": [PY, PROG + "/collector/collector.py", "direct-mode", "on", "--reason", "{reason}"],
           "direct_off_cmd": [PY, PROG + "/collector/collector.py", "direct-mode", "off", "--reason", "{reason}"]}
    json.dump(cfg, open(hermes + "/scripts/outside-check.json", "w"), indent=1)
    sh(["chown", "-R", "hermes:hermes", home])
    os.chmod(hermes + "/scripts/alert-sink.sh", 0o755)
    sink = hermes + "/logs/alert-sink-stub.jsonl"
    oc_env = dict(r.collector_env(), HOME=home, PATH="/usr/local/bin:/usr/bin:/bin")
    # the gateway's own heartbeat (the dead-man's first job) is fed by a loop, so only the two new verdicts can fire
    feeder = r.root + "/gateway-feeder.py"
    write_as(feeder, "import datetime, json, os, time\n"
                     "while True:\n"
                     "    open(%r, 'w').write(json.dumps({'pid': os.getpid(), 'updated_at': datetime.datetime.now(datetime.timezone.utc).isoformat()}))\n"
                     "    time.sleep(30)\n" % (hermes + "/state/gateway.heartbeat"), mode=0o755)
    r.procs["feeder"] = spawn([PY, feeder], "hermes", {}, r.logs + "/feeder.out")
    lock = hermes + "/scripts/.gateway-deadman.lock"
    r.start_collector_ticker(60)
    # the launcher timer: an hourly/event-driven launcher tick every minute with an empty-steps steward run
    r.start_launcher_ticker(steps_prompt([], "Steward sweep (rig b)."), every=60)
    r.procs["oc"] = spawn([PY, SRC + "/qa/assembly/ticker.py", "--every", "300", "--timeout", "900", "--log", r.logs + "/oc-ticker.log", "--",
                           "flock", "-n", lock, PY, hermes + "/scripts/gateway-deadman.py"], "hermes", oc_env, r.logs + "/oc-ticker.out")

    def sink_calls():
        return [json.loads(l) for l in read_lines(sink)]

    def tag_calls(tag, close):
        return [c for c in sink_calls() if c.get("tag") == tag and bool(c.get("close")) == close]
    say("steady state: collector timer, launcher timer, outside check (cron every 300 s) running; warm-up 8 minutes, no alert expected")
    t_end = time.time() + 480
    while time.time() < t_end:
        time.sleep(30)
    hb_c = float(open(r.control + "/heartbeat-collector").read().strip())
    quiet_ok = not sink_calls()
    record("L0 steady state raises no alert", quiet_ok, "after 8 minutes: collector heartbeat age %.0f s, alert sink calls=%d, outside-check log tail: %s" % (
        time.time() - hb_c, len(sink_calls()), " | ".join(read_lines(hermes + "/logs/gateway-deadman.log")[-3:])))
    # ---- phase 1: kill the collector
    hb_before = float(open(r.control + "/heartbeat-collector").read().strip())
    t_kill = time.time()
    r.stop("collector", signal.SIGKILL)       # the ticker's own process group, so an in-flight collector run dies with it
    say("collector timer killed (SIGKILL) at %s; last heartbeat %s (%.0f s old)" % (utc(t_kill), utc(hb_before), t_kill - hb_before))
    t_alert = None
    while time.time() - t_kill < 720:
        c = tag_calls(OC_TAG_C, False)
        if c:
            t_alert = c[0]["at"]
            break
        time.sleep(5)
    d = (t_alert - t_kill) if t_alert else None
    record("L8 killing the collector raises the alert within 5 minutes", bool(t_alert) and d <= 300,
           "killed %s, last heartbeat %.0f s before; alert (tag %s, channel %s) at %s = %.0f s after the kill (%.0f s of silence); title=%r" % (
               utc(t_kill), t_kill - hb_before, OC_TAG_C, tag_calls(OC_TAG_C, False)[0]["channel"] if t_alert else None,
               utc(t_alert) if t_alert else None, d if d is not None else -1, (t_alert - hb_before) if t_alert else -1,
               tag_calls(OC_TAG_C, False)[0]["title"] if t_alert else None))
    # recovery of the collector
    r.start_collector_ticker(60)
    t_back = time.time()
    cleared = None
    while time.time() - t_back < 700:
        if tag_calls(OC_TAG_C, True):
            cleared = tag_calls(OC_TAG_C, True)[0]["at"]
            break
        time.sleep(5)
    record("L8b the collector alert clears when the collector is back", bool(cleared),
           "restarted %s; clear call at %s (%.0f s later)" % (utc(t_back), utc(cleared) if cleared else None, (cleared - t_back) if cleared else -1))
    # ---- phase 2: kill the steward timer while an event waits
    r.stop("launcher", signal.SIGKILL)        # the ticker's own process group (a tick in flight dies with it)
    hb_s = int(float(open(r.control + "/heartbeat-steward").read().strip()))
    card = r.plant("software-co", "QA missed runs: a block that waits for the steward")
    r.kanban("block", card, "passing fault", "--kind", "transient", board="software-co")
    t_kill2 = time.time()
    say("steward timer (launcher loop) killed at %s; steward heartbeat last written %s; a block event is created now" % (utc(t_kill2), utc(hb_s)))
    t_wait = None
    t_alert2 = None
    while time.time() - t_kill2 < 3600:
        ev = [e for e in r.events() if e.get("card") == card]
        if ev and t_wait is None:
            t_wait = calendar_ts(ev[0]["at"])
            say("event waiting since %s" % utc(t_wait))
        c = tag_calls(OC_TAG_S, False)
        if c:
            t_alert2 = c[0]["at"]
            break
        if int(time.time() - t_kill2) % 600 < 30:
            say("waiting for the missed-runs alert: %.0f s since the kill" % (time.time() - t_kill2))
            time.sleep(30)
        time.sleep(10)
    d2 = (t_alert2 - t_wait) if (t_alert2 and t_wait) else None
    runs = r.launcher_runs()
    record("L11 killing the steward timer raises the alert after 2 missed runs (real 1200 s slot)", bool(t_alert2) and d2 is not None and 2400 - 60 <= d2 <= 2400 + 330,
           "launcher killed %s, first waiting event %s; alert (tag %s) at %s = %.0f s after the event (2 slots = 2400 s); direct-mode flag present=%s; alert body=%r; "
           "steward runs recorded since the kill=%d" % (
               utc(t_kill2), utc(t_wait) if t_wait else None, OC_TAG_S, utc(t_alert2) if t_alert2 else None, d2 if d2 is not None else -1,
               os.path.exists(r.control + "/direct-flag.json"), tag_calls(OC_TAG_S, False)[0]["body"][:300] if t_alert2 else None,
               len([x for x in runs if x.get("started_at") and calendar_ts(x["started_at"]) > t_kill2])))
    # recovery of the steward
    r.start_launcher_ticker(steps_prompt([], "Steward sweep (rig b, back)."), every=60)
    t_back2 = time.time()
    cleared2 = None
    while time.time() - t_back2 < 900:
        if tag_calls(OC_TAG_S, True):
            cleared2 = tag_calls(OC_TAG_S, True)[0]["at"]
            break
        time.sleep(5)
    record("L11b the steward alert clears when the steward runs again", bool(cleared2),
           "launcher timer restarted %s; clear call at %s (%.0f s later); direct-mode flag present now=%s" % (
               utc(t_back2), utc(cleared2) if cleared2 else None, (cleared2 - t_back2) if cleared2 else -1, os.path.exists(r.control + "/direct-flag.json")))
    say("outside-check log:\n" + "\n".join(read_lines(hermes + "/logs/gateway-deadman.log")[-12:]))
    r.stop_all()


def main():
    which = sys.argv[1]
    say("QA assembled long leg %s; %s" % (which, image_receipt()))
    fn = {"idle": leg_idle, "hung": leg_hung, "hungnext": leg_hungnext, "sender": leg_sender, "alarm": leg_alarm}[which]
    try:
        fn()
    except Exception as exc:
        import traceback
        traceback.print_exc()
        record("leg %s" % which, False, "harness exception: %r" % exc)
    print("SUMMARY " + json.dumps([(x["line"][:50], x["result"]) for x in RESULTS]))
    return 0 if all(x["result"] == "PASS" for x in RESULTS) else 1


if __name__ == "__main__":
    sys.exit(main())
