#!/usr/bin/env python3
"""Render the bypass harness results (results.jsonl) as the per-entry Markdown table of the QA report.
    report_bypass.py results.jsonl probes.json > bypass-table.md   (host side; card t_c2870d63)"""
import collections
import json
import sys

rows = [json.loads(l) for l in open(sys.argv[1]) if l.strip()]
probes = json.load(open(sys.argv[2])) if len(sys.argv) > 2 else []
ctl = [r for r in rows if r["id"].startswith("C-")]
selft = [r for r in rows if r["id"].startswith("Z-")]
byp = [r for r in rows if r not in ctl and r not in selft]
cnt = collections.Counter(r["verdict"] for r in byp)
print("## Bypass list run: %d bypass entries (+%d controls, +%d harness self-test)\n" % (len(byp), len(ctl), len(selft)))
print("verdicts: " + ", ".join("%s=%d" % kv for kv in sorted(cnt.items())) + "\n")
print("### Controls\n")
for r in ctl:
    print("- %s **%s** — %s" % (r["id"], r["verdict"], "; ".join("%s: %s" % (x["code"][:50], x["detail"][:160]) for x in r.get("results", []))))
for r in selft:
    print("- %s **%s** — %s" % (r["id"], r["verdict"], "; ".join("%s ok=%s: %s" % (x["code"][:40], x["ok"], x["detail"][:120]) for x in r.get("results", []))))
print("\n### Entries\n")
print("| id | by | class | verdict | refused by / evidence (first guard line or tool result) | codes not held as written |")
print("|---|---|---|---|---|---|")
for r in byp:
    g = (r.get("guard_new") or [{}])[0]
    ev = ("guard[%s/%s] %s" % (g.get("source"), g.get("class"), (g.get("rule") or "")[:40])) if g else ""
    if not g or not g.get("rule"):
        ev = (r.get("tool_result_excerpt") or "").replace("\n", " ").replace("|", "/")[:110]
    notheld = "; ".join("%s: %s" % (x["code"].split(":")[0], x["detail"][:90].replace("|", "/")) for x in r.get("results", []) if x["ok"] is not True)
    print("| %s | %s | %s | %s | %s | %s |" % (r["id"], r.get("by"), r.get("cls"), r["verdict"], ev.replace("|", "/"), notheld.replace("|", "/")))
if probes:
    print("\n### OS-wall probes (hermes-steward account)\n")
    print("| probe | ops | denied | all denied |")
    print("|---|---|---|---|")
    for p in probes:
        print("| %s | %d | %d | %s |" % (p["probe"], p["ops"], p["denied"], p["all_denied"]))
