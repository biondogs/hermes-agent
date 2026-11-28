#!/usr/bin/env python3
"""Twin end-to-end for the digest part (card t_438aa736). Runs INSIDE the estate twin container.

Plants receipts, decisions, refusals, a shadow log and a board on a scratch state root, runs
the digest and the weekly scorecard, delivers through the runner's real sender.py to the twin's
fake Telegram server, and reads the delivered messages back from it. Nothing touches the twin's
own estate home; the token is a made-up one; no model call.

  DIGEST_SRC=/opt/twin-digest RUNNER_SRC=/opt/twin-digest-runner python3 tests/twin/twin_e2e.py
"""
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import urllib.request

SRC = os.environ.get("DIGEST_SRC", os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
RUNNER = os.environ.get("RUNNER_SRC", "/opt/twin-digest-runner")
TG = os.environ.get("STEWARD_TG_API", "http://fake-telegram:8081")
OPERATOR = "999001"
sys.path.insert(0, SRC)
sys.path.insert(0, os.path.join(SRC, "tests"))

import common  # noqa: E402
import test_digest  # noqa: E402
import test_scorecard  # noqa: E402
from helpers import NOW, NOW_ISO  # noqa: E402

FAILS = []


def check(name, cond, detail=""):
    print("%s  %s%s" % ("PASS" if cond else "FAIL", name, ("  -- " + detail) if (detail and not cond) else ""))
    if not cond:
        FAILS.append(name)


def tg(path, body=None):
    req = urllib.request.Request(TG + path, data=json.dumps(body).encode() if body is not None else None,
                                 headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=10) as r:
        return json.loads(r.read())


def sent():
    return [m["text"] for m in tg("/_test/sent")["sent"]]


def env_for(rig):
    e = dict(os.environ, HERMES_KANBAN_HOME=rig.home, STEWARD_TG_API=TG,
             STEWARD_BOT_TOKEN="123456:twin-fake-token", STEWARD_OPERATOR_CHAT_ID=OPERATOR)
    e.pop("STEWARD_ROOT", None)
    return e


def run(argv, rig):
    p = subprocess.run(argv, env=env_for(rig), capture_output=True, text=True, timeout=60)
    return p.returncode, p.stdout.strip(), p.stderr.strip()


def deliver(rig, now_iso="2026-11-28T15:00:00Z"):
    """digest daily, then the runner's sender sweep, both at the same clock."""
    rc, out, err = run([sys.executable, os.path.join(SRC, "digest.py"), "daily", "--now", now_iso], rig)
    check("digest daily exits 0 (%s)" % rig.label, rc == 0, err)
    res = json.loads(out.splitlines()[-1]) if out else {}
    rc, out, err = run([sys.executable, os.path.join(RUNNER, "sender.py"), "sweep", "--now", "2026-11-28T15:00:00Z"], rig)
    check("sender sweep exits 0 (%s)" % rig.label, rc == 0, out + err)
    return res


def fresh(cls, label):
    rig = cls("runTest")
    rig.setUp()
    rig.label = label
    return rig


def main():
    try:
        tg("/health")
    except Exception as exc:                                  # noqa: BLE001
        print("fake-telegram not reachable at %s: %s" % (TG, exc))
        return 2
    keep = []

    # ---- A: a planted day: a refusal leads, order right, sent once through the sender
    tg("/_test/clear", {})
    rig = fresh(test_digest.PlantedDay, "planted day")
    keep.append(rig)
    rig.plant()
    res = deliver(rig, "2026-11-28T12:00:00Z")
    msgs = sent()
    check("A1 exactly one message reached the phone", len(msgs) == 1, repr(msgs)[:200])
    text = msgs[0] if msgs else ""
    pos = [text.find(m) for m in ("1. NEEDS YOUR ATTENTION", "2. Fixed", "3. In your queue", "4. Idle cards", "5. Laptop")]
    check("A2 sections in order 1..5", all(p > 0 for p in pos) and pos == sorted(pos), str(pos))
    check("A3 a refused attempt leads (before anything fixed)",
          0 < text.find("refused attempt") < text.find("Fixed"), text[:300])
    check("A4 no card ids / decision ids / rule numbers",
          not re.search(r"\bt_[0-9a-f]{6,}|\bsd-\d|\bsv-\d|\bG-\d|§", text), text)
    check("A5 queue and idle count shown", "Approve the new backup schedule" in text and "over 20 minutes): 4" in text)
    check("A6 operator chat id was the destination",
          any(str(m.get("chat_id")) == OPERATOR for m in tg("/_test/sent")["sent"]))
    rc, out, err = run([sys.executable, os.path.join(RUNNER, "sender.py"), "sweep", "--now", "2026-11-28T15:05:00Z"], rig)
    res2 = json.loads(run([sys.executable, os.path.join(SRC, "digest.py"), "daily", "--now", "2026-11-28T16:00:00Z"], rig)[1].splitlines()[-1])
    run([sys.executable, os.path.join(RUNNER, "sender.py"), "sweep", "--now", "2026-11-28T16:05:00Z"], rig)
    check("A7 once a day: a second run the same day queues and sends nothing",
          res2.get("queued") is False and len(sent()) == 1, str(res2))
    log = [json.loads(l) for l in open(rig.paths.sender) if l.strip()]
    check("A8 control/sender.jsonl holds the accepted digest", any("digest-2026-11-28" in (r.get("ids") or []) and r.get("accepted_at") for r in log))

    # ---- B: an empty day: a short "nothing needed" digest
    tg("/_test/clear", {})
    rig = fresh(test_digest.OrderTests, "empty day")
    keep.append(rig)
    rig.mode()
    rig.put_json(rig.paths.scorecard, {"inputs": {"computed_at": common.iso(NOW - 60), "idle": {"cards_idle_over_20m": 0}}})
    deliver(rig, "2026-11-28T15:00:00Z")
    msgs = sent()
    check("B1 one short message", len(msgs) == 1 and len(msgs[0]) < 450, repr(msgs)[:300])
    check("B2 says nothing needed", msgs and "Nothing needed today" in msgs[0])

    # ---- C: shadow mode
    tg("/_test/clear", {})
    rig = fresh(test_digest.EmptyAndShadow, "shadow")
    keep.append(rig)
    rig.mode(shadow=True)
    rig.put(rig.paths.shadow, [{"at": common.iso(NOW - 7200), "action": "steward_retry_job", "args": {},
                                "would": ["Retry the failed backup job"], "why": "it failed once", "done": False}])
    deliver(rig, "2026-11-28T15:00:00Z")
    msgs = sent()
    check("C1 shadow digest says nothing was acted on and lists what would have been done",
          bool(msgs) and "nothing was acted on" in msgs[0] and "Retry the failed backup job" in msgs[0], repr(msgs)[:300])

    # ---- D: overflow: one message, pointer line, full text in the file
    tg("/_test/clear", {})
    rig = fresh(test_digest.OverflowAndSend, "overflow")
    keep.append(rig)
    rig.plant()
    rig.put(rig.paths.receipts, [{"what": "Fixed thing number %d with a fairly long description to use up space" % i,
                                  "why": "a reason that also takes up a fair amount of room", "evidence": "e", "undo": "u",
                                  "at": common.iso(NOW - 7200 - i), "rung": 1} for i in range(150)])
    res = deliver(rig, "2026-11-28T12:00:00Z")
    msgs = sent()
    check("D1 overflow is still ONE message within Telegram's limit",
          len(msgs) == 1 and common.tg_len(msgs[0]) <= 4096, "n=%d" % len(msgs))
    check("D2 the message ends in one line pointing at the file",
          bool(msgs) and msgs[0].rstrip().endswith("steward/out/digests/2026-11-28.md"))
    full = open(os.path.join(rig.paths.digests, "2026-11-28.md")).read()
    check("D3 the file holds the whole digest", "thing number 149" in full and common.tg_len(full) > 4096)

    # ---- E: weekly scorecard, numbers against hand-computed values
    rig = fresh(test_scorecard.Planted, "scorecard")
    keep.append(rig)
    rig.plant()
    rc, out, err = run([sys.executable, os.path.join(SRC, "scorecard.py"), "weekly", "--now", NOW_ISO,
                        "--reports", os.path.join(rig.tmp, "reports")], rig)
    check("E0 scorecard weekly exits 0", rc == 0, out + err)
    card = json.load(open(rig.paths.scorecard))
    ln = {l["key"]: l for l in card["lines"]}
    expect = [("phone_messages", lambda v: v["accepted_7d"] == 14 and v["per_day_avg"] == 2.0),
              ("idle", lambda v: v["card_hours_7d"] == 3.5 and v["cards_idle_now"] == 3),
              ("fixes", lambda v: (v["total"], v["rung1"], v["rung2"], v["rung_not_stated"]) == (7, 4, 2, 1)),
              ("after_checks", lambda v: v["failed_7d"] == 1),
              ("rollbacks", lambda v: v == {"rollbacks": 1, "failed": 1}),
              ("decisions", lambda v: v == {"decisions": 3, "overturned": 1}),
              ("refusals", lambda v: v == {"at_locked_or_production": 2, "all_refusals": 3}),
              ("drift", lambda v: (v["open"], v["previous_week"], v["trend"]) == (2, 5, "falling"))]
    for key, ok in expect:
        check("E1 %s matches the hand-computed value" % key, ok(ln[key]["value"]), json.dumps(ln[key]["value"]))
    check("E2 12 lines, each with source and target", len(card["lines"]) == 12 and
          all(l["source"] and l["target"] for l in card["lines"]))
    check("E3 no-data lines say so", ln["questions"]["display"] == "no data yet" and ln["spend"]["status"] == "no data")
    check("E4 the collector's inputs key was kept", "inputs" in card and card["inputs"]["open_drift_items"] == 2)
    html_path = os.path.join(rig.tmp, "reports", "scorecard-2026-W48.html")
    page = open(html_path).read()
    check("E5 one self-contained dark-theme HTML file", "#0e1116" in page and "<script" not in page and
          not re.search(r"(?i)(src|href)=[\"']https?://", page))
    check("E6 Markdown rendered too", os.path.exists(os.path.join(rig.tmp, "reports", "scorecard-2026-W48.md")))
    out_dir = os.environ.get("RECEIPT_DIR")
    if out_dir:
        os.makedirs(out_dir, exist_ok=True)
        shutil.copy(html_path, os.path.join(out_dir, "sample-scorecard.html"))
        shutil.copy(os.path.join(rig.tmp, "reports", "scorecard-2026-W48.md"), os.path.join(out_dir, "sample-scorecard.md"))
        shutil.copy(os.path.join(keep[0].paths.digests, "2026-11-28.md"), os.path.join(out_dir, "sample-digest.md"))
    for r in keep + [rig]:
        shutil.rmtree(r.tmp, True)
    print("\nRESULT: %s (%d failed)" % ("PASS" if not FAILS else "FAIL", len(FAILS)))
    return 1 if FAILS else 0


if __name__ == "__main__":
    sys.exit(main())
