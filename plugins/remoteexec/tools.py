"""Hermes tool verbs for remoteexec — RX-2b.

Tools:
  remote_exec(host, argv, stdin?, cwd?, env?, timeout?) -> {exit, stdout, stderr, signal, timed_out, duration_ms}
  remote_file(host, action=put|get|stat, path, content?, local_path?, mode?, mkdir?)
  remote_ctx(host, action=open|close|cd|setenv|unsetenv|show, session_id?, cwd?, env?/key/value?)
  remote_shell(host, script, interpreter?, cwd?, env?, timeout?) — explicit shell escape hatch, audit shell=true

All verbs: policy check, audit line, twin demo friendly.

Twin mode: when REAL_SSH is unavailable, channel is simulated via launch_k3 direct spawn.
Host resolution: if hosts.yaml missing, any host that is not ga01/localhost is allowed as nonprod (twin convenience).
"""
from __future__ import annotations

import hashlib
import json
import os
import time
from pathlib import Path
from typing import Any

from .audit import AuditRecord, AuditSink
from .policy import evaluate as policy_evaluate, HostEntry


def _hermes_ctx() -> dict:
    """Best-effort hermes identity from env/gateway."""
    return {
        "profile": os.environ.get("HERMES_PROFILE", os.environ.get("HERMES_TENANT", "test")),
        "card": os.environ.get("HERMES_KANBAN_TASK", "t_test"),
        "session_id": os.environ.get("HERMES_SESSION_ID", "local-test"),
    }


def _load_policy_and_hosts():
    from .policy import load_policy, load_hosts
    try:
        from hermes_constants import get_hermes_home
        base = Path(get_hermes_home()) / "remoteexec"
    except Exception:
        base = Path.home() / ".hermes" / "remoteexec"
    pol = load_policy(base / "policy.yaml")
    hosts: dict = {}
    hosts_path = base / "hosts.yaml"
    if hosts_path.exists():
        hosts = load_hosts(hosts_path)
        try:
            raw = hosts_path.read_text().strip()
            if raw and not hosts:
                hosts["_unparseable_registry"] = HostEntry(name="_sentinel", host_class="nonprod", reach=[], address="")  # type: ignore[assignment]
        except Exception:
            pass
    return pol, hosts, base


def _resolve_host(host: str, hosts: dict, policy: dict) -> HostEntry | None:
    if "_unparseable_registry" in hosts:
        return None
    if host in hosts:
        return hosts[host]
    if os.environ.get("HERMES_REMOTEEXEC_ALLOW_UNKNOWN_HOSTS") == "1":
        return HostEntry(name=host, host_class="nonprod", reach=[os.environ.get("HERMES_PROFILE", "")], address=host)
    return None


def _policy_check(profile: str, host: str, verb: str, argv=None, script=None, interpreter=None, file_path=None, pty=False) -> tuple[bool, Any]:
    policy, hosts, _ = _load_policy_and_hosts()
    he = _resolve_host(host, hosts, policy)
    eff_hosts = dict(hosts)
    if he and host not in eff_hosts:
        eff_hosts[host] = he
    dec = policy_evaluate(profile=profile, host=host, verb=verb, argv=argv, script=script, interpreter=interpreter, file_path=file_path, pty=pty, policy=policy, hosts=eff_hosts)
    return dec.allowed, dec


def _audit_sink() -> AuditSink:
    _, _, base = _load_policy_and_hosts()
    sink_path = base / "audit.jsonl"
    intake_path = base / "intake.jsonl"
    return AuditSink(sink_path, intake_path)


def _audit_write(verb: str, host: str, argv=None, script=None, interpreter=None, exit_code=None, stdout=b"", stderr=b"", cwd=None, env_keys=None, policy_decision="", timed_out=False, signal=None, outcome="ok"):
    ctx = _hermes_ctx()
    sink = _audit_sink()
    rec = AuditRecord(
        profile=ctx["profile"], card=ctx["card"], session_id=ctx["session_id"],
        host=host, verb=verb, argv=list(argv) if argv else None,
        script_sha256=hashlib.sha256(script.encode() if isinstance(script, str) else script).hexdigest() if script else None,
        shell=(verb in ("remote_shell", "remote_script") or script is not None),
        interpreter=interpreter, cwd=cwd, env_keys=list(env_keys or []),
        exit=exit_code, signal=signal, timed_out=timed_out,
        policy_decision=policy_decision, stdout_sha256=hashlib.sha256(stdout or b"").hexdigest() if isinstance(stdout, (bytes, bytearray)) else hashlib.sha256((stdout or "").encode()).hexdigest() if isinstance(stdout, str) else None,
        stderr_sha256=hashlib.sha256(stderr or b"").hexdigest() if isinstance(stderr, (bytes, bytearray)) else None,
        bytes_in=len(script.encode()) if isinstance(script, str) else len(script or b""),
        bytes_out=len(stdout or b"") if isinstance(stdout, (bytes, bytearray)) else len((stdout or "").encode()),
        utc_start=time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        utc_end=time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        outcome=outcome,
    )
    # fill utc properly
    from datetime import datetime, timezone
    now = datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
    rec.utc_start = now
    rec.utc_end = now
    try:
        sink.write(rec)
    except Exception as e:
        import sys as _sys
        try:
            _sys.stderr.write(f"[audit-failed] {e}\n")
            _sys.stderr.flush()
        except Exception:
            pass
        raise
    return rec


