#!/usr/bin/env python3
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

import ctypes
import hashlib
import json
import os
import posixpath
import select
import signal
import struct
import subprocess
import sys
import threading
import time
from pathlib import Path

VERSION = 1
MAX_FRAME = 1 << 20  # 1 MiB per frame
MAX_TIMEOUT_MS = 120_000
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
_pending_frames: list = []  # buffered frames for per-rid state machine (R2-3 fix)
_recent_failed_rids: dict[int, float] = {}  # rid -> expiry monotonic (stray FILE/EOF window)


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


def _drain_stray_file_frames(rid: int, pending: list | None = None) -> None:
    """After an early file_put error, drain any FILE/EOF frames the client already sent.

    Uses select() with deadline — no orphan reader threads.  Any frame for a
    different rid is stashed in pending for the main loop.
    """
    if pending is None:
        pending = _pending_frames
    deadline = time.monotonic() + 0.5
    fd = sys.stdin.fileno()
    while time.monotonic() < deadline:
        remain = deadline - time.monotonic()
        if remain <= 0:
            break
        rlist, _, _ = select.select([fd], [], [], min(remain, 0.05))
        if not rlist:
            continue
        frm = _read_frame()
        if frm is None:
            return
        k, r2, _ = frm
        if r2 != rid:
            pending.append(frm)
            return
        if k == KIND_EOF:
            return
        # KIND_FILE for this rid — discard and keep draining until EOF or deadline
    # Record window so late-arriving stray frames for this rid are silently discarded in main loop
    with _lock:
        _recent_failed_rids[rid] = time.monotonic() + 2.0




# -- F4 fix: proper path normalization for protected-path check --------------
_PROTECTED_PREFIXES = [
    "/etc/ssh/",
    "/etc/sudoers",
    "/etc/shadow",
    "/etc/passwd",
]
_PROTECTED_SUBSTRINGS = [
    ".ssh/",
    "litellm/config.yaml",
]


def _resolve_for_guard(path: str) -> str:
    """Absolutize (join cwd if relative) then realpath (resolves symlinks)."""
    if not os.path.isabs(path):
        path = os.path.join(os.getcwd(), path)
    return os.path.realpath(path)


def _is_protected(path: str) -> str | None:
    """Return matching protected pattern or None. Operates on resolved absolute path."""
    rp = _resolve_for_guard(path)
    for pat in _PROTECTED_PREFIXES:
        pat_norm = posixpath.normpath(pat)
        if rp == pat_norm or rp.startswith(pat_norm.rstrip("/") + "/"):
            return pat
        if pat == "/etc/sudoers" and (rp == "/etc/sudoers" or rp.startswith("/etc/sudoers")):
            return pat
    for pat in _PROTECTED_SUBSTRINGS:
        if pat in rp:
            return pat
    return None


