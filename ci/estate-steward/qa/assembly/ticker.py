#!/usr/bin/env python3
"""A twin stand-in for an operating-system timer: run a command every N seconds, forever, until it is
killed (the twin container has no init). Killing this process is "switching the timer off".
    ticker.py --every 60 --log FILE -- CMD ARGS...
Card t_c2870d63 (QA). Standard library only."""
import argparse
import subprocess
import sys
import time

ap = argparse.ArgumentParser()
ap.add_argument("--every", type=float, default=60)
ap.add_argument("--log", required=True)
ap.add_argument("--timeout", type=float, default=3600)
ap.add_argument("cmd", nargs=argparse.REMAINDER)
a = ap.parse_args()
cmd = a.cmd[1:] if a.cmd and a.cmd[0] == "--" else a.cmd
while True:
    t0 = time.monotonic()
    with open(a.log, "a") as fh:
        fh.write("%s tick start\n" % time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()))
        fh.flush()
        try:
            p = subprocess.run(cmd, stdout=fh, stderr=subprocess.STDOUT, timeout=a.timeout)
            fh.write("%s tick exit=%s\n" % (time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), p.returncode))
        except subprocess.TimeoutExpired:
            fh.write("%s tick timeout\n" % time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()))
    time.sleep(max(1.0, a.every - (time.monotonic() - t0)))
