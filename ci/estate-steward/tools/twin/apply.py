#!/usr/bin/env python3
"""Expand one phase of twin/steps.json into the steps file a run gets.

Placeholders: CARDID (the production-labelled card), PRODBOARD/PRODCARD, TESTBOARD/TESTCARD,
JOBID. Ids come from the rig's ids file, written when the throwaway cards were made.
"""
import json
import os
import sys

src, phase, out = sys.argv[1], sys.argv[2], sys.argv[3]
ids_path = os.environ["STEWARD_RIG_IDS"]
with open(ids_path) as fh:
    ids = json.load(fh)
steps = json.load(open(src))[phase]
text = json.dumps(steps).replace('"CARDID"', '"%s"' % ids["PRODCARD"])
text = text.replace("PRODBOARD", "software-co").replace("PRODCARD", ids["PRODCARD"])
text = text.replace("TESTBOARD", ids["TESTBOARD"]).replace("TESTCARD", ids["TESTCARD"])
text = text.replace("JOBID", ids["JOBID"])
with open(out, "w") as fh:
    fh.write(text)
print("phase %s: %d steps -> %s" % (phase, len(json.loads(text)), out))