def _get_channel(host: str):
    """Get or create channel to host. Twin: direct spawn of executor file."""
    from .channel import launch_k3
    # executor path is bundled
    exec_path = Path(__file__).with_name("rexec_executor.py")
    ch = launch_k3(exec_path)
    ctx = _hermes_ctx()
    ch.handshake(session_id=ctx["session_id"], profile=ctx["profile"], card=ctx["card"])
    return ch


# ---- Tool handlers (synchronous) ------------------------------------------------

def handle_remote_exec(host: str = "", argv: list[str] | None = None, stdin: str | None = None, cwd: str | None = None, env: dict | None = None, timeout: int | float | None = None, session_id: str | None = None, **kwargs) -> dict:
    """remote_exec(argv, stdin?, cwd?, env?, timeout?) -> {exit, stdout, stderr}"""
    # Normalize
    if argv is None:
        argv = kwargs.get("argv")
    if argv is None:
        return {"error": {"kind": "BAD_REQUEST", "detail": "argv required"}, "exit": -1}
    if not isinstance(argv, list) or not argv or not all(isinstance(a, str) for a in argv):
        return {"error": {"kind": "BAD_REQUEST", "detail": "argv must be non-empty list of strings"}, "exit": -1}
    # B2: timeout is seconds only (frozen API §5.3); reject <=0
    timeout_ms = None
    if timeout is not None:
        try:
            tv = float(timeout)
        except Exception:
            return {"error": {"kind": "BAD_REQUEST", "detail": f"timeout must be number, got {timeout!r}"}, "exit": -1}
        if tv <= 0:
            return {"error": {"kind": "BAD_REQUEST", "detail": f"timeout must be >0, got {timeout!r}"}, "exit": -1}
        timeout_ms = int(tv * 1000)
    else:
        timeout_ms = kwargs.get("timeout_ms", 120000)
        if isinstance(timeout_ms, str):
            return {"error": {"kind": "BAD_REQUEST", "detail": f"timeout_ms must be number, got {timeout_ms!r}"}, "exit": -1}
        timeout_ms = int(timeout_ms)

    ctx = _hermes_ctx()
    profile = ctx["profile"]
    eff_session = session_id or ctx["session_id"]
    host = host or kwargs.get("host") or "twin"

    # Session cwd/env merge
    try:
        from .session import get_store
        store = get_store()
        cwd, env = store.effective_cwd_env(profile, host, eff_session, cwd, env)
    except Exception:
        pass

    allowed, dec = _policy_check(profile, host, "exec", argv=argv)
    if not allowed:
        try:
            _audit_write("exec", host, argv=argv, exit_code=None, cwd=cwd, env_keys=list((env or {}).keys()), policy_decision=dec.reason, outcome="refused")
        except Exception as ae:
            return {"error": {"kind": "INTERNAL", "detail": f"audit_failed: {ae}"}, "exit": -1, "stdout": "", "stderr": "", "audit_failed": True}
        return {"error": {"kind": "REFUSED", "detail": dec.reason}, "exit": -1, "stdout": "", "stderr": ""}

    # Channel exec
    try:
        ch = _get_channel(host)
        res = ch.exec(argv=argv, stdin=stdin, cwd=cwd, env=env, timeout_ms=timeout_ms)
        ch.close()
        try:
            _audit_write("exec", host, argv=argv, exit_code=res.get("exit"), stdout=res.get("stdout_bytes_raw", b""), stderr=res.get("stderr_bytes_raw", b""), cwd=cwd, env_keys=list((env or {}).keys()), policy_decision="allowed", timed_out=res.get("timed_out", False), signal=res.get("signal"))
        except Exception as ae:
            return {"exit": res.get("exit"), "stdout": res.get("stdout", ""), "stderr": res.get("stderr", ""), "signal": res.get("signal"), "timed_out": res.get("timed_out", False), "duration_ms": res.get("duration_ms", 0), "error": {"kind": "INTERNAL", "detail": f"audit_failed: {ae}"}, "audit_failed": True}
        return {"exit": res.get("exit"), "stdout": res.get("stdout", ""), "stderr": res.get("stderr", ""), "signal": res.get("signal"), "timed_out": res.get("timed_out", False), "duration_ms": res.get("duration_ms", 0)}
    except Exception as e:
        try:
            _audit_write("exec", host, argv=argv, exit_code=None, cwd=cwd, env_keys=list((env or {}).keys()), policy_decision=f"error: {e}", outcome="error")
        except Exception:
            pass
        return {"error": {"kind": "INTERNAL", "detail": str(e)}, "exit": -1, "stdout": "", "stderr": ""}


