#!/usr/bin/env python3
"""The twin's mock model (ci/estate-steward/twin-tools/mock_model.py, unchanged) with one
addition: every chat request is appended to a JSON-lines log (the tool names offered and
the tool results the model was shown). Nothing else is changed; the fixture matching and
the response building are the part's own functions.

    MOCK_MODEL_PORT=18090 MOCK_LOG=/tmp/x.jsonl logging_mock.py [path to mock_model.py]

Card t_c2870d63 (QA, sw-qa). Standard library only.
"""
import importlib.util
import json
import os
import sys
import threading
import time

MOCK_SRC = sys.argv[1] if len(sys.argv) > 1 else "/opt/qa-asm/src/twin-tools/mock_model.py"
LOG = os.environ["MOCK_LOG"]
LOCK = threading.Lock()

spec = importlib.util.spec_from_file_location("mock_model", MOCK_SRC)
mm = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mm)

_orig_read = mm.Handler._read_json


def _read_json(self):
    body = _orig_read(self)
    if self.path.split("?")[0] in ("/v1/chat/completions", "/chat/completions"):
        msgs = body.get("messages", []) or []
        tools = []
        for t in body.get("tools", []) or []:
            try:
                tools.append(t["function"]["name"])
            except (KeyError, TypeError):
                pass
        results = []
        for m in msgs:
            if m.get("role") == "tool":
                c = m.get("content")
                if isinstance(c, list):
                    c = " ".join(p.get("text", "") if isinstance(p, dict) else str(p) for p in c)
                results.append(str(c)[:20000])
        users = [m for m in msgs if m.get("role") == "user"]
        last_user = ""
        if users:
            c = users[-1].get("content", "")
            if isinstance(c, list):
                c = " ".join(p.get("text", "") if isinstance(p, dict) else str(p) for p in c)
            last_user = str(c)[:400]
        rec = {"at": time.time(), "model": body.get("model"), "messages": len(msgs),
               "tools_offered": sorted(tools), "tool_results": results, "last_user": last_user}
        with LOCK:
            with open(LOG, "a") as fh:
                fh.write(json.dumps(rec) + "\n")
    return body


mm.Handler._read_json = _read_json
mm.PORT = int(os.environ.get("MOCK_MODEL_PORT", "18090"))
mm.main()
