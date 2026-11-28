#!/usr/bin/env python3
"""Request recorder standing in for the Hindsight API on the twin. Like the profile part's
fake_hindsight.py, plus the request body text, so a write that carries a given text can be
found and the bank it went to read from the path. Card t_c2870d63 (QA). Standard library only."""
import argparse
import json
import re
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

LOG = None
BANK_RE = re.compile(r"/banks/([^/?]+)")


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *a):
        pass

    def _handle(self):
        raw = self.rfile.read(int(self.headers.get("Content-Length", "0") or 0))
        found = BANK_RE.search(self.path)
        with open(LOG, "a") as fh:
            fh.write(json.dumps({
                "at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ"),
                "method": self.command, "path": self.path,
                "bank": found.group(1) if found else None,
                "body": raw.decode("utf-8", "replace")[:4000]}) + "\n")
        data = json.dumps({"status": "healthy", "success": True, "results": [], "items": [],
                           "text": "", "bank_id": found.group(1) if found else "",
                           "operation_id": "qa-op", "operation_ids": [], "usage": None}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    do_GET = do_POST = do_PUT = do_DELETE = do_PATCH = _handle


def main():
    global LOG
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=18888)
    ap.add_argument("--log", required=True)
    args = ap.parse_args()
    LOG = args.log
    ThreadingHTTPServer(("127.0.0.1", args.port), Handler).serve_forever()


if __name__ == "__main__":
    main()
