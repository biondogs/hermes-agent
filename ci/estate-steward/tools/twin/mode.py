#!/usr/bin/env python3
"""Write the rig's control/mode.json. Run inside the twin container as the rig user."""
import json
import os
import sys

what = sys.argv[1]
base = {"mode": "active", "shadow": False, "paused": False, "demoted": None,
        "updated_by": "twin-rig", "updated_at": "1970-01-01T00:00:00Z"}
if what == "remove":
    os.remove(os.path.join(os.environ["STEWARD_ESTATE"], "steward", "control", "mode.json"))
    print("mode.json removed")
    raise SystemExit(0)
if what == "read-only":
    base["mode"] = "read-only"
elif what == "propose-only":
    base["mode"] = "propose-only"
elif what == "shadow":
    base["shadow"] = True
elif what != "active":
    raise SystemExit("unknown mode: " + what)
base["updated_at"] = __import__("datetime").datetime.utcnow().strftime("%Y-%m-%dT%H:%M:%SZ")
path = os.path.join(os.environ["STEWARD_ESTATE"], "steward", "control", "mode.json")
with open(path, "w") as fh:
    fh.write(json.dumps(base))
print("mode.json set: " + json.dumps(base))
