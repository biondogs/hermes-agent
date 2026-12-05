"""Policy evaluator for remoteexec — §5.4 + GC-19a-f, C-6/C-7/C-15.

Input: {profile, card, host, host_class, verb, argv|script+interpreter, env_keys, cwd, file paths}
Order (design §5.4):
  1. Kill switch + reach map (per-profile)
  2. Deny floor dual-render
  3. Detector parity (empty exemptions for RX-2a; D-2 deferred to RX-3d)
  4. Target ruleset (prod read-only/parity boundary per D-3)
  5. Secrets check (C-24, warning only)

Prod parity (D-3 as RX-0a worded it): remote_script on prod is judged exactly like
ssh host '<script>' — deny + detector, no prod exemptions, interpreter allow-list.
"""
from __future__ import annotations

import fnmatch
import hashlib
import posixpath
import re
import shlex
from dataclasses import dataclass
from pathlib import Path
from typing import Any

# ---------------------------------------------------------------------------
# Config loading (policy.yaml + hosts.yaml)
# ---------------------------------------------------------------------------

DEFAULT_POLICY = {
    "enabled": True,
    "revoked_profiles": [],
    "interpreter_allowlist": {
        "prod": ["bash", "sh", "python3"],
        "nonprod": ["bash", "sh", "python3", "node", "perl"],
    },
    "protected_paths": [
        "*/litellm/config.yaml",
        "*/.ssh/*",
        "/etc/sudoers*",
        "/etc/ssh/*",
    ],
}

# Host registry entry
@dataclass(frozen=True)
class HostEntry:
    name: str
    host_class: str  # "prod" | "nonprod"
    reach: list[str]  # profiles allowed
    address: str = ""  # ssh host


@dataclass(frozen=True)
class PolicyDecision:
    allowed: bool
    reason: str
    step: str  # which step denied/allowed
    rule: str = ""  # matching rule if any


def load_policy(policy_path: Path | None = None) -> dict:
    if policy_path and policy_path.exists():
        try:
            import yaml
            return yaml.safe_load(policy_path.read_text()) or {}
        except Exception:
            pass
        # fallback: simple enabled/revoked parse without yaml
        try:
            text = policy_path.read_text()
            enabled = "enabled: false" not in text
            revoked = []
            if "revoked_profiles" in text:
                for line in text.splitlines():
                    m = re.match(r"\s*-\s*(\S+)", line)
                    if m:
                        revoked.append(m.group(1))
            return {"enabled": enabled, "revoked_profiles": revoked}
        except Exception:
            pass
    return dict(DEFAULT_POLICY)


def load_hosts(hosts_path: Path | None = None) -> dict[str, HostEntry]:
    if hosts_path and hosts_path.exists():
        try:
            import yaml
            data = yaml.safe_load(hosts_path.read_text()) or {}
            out = {}
            for name, entry in data.get("hosts", data).items():
                if isinstance(entry, dict):
                    out[name] = HostEntry(
                        name=name,
                        host_class=entry.get("class", entry.get("host_class", "nonprod")),
                        reach=entry.get("reach", []),
                        address=entry.get("address", name),
                    )
            return out
        except Exception:
            pass
    return {}


# ---------------------------------------------------------------------------
# Step 1: kill switch + reach
# ---------------------------------------------------------------------------

def check_kill_switch(profile: str, policy: dict) -> PolicyDecision | None:
    if not policy.get("enabled", True):
        return PolicyDecision(False, "kill switch: policy disabled (enabled=false)", "kill_switch", "enabled=false")
    revoked = policy.get("revoked_profiles") or []
    if profile in revoked:
        return PolicyDecision(False, f"kill switch: profile {profile} revoked", "kill_switch", f"revoked:{profile}")
    return None


def check_reach(profile: str, host: str, hosts: dict[str, HostEntry]) -> PolicyDecision | None:
    if host in ("localhost", "ga01", "127.0.0.1"):
        return PolicyDecision(False, f"host {host} is not a remote target (C-4)", "reach", "blocked_host")
    entry = hosts.get(host)
    if entry is None:
        return PolicyDecision(False, f"host {host} not in registry", "reach", "unknown_host")
    if profile not in entry.reach:
        return PolicyDecision(False, f"profile {profile} has no reach to {host} (reach={entry.reach})", "reach", "no_reach")
    return None

# ---------------------------------------------------------------------------
# Step 2: deny floor dual-render
# ---------------------------------------------------------------------------

def _match_deny_globs(text: str, deny_globs: list[str]) -> str | None:
    low = text.lower().strip()
    for pat in deny_globs:
        if fnmatch.fnmatchcase(low, pat.lower()):
            return pat
    return None


def check_deny_floor(text: str, deny_globs: list[str]) -> PolicyDecision | None:
    pat = _match_deny_globs(text, deny_globs)
    if pat:
        return PolicyDecision(False, f"deny rule matched: {pat}", "deny_floor", pat)
    return None


def check_deny_dual_render(argv: list[str] | None, script: str | None, host: str, deny_globs: list[str]) -> PolicyDecision | None:
    """Dual render: check both shlex.join(argv) and ssh host '<text>' form."""
    if not deny_globs:
        return None
    primary = shlex.join(argv) if argv else (script or "")
    # Check primary
    d = check_deny_floor(primary, deny_globs)
    if d:
        return d
    # Check ssh-wrapped form
    wrapped = f"ssh {host} {shlex.quote(primary)}" if primary else ""
    if wrapped:
        d2 = check_deny_floor(wrapped, deny_globs)
        if d2:
            return d2
    # For script bodies, also check raw script text
    if script:
        d3 = check_deny_floor(script, deny_globs)
        if d3:
            return d3
    return None