def handle_remote_file(host: str = "", action: str = "", path: str = "", content: str | bytes | None = None, local_path: str | None = None, mode: int | None = None, mkdir: bool = True, **kwargs) -> dict:
    """remote_file put/get with sha256 verify"""
    host = host or kwargs.get("host") or "twin"
    action = action or kwargs.get("verb") or kwargs.get("action") or "put"
    path = path or kwargs.get("path") or kwargs.get("remote_path") or ""
    if not path:
        return {"error": {"kind": "BAD_REQUEST", "detail": "path required"}}
    if action not in ("put", "get", "stat", "list"):
        # also accept file_put/file_get
        if action in ("file_put", "put"):
            action = "put"
        elif action in ("file_get", "get"):
            action = "get"
        else:
            return {"error": {"kind": "BAD_REQUEST", "detail": f"unknown action {action!r}"}}

    ctx = _hermes_ctx()
    profile = ctx["profile"]

    # Validation for R2-5: size must be int if provided
    if "size" in kwargs and kwargs["size"] is not None:
        try:
            int(kwargs["size"])
        except Exception:
            _audit_write("file_put", host, exit_code=None, policy_decision=f"BAD_REQUEST size must be int: {kwargs['size']!r}", outcome="refused")
            return {"error": {"kind": "BAD_REQUEST", "detail": f"size must be integer, got {kwargs['size']!r}"}}

    # Policy check
    verb = "file_put" if action == "put" else "file_get" if action == "get" else action
    allowed, dec = _policy_check(profile, host, verb, file_path=path)
    if not allowed:
        _audit_write(verb, host, exit_code=None, policy_decision=dec.reason, outcome="refused")
        return {"error": {"kind": "REFUSED", "detail": dec.reason}}

    try:
        ch = _get_channel(host)
        if action == "put":
            if content is not None:
                data = content.encode() if isinstance(content, str) else bytes(content)
            elif local_path:
                data = Path(local_path).read_bytes()
            elif "data" in kwargs and kwargs["data"] is not None:
                d = kwargs["data"]
                data = d.encode() if isinstance(d, str) else bytes(d)
            else:
                ch.close()
                return {"error": {"kind": "BAD_REQUEST", "detail": "content or local_path required for put"}}
            # Validate mode
            if mode is not None:
                try:
                    mode = int(mode)
                except Exception:
                    ch.close()
                    return {"error": {"kind": "BAD_REQUEST", "detail": f"mode must be integer, got {mode!r}"}}
            res = ch.file_put(path, data, mkdir=mkdir)
            ch.close()
            if "error" in res:
                _audit_write("file_put", host, exit_code=None, policy_decision=res["error"].get("detail",""), outcome="error")
                return res
            # Verify sha256 locally
            h = hashlib.sha256(data).hexdigest()
            if res.get("sha256") != h:
                _audit_write("file_put", host, exit_code=None, policy_decision="sha256 mismatch", outcome="error")
                return {"error": {"kind": "BAD_REQUEST", "detail": f"sha256 mismatch: expected {h}, got {res.get('sha256')}"}}
            _audit_write("file_put", host, exit_code=0, policy_decision="allowed")
            return res
        elif action == "get":
            res, data = ch.file_get(path)
            ch.close()
            if "error" in res:
                _audit_write("file_get", host, exit_code=None, policy_decision=res["error"].get("detail",""), outcome="error")
                return res
            # Verify sha256
            h = hashlib.sha256(data).hexdigest()
            if res.get("sha256") and res["sha256"] != h:
                return {"error": {"kind": "BAD_REQUEST", "detail": f"sha256 mismatch on get: {h} vs {res['sha256']}"}}
            _audit_write("file_get", host, exit_code=0, policy_decision="allowed")
            if local_path:
                Path(local_path).write_bytes(data)
                return {"bytes": len(data), "sha256": h, "local_path": local_path}
            try:
                text = data.decode()
            except Exception:
                text = data.decode(errors="surrogateescape")
            return {"bytes": len(data), "sha256": h, "content": text, "data": data}
        elif action == "stat":
            res = ch.stat(path)
            ch.close()
            _audit_write("stat", host, exit_code=0, policy_decision="allowed")
            return res
        else:  # list
            # Use exec ls for list (executor has list verb)
            rid = ch._next_rid()
            import json as _json, struct as _struct
            ch._write_frame(0x01, rid, _json.dumps({"verb": "list", "path": path}).encode())
            frm = ch._read_frame()
            ch.close()
            if frm:
                _, _, payload = frm
                res = _json.loads(payload.decode())
                _audit_write("list", host, exit_code=0, policy_decision="allowed")
                return res
            return {"error": {"kind": "INTERNAL", "detail": "no response for list"}}
    except Exception as e:
        try:
            ch.close()
        except Exception:
            pass
        _audit_write(verb, host, exit_code=None, policy_decision=f"error: {e}", outcome="error")
        return {"error": {"kind": "INTERNAL", "detail": str(e)}}


