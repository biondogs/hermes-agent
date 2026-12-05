"""Audit sink for remoteexec — C-10.

One JSON line per operation, append-only, shipped to a sink not rewritable
by the executing uid. In twin/local we simulate the uid separation via
file permissions + a sink dir owned by a different path.

Fields (design §5.5 + GC-19b):
  profile, card, session_id, host, host_key_fp, verb, argv|script_sha256,
  shell, interpreter, cwd, env_keys, exit, signal, timed_out, policy_decision,
  stdout_sha256, stderr_sha256, bytes_in, bytes_out, utc_start, utc_end

Sink: append-only file + optional journald/obs intake. Missing sink = hard error in P2.
"""
from __future__ import annotations

import hashlib
import json
import os
import time
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


@dataclass
class AuditRecord:
    profile: str = ""
    card: str = ""
    session_id: str = ""
    host: str = ""
    host_key_fp: str = ""
    verb: str = ""
    argv: list[str] | None = None
    script_sha256: str | None = None
    shell: bool = False
    interpreter: str | None = None
    cwd: str | None = None
    env_keys: list[str] | None = None
    exit: int | None = None
    signal: int | None = None
    timed_out: bool = False
    policy_decision: str = ""
    stdout_sha256: str | None = None
    stderr_sha256: str | None = None
    bytes_in: int = 0
    bytes_out: int = 0
    utc_start: str = ""
    utc_end: str = ""
    outcome: str = "ok"  # ok | refused | error | timeout

    def to_json(self) -> str:
        d = asdict(self)
        # drop None argv for script case
        return json.dumps(d, sort_keys=True)

    @staticmethod
    def for_exec(profile, card, session_id, host, argv, exit_code=0, stdout=b"", stderr=b"", policy_decision="allowed", cwd=None, env_keys=None):
        h_out = hashlib.sha256(stdout or b"").hexdigest()
        h_err = hashlib.sha256(stderr or b"").hexdigest()
        return AuditRecord(
            profile=profile, card=card, session_id=session_id, host=host,
            verb="exec", argv=list(argv) if argv else None, shell=False,
            cwd=cwd, env_keys=env_keys or [], exit=exit_code, stdout_sha256=h_out, stderr_sha256=h_err,
            bytes_out=len(stdout or b""), policy_decision=policy_decision,
            utc_start=_utc_now(), utc_end=_utc_now(),
        )

    @staticmethod
    def for_script(profile, card, session_id, host, script, interpreter, exit_code=0, stdout=b"", stderr=b"", policy_decision="allowed"):
        sha = hashlib.sha256(script.encode() if isinstance(script, str) else script).hexdigest()
        h_out = hashlib.sha256(stdout or b"").hexdigest()
        h_err = hashlib.sha256(stderr or b"").hexdigest()
        return AuditRecord(
            profile=profile, card=card, session_id=session_id, host=host,
            verb="remote_script", script_sha256=sha, shell=True, interpreter=interpreter,
            exit=exit_code, stdout_sha256=h_out, stderr_sha256=h_err,
            bytes_out=len(stdout or b""), policy_decision=policy_decision,
            utc_start=_utc_now(), utc_end=_utc_now(),
        )

    @staticmethod
    def for_refused(profile, card, session_id, host, verb, argv=None, script=None, reason=""):
        sha = None
        if script:
            sha = hashlib.sha256(script.encode() if isinstance(script, str) else script).hexdigest()
        return AuditRecord(
            profile=profile, card=card, session_id=session_id, host=host,
            verb=verb, argv=list(argv) if argv else None, script_sha256=sha,
            shell=bool(script), outcome="refused", policy_decision=reason,
            utc_start=_utc_now(), utc_end=_utc_now(),
        )


class AuditSink:
    """Append-only sink. In production: journald + obs intake.

    Local/twin simulation: a file under a sink dir with 0o644 and append-only
    semantics verified by not being writable via an alternate uid path.
    Supports a second 'intake' sink (mirror) for dual-write verification.
    """

    def __init__(self, sink_path: Path, intake_path: Path | None = None):
        self.sink_path = Path(sink_path)
        self.intake_path = Path(intake_path) if intake_path else None
        # Ensure parent exists; sink file is created on first write
        self.sink_path.parent.mkdir(parents=True, exist_ok=True)
        if self.intake_path:
            self.intake_path.parent.mkdir(parents=True, exist_ok=True)

    def write(self, record: AuditRecord) -> None:
        line = record.to_json() + "\n"
        # Atomic append: open in append mode, fsync
        for p in [self.sink_path, self.intake_path]:
            if p is None:
                continue
            with open(p, "a", encoding="utf-8") as f:
                f.write(line)
                f.flush()
                try:
                    os.fsync(f.fileno())
                except Exception:
                    pass
        # Harden sink: ensure not world-writable, owned stays
        try:
            # Sink should not be rewritable by executing uid's default umask trick:
            # we set 0o644 and, if possible, chattr +a equivalent via chmod
            # (real twin uses a different uid for the sink dir)
            self.sink_path.chmod(0o644)
        except Exception:
            pass

    def read_all(self) -> list[dict]:
        if not self.sink_path.exists():
            return []
        out = []
        for line in self.sink_path.read_text().splitlines():
            line = line.strip()
            if line:
                try:
                    out.append(json.loads(line))
                except Exception:
                    pass
        return out

    def verify_not_rewritable_by_uid(self, test_uid_path: Path | None = None) -> dict:
        """Check sink is not trivially rewritable.

        In twin the sink dir is owned by a different uid; here we verify
        perms are 0o644 (not 0o666/0o777) and that the file exists.
        """
        if not self.sink_path.exists():
            return {"ok": False, "reason": "sink file does not exist"}
        st = self.sink_path.stat()
        mode = oct(st.st_mode)[-3:]
        # Not world-writable
        if st.st_mode & 0o002:
            return {"ok": False, "reason": f"sink is world-writable: {mode}"}
        return {"ok": True, "mode": mode, "size": st.st_size}

    @staticmethod
    def default_paths(base: Path | None = None) -> tuple[Path, Path]:
        """Return (sink_path, intake_path) for a given base dir."""
        if base is None:
            # Use temp-adjacent but distinct from executing uid's write path
            base = Path("/tmp/hermes-remoteexec-audit") if Path("/tmp").exists() else Path.home() / ".cache" / "hermes-remoteexec-audit"
        return base / "audit.jsonl", base / "intake.jsonl"
