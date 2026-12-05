"""K3 executor — stdlib-only, Python 3.9+, framed protocol v1.

Wire protocol (design §5.2):
  frame = u32 BE len | u8 kind | u32 BE rid | payload
  kind: 0x01 JSON control, 0x02 stdin chunk, 0x03 stdout chunk,
        0x04 stderr chunk, 0x05 stream EOF, 0x06 file chunk, 0x07 fd3 ctx
  Bootstrap (only for K2 path): "<len>\\n<blob>" then hash check; K3 path
  execs this file directly as Subsystem — no bootstrap needed.

Requests (JSON, kind 0x01): hello, exec, file_put, file_get, stat, list, signal, probe
Responses mirror spec. Children use start_new_session=True; timeout kills pgrp;
stdin EOF kills all live pgrps and exits (C-13 teeth).
"""
from __future__ import annotations

import hashlib
import json
import os
import signal
import struct
import subprocess
import sys
import threading
import time
from pathlib import Path

VERSION = 1
MAX_FRAME = 1 << 20  # 1 MiB per frame
BUILTIN_EXECUTOR_SHA256 = ""  # filled by build; empty means skip self-check in dev

KIND_CTRL = 0x01
KIND_STDIN = 0x02
KIND_STDOUT = 0x03
KIND_STDERR = 0x04
KIND_EOF = 0x05
KIND_FILE = 0x06
KIND_FD3 = 0x07

# Global live pgroups for EOF-kill
_live_pgroups: set[int] = set()
_lock = threading.Lock()


def _write_frame(kind: int, rid: int, payload: bytes) -> None:
    body = struct.pack("!BI", kind, rid) + payload
    sys.stdout.buffer.write(struct.pack("!I", len(body)) + body)
    sys.stdout.buffer.flush()


def _read_exact(n: int) -> bytes | None:
    buf = b""
    while len(buf) < n:
        chunk = sys.stdin.buffer.read(n - len(buf))
        if not chunk:
            return None
        buf += chunk
    return buf


def _read_frame():
    hdr = _read_exact(4)
    if hdr is None:
        return None
    (ln,) = struct.unpack("!I", hdr)
    if ln > MAX_FRAME + 9:
        sys.stderr.write(f"frame too large: {ln}\n")
        sys.exit(1)
    body = _read_exact(ln)
    if body is None:
        return None
    kind = body[0]
    (rid,) = struct.unpack("!I", body[1:5])
    payload = body[5:]
    return kind, rid, payload


def _error(rid: int, kind: str, detail: str) -> None:
    _write_frame(KIND_CTRL, rid, json.dumps({"error": {"kind": kind, "detail": detail}}).encode())