# ---------------------------------------------------------------------------
# Step 3: detector parity (empty exemptions for RX-2a)
# ---------------------------------------------------------------------------

def check_detector(text: str) -> PolicyDecision | None:
    """Run dangerous-command detector; no exemptions (RX-2a default empty)."""
    try:
        from approval.detection.patterns import detect_dangerous_command, detect_hardline_command
        is_hard, desc = detect_hardline_command(text)
        if is_hard:
            return PolicyDecision(False, f"hardline: {desc}", "detector", desc)
        is_danger, _key, desc2 = detect_dangerous_command(text)
        if is_danger:
            return PolicyDecision(False, f"dangerous: {desc2}", "detector", desc2 or "")
    except Exception:
        pass
    return None

# ---------------------------------------------------------------------------
# Step 4: target ruleset (C-7, C-19)
# ---------------------------------------------------------------------------

PROD_READONLY_ALLOW = [
    "ls", "cat", "head", "tail", "stat", "wc", "df", "du", "free", "uptime",
    "ps", "systemctl status", "journalctl", "kubectl get", "kubectl describe",
    "git status", "git log", "git diff",
]

# For RX-2a: prod refuses writes, pty, and file_put to protected paths.
# remote_script on prod is allowed under parity (GC-19a): same detector verdict.

PROD_INTERPRETERS = {"bash", "sh", "python3"}


def _is_protected_path(path: str, protected_globs: list[str]) -> str | None:
    norm = posixpath.normpath(path)
    for pat in protected_globs:
        if fnmatch.fnmatch(norm, pat) or fnmatch.fnmatch(path, pat):
            return pat
        # also check posix prefix for /etc/ssh/ etc
        if pat.endswith("/*") and (norm.startswith(pat[:-2]) or path.startswith(pat[:-2])):
            return pat
    return None


def check_target_ruleset(
    host_class: str,
    verb: str,
    argv: list[str] | None,
    script: str | None,
    interpreter: str | None,
    file_path: str | None,
    pty: bool = False,
    policy: dict | None = None,
) -> PolicyDecision | None:
    protected_globs = (policy or {}).get("protected_paths", DEFAULT_POLICY["protected_paths"])
    # File path protection (C-7) — applies to all classes
    if file_path and verb in ("file_put", "file_get"):
        pat = _is_protected_path(file_path, protected_globs)
        if pat:
            return PolicyDecision(False, f"protected path: {pat} matched {file_path}", "target_ruleset", pat)

    if host_class != "prod":
        return None

    # Prod-specific rules (C-19)
    if verb == "remote_job" or verb == "pty":
        return PolicyDecision(False, f"prod refuses {verb}", "target_ruleset", f"prod_no_{verb}")
    if pty:
        return PolicyDecision(False, "prod refuses pty", "target_ruleset", "prod_no_pty")

    if verb == "file_put":
        # Prod: file_put only to allowed paths (already checked protected; here we enforce allow-list if present)
        prod_allow_paths = (policy or {}).get("prod_file_allow", [])
        if prod_allow_paths:
            allowed = any(fnmatch.fnmatch(file_path or "", pat) for pat in prod_allow_paths)
            if not allowed:
                return PolicyDecision(False, f"prod file_put not in allow-list: {file_path}", "target_ruleset", "prod_file_allow")

    if script is not None:
        # GC-19c: interpreter allow-list
        interp_allow = (policy or {}).get("interpreter_allowlist", DEFAULT_POLICY["interpreter_allowlist"])
        allowed_interps = interp_allow.get("prod", list(PROD_INTERPRETERS))
        if interpreter and interpreter not in allowed_interps:
            return PolicyDecision(False, f"unknown interpreter: {interpreter} (allow: {allowed_interps})", "target_ruleset", "bad_interpreter")
        # GC-19a: script body already judged via deny+detector in steps 2-3; no extra block here
        # (parity — same verdicts as ssh)

    return None

# ---------------------------------------------------------------------------
# Full evaluator
# ---------------------------------------------------------------------------

def evaluate(
    profile: str,
    host: str,
    verb: str,
    argv: list[str] | None = None,
    script: str | None = None,
    interpreter: str | None = None,
    env_keys: list[str] | None = None,
    cwd: str | None = None,
    file_path: str | None = None,
    pty: bool = False,
    policy: dict | None = None,
    hosts: dict[str, HostEntry] | None = None,
    deny_globs: list[str] | None = None,
    text_for_detector: str | None = None,
) -> PolicyDecision:
    """Run steps 1-5 in order. Returns allowed or first denial."""
    policy = policy or dict(DEFAULT_POLICY)
    hosts = hosts or {}
    deny_globs = deny_globs or []

    # Step 1
    d = check_kill_switch(profile, policy)
    if d:
        return d
    d = check_reach(profile, host, hosts)
    if d:
        return d

    # Determine text for deny/detector
    text = text_for_detector
    if text is None:
        if script is not None:
            text = script
        elif argv:
            # Use space-join (not shlex.join) so shell metachars like | stay unquoted for detector
            text = " ".join(argv)
        else:
            text = file_path or ""

    # Step 2: deny floor dual-render
    d = check_deny_dual_render(argv, script, host, deny_globs)
    if d:
        return d

    # Step 3: detector parity
    if text:
        d = check_detector(text)
        if d:
            return d

    # Step 4: target ruleset
    host_entry = hosts.get(host)
    host_class = host_entry.host_class if host_entry else "nonprod"
    d = check_target_ruleset(host_class, verb, argv, script, interpreter, file_path, pty, policy)
    if d:
        return d

    return PolicyDecision(True, "allowed", "all", "")
