#!/usr/bin/env python3
"""Re-make gateway-deadman.diff: diff -u of the live dead-man and the delivered
file, with the live file's sha256 in the header. Reads the live file, writes only
the diff in this part. Run from the part directory: python3 make_diff.py"""
import hashlib
import os
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
LIVE = os.path.expanduser("~/.hermes/scripts/gateway-deadman.py")
BASE = os.path.join(HERE, "baseline", "gateway-deadman.live.py")
NEW = os.path.join(HERE, "gateway-deadman.py")


def sha(path):
    with open(path, "rb") as fh:
        return hashlib.sha256(fh.read()).hexdigest()


def main():
    live = LIVE if os.path.exists(LIVE) else BASE
    if sha(live) != sha(BASE):
        print("the live file (%s) is not the baseline (%s): re-read it first"
              % (sha(live), sha(BASE)), file=sys.stderr)
        return 1
    out = subprocess.run(["diff", "-u", live, NEW], capture_output=True, text=True).stdout
    lines = out.splitlines(keepends=True)
    lines[0] = "--- live: ~/.hermes/scripts/gateway-deadman.py sha256 %s\n" % sha(live)
    lines[1] = "+++ delivered: ci/estate-steward/outside-check/gateway-deadman.py\n"
    with open(os.path.join(HERE, "gateway-deadman.diff"), "w") as fh:
        fh.writelines(lines)
    body = lines[2:]
    print("hunks=%d added=%d removed=%d delivered sha256 %s" % (
        sum(1 for l in body if l.startswith("@@")),
        sum(1 for l in body if l.startswith("+")),
        sum(1 for l in body if l.startswith("-")), sha(NEW)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
