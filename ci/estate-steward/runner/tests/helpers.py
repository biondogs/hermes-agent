"""Shared test plumbing: temp state root, in-process fake Telegram, stub programs."""
import glob
import json
import os
import shutil
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

RUNNER_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if RUNNER_DIR not in sys.path:
    sys.path.insert(0, RUNNER_DIR)

import runner_common as rc  # noqa: E402

OPERATOR = 7770001
TOKEN = "faketesttoken-not-a-secret-12345"


class FakeTG:
    """Minimal Bot API stand-in for unit tests (getUpdates, sendMessage) with a
    failing switch — mirrors the twin fake's contract, not its code."""

    def __init__(self):
        self.sent = []
        self.updates = []
        self.uid = 0
        self.failing = False
        self.lock = threading.Lock()
        outer = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, format, *args):
                pass

            def _send(self, code, obj):
                body = json.dumps(obj).encode()
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_POST(self):
                n = int(self.headers.get("Content-Length", 0) or 0)
                body = json.loads(self.rfile.read(n) or b"{}")
                path = self.path
                if path.endswith("/sendMessage"):
                    with outer.lock:
                        if outer.failing:
                            self._send(500, {"ok": False, "description": "down"})
                            return
                        outer.uid += 1
                        msg = {"message_id": outer.uid,
                               "chat_id": body.get("chat_id"),
                               "text": body.get("text")}
                        outer.sent.append(msg)
                    self._send(200, {"ok": True, "result": msg})
                elif path.endswith("/getUpdates"):
                    offset = int(body.get("offset", 0) or 0)
                    with outer.lock:
                        res = [u for u in outer.updates if u["update_id"] >= offset]
                    self._send(200, {"ok": True, "result": res})
                else:
                    self._send(404, {"ok": False})

            def do_GET(self):
                self.do_POST()

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.url = "http://127.0.0.1:%d" % self.server.server_address[1]

    def inject(self, text, chat_id=OPERATOR):
        with self.lock:
            self.uid += 1
            self.updates.append({"update_id": self.uid, "message": {
                "message_id": self.uid, "text": text,
                "from": {"id": chat_id}, "chat": {"id": chat_id}, "date": 0}})
            return self.uid

    def texts(self):
        with self.lock:
            return [m["text"] for m in self.sent]

    def stop(self):
        self.server.shutdown()
        self.server.server_close()


class RunnerCase(unittest.TestCase):
    """Temp state root (contract v2 layout) + fake TG wired through the env."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="runner-test-")
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.home = os.path.join(self.tmp, "estate-home")
        self.paths = rc.Paths(self.home)
        self.paths.ensure()
        rc.atomic_write(self.paths.mode, json.dumps(rc.DEFAULT_MODE))
        self.tg = FakeTG()
        self.addCleanup(self.tg.stop)
        patch = {"HERMES_KANBAN_HOME": self.home,
                 "STEWARD_BOT_TOKEN": TOKEN,
                 "STEWARD_OPERATOR_CHAT_ID": str(OPERATOR),
                 "STEWARD_TG_API": self.tg.url}
        old = {}
        for k, v in patch.items():
            old[k] = os.environ.get(k)
            os.environ[k] = v

        def restore():
            for k, v in old.items():
                if v is None:
                    os.environ.pop(k, None)
                else:
                    os.environ[k] = v
        self.addCleanup(restore)

    # -- helpers ----------------------------------------------------------
    def queue_notice(self, nid, kind, text, urgent=False):
        rc.atomic_write(os.path.join(self.paths.notify, nid + ".json"),
                        json.dumps({"id": nid, "kind": kind, "text": text,
                                    "at": rc.now_iso(), "urgent": urgent}))

    def sender_records(self):
        return rc.read_jsonl(self.paths.sender)

    def state_files_text(self):
        blob = []
        for path in glob.glob(os.path.join(self.paths.root, "**"), recursive=True):
            if os.path.isfile(path):
                with open(path, errors="replace") as fh:
                    blob.append(fh.read())
        return "\n".join(blob)


def utc(iso):
    from datetime import datetime, timezone
    return datetime.strptime(iso, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