def _handle_exec(rid: int, req: dict) -> None:
    argv = req.get("argv")
    if not isinstance(argv, list) or not argv or not all(isinstance(a, str) for a in argv):
        _error(rid, "BAD_REQUEST", "argv must be non-empty list of strings")
        return
    cwd = req.get("cwd")
    if cwd is not None and not isinstance(cwd, str):
        _error(rid, "BAD_REQUEST", "cwd must be string")
        return
    env_overlay = req.get("env_overlay") or req.get("env") or {}
    stdin_data = req.get("stdin")
    timeout_ms = req.get("timeout_ms") or req.get("timeout", 120) * 1000 if isinstance(req.get("timeout"), (int, float)) else req.get("timeout_ms", 120000)
    if isinstance(req.get("timeout_ms"), (int, float)):
        timeout_ms = int(req["timeout_ms"])
    elif isinstance(req.get("timeout"), (int, float)):
        timeout_ms = int(req["timeout"] * 1000)
    deadline_ms = req.get("deadline_ms")
    if deadline_ms is not None:
        # honour smallest
        if timeout_ms is None:
            timeout_ms = int(deadline_ms)
        else:
            timeout_ms = min(int(timeout_ms), int(deadline_ms))

    env = None
    if env_overlay:
        env = os.environ.copy()
        env.update({k: str(v) for k, v in env_overlay.items() if isinstance(k, str)})

    t0 = time.monotonic()
    try:
        proc = subprocess.Popen(
            argv,
            stdin=subprocess.PIPE if stdin_data is not None else None,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            cwd=cwd,
            env=env,
            start_new_session=True,
        )
    except FileNotFoundError as e:
        _write_frame(KIND_CTRL, rid, json.dumps({"exit": 127, "signal": None, "timed_out": False, "duration_ms": 0, "stdout_bytes": 0, "stderr_bytes": 0, "stdout_sha256": hashlib.sha256(b"").hexdigest(), "stderr": str(e)}).encode())
        return
    except Exception as e:
        _error(rid, "INTERNAL", str(e))
        return

    pgid = proc.pid
    with _lock:
        _live_pgroups.add(pgid)

    stdin_bytes = None
    if isinstance(stdin_data, str):
        stdin_bytes = stdin_data.encode()
    elif isinstance(stdin_data, bytes):
        stdin_bytes = stdin_data

    timed_out = False
    try:
        stdout_b, stderr_b = proc.communicate(input=stdin_bytes, timeout=(timeout_ms / 1000) if timeout_ms else None)
    except subprocess.TimeoutExpired:
        timed_out = True
        try:
            os.killpg(pgid, signal.SIGTERM)
        except OSError:
            pass
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            try:
                os.killpg(pgid, signal.SIGKILL)
            except OSError:
                pass
            proc.wait()
        stdout_b = b""
        stderr_b = b""
        try:
            # drain if available
            if proc.stdout:
                stdout_b = proc.stdout.read() or b""
            if proc.stderr:
                stderr_b = proc.stderr.read() or b""
        except Exception:
            pass
        proc.poll()

    with _lock:
        _live_pgroups.discard(pgid)

    exit_code = proc.returncode
    sig = None
    if exit_code is not None and exit_code < 0:
        sig = -exit_code
        exit_code = 128 + sig

    duration_ms = int((time.monotonic() - t0) * 1000)
    # Stream stdout/stderr as chunks if non-empty (for fidelity), then control response
    if stdout_b:
        # chunk at 64k
        for i in range(0, len(stdout_b), 65536):
            _write_frame(KIND_STDOUT, rid, stdout_b[i:i+65536])
    if stderr_b:
        for i in range(0, len(stderr_b), 65536):
            _write_frame(KIND_STDERR, rid, stderr_b[i:i+65536])
    _write_frame(KIND_EOF, rid, b"")
    resp = {
        "exit": exit_code if exit_code is not None else -1,
        "signal": sig,
        "timed_out": timed_out,
        "duration_ms": duration_ms,
        "stdout_bytes": len(stdout_b or b""),
        "stderr_bytes": len(stderr_b or b""),
        "stdout_sha256": hashlib.sha256(stdout_b or b"").hexdigest(),
        "stderr_sha256": hashlib.sha256(stderr_b or b"").hexdigest(),
    }
    _write_frame(KIND_CTRL, rid, json.dumps(resp).encode())


def _handle_file_put(rid: int, req: dict) -> None:
    path = req.get("path")
    size = req.get("size")
    sha256 = req.get("sha256")
    mode = req.get("mode", 0o644)
    mkdir = req.get("mkdir", False)
    if not isinstance(path, str) or not path:
        _error(rid, "BAD_REQUEST", "path required")
        return
    # C-7 protected paths (minimal for spike)
    protected = ["/etc/ssh/", "/etc/sudoers", ".ssh/", "litellm/config.yaml"]
    for pat in protected:
        if pat in path:
            _error(rid, "EACCES", f"protected path: {pat}")
            return
    if mkdir:
        Path(path).parent.mkdir(parents=True, exist_ok=True)
    # Expect file chunks on KIND_FILE with same rid, then EOF
    received = bytearray()
    while True:
        frm = _read_frame()
        if frm is None:
            return
        k, r2, payload = frm
        if r2 != rid:
            # not for this transfer — protocol violation
            _error(rid, "BAD_REQUEST", "interleaved rid during file_put")
            return
        if k == KIND_FILE:
            received.extend(payload)
        elif k == KIND_EOF:
            break
        else:
            _error(rid, "BAD_REQUEST", f"unexpected kind {k} during file_put")
            return
    if size is not None and len(received) != int(size):
        _error(rid, "BAD_REQUEST", f"size mismatch: expected {size}, got {len(received)}")
        return
    got_hash = hashlib.sha256(received).hexdigest()
    if sha256 and got_hash != sha256:
        _error(rid, "BAD_REQUEST", f"sha256 mismatch: expected {sha256}, got {got_hash}")
        return
    # atomic write
    tmp = path + ".tmp.rexec"
    try:
        with open(tmp, "wb") as f:
            f.write(received)
            f.flush()
            os.fsync(f.fileno())
        os.rename(tmp, path)
        if mode:
            os.chmod(path, int(mode))
    except Exception as e:
        _error(rid, "EACCES", str(e))
        return
    _write_frame(KIND_CTRL, rid, json.dumps({"bytes": len(received), "sha256": got_hash}).encode())


