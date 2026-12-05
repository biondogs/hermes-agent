"""Hosts registry + per-profile reach map — C-5, C-15, C-17.

hosts.yaml (operator-owned data):
  hosts:
    gargantua03: {class: nonprod, address: gargantua03, reach: [sw-devops, sw-dev-a]}
    gh201:       {class: prod,    address: gh201,       reach: [sw-devops]}

policy.yaml (operator-owned, one-edit kill switch C-15):
  enabled: true
  revoked_profiles: []   # kill-one-profile
  # enabled: false       # kill-all (one edit)

This module loads both and exposes helpers for the evaluator.
"""
from __future__ import annotations

import re
from pathlib import Path
from typing import Any


def default_remoteexec_dir(hermes_home: Path | None = None) -> Path:
    if hermes_home is None:
        try:
            from hermes_constants import get_hermes_home
            hermes_home = get_hermes_home()
        except Exception:
            hermes_home = Path.home() / ".hermes"
    return Path(hermes_home) / "remoteexec"


def _parse_simple_yaml(text: str) -> dict:
    """Minimal YAML subset parser for hosts.yaml/policy.yaml without pyyaml."""
    # Only handles flat mappings and simple lists; for complex fixtures tests use pyyaml.
    try:
        import yaml
        return yaml.safe_load(text) or {}
    except ImportError:
        pass
    # fallback: very small parser
    result: dict[str, Any] = {}
    current_key = None
    current_list = None
    for raw in text.splitlines():
        line = raw.rstrip()
        if not line or line.lstrip().startswith("#"):
            continue
        # list item
        m = re.match(r"^\s*-\s*(.+)", line)
        if m and current_key:
            val = m.group(1).strip().strip('"\'')
            if current_list is not None:
                current_list.append(val)
            continue
        # key: value
        m2 = re.match(r"^(\S[^:]*):\s*(.*)", line)
        if m2:
            k = m2.group(1).strip()
            v = m2.group(2).strip()
            if v == "":
                # start of nested/list
                current_key = k
                current_list = []
                result[k] = current_list
            elif v in ("true", "false"):
                result[k] = v == "true"
                current_key = None
                current_list = None
            else:
                result[k] = v.strip('"\'')
                current_key = None
                current_list = None
    return result


def load_policy_yaml(path: Path) -> dict:
    if not path.exists():
        return {"enabled": True, "revoked_profiles": []}
    return _parse_simple_yaml(path.read_text())


def load_hosts_yaml(path: Path) -> dict:
    if not path.exists():
        return {}
    return _parse_simple_yaml(path.read_text())


def is_killed(profile: str, policy: dict) -> bool:
    if not policy.get("enabled", True):
        return True
    revoked = policy.get("revoked_profiles") or []
    return profile in revoked
