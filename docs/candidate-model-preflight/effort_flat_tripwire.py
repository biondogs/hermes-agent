#!/usr/bin/env python3
"""Candidate-model pre-flight check (c): the effort-flat tripwire.

If completion-token p50 stays within BAND (default 20%) across reasoning-effort
levels, the effort setting is not reaching the model (missing reasoning parser,
wrong request field, chat template ignoring it). Stop the run before scoring it.

Input: one JSONL file per effort level, given as LEVEL=PATH. Each row needs
OpenAI-style usage: {"usage": {"completion_tokens": N,
"completion_tokens_details": {"reasoning_tokens": M}}}. Rows with an "error"
or no usage are skipped and counted. --kind filters on a row's "kind" field.

Verdicts (exit code):
  PASS (0)  p50 spread across levels exceeds the band, and some level above the
            lowest reports reasoning tokens
  TRIP (3)  p50 spread is within the band  -> effort is not reaching the model
  TRIP (3)  reasoning_tokens is 0 or absent on every row of every level
            -> reasoning is not being separated; check the reasoning parser
  usage error (2)

Run it on the first smoke (5-10 rows per level is enough), before any full run.
"""
import argparse
import json
import statistics
import sys


def load(path, kind):
    ct, rt, skipped = [], [], 0
    with open(path) as fh:
        for line in fh:
            line = line.strip()
            if not line:
                continue
            row = json.loads(line)
            if kind and row.get("kind") != kind:
                continue
            usage = row.get("usage") or {}
            if row.get("error") or usage.get("completion_tokens") is None:
                skipped += 1
                continue
            ct.append(usage["completion_tokens"])
            det = usage.get("completion_tokens_details") or {}
            rt.append(det.get("reasoning_tokens") or 0)
    return ct, rt, skipped


def main():
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("levels", nargs="+", metavar="LEVEL=PATH",
                    help="effort level and its JSONL file, lowest effort first")
    ap.add_argument("--band", type=float, default=0.20,
                    help="flat band as a fraction (default 0.20 = 20%%)")
    ap.add_argument("--kind", default=None,
                    help="only rows whose 'kind' field equals this")
    a = ap.parse_args()

    if len(a.levels) < 2:
        print("need at least two effort levels", file=sys.stderr)
        return 2
    rows = []
    for spec in a.levels:
        if "=" not in spec:
            print(f"bad argument {spec!r}: want LEVEL=PATH", file=sys.stderr)
            return 2
        level, path = spec.split("=", 1)
        ct, rt, skipped = load(path, a.kind)
        if not ct:
            print(f"{level}: no usable rows in {path}", file=sys.stderr)
            return 2
        rows.append((level, len(ct), skipped, statistics.median(ct),
                     statistics.median(rt), sum(1 for x in rt if x > 0)))

    print(f"{'level':<10} {'rows':>5} {'skipped':>7} {'ctok_p50':>9} {'rtok_p50':>9} {'rows_w_reasoning':>16}")
    for level, n, sk, cp50, rp50, rpos in rows:
        print(f"{level:<10} {n:>5} {sk:>7} {cp50:>9.0f} {rp50:>9.0f} {rpos:>16}")

    p50s = [r[3] for r in rows]
    lo, hi = min(p50s), max(p50s)
    spread = (hi - lo) / lo if lo > 0 else float("inf")
    any_reasoning = any(r[5] > 0 for r in rows)
    print(f"completion-token p50 spread: {spread:.1%} (band {a.band:.0%})")

    verdict, reasons = "PASS", []
    if spread <= a.band:
        verdict = "TRIP"
        reasons.append("completion-token p50 is flat across effort levels: "
                       "the effort setting is not reaching the model")
    if not any_reasoning:
        verdict = "TRIP"
        reasons.append("reasoning_tokens is 0 or absent on every row: reasoning "
                       "is not being separated (check --reasoning-parser)")
    print(f"VERDICT: {verdict}")
    for r in reasons:
        print(f"  - {r}")
    if verdict == "TRIP":
        print("  -> stop: do not score this run; fix the serve or request first")
        return 3
    return 0


if __name__ == "__main__":
    sys.exit(main())
