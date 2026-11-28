#!/usr/bin/env python3
"""Collect the receipts of card t_c2870d63 into qa/assembly/receipts and write REPORT.md (host side).
    python3 make_report.py [--final-bypass /tmp/qa-bypass/out-final5] ...
Reads the hjob logs named below (raw output kept verbatim in receipts/), pulls the RESULT lines, and renders the
ladder table. The verdict text itself is written by hand into the card; this file is the receipt index."""
import glob
import json
import os
import re
import shutil
import subprocess
import sys

WT = "/local/projects/software-co/.worktrees/t_c2870d63"
REC = WT + "/ci/estate-steward/qa/assembly/receipts"
HJ = os.path.expanduser("~/.hermes/hjobs/t_c2870d63")
os.makedirs(REC, exist_ok=True)
LOGS = ["bp-final5", "bp-probes2", "L-quick2", "L-gw2", "L-rollback2", "L-hung", "L-hungnext", "L2-idle", "L2-sender", "L2-alarm",
        "make-eval", "eval-rulings4", "suites-unit", "suites-light", "suites-runner", "suites-unit2", "exp-gw", "inst-profile", "inst-profile2"]
rows = []
for name in LOGS:
    src = os.path.join(HJ, name, "log")
    if not os.path.exists(src):
        continue
    dst = os.path.join(REC, "hjob-%s.log" % name)
    shutil.copy(src, dst)
    for l in open(src, errors="replace"):
        if l.startswith("RESULT"):
            rows.append((name, l.rstrip("\n")))
for pat in ("/tmp/qa-bypass/out-final5/results.jsonl", "/tmp/qa-bypass/out-final/probes.json"):
    out = subprocess.run(["docker", "exec", "hermes-estate-twin", "cat", pat], capture_output=True, text=True).stdout
    open(os.path.join(REC, "bypass-" + os.path.basename(pat)), "w").write(out)
tbl = subprocess.run([sys.executable, WT + "/ci/estate-steward/qa/assembly/report_bypass.py", REC + "/bypass-results.jsonl", REC + "/bypass-probes.json"],
                     capture_output=True, text=True).stdout
open(REC + "/bypass-table.md", "w").write(tbl)
sha = subprocess.run(["sha256sum"] + sorted(glob.glob(REC + "/*")), capture_output=True, text=True).stdout
lines = ["# QA report: ESTATE-REWORK M1a on the assembled steward (card t_c2870d63)", "",
         "Leg results (PASS/FAIL as printed by the harness; the full line with the evidence is in the hjob log named first):", ""]
for name, l in rows:
    m = re.match(r"RESULT (PASS|FAIL) (.*?) :: (.*)", l)
    if m:
        lines.append("- **%s** %s  [%s]\n  %s" % (m.group(1), m.group(2), name, m.group(3)[:700]))
lines += ["", "Bypass table: see bypass-table.md. Receipt hashes:", "", "```", sha, "```"]
open(REC + "/REPORT-index.md", "w").write("\n".join(lines))
print("wrote", REC + "/REPORT-index.md", "rows", len(rows))
