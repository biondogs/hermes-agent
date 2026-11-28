#!/usr/bin/env python3
"""A scripted OpenAI-compatible model for THIS card's twin run (stdlib only).

Throwaway test rig, not a steward part. Like the tools card's rig mock, the shared
twin mock-model answers by prompt substring and cannot script a multi-call
sequence, so this card drives its own instance on 127.0.0.1 inside the container.

The prompt carries one line:
    STEWARD-RIG-STEPS: [{"tool": "...", "args": {...}, "gate_paused": true?}, ...]
and the mock issues those calls one per turn, in order, then answers with the tool
results. A step with "gate_paused": true makes the mock HOLD that model turn until
control/mode.json says paused=true (up to --gate-timeout s), which turns the race
between the operator's pause and the run's next tool call into a deterministic
interleaving: the run is mid-flight, live, when the pause lands.

Serves GET /health and /v1/models for probes. Python stdlib only.
"""
import argparse
import json
import os
import re
import sys
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

STEPS_RE = re.compile(r"STEWARD-RIG-STEPS:\s*(\[.*\])\s*$", re.M)
MODE_FILE = ""
GATE_TIMEOUT = 150.0
LOG_PATH = ""


def log(line):
    now = time.time()
    stamp = time.strftime("%H:%M:%S", time.gmtime(now)) + ".%03d" % int(now % 1 * 1000)
    with open(LOG_PATH, "a") as fh:
        fh.write("%s %s\n" % (stamp, line))


def text_of(content):
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "\n".join(p.get("text", "") for p in content if isinstance(p, dict))
    return ""


def mode_paused():
    try:
        with open(MODE_FILE) as fh:
            return bool(json.load(fh).get("paused"))
    except (OSError, ValueError):
        return False


def plan(messages):
    """("tool", name, args, gate) for the next scripted call, or ("final", text)."""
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
        step = steps[done]
        if step.get("gate_paused"):
            log("GATE-PAUSED wait-start step=%d" % done)
            t0 = time.monotonic()
            while not mode_paused():
                if time.monotonic() - t0 > GATE_TIMEOUT:
                    log("GATE-PAUSED timeout step=%d" % done)
                    break
                time.sleep(0.25)
            log("GATE-PAUSED wait-end step=%d paused=%s" % (done, mode_paused()))
        return ("tool", step["tool"], step.get("args", {}), done)
    results = [text_of(m.get("content")) for m in messages if m.get("role") == "tool"]
    return ("final", "RIG-DONE\n" + "\n".join("TOOL-RESULT[%d]: %s" % (i, r[:600])
                                              for i, r in enumerate(results)))


class H(BaseHTTPRequestHandler):
    n = 0
    protocol_version = "HTTP/1.1"

    def log_message(self, format, *args):
        pass

    def _json(self, code, obj):
        body = json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _sse(self, completion_id, created, model, msg, finish):
        """Answer a stream:true request as OpenAI server-sent events (the client
        asks for a stream by default; a plain-JSON answer to it reads as an empty
        stream and the run dies — shape proven by the tools card's rig)."""
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Cache-Control", "no-cache")
        self.end_headers()

        def event(obj):
            self.wfile.write(b"data: " + json.dumps(obj).encode() + b"\n\n")

        def shell(delta, finish_reason):
            return {"id": completion_id, "object": "chat.completion.chunk",
                    "created": created, "model": model,
                    "choices": [{"index": 0, "delta": delta,
                                 "finish_reason": finish_reason}]}

        delta = {"role": "assistant"}
        if msg.get("content"):
            delta["content"] = msg["content"]
        if msg.get("tool_calls"):
            delta["tool_calls"] = [{
                "index": i, "id": tc["id"], "type": "function",
                "function": {"name": tc["function"]["name"],
                             "arguments": tc["function"]["arguments"]}}
                for i, tc in enumerate(msg["tool_calls"])]
        event(shell(delta, None))
        event(shell({}, finish))
        self.wfile.write(b"data: [DONE]\n\n")
        self.wfile.flush()

    def do_GET(self):
        if self.path in ("/health", "/v1/models", "/models"):
            self._json(200, {"object": "list",
                             "data": [{"id": "glm53", "object": "model"}]})
        else:
            self._json(404, {"error": "not found"})

    def do_POST(self):
        H.n += 1
        length = int(self.headers.get("Content-Length", 0) or 0)
        try:
            req = json.loads(self.rfile.read(length) or b"{}")
        except ValueError:
            self._json(400, {"error": "bad json"})
            return
        messages = req.get("messages", [])
        mine = H.n
        offered = [(t.get("function") or {}).get("name") for t in req.get("tools") or []
                   if isinstance(t, dict)]
        # what kind of request it is: how many tool results it carries (a tool call
        # that was executed shows as one more), and whether tools are offered at all
        # (a side request of Hermes, a title or a summary, offers none)
        log("request n=%d (%d messages, %d tool results, %d tools offered) received"
            % (mine, len(messages), sum(1 for m in messages if m.get("role") == "tool"),
               len(offered)))               # before any hold: arrival time
        decision = plan(messages)
        if decision[0] == "tool" and not offered:
            decision = ("final", "RIG-SIDE-REQUEST (no tools offered)")
        if decision[0] == "tool":
            _, name, args, idx = decision
            via = ""
            if name not in offered and "tool_call" in offered:
                # This Hermes loads plugin tools on demand: they are not in the tool
                # list and are invoked through its `tool_call` tool.
                name, args, via = "tool_call", {"calls": [{"name": name, "arguments": args}]}, \
                    " via tool_call"
                log("call step=%d tool=%s%s (answer to request n=%d)"
                    % (idx, decision[1], via, mine))
            else:
                log("call step=%d tool=%s (answer to request n=%d)" % (idx, name, mine))
            msg = {"role": "assistant", "content": None, "tool_calls": [{
                "id": "call_rig_%d" % H.n, "type": "function",
                "function": {"name": name, "arguments": json.dumps(args)}}]}
            finish = "tool_calls"
        else:
            log("final after %d requests (answer to request n=%d)" % (H.n, mine))
            msg = {"role": "assistant", "content": decision[1]}
            finish = "stop"
        completion_id = "chatcmpl-rig-%d" % (int(time.time() * 1000) + H.n)
        created = int(time.time())
        model = req.get("model", "glm53")
        if req.get("stream"):
            return self._sse(completion_id, created, model, msg, finish)
        self._json(200, {"id": completion_id, "object": "chat.completion",
                         "created": created, "model": model,
                         "choices": [{"index": 0, "message": msg,
                                      "finish_reason": finish}],
                         "usage": {"prompt_tokens": 1, "completion_tokens": 1,
                                   "total_tokens": 2}})


def main():
    global MODE_FILE, GATE_TIMEOUT, LOG_PATH
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=8099)
    ap.add_argument("--mode-file", required=True)
    ap.add_argument("--log", required=True)
    ap.add_argument("--gate-timeout", type=float, default=150.0)
    args = ap.parse_args()
    MODE_FILE = args.mode_file
    GATE_TIMEOUT = args.gate_timeout
    LOG_PATH = args.log
    srv = ThreadingHTTPServer(("127.0.0.1", args.port), H)
    log("listening on 127.0.0.1:%d mode_file=%s" % (args.port, MODE_FILE))
    print("steps-mock listening on 127.0.0.1:%d" % args.port, flush=True)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    sys.exit(main())
