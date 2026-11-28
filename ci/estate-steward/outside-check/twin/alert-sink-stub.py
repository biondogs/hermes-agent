#!/usr/bin/env python3
"""Stand-in for ~/.hermes/scripts/alert-sink.sh on the twin and in the tests
(installed there under that name).

It takes the same arguments as the real sink, sends nothing anywhere, and
appends one JSON line per call to ~/.hermes/logs/alert-sink-stub.jsonl:
{"at", "tag", "title", "body", "channel", "close", "close_body", "argv"}.
Like the real sink it always exits 0.
"""
import json
import os
import sys
import time

argv = sys.argv[1:]
rec = {"at": time.time(), "tag": "", "title": "", "body": "", "channel": "both",
       "close": False, "close_body": "", "argv": argv}
names = {"--tag": "tag", "--title": "title", "--body": "body", "--channel": "channel",
         "--close-body": "close_body"}
i = 0
while i < len(argv):
    if argv[i] in names and i + 1 < len(argv):
        rec[names[argv[i]]] = argv[i + 1]
        i += 2
    elif argv[i] == "--close":
        rec["close"] = True
        i += 1
    else:
        i += 1
out = os.path.join(os.path.expanduser("~/.hermes"), "logs", "alert-sink-stub.jsonl")
try:
    os.makedirs(os.path.dirname(out), exist_ok=True)
    with open(out, "a") as fh:
        fh.write(json.dumps(rec) + "\n")
except OSError:
    pass
sys.exit(0)
