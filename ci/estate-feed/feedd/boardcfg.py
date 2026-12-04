"""
board-feed.yaml schema v1: unknown keys rejected → defaults with flag; clamping; production union; refusal.
NO offhost setting.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
import re

KNOWN_KEYS = {"version", "seat", "production", "thresholds", "escalate_after", "packet_first"}
KNOWN_THRESHOLD_KEYS = {
    "LIVE_SUSPECT", "LIVE_LOST", "PROGRESS_SUSPECT", "PROGRESS_STALL",
    "READY_SUSPECT", "READY_STALL", "PROMOTE_STALL", "WAKE_LATE", "CLEAR_ACT",
    "ORPHAN_GRACE", "GUARD_STALL",
}
# Production boards central list (cannot be downgraded)
PRODUCTION_BOARDS = {"skipjack"}

DEFAULTS = {
    "LIVE_SUSPECT": 2700,
    "LIVE_LOST": 1500,
    "PROGRESS_SUSPECT": 2700,
    "PROGRESS_STALL": 5400,
    "READY_SUSPECT": 600,
    "READY_STALL": 1800,
    "PROMOTE_STALL": 600,
    "WAKE_LATE": 600,
    "ORPHAN_GRACE": 1200,
    "GUARD_STALL": 1800,
}

@dataclass
class BoardCfg:
    version: int = 1
    seat: str | None = None
    production: bool = False
    thresholds: dict = field(default_factory=dict)
    escalate_after: dict = field(default_factory=dict)
    packet_first: bool = False
    # meta
    valid: bool = True
    error: str | None = None
    clamped: list[str] = field(default_factory=list)

def _clamp(v: float, default: float) -> tuple[float, bool]:
    lo, hi = default * 0.5, default * 4.0
    if v < lo:
        return lo, True
    if v > hi:
        return hi, True
    return v, False

def load(board_slug: str, board_home: Path | str, central_production: set[str] | None = None) -> BoardCfg:
    central_production = central_production or PRODUCTION_BOARDS
    is_production_board = board_slug in central_production
    path = Path(board_home) / "board-feed.yaml"
    if not path.exists():
        return BoardCfg(production=is_production_board, valid=True, error="absent")
    try:
        import yaml  # type: ignore
        data = yaml.safe_load(path.read_text()) or {}
    except ImportError:
        # fallback: tiny yaml-ish parse (only needed for tests without yaml)
        data = _mini_yaml(path.read_text())
    except Exception as e:
        return BoardCfg(production=is_production_board, valid=False, error=f"parse: {e}")

    if not isinstance(data, dict):
        return BoardCfg(production=is_production_board, valid=False, error="top-level must be mapping")

    # unknown keys -> reject to defaults with flag (v2 §2.3)
    unknown = set(data.keys()) - KNOWN_KEYS
    if unknown:
        return BoardCfg(
            production=is_production_board,
            valid=False,
            error=f"unknown key(s): {', '.join(sorted(unknown))}",
        )
    # offhost is forbidden explicitly (v4)
    if "offhost" in str(path.read_text()):
        return BoardCfg(production=is_production_board, valid=False, error="offhost not allowed")

    if data.get("version") != 1:
        return BoardCfg(production=is_production_board, valid=False, error="version must be 1")

    seat = data.get("seat")
    production = bool(data.get("production", is_production_board))
    # production union: file can add, never remove
    if is_production_board and production is False:
        return BoardCfg(production=True, valid=False, error="production:false on skipjack refused")

    thresholds = {}
    clamped = []
    for k, v in (data.get("thresholds") or {}).items():
        if k not in KNOWN_THRESHOLD_KEYS:
            return BoardCfg(production=production, valid=False, error=f"unknown threshold {k}")
        try:
            fv = float(v)
        except Exception:
            return BoardCfg(production=production, valid=False, error=f"threshold {k} not numeric")
        default = DEFAULTS.get(k, fv)
        cv, did = _clamp(fv, default)
        if did:
            clamped.append(k)
        thresholds[k] = cv

    escalate_after = data.get("escalate_after") or {}
    packet_first = bool(data.get("packet_first", False))

    return BoardCfg(
        version=1,
        seat=seat,
        production=production,
        thresholds=thresholds,
        escalate_after=dict(escalate_after),
        packet_first=packet_first,
        valid=True,
        error=None,
        clamped=clamped,
    )

def _scalar(v: str):
    if v in ("", "null", "~"):
        return None
    if v in ("true", "True"):
        return True
    if v in ("false", "False"):
        return False
    if (v.startswith('"') and v.endswith('"')) or (v.startswith("'") and v.endswith("'")):
        return v[1:-1]
    try:
        return int(v)
    except ValueError:
        pass
    try:
        return float(v)
    except ValueError:
        pass
    return v


def _mini_yaml(text: str) -> dict:
    # Vendored fallback for hosts without pyyaml (twin). Handles nested block
    # mappings one level deep (thresholds:, escalate_after:). Raises on shapes
    # it cannot represent — never a silent partial parse.
    out: dict = {}
    cur: dict | None = None
    for raw in text.splitlines():
        if not raw.strip() or raw.strip().startswith("#"):
            continue
        indent = len(raw) - len(raw.lstrip(" "))
        line = raw.strip()
        if ":" not in line:
            raise ValueError(f"boardcfg mini-yaml: cannot parse {line!r}")
        k, v = line.split(":", 1)
        k, v = k.strip(), v.strip()
        if indent == 0:
            if v == "":
                cur = {}
                out[k] = cur
            else:
                out[k] = _scalar(v)
                cur = None
        else:
            if cur is None:
                raise ValueError(f"boardcfg mini-yaml: unexpected indent at {line!r}")
            if v == "":
                raise ValueError(f"boardcfg mini-yaml: nesting >1 level unsupported: {line!r}")
            cur[k] = _scalar(v)
    return out
