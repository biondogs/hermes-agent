"""Mock Anthropic (TLS 443) + Mock fallback (OpenAI compat) with token lifecycle."""
import http.server, ssl, json, time, os, threading, urllib.parse, pathlib
from http import HTTPStatus

STATE_PATH = os.environ.get("MOCK_STATE", "/tmp/mock-state.json")
LOG_PATH = os.environ.get("MOCK_LOG", "/tmp/mock-requests.jsonl")

def load_state():
    import json, pathlib
    try: return json.loads(pathlib.Path(STATE_PATH).read_text())
    except: return {}

def save_state(s):
    pathlib.Path(STATE_PATH).write_text(json.dumps(s))

class Handler(http.server.BaseHTTPRequestHandler):
    def log_message(self, fmt, *args): pass
    def do_POST(self):
        length = int(self.headers.get('Content-Length',0))
        body = self.rfile.read(length) if length else b''
        path = urllib.parse.urlparse(self.path).path
        auth = self.headers.get('x-api-key','') or self.headers.get('Authorization','') or ''
        # strip Bearer
        if auth.startswith('Bearer '): auth = auth[7:]
        ts = time.time()
        state = load_state()
        # helpers
        def log_entry(status):
            label = state.get('labels',{}).get(auth, auth[:20] if auth else 'no-auth')
            rec = {"ts": ts, "path": path, "token_label": label, "status": status}
            with open(LOG_PATH,'a') as f: f.write(json.dumps(rec)+'\n')
        # OAuth token endpoint
        if path == "/v1/oauth/token":
            try: data=json.loads(body)
            except: data={}
            gt=data.get('grant_type')
            if gt=='refresh_token':
                rt=data.get('refresh_token','')
                # invalid_grant mode
                if state.get('reject_all_refresh'):
                    self.send_response(400); self.send_header('Content-Type','application/json'); self.end_headers()
                    self.wfile.write(b'{"error":"invalid_grant","error_description":"refresh token invalid"}')
                    log_entry(400); return
                # single-use check
                used = state.get('used_refresh_tokens',[])
                if rt in used:
                    self.send_response(400); self.send_header('Content-Type','application/json'); self.end_headers()
                    self.wfile.write(b'{"error":"invalid_grant","error_description":"refresh token already used"}')
                    log_entry(400); return
                # find row for this refresh token
                row = None
                for r in state.get('rows',[]):
                    if r.get('refresh_token')==rt:
                        row=r; break
                if not row:
                    self.send_response(400); self.send_header('Content-Type','application/json'); self.end_headers()
                    self.wfile.write(b'{"error":"invalid_grant"}')
                    log_entry(400); return
                # issue new pair
                g = state.get('gen',0)+1; state['gen']=g
                row_id=row['id']
                new_access=f"sk-ant-api03-NTH-{row_id}-g{g}"
                new_refresh=f"sk-ant-oat01-NTH-{row_id}-g{g}"
                row['access_token']=new_access; row['refresh_token']=new_refresh
                # revoke old access if flag
                if state.get('revoke_old_on_refresh', True):
                    # mark old access as expired
                    state.setdefault('revoked_access',[]).append(auth)
                # labels
                state.setdefault('labels',{})[new_access]=f"{row_id}-g{g}"
                state.setdefault('labels',{})[new_refresh]=f"{row_id}-g{g}-refresh"
                used.append(rt); state['used_refresh_tokens']=used
                save_state(state)
                # also mirror to auth.json file path if provided
                ap=state.get('auth_json_path')
                if ap:
                    try:
                        import json as _j, pathlib as _p
                        aj=_j.loads(_p.Path(ap).read_text())
                        for e in aj.get('credentials',[]):
                            if e.get('id')==row_id:
                                e['access_token']=new_access; e['refresh_token']=new_refresh
                                e['expires_at_ms']=int(time.time()*1000)+28800000
                        _p.Path(ap).write_text(_j.dumps(aj))
                    except: pass
                self.send_response(200); self.send_header('Content-Type','application/json'); self.end_headers()
                self.wfile.write(json.dumps({"access_token":new_access,"refresh_token":new_refresh,"expires_in":28800,"token_type":"Bearer"}).encode())
                log_entry(200); return
            else:
                self.send_response(400); self.end_headers(); log_entry(400); return
        elif path == "/v1/messages":
            # check expiry
            expired = state.get('expired_tokens',[])
            revoked = state.get('revoked_access',[])
            if auth in expired or auth in revoked:
                self.send_response(401); self.send_header('Content-Type','application/json'); self.end_headers()
                self.wfile.write(b'{"type":"error","error":{"type":"authentication_error","message":"OAuth access token has expired. Re-authenticate to continue."}}')
                log_entry(401); return
            # also check if token unknown -> 401
            # Minimal valid reply
            is_stream=False
            try:
                j=json.loads(body) if body else {}
                is_stream=j.get('stream',False)
            except: pass
            if is_stream:
                self.send_response(200)
                self.send_header('Content-Type','text/event-stream')
                self.send_header('Cache-Control','no-cache')
                self.end_headers()
                for evt in ['event: message_start\ndata: {"type":"message_start","message":{"id":"msg_1","type":"message","role":"assistant","content":[],"model":"claude-opus-5-5","stop_reason":null}}\n\n',
                            'event: content_block_delta\ndata: {"type":"content_block_delta","index":0,"delta":{"type":"text_delta","text":"hello"}}\n\n',
                            'event: message_stop\ndata: {"type":"message_stop"}\n\n']:
                    self.wfile.write(evt.encode()); self.wfile.flush()
                log_entry(200); return
            else:
                self.send_response(200); self.send_header('Content-Type','application/json'); self.end_headers()
                self.wfile.write(json.dumps({"id":"msg_1","type":"message","role":"assistant","content":[{"type":"text","text":"hello"}],"model":"claude-opus-5-5","stop_reason":"end_turn"}).encode())
                log_entry(200); return
        else:
            self.send_response(404); self.end_headers(); log_entry(404); return
    def do_GET(self):
        self.send_response(404); self.end_headers()

def run(port, cert, key):
    import socketserver
    socketserver.TCPServer.allow_reuse_address=True
    with http.server.ThreadingHTTPServer(("0.0.0.0",port), Handler) as httpd:
        if cert and key:
            ctx=ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            ctx.load_cert_chain(cert, key)
            httpd.socket=ctx.wrap_socket(httpd.socket, server_side=True)
        httpd.serve_forever()

if __name__=="__main__":
    import argparse
    ap=argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=443)
    ap.add_argument("--cert")
    ap.add_argument("--key")
    args=ap.parse_args()
    run(args.port, args.cert, args.key)