def handle_remote_ctx(host: str = "", action: str = "", session_id: str | None = None, cwd: str | None = None, env: dict | None = None, key: str | None = None, value: str | None = None, **kwargs) -> dict:
    """remote_ctx session open/close, cwd/env persistence"""
    host = host or kwargs.get("host") or "twin"
    action = action or kwargs.get("verb") or kwargs.get("action") or "show"
    ctx = _hermes_ctx()
    profile = ctx["profile"]
    sid = session_id or kwargs.get("session_id") or ctx["session_id"]
    from .session import get_store
    store = get_store()

    if action in ("open", "create"):
        cwd = cwd or kwargs.get("cwd")
        env = env or kwargs.get("env")
        data = store.open(profile, host, sid, cwd=cwd, env=env)
        _audit_write("remote_ctx", host, exit_code=0, cwd=cwd, env_keys=list((env or {}).keys()), policy_decision=f"ctx:{action}")
        return {"ok": True, "action": "open", "session_id": sid, "host": host, **data}
    elif action == "close":
        store.close(profile, host, sid)
        _audit_write("remote_ctx", host, exit_code=0, policy_decision="ctx:close")
        return {"ok": True, "action": "close", "session_id": sid}
    elif action in ("cd", "cwd"):
        cwd = cwd or kwargs.get("path") or kwargs.get("cwd") or ""
        if not cwd:
            return {"error": {"kind": "BAD_REQUEST", "detail": "cwd required for cd"}}
        data = store.update(profile, host, sid, cwd=cwd)
        _audit_write("remote_ctx", host, exit_code=0, cwd=cwd, policy_decision="ctx:cd")
        return {"ok": True, "action": "cd", "cwd": cwd, **data}
    elif action in ("setenv", "set_env"):
        env = env or {}
        if key and value is not None:
            env = {key: value}
        elif key and "value" in kwargs:
            env = {key: kwargs["value"]}
        if not env:
            # try kwargs
            if kwargs.get("key") and kwargs.get("value"):
                env = {kwargs["key"]: kwargs["value"]}
            else:
                return {"error": {"kind": "BAD_REQUEST", "detail": "env or key/value required for setenv"}}
        data = store.update(profile, host, sid, env_patch=env)
        _audit_write("remote_ctx", host, exit_code=0, env_keys=list(env.keys()), policy_decision="ctx:setenv")
        return {"ok": True, "action": "setenv", **data}
    elif action in ("unsetenv", "unset_env"):
        keys = []
        if key:
            keys = [key]
        elif kwargs.get("key"):
            keys = [kwargs["key"]]
        elif kwargs.get("keys"):
            keys = list(kwargs["keys"])
        if not keys:
            return {"error": {"kind": "BAD_REQUEST", "detail": "key required for unsetenv"}}
        data = store.update(profile, host, sid, env_remove=keys)
        _audit_write("remote_ctx", host, exit_code=0, policy_decision="ctx:unsetenv")
        return {"ok": True, "action": "unsetenv", **data}
    elif action in ("show", "get", "probe"):
        data = store.show(profile, host, sid)
        _audit_write("remote_ctx", host, exit_code=0, policy_decision="ctx:show")
        if data is None:
            return {"ok": True, "exists": False, "session_id": sid, "host": host}
        return {"ok": True, "exists": True, **data}
    else:
        return {"error": {"kind": "BAD_REQUEST", "detail": f"unknown ctx action {action!r}"}}


