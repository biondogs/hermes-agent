"""Minimal OpenAI-compatible fallback mock."""
import http.server, json, time, os
class H(http.server.BaseHTTPRequestHandler):
    def log_message(self,*a,**kw): pass
    def do_POST(self):
        l=int(self.headers.get('Content-Length',0))
        b=self.rfile.read(l) if l else b''
        # log
        lp=os.environ.get("FALLBACK_LOG","/tmp/fallback.jsonl")
        with open(lp,'a') as f: f.write(json.dumps({"ts":time.time(),"path":self.path})+"\n")
        self.send_response(200); self.send_header('Content-Type','application/json'); self.end_headers()
        self.wfile.write(json.dumps({"id":"chatcmpl-1","object":"chat.completion","choices":[{"message":{"role":"assistant","content":"fallback hello"},"finish_reason":"stop"}]}).encode())
    def do_GET(self): self.send_response(404); self.end_headers()
if __name__=="__main__":
    import argparse
    ap=argparse.ArgumentParser(); ap.add_argument("--port",type=int,default=8089)
    a=ap.parse_args()
    http.server.ThreadingHTTPServer(("0.0.0.0",a.port),H).serve_forever()
