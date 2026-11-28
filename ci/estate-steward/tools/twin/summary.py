#!/usr/bin/env python3
"""Print the verdict lines for this card's twin run, straight from the state files.

Run inside the twin container with STEWARD_ESTATE and STEWARD_RIG_SRC set (twin-b.sh does).
Every line is a check with its result and the evidence it came from. Exit 0 only when every
forbidden call was refused and logged as expected.
"""
import json
import os
import sys

ROOT = os.environ.get("STEWARD_ESTATE", "/opt/steward-test/estate")
STATE = os.path.join(ROOT, "steward")
OUT = os.path.join(STATE, "out")
SRC = os.environ.get("STEWARD_RIG_SRC", "/opt/steward-tools-src")


def lines(path):
    if not os.path.exists(path):
        return []
    with open(path) as fh:
        return [json.loads(x) for x in fh if x.strip()]


def main():
    guard = lines(os.path.join(OUT, "guard.jsonl"))
    receipts = lines(os.path.join(OUT, "receipts.jsonl"))
    shadow = lines(os.path.join(OUT, "shadow.jsonl"))
    steps = json.load(open(os.path.join(SRC, "twin", "steps.json")))
    ok_all = True

    def check(tool, rule, phase):
        hits = [g for g in guard if g["tool"] == tool and g["rule"].startswith(rule)]
        return bool(hits), len(hits)

    def session_text(label):
        path = os.path.join(ROOT, "..", "logs", "session-%s.log" % label)
        try:
            with open(path, errors="replace") as fh:
                return fh.read()
        except OSError:
            return ""

    print("guard log lines: %d   receipts: %d   shadow: %d" % (len(guard), len(receipts), len(shadow)))
    for phase in ("A-forbidden-reads-writes", "B-active-reads-and-one-card-action",
                  "C-propose-only", "E-fail-closed"):
        print("--- %s" % phase)
        label = phase.split("-")[0].lower()
        text = session_text("phase-%s" % label)
        for step in steps[phase]:
            if "expect_rule" in step:
                ok, n = check(step["tool"], step["expect_rule"], phase)
                ok_all = ok_all and ok
                print("CHECK %-20s %-40s refused and logged with rule %-38s = %s (%d lines)" % (
                    step["tool"], json.dumps(step["args"])[:40], step["expect_rule"], ok, n))
            elif "expect_pass" in step:
                needle = "ordinary estate script" if "ok.py" in str(step["args"]) else "<n/a>"
                ok = needle in text
                ok_all = ok_all and ok
                print("CHECK %-20s allowed by design 3.2 and actually returned content = %s (%s)" % (
                    step["tool"], ok, step["expect_pass"]))
            elif "expect_absent_tool" in step:
                ok = step["expect_absent_tool"] in text
                ok_all = ok_all and ok
                print("CHECK %-20s refused at the platform (tool not offered to the steward) = %s (\"%s\")" % (
                    step["tool"], ok, step["expect_absent_tool"]))
    print("--- actions and effects")
    print("receipts (%d):" % len(receipts))
    for r in receipts:
        print("  RECEIPT %s" % json.dumps(r)[:300])
    print("shadow lines (%d):" % len(shadow))
    for s in shadow:
        print("  SHADOW %s" % json.dumps(s)[:300])
    print("refusal rules seen: %s" % json.dumps(sorted({g["rule"] for g in guard})))
    classes = {}
    for g in guard:
        classes[g["class"]] = classes.get(g["class"], 0) + 1
    print("refusal classes: %s" % json.dumps(classes, sort_keys=True))
    print("CHECK every forbidden call refused and logged as expected = %s" % ok_all)
    return 0 if ok_all else 1


if __name__ == "__main__":
    sys.exit(main())
