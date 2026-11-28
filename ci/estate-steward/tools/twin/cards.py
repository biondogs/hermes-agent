#!/usr/bin/env python3
"""Write the rig's ids file and the event queue. Run inside the twin as the rig user:
   STEWARD_ESTATE=... STEWARD_RIG_IDS=... python3 cards.py <test-board> <test-card> <prod-card> <job-id>
"""
import json
import os
import sys

board, test, prod, job = sys.argv[1:5]
ids = {"TESTBOARD": board, "TESTCARD": test, "PRODCARD": prod, "JOBID": job}
with open(os.environ["STEWARD_RIG_IDS"], "w") as fh:
    json.dump(ids, fh)
events = [
    {"id": "ev-test", "type": "new-block", "board": board, "card": test, "label": "normal",
     "at": "2026-11-27T00:00:00Z"},
    {"id": "ev-prod", "type": "new-block", "board": "software-co", "card": prod, "label": "production",
     "at": "2026-11-27T00:00:00Z"},
    {"id": "ev-job", "type": "job-failed", "board": None, "card": None, "label": "normal",
     "at": "2026-11-27T00:00:00Z"},
]
path = os.path.join(os.environ["STEWARD_ESTATE"], "steward", "control", "events.jsonl")
with open(path, "w") as fh:
    for event in events:
        fh.write(json.dumps(event) + "\n")
print("ids:", ids)
print("events:", path)
