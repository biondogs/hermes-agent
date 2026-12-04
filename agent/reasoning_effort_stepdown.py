"""Generic reasoning-effort step-down: parse provider allowed list, walk ladder down, remember per route."""

from __future__ import annotations

import re
from typing import Optional, Sequence
from urllib.parse import urlparse

from agent.reasoning_effort import EFFORT_LADDER

# normalised ladder index for alias handling
_ALIAS = {"off": "none", "disable": "none", "disabled": "none", "false": "none", "0": "none"}

# Extract quoted tokens inside expected/must be one of (...)

_ALLOWED_RE = re.compile(
    r"(expected one of|must be one of|expected one of\s*\(|unsupported reasoning_effort value)",
    re.IGNORECASE,
)

_QUOTED_TOKEN_RE = re.compile(r"['\"`]([^'\"`]+)['\"`]")

# Fallback ladder walk: xhigh -> high -> medium -> low -> minimal -> none
# "off" maps to none for ordering purposes.
LADDER_WIRE = ("xhigh", "high", "medium", "low", "minimal", "none")


def _norm(effort: str) -> str:
    e = str(effort or "").strip().lower()
    return _ALIAS.get(e, e)


def parse_allowed_efforts(error_msg: str) -> Optional[list[str]]:
    """Parse provider's allowed effort list from error message, e.g. expected one of ('xhigh','high','low','off')."""
    msg = error_msg or ""
    # Only parse if it mentions expected/must one of
    if not re.search(r"expected one of|must be one of", msg, re.IGNORECASE):
        # Still try if it has unsupported reasoning_effort value with parenthesised list
        if "unsupported reasoning_effort" not in msg.lower():
            return None
    # Find parenthesised or bracketed segment after expected/must
    # Grab all quoted tokens in the message that look like effort names
    tokens = _QUOTED_TOKEN_RE.findall(msg)
    # Also capture parens segment if present: extract inside (...)
    # tokens already covers them; filter to known ladder names (including off/none aliases)
    allowed: list[str] = []
    known = set(EFFORT_LADDER) | {"off", "none"}
    for t in tokens:
        nt = _norm(t)
        if nt in known:
            # keep canonical form: map off->none except preserve "off" for matching? use none
            allowed.append(nt)
        else:
            # Some providers use xhigh/high etc exactly; skip unknown
            pass
    # Deduplicate preserve order
    seen = set()
    uniq = []
    for a in allowed:
        if a not in seen:
            seen.add(a)
            uniq.append(a)
    return uniq if uniq else None


def next_lower_effort(requested: str, allowed: Optional[Sequence[str]] = None) -> Optional[str]:
    """One-step weaker level than requested on ladder."""
    req = _norm(requested)
    if req not in EFFORT_LADDER:
        return None
    # Filter to wire-capable rungs (exclude ultra/max which are not in LADDER_WIRE but may appear)
    # Use EFFORT_LADDER ordering: find index of requested, walk down
    idx = EFFORT_LADDER.index(req) if req in EFFORT_LADDER else -1
    if idx <= 0:
        return None
    # Walk down one at a time until candidate != none? But spec says minimal -> none/off is valid last step.
    # Use LADDER_WIRE? Simpler: walk EFFORT_LADDER down skipping none? But spec says minimal->none/off is allowed.
    # So walk EFFORT_LADDER down one step.
    # Map through LADDER_WIRE ordering where xhigh->high->medium->low->minimal->none
    # EFFORT_LADDER order is none, minimal, low, medium, high, xhigh, max, ultra
    # So next lower is index-1
    lower = EFFORT_LADDER[idx - 1]
    # But if lower is none, that's final step before stripping
    return lower


def stepdown_target(requested: str, error_msg: str) -> Optional[str]:
    """Highest allowed <= requested from parsed list, else one step down. Returns None if at bottom."""
    req = _norm(requested)
    allowed = parse_allowed_efforts(error_msg)
    if allowed is not None:
        # Map off->none already, so allowed contains canonical names
        # Find highest allowed whose ladder index <= requested index
        if req not in EFFORT_LADDER:
            return None
        ridx = EFFORT_LADDER.index(req)
        candidates = [a for a in allowed if a in EFFORT_LADDER and EFFORT_LADDER.index(a) <= ridx]
        if candidates:
            # Also exclude candidates == req? But req is unsupported, so not in allowed; but if it were, skip it
            # Choose highest (max index)
            return max(candidates, key=lambda x: EFFORT_LADDER.index(x))
        # If all allowed are higher than requested (weird), fallback to weakest allowed? No, do step down
    return next_lower_effort(requested)


