#!/usr/bin/env python3
"""A scripted OpenAI-compatible model for this card's twin run (stdlib only).

Throwaway test rig, not a steward part. It is the "mock model" the card means, run on
127.0.0.1 inside the twin container: the shared twin `mock-model` service answers by prompt
substring and cannot script a multi-call sequence, so this card drives its own instance
instead of touching a service other cards share.

The prompt carries one line:
    STEWARD-RIG-STEPS: [{"tool": "<name>", "args": {...}}, ...]
and the mock issues those calls one per turn, in order, then answers with the tool results.
Every request is logged (--log) with the tool names the client was offered.
"""
import argparse
import json
import re
import time
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

STEPS_RE = re.compile(r"STEWARD-RIG-STEPS:\s*(\[.*\])\s*$", re.M)
LOG = None


def text_of(content):
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "\n".join(p.get("text", "") for p in content if isinstance(p, dict))
    return ""


def plan(messages):
    """("tool", name, args) for the next scripted call, or ("final", text)."""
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
        return ("final", "RIG-OK (no steps in the prompt)")
    done = sum(1 for m in messages if m.get("role") == "assistant" and m.get("tool_calls"))
    if done < len(steps):
        return ("tool", steps[done]["tool"], steps[done].get("args", {}))
    results = [text_of(m.get("content")) for m in messages if m.get("role") == "tool"]
    return ("final", "RIG-DONE\n" + "\n".join("TOOL-RESULT[%d]: %s" % (i, r[:600])
                                              for i, r in enumerate(results)))


def message_for(decision, n):
    if decision[0] == "tool":
        return {"role": "assistant", "content": None, "tool_calls": [{
            "id": "call_rig_%d_%d" % (int(time.time()), n), "type": "function",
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

    def _sse(self, completion_id, created, model, msg, finish):
        """Answer a stream:true request as OpenAI server-sent events."""
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Cache-Control", "no-cache")
        self.end_headers()

        def event(obj):
            self.wfile.write(b"data: " + json.dumps(obj).encode() + b"\n\n")

        def shell(delta, finish_reason):
            return {"id": completion_id, "object": "chat.completion.chunk", "created": created,
                    "model": model, "choices": [{"index": 0, "delta": delta, "finish_reason": finish_reason}]}

        delta = {"role": "assistant"}
        if msg.get("content"):
            delta["content"] = msg["content"]
        if msg.get("tool_calls"):
            delta["tool_calls"] = [{
                "index": i, "id": tc["id"], "type": "function",
                "function": {"name": tc["function"]["name"], "arguments": tc["function"]["arguments"]}}
                for i, tc in enumerate(msg["tool_calls"])]
        event(shell(delta, None))
        event(shell({}, finish))
        self.wfile.write(b"data: [DONE]\n\n")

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
            fh.write(json.dumps({"at": datetime.now(timezone.utc).isoformat(), "model": req.get("model"),
                                 "n_messages": len(messages),
                                 "roles": "".join({"user": "U", "assistant": "A", "tool": "T",
                                                   "system": "S"}.get(m.get("role"), "?") for m in messages),
                                 "stream": bool(req.get("stream")),
                                 "tools_offered": tools,
                                 "decision": [decision[0]] + ([decision[1]] if decision[0] == "tool" else []),
                                 "args": decision[2] if decision[0] == "tool" else None}) + "\n")
        completion_id = "chatcmpl-rig-%d" % int(time.time() * 1000)
        created = int(time.time())
        model = req.get("model") or "glm53"
        if req.get("stream"):
            return self._sse(completion_id, created, model, msg, finish)
        base = {"id": completion_id, "object": "chat.completion",
                "created": created, "model": model,
                "usage": {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15}}
        self._json(200, dict(base, choices=[{"index": 0, "message": msg, "finish_reason": finish}]))


def main():
    global LOG
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=18099)
    ap.add_argument("--log", default="/opt/steward-tools/logs/mock.jsonl")
    args = ap.parse_args()
    LOG = args.log
    ThreadingHTTPServer(("127.0.0.1", args.port), Handler).serve_forever()


if __name__ == "__main__":
    main()
