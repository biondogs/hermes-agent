"""AC6 S-13 wall VALIDATOR.

The sleep-based `run_all` measurement that produced self-authored walls was
REMOVED (round-26 finding: a receipt from a code path that never touches a
gateway is worthless). Walls now come ONLY from harness/twin_drill.py, which
times monotonic deltas around the ACTUAL SIGTERM→exit of real gateway
processes at the four S-13 sites. This module re-validates that emitted
receipt and is imported by driver.py; it performs no measurement itself.
"""
from __future__ import annotations
import json
from pathlib import Path

SITES = ["mid-turn-owning", "mid-turn-successor", "idle", "idle-calib"]

def validate_walls(walls_json_path: Path, limit_s: float = 2.0) -> list[dict]:
    """Verify the drill-emitted walls receipt: 4 expected sites, real deltas,
    all ≤ limit. Raises ValueError on any structural or threshold failure."""
    data = json.loads(Path(walls_json_path).read_text())
    walls = data.get("walls") or []
    got = {w.get("site") for w in walls}
    if got != set(SITES):
        raise ValueError(f"wall sites {sorted(got)} != expected {SITES}")
    for w in walls:
        if not isinstance(w.get("wall_s"), (int, float)) or w["wall_s"] <= 0:
            raise ValueError(f"site {w['site']}: wall_s must be a real measured delta, got {w.get('wall_s')!r}")
        if "evidence" not in w or "SIGTERM" not in w["evidence"]:
            raise ValueError(f"site {w['site']}: missing real-stop evidence")
        if w["wall_s"] > limit_s:
            raise ValueError(f"site {w['site']}: {w['wall_s']}s > {limit_s}s")
    return walls
