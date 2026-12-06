"""Session manager for remote_ctx — cwd/env persistence (feels local).

Each session is (profile, host, session_id). Stored client-side in memory + on-disk JSON under ~/.hermes/remoteexec/sessions/.
Allows remote_ctx open/close/cd/setenv/unsetenv/show and injection into remote_exec via cwd/env_overlay.
"""
from __future__ import annotations

import json
import os
import threading
from pathlib import Path
from typing import Dict, Optional


class SessionStore:
    def __init__(self, base: Path | None = None):
        if base is None:
            try:
                from hermes_constants import get_hermes_home
                base = Path(get_hermes_home()) / "remoteexec" / "sessions"
            except Exception:
                base = Path.home() / ".hermes" / "remoteexec" / "sessions"
        self.base = Path(base)
        self.base.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self._mem: Dict[str, dict] = {}  # key -> {cwd, env, session_id, host, profile}

    def _key(self, profile: str, host: str, session_id: str) -> str:
        return f"{profile}@{host}#{session_id}"

    def _path(self, key: str) -> Path:
        safe = key.replace("/", "_").replace("\\", "_")
        return self.base / f"{safe}.json"

    def open(self, profile: str, host: str, session_id: str, cwd: str | None = None, env: dict | None = None) -> dict:
        k = self._key(profile, host, session_id)
        with self._lock:
            data = {"profile": profile, "host": host, "session_id": session_id, "cwd": cwd or "", "env": dict(env or {})}
            self._mem[k] = data
            try:
                self._path(k).write_text(json.dumps(data))
            except Exception:
                pass
            return data

    def get(self, profile: str, host: str, session_id: str) -> dict | None:
        k = self._key(profile, host, session_id)
        with self._lock:
            if k in self._mem:
                return dict(self._mem[k])
            p = self._path(k)
            if p.exists():
                try:
                    d = json.loads(p.read_text())
                    self._mem[k] = d
                    return dict(d)
                except Exception:
                    pass
            return None

    def update(self, profile: str, host: str, session_id: str, cwd: str | None = None, env_patch: dict | None = None, env_remove: list[str] | None = None) -> dict:
        k = self._key(profile, host, session_id)
        with self._lock:
            cur = self._mem.get(k)
            if cur is None:
                p = self._path(k)
                if p.exists():
                    try:
                        cur = json.loads(p.read_text())
                    except Exception:
                        cur = None
                if cur is None:
                    cur = {"profile": profile, "host": host, "session_id": session_id, "cwd": "", "env": {}}
                self._mem[k] = cur
            if cwd is not None:
                cur["cwd"] = cwd
            if env_patch:
                cur["env"].update({str(k2): str(v) for k2, v in env_patch.items()})
            if env_remove:
                for kk in env_remove:
                    cur["env"].pop(kk, None)
            try:
                self._path(k).write_text(json.dumps(cur))
            except Exception:
                pass
            return dict(cur)

    def close(self, profile: str, host: str, session_id: str) -> bool:
        k = self._key(profile, host, session_id)
        with self._lock:
            self._mem.pop(k, None)
            try:
                self._path(k).unlink(missing_ok=True)
            except Exception:
                pass
            return True

    def show(self, profile: str, host: str, session_id: str) -> dict | None:
        return self.get(profile, host, session_id)

    def effective_cwd_env(self, profile: str, host: str, session_id: str, cwd_arg: str | None = None, env_arg: dict | None = None) -> tuple[str | None, dict | None]:
        """Merge session state with per-call args: per-call overrides session."""
        sess = self.get(profile, host, session_id)
        if sess is None:
            return cwd_arg, env_arg
        eff_cwd = cwd_arg if cwd_arg is not None else (sess.get("cwd") or None)
        eff_env = dict(sess.get("env") or {})
        if env_arg:
            eff_env.update(env_arg)
        return eff_cwd, (eff_env if eff_env else None)


# singleton
_store: SessionStore | None = None

def get_store() -> SessionStore:
    global _store
    if _store is None:
        _store = SessionStore()
    return _store