def _handle_file_get(rid: int, req: dict) -> None:
    path = req.get("path")
    max_bytes = req.get("max_bytes", 10 * 1024 * 1024)
    if not isinstance(path, str) or not path:
        _error(rid, "BAD_REQUEST", "path required")
        return
    try:
        data = Path(path).read_bytes()
    except FileNotFoundError:
        _error(rid, "ENOENT", f"not found: {path}")
        return
    except PermissionError as e:
        _error(rid, "EACCES", str(e))
        return
    if len(data) > int(max_bytes):
        _error(rid, "LIMIT", f"file too large: {len(data)} > {max_bytes}")
        return
    h = hashlib.sha256(data).hexdigest()
    # Send file chunks
    for i in range(0, len(data), 65536):
        _write_frame(KIND_FILE, rid, data[i:i+65536])
    _write_frame(KIND_EOF, rid, b"")
    _write_frame(KIND_CTRL, rid, json.dumps({"bytes": len(data), "sha256": h}).encode())


def _handle_stat(rid: int, req: dict) -> None:
    path = req.get("path")
    if not isinstance(path, str):
        _error(rid, "BAD_REQUEST", "path required")
        return
    p = Path(path)
    if not p.exists():
        _error(rid, "ENOENT", f"not found: {path}")
        return
    st = p.stat()
    _write_frame(KIND_CTRL, rid, json.dumps({"exists": True, "size": st.st_size, "mode": oct(st.st_mode), "is_dir": p.is_dir()}).encode())


def _handle_list(rid: int, req: dict) -> None:
    path = req.get("path")
    if not isinstance(path, str):
        _error(rid, "BAD_REQUEST", "path required")
        return
    p = Path(path)
    if not p.exists():
        _error(rid, "ENOENT", f"not found: {path}")
        return
    if not p.is_dir():
        _error(rid, "BAD_REQUEST", "not a directory")
        return
    entries = sorted(e.name for e in p.iterdir())
    _write_frame(KIND_CTRL, rid, json.dumps({"entries": entries}).encode())


def main() -> None:
    # Optional self-hash check when invoked via K2 bootstrap (loader already checked, but double-check for K3 drift)
    executor_path = Path(__file__).resolve()
    executor_bytes = executor_path.read_bytes()
    executor_sha256 = hashlib.sha256(executor_bytes).hexdigest()

    # Hello is sent unsolicited on start (K3: after launch; K2: after blob exec)
    # But spec says client sends hello first; we wait for it to keep ordering simple.
    # To support both, we send hello proactively as welcome, then handle client hello as probe.
    import platform
    import getpass

    hello = {
        "v": VERSION,
        "executor_sha256": executor_sha256,
        "python": platform.python_version(),
        "os": platform.system(),
        "arch": platform.machine(),
        "uid": os.getuid() if hasattr(os, "getuid") else None,
        "user": getpass.getuser() if hasattr(getpass, "getuser") else None,
        "home": os.path.expanduser("~"),
        "verbs": ["exec", "file_put", "file_get", "stat", "list", "signal", "probe"],
        "limits": {"max_frame": MAX_FRAME, "max_inflight": 1},
    }
    _write_frame(KIND_CTRL, 0, json.dumps({"hello": hello}).encode())

    while True:
        frm = _read_frame()
        if frm is None:
            # EOF — C-13: kill all live pgroups and exit
            with _lock:
                for pgid in list(_live_pgroups):
                    try:
                        os.killpg(pgid, signal.SIGKILL)
                    except OSError:
                        pass
            sys.exit(0)
        kind, rid, payload = frm
        if kind != KIND_CTRL:
            # Only control frames initiate requests (file_put data follows its control)
            _error(rid, "BAD_REQUEST", f"unexpected kind {kind} outside file transfer")
            continue
        try:
            req = json.loads(payload.decode())
        except Exception as e:
            _error(rid, "BAD_REQUEST", f"invalid JSON: {e}")
            continue

        verb = req.get("verb") or req.get("v") or ""
        # hello from client
        if "session_id" in req or req.get("verb") == "hello" or "hello" in req:
            # Acknowledge hello, echo our hello again for client convenience
            _write_frame(KIND_CTRL, rid, json.dumps({"hello": hello, "ok": True}).encode())
            continue
        if verb == "exec":
            _handle_exec(rid, req)
        elif verb == "file_put":
            _handle_file_put(rid, req)
        elif verb == "file_get":
            _handle_file_get(rid, req)
        elif verb == "stat":
            _handle_stat(rid, req)
        elif verb == "list":
            _handle_list(rid, req)
        elif verb == "probe":
            _write_frame(KIND_CTRL, rid, json.dumps({"hello": hello}).encode())
        elif verb == "signal":
            _error(rid, "BAD_REQUEST", "signal not yet implemented")
        else:
            _error(rid, "BAD_REQUEST", f"unknown verb: {verb!r}")


if __name__ == "__main__":
    main()
