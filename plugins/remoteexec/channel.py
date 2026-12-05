"""Channel manager — client side: launch executor, frame I/O, request/response.

Supports both launch paths (same wire protocol):
  K2 bootstrap: python3 -I -S -c '<loader>'  with blob sent over stdin
  K3 subsystem: /usr/local/lib/rexec/rexec.py  (direct exec, no bootstrap)

In the twin the Subsystem is simulated by directly spawning the executor file
(which is exactly what sshd does: exec the Subsystem binary with channel fds).
"""
from __future__ import annotations

import hashlib
import json
import os
import struct
import subprocess
import sys
import time
from pathlib import Path

KIND_CTRL = 0x01
KIND_STDIN = 0x02
KIND_STDOUT = 0x03
KIND_STDERR = 0x04
KIND_EOF = 0x05
KIND_FILE = 0x06
KIND_FD3 = 0x07


class Channel:
    """Held channel to one executor instance."""

    def __init__(self, proc: subprocess.Popen, mode: str):
        self.proc = proc
        self.mode = mode  # 'k2' or 'k3'
        self._rid = 1
        self.hello = None

    def _write_frame(self, kind: int, rid: int, payload: bytes) -> None:
        body = struct.pack("!BI", kind, rid) + payload
        assert self.proc.stdin is not None
        self.proc.stdin.write(struct.pack("!I", len(body)) + body)
        self.proc.stdin.flush()

    def _read_exact(self, n: int) -> bytes | None:
        buf = b""
        assert self.proc.stdout is not None
        while len(buf) < n:
            chunk = self.proc.stdout.read(n - len(buf))
            if not chunk:
                return None
            buf += chunk
        return buf

    def _read_frame(self):
        hdr = self._read_exact(4)
        if hdr is None:
            return None
        (ln,) = struct.unpack("!I", hdr)
        body = self._read_exact(ln)
        if body is None:
            return None
        kind = body[0]
        (rid,) = struct.unpack("!I", body[1:5])
        payload = body[5:]
        return kind, rid, payload

    def _next_rid(self) -> int:
        r = self._rid
        self._rid += 1
        return r

    def handshake(self, session_id: str = "test-session", profile: str = "test", card: str = "t_test") -> dict:
        # Read welcome hello (rid 0)
        frm = self._read_frame()
        assert frm is not None, "no welcome hello"
        kind, rid, payload = frm
        assert kind == KIND_CTRL
        msg = json.loads(payload.decode())
        assert "hello" in msg, f"expected hello, got {msg}"
        self.hello = msg["hello"]
        # Send our hello
        rid2 = self._next_rid()
        self._write_frame(KIND_CTRL, rid2, json.dumps({"verb": "hello", "session_id": session_id, "profile": profile, "card": card, "v": 1}).encode())
        frm2 = self._read_frame()
        assert frm2 is not None
        k2, r2, p2 = frm2
        assert k2 == KIND_CTRL
        # r2 should == rid2
        resp = json.loads(p2.decode())
        return self.hello

    def exec(self, argv: list[str], stdin: str | bytes | None = None, cwd: str | None = None, env: dict | None = None, timeout_ms: int = 120000) -> dict:
        rid = self._next_rid()
        req: dict = {"verb": "exec", "argv": argv, "timeout_ms": timeout_ms}
        if cwd:
            req["cwd"] = cwd
        if env:
            req["env_overlay"] = env
        if stdin is not None:
            req["stdin"] = stdin.decode() if isinstance(stdin, bytes) else stdin
        self._write_frame(KIND_CTRL, rid, json.dumps(req).encode())
        stdout_chunks: list[bytes] = []
        stderr_chunks: list[bytes] = []
        result = None
        while True:
            frm = self._read_frame()
            if frm is None:
                raise RuntimeError("executor died during exec")
            kind, r2, payload = frm
            if r2 != rid:
                continue  # ignore stray (shouldn't happen with max_inflight 1)
            if kind == KIND_STDOUT:
                stdout_chunks.append(payload)
            elif kind == KIND_STDERR:
                stderr_chunks.append(payload)
            elif kind == KIND_EOF:
                pass
            elif kind == KIND_CTRL:
                result = json.loads(payload.decode())
                break
        stdout_b = b"".join(stdout_chunks)
        stderr_b = b"".join(stderr_chunks)
        result["stdout"] = stdout_b.decode(errors="surrogateescape")
        result["stderr"] = stderr_b.decode(errors="surrogateescape")
        result["stdout_bytes_raw"] = stdout_b
        result["stderr_bytes_raw"] = stderr_b
        return result

    def file_put(self, remote_path: str, data: bytes, mkdir: bool = True) -> dict:
        rid = self._next_rid()
        h = hashlib.sha256(data).hexdigest()
        req = {"verb": "file_put", "path": remote_path, "size": len(data), "sha256": h, "mkdir": mkdir}
        self._write_frame(KIND_CTRL, rid, json.dumps(req).encode())
        # send file chunks — use non-blocking peek for early error is not possible with this
        # framed protocol, so we send chunks optimistically; server will drain on early reject.
        for i in range(0, len(data), 65536):
            self._write_frame(KIND_FILE, rid, data[i:i+65536])
        self._write_frame(KIND_EOF, rid, b"")
        # Drain until we get the CTRL response for this rid (server may have errored early
        # and we need to skip its FILE/EOF handling)
        while True:
            frm = self._read_frame()
            if frm is None:
                raise RuntimeError("executor died during file_put")
            kind, r2, payload = frm
            if r2 != rid:
                continue
            if kind == KIND_CTRL:
                return json.loads(payload.decode())
            # FILE/EOF echoes shouldn't happen for file_put response; ignore if they do
            continue

    def file_get(self, remote_path: str) -> tuple[dict, bytes]:
        rid = self._next_rid()
        self._write_frame(KIND_CTRL, rid, json.dumps({"verb": "file_get", "path": remote_path}).encode())
        chunks: list[bytes] = []
        result = None
        while True:
            frm = self._read_frame()
            if frm is None:
                raise RuntimeError("executor died during file_get")
            kind, r2, payload = frm
            if r2 != rid:
                continue
            if kind == KIND_FILE:
                chunks.append(payload)
            elif kind == KIND_EOF:
                pass
            elif kind == KIND_CTRL:
                result = json.loads(payload.decode())
                break
        data = b"".join(chunks)
        return result, data

    def stat(self, path: str) -> dict:
        rid = self._next_rid()
        self._write_frame(KIND_CTRL, rid, json.dumps({"verb": "stat", "path": path}).encode())
        frm = self._read_frame()
        assert frm is not None
        _, _, payload = frm
        return json.loads(payload.decode())

    def close(self):
        try:
            assert self.proc.stdin is not None
            self.proc.stdin.close()
        except Exception:
            pass
        try:
            self.proc.wait(timeout=3)
        except subprocess.TimeoutExpired:
            self.proc.kill()
            self.proc.wait()


def launch_k3(executor_path: str | Path) -> Channel:
    """K3 Subsystem path: direct exec of the executor file (what sshd does)."""
    proc = subprocess.Popen(
        [sys.executable, "-I", "-S", str(executor_path)],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        bufsize=0,
    )
    ch = Channel(proc, mode="k3")
    return ch


def launch_k2(executor_path: str | Path, loader: str) -> Channel:
    """K2 bootstrap path: fixed loader string + blob over stdin."""
    proc = subprocess.Popen(
        [sys.executable, "-I", "-S", "-c", loader],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        bufsize=0,
    )
    # Send bootstrap blob: "<len>\\n<bytes>"
    blob = Path(executor_path).read_bytes()
    assert proc.stdin is not None
    proc.stdin.write(f"{len(blob)}\n".encode() + blob)
    proc.stdin.flush()
    ch = Channel(proc, mode="k2")
    return ch
