#!/usr/bin/env python3
"""Scripted OpenAI-compatible model for the M1a-1 profile proof (t_87480435).

Verbatim copy of the M1a-0 spike's step model (ci/estate-steward/spike/mock_model.py,
branch estate-steward/spike, commit 52f86af): the shared M0 mock-model answers from
fixtures matched on the last user message and cannot walk a list of tool calls inside
one turn, which the refusal proof needs (the last user message never changes during a
turn). Standard library only.

The prompt drives it: a user message containing a line
    SPIKE-STEPS: [{"tool": "<name>", "args": {...}}, ...]
makes the mock issue those tool calls one per turn, in order, then answer with
"SPIKE-DONE" plus every tool result it was given. A prompt without that line
gets the plain answer "SPIKE-OK". Every request is appended to a JSON-lines log
(--log), including the names of the tools the client offered, which is how the
spike reads what a run really loaded.
"""
import argparse
import json
import re
import time
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

STEPS_RE = re.compile(r"SPIKE-STEPS:\s*(\[.*\])\s*$", re.M)
LOG = None


def now():
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def text_of(content):
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "\n".join(p.get("text", "") for p in content if isinstance(p, dict))
    return ""


def plan(messages):
    """Return ("tool", name, args) or ("final", text)."""
    steps = None
    for m in messages:
        if m.get("role") == "user":
            found = STEPS_RE.search(text_of(m.get("content")))
            if found:
                try:
                    steps = json.loads(found.group(1))
                except ValueError:
                    steps = None
    if steps is None:
        return ("final", "SPIKE-OK")
    done = sum(1 for m in messages if m.get("role") == "assistant" and m.get("tool_calls"))
    if done < len(steps):
        return ("tool", steps[done]["tool"], steps[done].get("args", {}))
    results = [text_of(m.get("content")) for m in messages if m.get("role") == "tool"]
    body = "\n".join("TOOL-RESULT[%d]: %s" % (i, r[:1500]) for i, r in enumerate(results))
    return ("final", "SPIKE-DONE\n" + body)


def message_for(decision, n):
    if decision[0] == "tool":
        return {"role": "assistant", "content": None, "tool_calls": [{
            "id": "call_spike_%d_%d" % (int(time.time()), n), "type": "function",
            "function": {"name": decision[1], "arguments": json.dumps(decision[2])}}]}, "tool_calls"
    return {"role": "assistant", "content": decision[1]}, "stop"


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *a):
        pass

    def _json(self, code, obj):
        data = json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        self._json(200, {"object": "list", "data": [{"id": "glm53", "object": "model"}]})

    def do_POST(self):
        raw = self.rfile.read(int(self.headers.get("Content-Length", "0") or 0))
        try:
            req = json.loads(raw or b"{}")
        except ValueError:
            req = {}
        messages = req.get("messages") or []
        tools = [t.get("function", {}).get("name") for t in (req.get("tools") or [])]
        decision = plan(messages)
        msg, finish = message_for(decision, len(messages))
        with open(LOG, "a") as fh:
            fh.write(json.dumps({
                "at": now(), "path": self.path, "model": req.get("model"),
                "stream": bool(req.get("stream")), "n_messages": len(messages),
                "tools_offered": tools, "decision": list(decision[:2]),
            }) + "\n")
        rid = "chatcmpl-spike-%d" % int(time.time() * 1000)
        usage = {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15}
        model = req.get("model") or "glm53"
        if not req.get("stream"):
            self._json(200, {"id": rid, "object": "chat.completion", "created": int(time.time()),
                             "model": model, "usage": usage,
                             "choices": [{"index": 0, "message": msg, "finish_reason": finish}]})
            return
        delta = {"role": "assistant"}
        if msg.get("tool_calls"):
            delta["tool_calls"] = [dict(tc, index=i) for i, tc in enumerate(msg["tool_calls"])]
        else:
            delta["content"] = msg["content"]
        base = {"id": rid, "object": "chat.completion.chunk", "created": int(time.time()), "model": model}
        chunks = [
            dict(base, choices=[{"index": 0, "delta": delta, "finish_reason": None}]),
            dict(base, choices=[{"index": 0, "delta": {}, "finish_reason": finish}]),
            dict(base, choices=[], usage=usage),
        ]
        body = "".join("data: %s\n\n" % json.dumps(c) for c in chunks) + "data: [DONE]\n\n"
        data = body.encode()
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)


def main():
    global LOG
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=18080)
    ap.add_argument("--log", default="/opt/spike/logs/mock-model.jsonl")
    args = ap.parse_args()
    LOG = args.log
    ThreadingHTTPServer(("127.0.0.1", args.port), Handler).serve_forever()


if __name__ == "__main__":
    main()