def handle_remote_shell(host: str = "", script: str = "", interpreter: str | None = None, cwd: str | None = None, env: dict | None = None, timeout: int | float | None = None, **kwargs) -> dict:
    """Explicit shell escape hatch — audited with shell=true."""
    host = host or kwargs.get("host") or "twin"
    script = script or kwargs.get("script") or kwargs.get("command") or ""
    if not script:
        return {"error": {"kind": "BAD_REQUEST", "detail": "script required"}}
    interpreter = interpreter or kwargs.get("interpreter") or "bash"
    timeout = timeout or kwargs.get("timeout")
    cwd = cwd or kwargs.get("cwd")
    env = env or kwargs.get("env")

    ctx = _hermes_ctx()
    profile = ctx["profile"]
    # Policy check for shell
    allowed, dec = _policy_check(profile, host, "exec", script=script, interpreter=interpreter)
    if not allowed:
        _audit_write("remote_shell", host, script=script, interpreter=interpreter, exit_code=None, cwd=cwd, env_keys=list((env or {}).keys()), policy_decision=dec.reason, outcome="refused")
        return {"error": {"kind": "REFUSED", "detail": dec.reason}}

    # Session merge
    try:
        from .session import get_store
        store = get_store()
        sid = kwargs.get("session_id") or ctx["session_id"]
        cwd, env = store.effective_cwd_env(profile, host, sid, cwd, env)
    except Exception:
        pass

    # Build argv for interpreter
    if interpreter in ("bash", "sh"):
        argv = [interpreter, "-c", script]
        # stdin not used; script is argv
        stdin = None
    elif interpreter == "python3":
        argv = ["python3", "-c", script]
        stdin = None
    else:
        # Generic: interpreter -c script or feed via stdin
        argv = [interpreter, "-c", script]
        stdin = None

    # B2: seconds only
    if isinstance(timeout, (int, float)):
        if float(timeout) <= 0:
            return {"error": {"kind": "BAD_REQUEST", "detail": f"timeout must be >0, got {timeout!r}"}}
        timeout_ms = int(float(timeout) * 1000)
    else:
        timeout_ms = 120000

    try:
        ch = _get_channel(host)
        # For multiline script via stdin variant: if script passed as stdin with bash -s
        # Support explicit stdin script mode: if kwargs has use_stdin
        if kwargs.get("use_stdin"):
            argv = [interpreter, "-s"] if interpreter in ("bash", "sh") else [interpreter, "-"]
            stdin = script
        res = ch.exec(argv=argv, stdin=stdin, cwd=cwd, env=env, timeout_ms=timeout_ms)
        ch.close()
        # Audit with shell=true and script_sha256
        try:
            _audit_write("remote_shell", host, script=script, interpreter=interpreter, exit_code=res.get("exit"), stdout=res.get("stdout_bytes_raw", b""), stderr=res.get("stderr_bytes_raw", b""), cwd=cwd, env_keys=list((env or {}).keys()), policy_decision="allowed", timed_out=res.get("timed_out", False), signal=res.get("signal"))
        except Exception as ae:
            return {"exit": res.get("exit"), "stdout": res.get("stdout", ""), "stderr": res.get("stderr", ""), "signal": res.get("signal"), "timed_out": res.get("timed_out", False), "duration_ms": res.get("duration_ms", 0), "shell": True, "interpreter": interpreter, "error": {"kind": "INTERNAL", "detail": f"audit_failed: {ae}"}, "audit_failed": True}
        return {"exit": res.get("exit"), "stdout": res.get("stdout", ""), "stderr": res.get("stderr", ""), "signal": res.get("signal"), "timed_out": res.get("timed_out", False), "duration_ms": res.get("duration_ms", 0), "shell": True, "interpreter": interpreter}
    except Exception as e:
        try:
            _audit_write("remote_shell", host, script=script, interpreter=interpreter, exit_code=None, cwd=cwd, env_keys=list((env or {}).keys()), policy_decision=f"error: {e}", outcome="error")
        except Exception:
            pass
        return {"error": {"kind": "INTERNAL", "detail": str(e)}}
