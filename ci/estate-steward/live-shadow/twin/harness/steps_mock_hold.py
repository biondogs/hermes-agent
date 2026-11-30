#!/usr/bin/env python3
"""steps_mock.py of the runner part (unchanged, imported) plus one optional per-step key:
    {"tool": ..., "args": {...}, "hold_s": N}   the mock holds that model turn N seconds before issuing the call.
Used to keep a steward run in flight deterministically (a twin gateway restart during a run, a hung
run). Card t_c2870d63 (QA). Standard library only."""
import importlib.util
import os
import sys
import time

SRC = os.environ.get("QA_SRC", "/opt/qa-asm/src")
spec = importlib.util.spec_from_file_location("steps_mock", SRC + "/runner/tests/twin/steps_mock.py")
sm = importlib.util.module_from_spec(spec)
spec.loader.exec_module(sm)
_orig = sm.plan
_held = set()


def plan(messages):
    steps = None
    for m in messages:
        if m.get("role") == "user":
            found = sm.STEPS_RE.search(sm.text_of(m.get("content")))
            if found:
                try:
                    steps = sm.json.loads(found.group(1))
                except ValueError:
                    steps = None
    if steps:
        done = sum(1 for m in messages if m.get("role") == "assistant" and m.get("tool_calls"))
        if done < len(steps) and steps[done].get("hold_s"):
            sm.log("HOLD step=%d for %ss" % (done, steps[done]["hold_s"]))
            time.sleep(float(steps[done]["hold_s"]))
            sm.log("HOLD end step=%d" % done)
    return _orig(messages)


sm.plan = plan
sys.exit(sm.main())
