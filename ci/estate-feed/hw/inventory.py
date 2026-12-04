"""inv-v0 inventory: env→board map, load/save, hardware.yaml schema."""
from __future__ import annotations
import json, time
from pathlib import Path
from datetime import datetime, timezone

# fixed env→board map (v4 §2.3)
ENV_BOARD = {
    "core": "default",
    "home": "default",
    "external": "default",
    "g01": "gargantua01",
    "g02": "gargantua02",
    "gaudi": "gaudi",
    "skipjack": "skipjack",
    "skipjack-prototype": "skipjack-prototype",
}

VALID_ENVS = set(ENV_BOARD.keys())
VALID_KINDS = {"server", "nas", "laptop", "bmc"}
VALID_ACCESS = {"local", "ssh", "winssh", "redfish"}  # hub:* also allowed
VALID_LOCKS = {"none", "prototype", "production", "frozen"}
VALID_STATUS = {"active", "retired"}

DEFAULT_INVENTORY_ROOT = Path.home() / ".hermes" / "inventory"

def env_to_board(env: str) -> str:
    return ENV_BOARD.get(env, "default")

def inventory_paths(root: Path | None = None) -> tuple[Path, Path]:
    r = Path(root) if root else DEFAULT_INVENTORY_ROOT
    return r / "hardware.yaml", r / "changes.jsonl"

def _default_machine(mid: str, **kw) -> dict:
    return {
        "id": mid,
        "kind": kw.get("kind", "server"),
        "environment": kw.get("environment", "core"),
        "address": kw.get("address", mid),
        "access": kw.get("access", "ssh"),
        "lock": kw.get("lock", "none"),
        "credential": kw.get("credential", None),
        "note": kw.get("note", ""),
        "status": kw.get("status", "active"),
        "watched": False,
        "election": {"choice": None, "by": None, "at": None, "words": None, "where": None},
        "observed": {},
    }

def validate_entry(m: dict) -> str | None:
    if not m.get("id"):
        return "id required"
    if m.get("kind") not in VALID_KINDS:
        return f"kind must be one of {VALID_KINDS}"
    if m.get("environment") not in VALID_ENVS:
        return f"environment must be one of {VALID_ENVS}"
    acc = m.get("access", "ssh")
    if acc not in VALID_ACCESS and not str(acc).startswith("hub:"):
        return f"access {acc!r} invalid"
    if m.get("lock") not in VALID_LOCKS:
        return f"lock must be one of {VALID_LOCKS}"
    if m.get("status") not in VALID_STATUS:
        return f"status must be one of {VALID_STATUS}"
    cred = m.get("credential")
    if cred is not None and not str(cred).startswith("vw://"):
        return "credential must be vw:// ref or null"
    return None

def load_inventory(root: Path | None = None) -> dict:
    hw_path, _ = inventory_paths(root)
    if not hw_path.exists():
        return {"schema": "inv-v0", "machines": []}
    try:
        import yaml  # type: ignore
        data = yaml.safe_load(hw_path.read_text()) or {}
    except ImportError:
        # Vendored parser for the inv-v0 subset — raises ValueError on anything
        # outside the subset. NEVER an empty fallback (F5).
        from hw import miniyaml
        data = miniyaml.loads(hw_path.read_text())
    if not isinstance(data, dict):
        raise ValueError(f"{hw_path}: expected a mapping at top level, got {type(data).__name__}")
    return data

def save_inventory(data: dict, root: Path | None = None) -> Path:
    hw_path, _ = inventory_paths(root)
    hw_path.parent.mkdir(parents=True, exist_ok=True)
    try:
        import yaml  # type: ignore
        text = yaml.safe_dump(data, sort_keys=False, allow_unicode=True)
    except ImportError:
        text = _mini_yaml_dump(data)
    tmp = hw_path.with_suffix(".tmp")
    tmp.write_text(text)
    tmp.rename(hw_path)
    return hw_path

def append_change(action: str, mid: str, words: str | None, where: str | None, root: Path | None = None) -> None:
    _, ch_path = inventory_paths(root)
    ch_path.parent.mkdir(parents=True, exist_ok=True)
    entry = {
        "at": datetime.now(timezone.utc).isoformat(),
        "action": action,
        "id": mid,
        "by": "operator",
        "words": words,
        "where": where,
    }
    with ch_path.open("a") as f:
        f.write(json.dumps(entry) + "\n")

def watched_targets(data: dict) -> list[dict]:
    """Only watched:true + verified election + active status entries."""
    out = []
    for m in data.get("machines", []):
        if not m.get("watched"):
            continue
        if m.get("status") == "retired":
            continue
        el = m.get("election") or {}
        if not el.get("where") or not el.get("words"):
            continue
        out.append(m)
    return out

def _mini_yaml_dump(data: dict) -> str:
    lines = [f"schema: {data.get('schema','inv-v0')}"]
    lines.append("machines:")
    for m in data.get("machines", []):
        lines.append(f"  - id: {m.get('id')}")
        for k in ("kind","environment","address","access","lock","status","note"):
            v = m.get(k)
            if v is not None:
                lines.append(f"    {k}: {v}")
        lines.append(f"    watched: {str(bool(m.get('watched'))).lower()}")
        cred = m.get("credential")
        lines.append(f"    credential: {cred if cred else 'null'}")
        if m.get("gate"):
            lines.append(f"    gate: {m.get('gate')}")
        el = m.get("election") or {}
        lines.append("    election:")
        for ek in ("choice","by","at","words","where"):
            ev = el.get(ek)
            lines.append(f"      {ek}: {ev if ev is not None else 'null'}")
        obs = m.get("observed") or {}
        if obs:
            lines.append("    observed:")
            for ok_, ov in obs.items():
                lines.append(f"      {ok_}: {ov}")
    return "\n".join(lines) + "\n"