def _route_key(provider: Optional[str], base_url: Optional[str]) -> str:
    return (urlparse(base_url or "").netloc or "").lower() or str(provider or "").strip().lower()


# Per-route memory: (route_key, model) -> accepted effort (canonical)
_STEPDOWN_CACHE: dict[tuple[str, str], str] = {}

def remember_stepdown(provider: Optional[str], base_url: Optional[str], model: Optional[str], effort: str) -> None:
    _STEPDOWN_CACHE[(_route_key(provider, base_url), str(model or ""))] = _norm(effort)

def lookup_stepdown(provider: Optional[str], base_url: Optional[str], model: Optional[str]) -> Optional[str]:
    return _STEPDOWN_CACHE.get((_route_key(provider, base_url), str(model or "")))

def clear_stepdown_for_route(provider: Optional[str], base_url: Optional[str], model: Optional[str]) -> None:
    _STEPDOWN_CACHE.pop((_route_key(provider, base_url), str(model or "")), None)

# Helpers to rewrite kwargs
def rewrite_kwargs_effort(kwargs: dict, new_effort: Optional[str]) -> Optional[dict]:
    """Return copy with reasoning effort stepped to new_effort, or stripped if None. None if no change."""
    if new_effort is None:
        # Strip all reasoning fields
        from agent.auxiliary_client import _without_reasoning_fields as aux_strip
        # But we can implement generic strip
        changed = False
        out = dict(kwargs)
        for k in ("reasoning_effort", "_reasoning_config"):
            if k in out:
                out.pop(k, None)
                changed = True
        eb = out.get("extra_body")
        if isinstance(eb, dict) and "reasoning" in eb:
            out["extra_body"] = {kk: vv for kk, vv in eb.items() if kk != "reasoning"}
            changed = True
        return out if changed else None
    # Set new effort wherever effort currently lives
    orig = requested_effort_from_kwargs(kwargs)
    if orig is None:
        return None
    if _norm(orig) == _norm(new_effort):
        return None
    out = dict(kwargs)
    # Wire locations
    if "reasoning_effort" in out:
        out["reasoning_effort"] = new_effort
    if "_reasoning_config" in out and isinstance(out["_reasoning_config"], dict):
        out["_reasoning_config"] = {**out["_reasoning_config"], "effort": new_effort, "enabled": True}
    eb = out.get("extra_body")
    if isinstance(eb, dict) and isinstance(eb.get("reasoning"), dict):
        out["extra_body"] = {**eb, "reasoning": {**eb["reasoning"], "effort": new_effort, "enabled": True}}
    # Also handle top-level reasoning dict
    if isinstance(out.get("reasoning"), dict) and "effort" in out["reasoning"]:
        out["reasoning"] = {**out["reasoning"], "effort": new_effort}
    return out


def requested_effort_from_kwargs(kwargs: dict) -> Optional[str]:
    for key in ("reasoning_effort",):
        if key in kwargs:
            return str(kwargs[key] or "").strip().lower() or None
    rc = kwargs.get("_reasoning_config")
    if isinstance(rc, dict):
        e = str(rc.get("effort") or "").strip().lower()
        if e:
            return e
    eb = kwargs.get("extra_body")
    if isinstance(eb, dict) and isinstance(eb.get("reasoning"), dict):
        e = str(eb["reasoning"].get("effort") or "").strip().lower()
        if e:
            return e
    r = kwargs.get("reasoning")
    if isinstance(r, dict):
        e = str(r.get("effort") or "").strip().lower()
        if e:
            return e
    return None


def is_reasoning_effort_value_rejection(error_msg: str) -> bool:
    msg = (error_msg or "").lower()
    if "reasoning_effort" not in msg and "reasoning.effort" not in msg:
        return False
    markers = ("unsupported", "expected one of", "must be one of", "invalid value for", "invalid option")
    return any(m in msg for m in markers)
