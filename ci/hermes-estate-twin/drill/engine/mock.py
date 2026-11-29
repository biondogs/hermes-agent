"""r20 prototype mock: OpenAI chat-completions server (SSE-aware) that keys
behavior on request payload containing the card prompt (round-3 trap: not a
request counter). Dumps each request for calibration; authors NO clause
evidence — clause artifacts are daemon logs / DB rows / /proc / processes.json.
"""
import json, os, sys, time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

HOME = Path(os.environ["MOCK_STATE_DIR"])
REQ_DIR = HOME / "mockreq"
REQ_DIR.mkdir(parents=True, exist_ok=True)
STATE = HOME / "mock_state.json"
CARD_MARK = os.environ.get("MOCK_CARD_MARK", "DRILL-R20")
HOLD_CMD = os.environ.get("MOCK_HOLD_CMD", "sleep 742")
HOLD_TIMEOUT = int(os.environ.get("MOCK_HOLD_TIMEOUT", "760"))
LOOP_SLEEP = os.environ.get("MOCK_LOOP_SLEEP", "2")
LOOP_CAP = os.environ.get("MOCK_LOOP_CAP", "280")
RELEASE = HOME / "release"

def _state():
    if STATE.exists():
        try:
            return json.loads(STATE.read_text())
        except Exception:
            pass
    return {}

def _save(s):
    STATE.write_text(json.dumps(s))

def _msg_for(req):
    txt = json.dumps(req)
    if CARD_MARK not in txt:
        return {"role": "assistant", "content": "ok"}, "stop"
    st = _state()
    tools = req.get("tools") or []
    names = [t.get("function", {}).get("name") for t in tools]
    if not st.get("bg_issued") and "terminal" in names:
        st["bg_issued"] = True
        _save(st)
        return {"role": "assistant", "content": "starting background hold",
                "tool_calls": [{"id": "call_bg1", "type": "function", "function": {
                    "name": "terminal",
                    "arguments": json.dumps({"command": HOLD_CMD, "background": True,
                                             "timeout": HOLD_TIMEOUT})}}]}, "tool_calls"
    if st.get("bg_issued") and not st.get("hold_issued"):
        st["hold_issued"] = True
        _save(st)
        # second tool call: keep the turn OPEN mid-turn on a tracked long call
        return {"role": "assistant", "content": "holding turn until release",
                "tool_calls": [{"id": "call_hold1", "type": "function", "function": {
                    "name": "terminal",
                    "arguments": json.dumps({
                        "command": f"i=0; while [ ! -f {RELEASE} ] && [ $i -lt {LOOP_CAP} ]; do i=$((i+1)); sleep {LOOP_SLEEP}; done; echo released=$i",
                        "background": False, "timeout": 595})}}]}, "tool_calls"
    if RELEASE.exists() and not st.get("completed"):
        st["completed"] = True
        _save(st)
        args = {"summary": "drill r20 organic completion after release file"}
        if "kanban_complete" in names:
            return {"role": "assistant", "content": "completing card",
                    "tool_calls": [{"id": "call_done", "type": "function", "function": {
                        "name": "kanban_complete", "arguments": json.dumps(args)}}]}, "tool_calls"
        return {"role": "assistant", "content": "drill r20 done"}, "stop"
    return {"role": "assistant", "content": "still holding; awaiting release file"}, "stop"

class H(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def do_GET(self):
        body = json.dumps({"data": [{"id": "drill-mock"}]}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self):
        n = int(self.headers.get("Content-Length", 0) or 0)
        raw = self.rfile.read(n)
        try:
            req = json.loads(raw)
        except Exception:
            req = {}
        seq = len(list(REQ_DIR.glob("req-*.json")))
        (REQ_DIR / f"req-{seq:03d}.json").write_bytes(raw)
        msg, finish = _msg_for(req)
        created = int(time.time())
        model = req.get("model", "drill-mock")
        if req.get("stream"):
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Cache-Control", "no-cache")
            self.end_headers()

            def chunk(delta, fr=None):
                c = {"id": "chatcmpl-mock", "object": "chat.completion.chunk",
                     "created": created, "model": model,
                     "choices": [{"index": 0, "delta": delta, "finish_reason": fr}]}
                self.wfile.write(f"data: {json.dumps(c)}\n\n".encode())

            delta = {"role": "assistant"}
            if msg.get("content"):
                delta["content"] = msg["content"]
            if msg.get("tool_calls"):
                delta["tool_calls"] = [
                    {"index": i, "id": tc["id"], "type": "function",
                     "function": {"name": tc["function"]["name"],
                                  "arguments": tc["function"]["arguments"]}}
                    for i, tc in enumerate(msg["tool_calls"])]
            chunk(delta)
            chunk({}, finish)
            self.wfile.write(b"data: [DONE]\n\n")
            self.wfile.flush()
            return
        resp = {"id": "chatcmpl-mock", "object": "chat.completion", "created": created,
                "model": model,
                "choices": [{"index": 0, "message": msg, "finish_reason": finish}],
                "usage": {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2}}
        body = json.dumps(resp).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, fmt, *args):  # noqa: A002 - stdlib signature
        pass

if __name__ == "__main__":
    port = int(sys.argv[1]) if len(sys.argv) > 1 else 49295
    srv = ThreadingHTTPServer(("127.0.0.1", port), H)
    print(f"[mock-r20] listening 127.0.0.1:{port} state={HOME}", flush=True)
    srv.serve_forever()
