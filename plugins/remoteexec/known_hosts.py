"""Pinned known_hosts management — C-8.

Each profile has its own known_hosts file under ~/.hermes/remoteexec/known_hosts
(or under a configured base). StrictHostKeyChecking=yes equivalent: change →
needs_input, not silent accept.

This module provides a file-backed store + verification against a pinned set.
"""
from __future__ import annotations

import hashlib
from pathlib import Path


class KnownHostsStore:
    """Per-profile pinned known_hosts.

    Format: OpenSSH known_hosts lines (host [algo key] [comment]).
    Verification is exact-match on host+key; unknown host or key mismatch
    raises (needs_input) rather than appending.
    """

    def __init__(self, path: Path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        if not self.path.exists():
            self.path.write_text("# hermes remoteexec known_hosts — pinned, do not hand-edit\n")
            try:
                self.path.chmod(0o644)
            except Exception:
                pass

    def add(self, host: str, algo: str, key_b64: str) -> None:
        line = f"{host} {algo} {key_b64}\n"
        # dedupe: don't add duplicate host+algo+key
        existing = self.path.read_text() if self.path.exists() else ""
        if line.strip() in existing:
            return
        with open(self.path, "a") as f:
            f.write(line)

    def remove(self, host: str) -> None:
        if not self.path.exists():
            return
        lines = self.path.read_text().splitlines()
        out = [l for l in lines if not l.strip().startswith(host + " ") and not l.strip().startswith(host + ",")]
        self.path.write_text("\n".join(out) + ("\n" if out else ""))

    def verify(self, host: str, algo: str, key_b64: str) -> dict:
        """Return {ok: bool, reason: str}. Unknown host or key mismatch = needs_input."""
        if not self.path.exists():
            return {"ok": False, "reason": f"known_hosts missing: {self.path}", "needs_input": True}
        text = self.path.read_text()
        for line in text.splitlines():
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            parts = line.split()
            if len(parts) < 3:
                continue
            hosts_field, algo_field, key_field = parts[0], parts[1], parts[2]
            hosts = hosts_field.split(",")
            if host in hosts and algo_field == algo:
                if key_field == key_b64:
                    return {"ok": True, "reason": "pinned match"}
                else:
                    return {"ok": False, "reason": f"host key mismatch for {host} ({algo}) — expected pinned, got different", "needs_input": True, "expected_fp": _fp(key_field), "got_fp": _fp(key_b64)}
        return {"ok": False, "reason": f"unknown host {host} — not in pinned known_hosts", "needs_input": True}

    def fingerprint(self, key_b64: str) -> str:
        return _fp(key_b64)

    def list_hosts(self) -> list[str]:
        if not self.path.exists():
            return []
        hosts = []
        for line in self.path.read_text().splitlines():
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            parts = line.split()
            if parts:
                hosts.append(parts[0])
        return hosts

    @staticmethod
    def default_path(profile_home: Path | None = None) -> Path:
        if profile_home is None:
            from hermes_constants import get_hermes_home
            try:
                profile_home = get_hermes_home()
            except Exception:
                profile_home = Path.home() / ".hermes"
        return Path(profile_home) / "remoteexec" / "known_hosts"


def _fp(key_b64: str) -> str:
    try:
        import base64
        raw = base64.b64decode(key_b64)
        return "SHA256:" + hashlib.sha256(raw).hexdigest()[:16]
    except Exception:
        return "unknown"
