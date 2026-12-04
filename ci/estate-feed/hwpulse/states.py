"""hwpulse states: thresholds, state machine, item classes. v4 §3.6"""
from __future__ import annotations
from dataclasses import dataclass, field

# states
UP = "up"
DEGRADED = "degraded"
QUIET = "quiet"
DOWN = "down"
REACHABLE_SSH_FAILING = "reachable, ssh failing"
ASLEEP = "asleep"
NOT_COLLECTED = "not collected"
NOT_WATCHED = "not watched"

# item classes
H1 = "H1"  # quiet/down
H2 = "H2"  # degraded
H3 = "H3"  # feed dark

# thresholds (estate defaults, board may tune 0.5-4x)
DISK_WARN_PCT = 90
DISK_ITEM_PCT = 95
MEM_AVAIL_PCT = 5
GPU_TEMP_C = 85
FEED_DARK_MIN = 30
QUIET_PULLS = 3
DOWN_MIN = 10
CLEAR_PULLS = 2
HEALTH_FAIL_PULLS = 3

def classify_host(pulls: list[dict], thresholds: dict | None = None) -> tuple[str, list[str]]:
    """Given recent pulls (newest last), return (state, reasons).
    Each pull: {ok: bool, ssh_ok: bool, ping_ok: bool, metrics: dict, second_source_ok: bool}
    DOWN requires fails >= DOWN_MIN AND second_source_ok == True on the last pull (True means second source AGREES host is down, i.e. ping unreachable).
    Otherwise fails >= quiet_pulls -> QUIET.
    """
    th = thresholds or {}
    if not pulls:
        return NOT_COLLECTED, ["no pulls yet"]
    last = pulls[-1]
    if last.get("state") == NOT_WATCHED:
        return NOT_WATCHED, []
    # count consecutive failures
    fails = 0
    for p in reversed(pulls):
        if not p.get("ok"):
            fails += 1
        else:
            break
    qp = th.get("quiet_pulls", QUIET_PULLS)
    dp = th.get("down_pulls", DOWN_MIN)
    if fails >= qp:
        # DOWN requires both: enough consecutive fails AND independent second source agrees host is down
        if fails >= dp and last.get("second_source_ok") is True:
            return DOWN, ["quiet 10m, second source confirms"]
        return QUIET, [f"missed {fails} pulls"]
    if not last.get("ok"):
        if last.get("ping_ok") and not last.get("ssh_ok"):
            return REACHABLE_SSH_FAILING, ["ping ok, ssh failing"]
        # below the quiet threshold: transient miss, not quiet (v4: quiet needs 3)
        return UP, [f"transient miss ({fails}/{qp})"]
    # ok pull: check degradation
    reasons = []
    m = last.get("metrics") or {}
    disk = m.get("disk_used_pct", 0)
    if disk >= th.get("disk_item", DISK_ITEM_PCT):
        reasons.append(f"disk {disk}%")
    mem_avail = m.get("mem_avail_pct", 100)
    if mem_avail < th.get("mem_avail", MEM_AVAIL_PCT):
        reasons.append(f"mem avail {mem_avail}%")
    if m.get("pool_healthy") is False:
        reasons.append(f"pool {m.get('pool_name','?')} not ONLINE")
    if m.get("gpu_temp", 0) >= th.get("gpu_temp", GPU_TEMP_C):
        reasons.append(f"gpu {m.get('gpu_temp')}C")
    if m.get("service_up") is False:
        reasons.append("service down")
    if reasons:
        return DEGRADED, reasons
    return UP, []

def should_clear(item_pulls_ok: int, need: int = CLEAR_PULLS) -> bool:
    return item_pulls_ok >= need

def episode_key(board: str, host: str, klass: str, start: str) -> str:
    return f"{board}:{host}:{klass}:{start}"
