"""Minimal OpenAI-compatible fallback mock. Logs every request to FALLBACK_LOG."""
import http.server
import json
import os
import time

LOG_PATH = os.environ.get("FALLBACK_LOG", "/tmp/fallback.jsonl")


class Handler(http.server.BaseHTTPRequestHandler):
    def log_message(self, *a, **kw):
        pass

    def do_POST(self):
        length = int(self.headers.get("Content-Length", 0))
        body = self.rfile.read(length) if length else b""
        ts = time.time()
        rec = {"ts": ts, "path": self.path, "method": "POST", "body_len": len(body)}
        with open(LOG_PATH, "a") as f:
            f.write(json.dumps(rec) + "\n")
        # Also log to stderr for debugging
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(json.dumps({
            "id": "chatcmpl-fallback-1",
            "object": "chat.completion",
            "choices": [{"message": {"role": "assistant", "content": "fallback hello"}, "finish_reason": "stop"}],
            "usage": {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2},
        }).encode())

    def do_GET(self):
        if self.path == "/health" or self.path == "/v1/models":
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(b'{"ok":true}')
            return
        self.send_response(404)
        self.end_headers()


if __name__ == "__main__":
    import argparse
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=8089)
    args = ap.parse_args()
    import socketserver
    socketserver.TCPServer.allow_reuse_address = True
    with http.server.ThreadingHTTPServer(("0.0.0.0", args.port), Handler) as httpd:
        httpd.serve_forever()
