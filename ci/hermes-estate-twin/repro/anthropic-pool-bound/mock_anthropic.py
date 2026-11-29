"""Mock Anthropic over plain HTTP (TLS termination via certs when provided).

Reached ONLY through the network-layer shim (sitecustomize.py getaddrinfo redirect).
Rules (per t_831f8016 spec):
- Synthetic tokens only (sk-ant-...-NTH-<row>-g<n>), never real tokens
- Each refresh_token works once; reuse -> 400 invalid_grant
- Each refresh mints new access+refresh pair
- Harness can mark tokens expired -> 401 "OAuth access token has expired"
- Every request appends one JSONL line {ts, path, token_label, status, pid}
- NEVER writes auth.json (no file I/O beyond STATE_PATH, LOG_PATH)

Bug fixed vs prior: revoke_old_on_refresh now revokes the row's old access_token,
not the Authorization header of the token POST (which is empty/Bearer on refresh).
"""
import fcntl
import http.server
import json
import os
import pathlib
import ssl
import time
import urllib.parse

STATE_PATH = os.environ.get("MOCK_STATE", "/tmp/mock-state.json")
LOG_PATH = os.environ.get("MOCK_LOG", "/tmp/mock-requests.jsonl")


def load_state():
    try:
        return json.loads(pathlib.Path(STATE_PATH).read_text())
    except Exception:
        return {}


def save_state(s):
    pathlib.Path(STATE_PATH).write_text(json.dumps(s))


def _locked_state_update(fn):
    """fn(state) -> state or None; hold exclusive flock across load+fn+save."""
    path = pathlib.Path(STATE_PATH)
    path.touch(exist_ok=True)
    with open(path, "r+") as f:
        try:
            fcntl.flock(f, fcntl.LOCK_EX)
        except Exception:
            pass
        try:
            raw = f.read()
            state = json.loads(raw) if raw.strip() else {}
        except Exception:
            state = {}
        new_state = fn(state)
        if new_state is not None:
            state = new_state
            f.seek(0); f.truncate()
            f.write(json.dumps(state)); f.flush()
        try:
            fcntl.flock(f, fcntl.LOCK_UN)
        except Exception:
            pass
        return state