def _pdeathsig_preexec():
    """Set PDEATHSIG=SIGKILL so children die if executor is SIGKILLed."""
    try:
        libc = ctypes.CDLL("libc.so.6", use_errno=True)
        # prctl(PR_SET_PDEATHSIG, SIGKILL) = 1, 9
        libc.prctl(1, signal.SIGKILL)
    except Exception:
        pass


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
        if timeout_ms is None:
            timeout_ms = int(deadline_ms)
        else:
            timeout_ms = min(int(timeout_ms), int(deadline_ms))
    # R2-2: clamp timeout_ms<=0 to max (unbounded communicate is not allowed)
    if timeout_ms is not None and isinstance(timeout_ms, (int, float)) and int(timeout_ms) <= 0:
        timeout_ms = MAX_TIMEOUT_MS
    # Also clamp any remaining None/0 to max via same logic downstream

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
            preexec_fn=_pdeathsig_preexec,
            close_fds=True,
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
    # R2-2: stdin-EOF watchdog inside exec wait — poll on stdin, SIGKILL live pgroups immediately
    stdin_fd = sys.stdin.fileno()
    _eof_fired = threading.Event()

    def _watch_stdin_eof():
        try:
            # blocking peek: use poll to avoid consuming valid data
            p = select.poll()
            p.register(stdin_fd, select.POLLIN | select.POLLHUP | select.POLLERR)
            while not _eof_fired.is_set() and proc.poll() is None:
                ev = p.poll(100)
                if not ev:
                    continue
                _, mask = ev[0]
                if mask & (select.POLLHUP | select.POLLERR):
                    with _lock:
                        for pg in list(_live_pgroups):
                            try:
                                os.killpg(pg, signal.SIGKILL)
                            except OSError:
                                pass
                    _eof_fired.set()
                    break
                # POLLIN without HUP means unexpected data during exec — ignore
        except Exception:
            pass

    _watcher = threading.Thread(target=_watch_stdin_eof, daemon=True)
    _watcher.start()
    def _stdin_eof() -> bool:
        return _eof_fired.is_set()

    # R3-2: drain pipes while polling (reader threads) to avoid 64KiB deadlock
    stdout_chunks: list[bytes] = []
    stderr_chunks: list[bytes] = []

    def _drain_pipe(pipe, buf: list[bytes]):
        try:
            while True:
                ch = pipe.read(65536)
                if not ch:
                    break
                buf.append(ch)
        except Exception:
            pass

    t_out = threading.Thread(target=_drain_pipe, args=(proc.stdout, stdout_chunks), daemon=True)
    t_err = threading.Thread(target=_drain_pipe, args=(proc.stderr, stderr_chunks), daemon=True)
    t_out.start()
    t_err.start()

    # R4-1: stdin feed must not block the deadline-checked poll loop — use a helper thread
    # that swallows exceptions (same pattern as stdout/stderr drain threads).
    timeout_s = (timeout_ms / 1000) if timeout_ms else (MAX_TIMEOUT_MS / 1000)
    deadline = t0 + timeout_s

    def _feed_stdin(pipe, data: bytes):
        try:
            pipe.write(data)
            try:
                pipe.close()
            except Exception:
                pass
        except Exception:
            pass

    t_in = None
    if stdin_bytes is not None and proc.stdin is not None:
        t_in = threading.Thread(target=_feed_stdin, args=(proc.stdin, stdin_bytes), daemon=True)
        t_in.start()

    def _collect_drained() -> tuple[bytes, bytes]:
        t_out.join(timeout=2)
        t_err.join(timeout=2)
        return b"".join(stdout_chunks), b"".join(stderr_chunks)

    try:
        eof_killed = False
        while proc.poll() is None:
            if _stdin_eof():
                with _lock:
                    for pg in list(_live_pgroups):
                        try:
                            os.killpg(pg, signal.SIGKILL)
                        except OSError:
                            pass
                eof_killed = True
                break
            if time.monotonic() >= deadline:
                raise subprocess.TimeoutExpired(proc.args, timeout_s)
            time.sleep(0.05)
        if eof_killed:
            try:
                proc.wait(timeout=1)
            except Exception:
                pass
            with _lock:
                _live_pgroups.discard(pgid)
            sys.exit(0)
        if _eof_fired.is_set():
            sys.exit(0)
        # normal completion: collect drained output
        stdout_b, stderr_b = _collect_drained()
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
        stdout_b, stderr_b = _collect_drained()
        proc.poll()
    with _lock:
        _live_pgroups.discard(pgid)

    exit_code = proc.returncode
    sig = None
    if exit_code is not None and exit_code < 0:
        sig = -exit_code
        exit_code = 128 + sig

    duration_ms = int((time.monotonic() - t0) * 1000)
    if stdout_b:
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
        _drain_stray_file_frames(rid)
        return
    # F3 fix: require sha256 — client must supply digest
    if not isinstance(sha256, str) or not sha256:
        _error(rid, "BAD_REQUEST", "sha256 required for file_put")
        _drain_stray_file_frames(rid)
        return
    if size is None:
        _error(rid, "BAD_REQUEST", "size required for file_put")
        _drain_stray_file_frames(rid)
        return
    # R2-5 fix: size must be int, not crash
    try:
        size = int(size)
    except Exception:
        _error(rid, "BAD_REQUEST", f"size must be integer, got {size!r}")
        _drain_stray_file_frames(rid)
        return
    # R3-1: resolve path, guard-check RESOLVED, only then mkdir — zero side effects before authz
    resolved = _resolve_for_guard(path)
    prot = _is_protected(resolved)
    if prot:
        _error(rid, "EACCES", f"protected path: {prot}")
        _drain_stray_file_frames(rid)
        return
    if mkdir:
        try:
            Path(resolved).parent.mkdir(parents=True, exist_ok=True)
        except Exception:
            pass
    # Expect file chunks on KIND_FILE with same rid, then EOF
    received = bytearray()
    while True:
        frm = _read_frame()
        if frm is None:
            return
        k, r2, payload = frm
        if r2 != rid:
            _error(rid, "BAD_REQUEST", "interleaved rid during file_put")
            return
        if k == KIND_FILE:
            received.extend(payload)
        elif k == KIND_EOF:
            break
        else:
            _error(rid, "BAD_REQUEST", f"unexpected kind {k} during file_put")
            return
    if len(received) != int(size):
        _error(rid, "BAD_REQUEST", f"size mismatch: expected {size}, got {len(received)}")
        return
    got_hash = hashlib.sha256(received).hexdigest()
    if got_hash != sha256:
        _error(rid, "BAD_REQUEST", f"sha256 mismatch: expected {sha256}, got {got_hash}")
        return
    tmp = resolved + ".tmp.rexec"
    try:
        with open(tmp, "wb") as f:
            f.write(received)
            f.flush()
            os.fsync(f.fileno())
        os.rename(tmp, resolved)
        if mode:
            os.chmod(resolved, int(mode))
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
    try:
        executor_path = Path(__file__).resolve()
        executor_bytes = executor_path.read_bytes()
        executor_sha256 = hashlib.sha256(executor_bytes).hexdigest()
    except Exception:
        # When bootstrapped via K2 (compile/exec), __file__ is not defined
        try:
            executor_sha256 = BUILTIN_EXECUTOR_SHA256 or "k2-bootstrapped"
        except Exception:
            executor_sha256 = "unknown"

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
        if _pending_frames:
            frm = _pending_frames.pop(0)
        else:
            frm = _read_frame()
        if frm is None:
            with _lock:
                for pgid in list(_live_pgroups):
                    try:
                        os.killpg(pgid, signal.SIGKILL)
                    except OSError:
                        pass
            sys.exit(0)
        kind, rid, payload = frm
        if kind != KIND_CTRL:
            # Discard stray FILE/EOF that arrived after drain window for a recently-failed rid
            with _lock:
                exp = _recent_failed_rids.get(rid, 0)
                if exp and time.monotonic() < exp:
                    if exp and kind in (KIND_FILE, KIND_EOF):
                        # last stray for this rid is EOF — clear window early
                        if kind == KIND_EOF:
                            _recent_failed_rids.pop(rid, None)
                        continue
                    # also discard if expired
                elif exp and time.monotonic() >= exp:
                    _recent_failed_rids.pop(rid, None)
            _error(rid, "BAD_REQUEST", f"unexpected kind {kind} outside file transfer")
            continue
        try:
            req = json.loads(payload.decode())
        except Exception as e:
            _error(rid, "BAD_REQUEST", f"invalid JSON: {e}")
            continue
        # Guard: req must be a dict
        if not isinstance(req, dict):
            _error(rid, "BAD_REQUEST", "request must be JSON object")
            continue

        # hello dispatch — only verb==hello is hello, not any request carrying a "hello" key
        verb = req.get("verb") or req.get("v") or ""
        if verb == "hello":
            _write_frame(KIND_CTRL, rid, json.dumps({"hello": hello, "ok": True}).encode())
            continue
        # Also handle hello sent as {"hello": {...}} without verb (legacy)
        if not verb and "hello" in req and len(req) == 1:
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
        elif verb == "hello":
            _write_frame(KIND_CTRL, rid, json.dumps({"hello": hello, "ok": True}).encode())
        elif verb == "signal":
            _error(rid, "BAD_REQUEST", "signal not yet implemented")
        else:
            _error(rid, "BAD_REQUEST", f"unknown verb: {verb!r}")


if __name__ == "__main__":
    main()