class Handler(http.server.BaseHTTPRequestHandler):
    def log_message(self, fmt, *args):
        pass

    def do_POST(self):
        length = int(self.headers.get("Content-Length", 0))
        body = self.rfile.read(length) if length else b""
        path = urllib.parse.urlparse(self.path).path
        auth = self.headers.get("x-api-key", "") or self.headers.get("Authorization", "") or ""
        if auth.startswith("Bearer "):
            auth = auth[7:]
        ts = time.time()
        state = load_state()
        pid = os.getpid()

        def log_entry(status):
            label = state.get("labels", {}).get(auth, auth[:24] if auth else "no-auth")
            rec = {"ts": ts, "path": path, "token_label": label, "status": status, "pid": pid}
            with open(LOG_PATH, "a") as f:
                f.write(json.dumps(rec) + "\n")

        if path == "/v1/oauth/token":
            try:
                ctype = self.headers.get("Content-Type", "")
                if "application/json" in ctype:
                    data = json.loads(body) if body else {}
                else:
                    data = dict(urllib.parse.parse_qsl(body.decode() if body else ""))
            except Exception:
                data = {}
            gt = data.get("grant_type")
            if gt == "refresh_token":
                rt = data.get("refresh_token", "")
                if state.get("reject_all_refresh"):
                    self.send_response(400)
                    self.send_header("Content-Type", "application/json")
                    self.end_headers()
                    self.wfile.write(b'{"error":"invalid_grant","error_description":"refresh token invalid"}')
                    log_entry(400)
                    return
                used = state.get("used_refresh_tokens", [])
                if rt in used:
                    self.send_response(400)
                    self.send_header("Content-Type", "application/json")
                    self.end_headers()
                    self.wfile.write(b'{"error":"invalid_grant","error_description":"refresh token already used"}')
                    log_entry(400)
                    return
                row = None
                for r in state.get("rows", []):
                    if r.get("refresh_token") == rt:
                        row = r
                        break
                if not row:
                    self.send_response(400)
                    self.send_header("Content-Type", "application/json")
                    self.end_headers()
                    self.wfile.write(b'{"error":"invalid_grant"}')
                    log_entry(400)
                    return
                # Serialize refresh via flock so concurrent token refreshes don't lose updates
                def _do_refresh(s):
                    g = s.get("gen", 0) + 1
                    s["gen"] = g
                    # re-find row by refresh_token (another thread may have rotated it)
                    target = next((r for r in s.get("rows", []) if r.get("refresh_token") == rt), None)
                    if target is None:
                        # already consumed by racing thread
                        return None
                    old_access = target.get("access_token", "")
                    new_access = f"sk-ant-api03-NTH-{target['id']}-g{g}"
                    new_refresh = f"sk-ant-oat01-NTH-{target['id']}-g{g}"
                    target["access_token"] = new_access
                    target["refresh_token"] = new_refresh
                    if s.get("revoke_old_on_refresh", True) and old_access:
                        s.setdefault("revoked_access", []).append(old_access)
                    s.setdefault("labels", {})[new_access] = f"{target['id']}-g{g}"
                    s.setdefault("labels", {})[new_refresh] = f"{target['id']}-g{g}-refresh"
                    s.setdefault("used_refresh_tokens", []).append(rt)
                    return s
                cur = _locked_state_update(_do_refresh)
                if cur is None or not any(r.get("access_token", "").startswith("sk-ant-api03-NTH-") for r in cur.get("rows", [])):
                    self.send_response(400)
                    self.send_header("Content-Type", "application/json")
                    self.end_headers()
                    self.wfile.write(b'{"error":"invalid_grant","error_description":"refresh token already used"}')
                    log_entry(400)
                    return
                # extract minted tokens for response
                minted = next((r for r in cur.get("rows", []) if r.get("refresh_token", "").endswith(f"-g{cur['gen']}")), None)
                new_access = minted["access_token"] if minted else ""
                new_refresh = minted["refresh_token"] if minted else ""
                state = cur
                # NOTE: intentionally never writes auth.json — that is the
                # CredentialPool's job via its own refresh path.
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(json.dumps({
                    "access_token": new_access,
                    "refresh_token": new_refresh,
                    "expires_in": 28800,
                    "token_type": "Bearer",
                }).encode())
                log_entry(200)
                return
            else:
                self.send_response(400)
                self.end_headers()
                log_entry(400)
                return

        elif path == "/v1/messages":
            expired = state.get("expired_tokens", [])
            revoked = state.get("revoked_access", [])
            if auth in expired or auth in revoked:
                self.send_response(401)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(
                    b'{"type":"error","error":{"type":"authentication_error",'
                    b'"message":"OAuth access token has expired. Re-authenticate to continue."}}'
                )
                log_entry(401)
                return
            is_stream = False
            try:
                j = json.loads(body) if body else {}
                is_stream = j.get("stream", False)
            except Exception:
                pass
            if is_stream:
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.send_header("Cache-Control", "no-cache")
                self.end_headers()
                for evt in [
                    'event: message_start\ndata: {"type":"message_start","message":{"id":"msg_1","type":"message","role":"assistant","content":[],"model":"claude-opus-5-5","stop_reason":null}}\n\n',
                    'event: content_block_delta\ndata: {"type":"content_block_delta","index":0,"delta":{"type":"text_delta","text":"hello"}}\n\n',
                    'event: message_stop\ndata: {"type":"message_stop"}\n\n',
                ]:
                    self.wfile.write(evt.encode())
                    self.wfile.flush()
                log_entry(200)
                return
            else:
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(json.dumps({
                    "id": "msg_1", "type": "message", "role": "assistant",
                    "content": [{"type": "text", "text": "hello"}],
                    "model": "claude-opus-5-5", "stop_reason": "end_turn",
                }).encode())
                log_entry(200)
                return
        else:
            self.send_response(404)
            self.end_headers()
            log_entry(404)
            return

    def do_GET(self):
        self.send_response(404)
        self.end_headers()

    def do_PUT(self):
        self.send_response(404)
        self.end_headers()


def run(port, cert, key):
    import socketserver
    socketserver.TCPServer.allow_reuse_address = True
    with http.server.ThreadingHTTPServer(("0.0.0.0", port), Handler) as httpd:
        if cert and key:
            ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            ctx.load_cert_chain(cert, key)
            httpd.socket = ctx.wrap_socket(httpd.socket, server_side=True)
        httpd.serve_forever()


if __name__ == "__main__":
    import argparse
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=8443)
    ap.add_argument("--cert")
    ap.add_argument("--key")
    args = ap.parse_args()
    run(args.port, args.cert, args.key)
