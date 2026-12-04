"""
Classifier: R1 §2b/§2c rules (P1-P2, R1-R19, B1-B2).
Pure functions, no I/O. Zero model calls.
Thresholds per R1 §2b.

Input card dict expected keys (all optional, classifier is defensive):
  status, block_kind, block_reason, assignee, current_run_id,
  last_event_kind, last_event_at (epoch int), last_progress_at,
  last_heartbeat_at, last_note, parents_open (int), title,
  created_at, status_since, guard_reason, scheduled_until (epoch),
  hold_marker (bool/str), decision_prompted (bool),
  is_review (bool), review_claimed (bool),
  task_id, board

Now param is epoch seconds (int/float).

Returns (phase, reason) where phase in {moving, waiting, stalled, terminal, unknown}
and reason like "R3(silent 5400s)" etc. Unknown reasons include "unknown(new-kind:...)".
"""
from __future__ import annotations

import re
import time

# Measured constants — R1 §2b
HB = 60
LIVE_SUSPECT = 300
LIVE_LOST = 1500
DEAD_GRACE = 120
PROGRESS_SUSPECT = 2700  # 45 min
PROGRESS_STALL = 5400    # 90 min
READY_SUSPECT = 600
READY_STALL = 1800
PROMOTE_STALL = 600
WAKE_LATE = 600
CLEAR_ACT = 3600
ORPHAN_GRACE = 1200
GUARD_STALL = 1800

# Hold markers (copy of board-sweep HOLD_RE grain)
HOLD_MARKERS = re.compile(
    r"(NUDGE-DEFER|STALL-DEFER|OPERATOR HOLD|SEQUENCE GATE|DO NOT RESUME|PARKED per operator)",
    re.I,
)
DECISION_SUMMARY_RE = re.compile(r"DECISION-SUMMARY:", re.I)
CLEAR_PATTERNS = re.compile(
    r"(ROUTE READY|TOOLING ROUTE READY|UNBLOCK RELAY|ROUTE CONFIRMED|OPERATOR GO|OPERATOR RULING|OPERATOR DECISION|RESOLVED)",
    re.I,
)

# Bookkeeping / non-progress: do not reset the silent-progress timer.
# Feedd's read_board_state() treats these (plus bare heartbeat) as liveness-only.
NON_PROGRESS_KINDS = {
    "archive_worker_termination", "assigned", "attached", "attachment",
    "block_loop_detected", "child_created", "claim_extended", "claim_rejected",
    "comment", "complete", "completion_blocked_hallucination",
    "completion_blocked_missing_successor", "decomposed", "drain_refused",
    "edited", "imported", "model_override_set", "protocol_violation",
    "rate_limited", "reconciled", "reprioritized", "skipped_nonspawnable",
    "specified", "status", "status_change", "status_corrected",
    "successor_recheck_fired", "successor_waived", "successor_wake_fired",
    "successor_wake_skipped", "suspected_hallucinated_references",
    "terminal_worker_reaped", "tip_scratch_workspace", "unarchived", "unlinked",
    "workspace_cleanup_deferred_shared", "worker_result",
}

KNOWN_STATUSES = {"todo", "ready", "running", "blocked", "scheduled", "triage", "done", "archived", "review"}
KNOWN_EVENT_KINDS = {
    "archive_worker_termination", "archived", "assigned", "attached", "attachment",
    "block_loop_detected", "blocked", "changes_requested", "child_created",
    "claim_extended", "claim_rejected", "claimed", "comment", "commented",
    "complete", "completed", "completion_blocked_hallucination",
    "completion_blocked_missing_successor", "crashed", "created", "decomposed",
    "dependency_wait", "drain_refused", "edited", "gave_up", "heartbeat",
    "imported", "linked", "model_override_set", "owner_admitted", "promoted",
    "protocol_violation", "rate_limited", "reclaimed", "reconciled",
    "reprioritized", "respawn_guarded", "review_requested", "scheduled",
    "skipped_nonspawnable", "specified", "spawned", "status", "status_change",
    "status_corrected", "successor_created", "successor_recheck_fired",
    "successor_waived", "successor_wake_fired", "successor_wake_skipped",
    "suspected_hallucinated_references", "terminal_worker_reaped",
    "timed_out", "tip_scratch_workspace", "unarchived", "unblocked", "unlinked",
    "worker_bound", "worker_lost", "worker_result",
    "workspace_cleanup_deferred_shared",
}


def _th(thresholds, key):
    if thresholds and key in thresholds:
        return float(thresholds[key])
    return float(globals()[key])

def classify(card: dict, now: float | None = None, thresholds=None) -> tuple[str, str]:
    if now is None:
        now = time.time()
    status = (card.get("status") or "").lower()
    # P1/P2 are handled by feedd caller (board unreadable, bounce window)
    # Unknown status/kind -> unknown(new-kind)
    if status and status not in KNOWN_STATUSES:
        return "unknown", f"unknown(new-kind:status:{status})"
    lek = (card.get("last_event_kind") or "").lower()
    if lek and lek not in KNOWN_EVENT_KINDS:
        return "unknown", f"unknown(new-kind:{lek})"

    # terminal
    if status in ("done", "archived"):
        return "terminal", "terminal"

    if status == "running":
        return _running(card, now, thresholds)
    if status == "ready":
        return _ready(card, now, thresholds)
    if status == "todo":
        return _todo(card, now, thresholds)
    if status == "scheduled":
        return _scheduled(card, now, thresholds)
    if status in ("blocked", "triage"):
        return _blocked(card, now, thresholds)
    if status == "review":
        return _review(card, now, thresholds)
    # fallback: unknown status value
    return "unknown", f"unknown(new-kind:status:{status or 'empty'})"


def _running(card: dict, now: float, thresholds=None) -> tuple[str, str]:
    # R1 dead-claim
    if card.get("dead_claim"):
        # expected to be set by feedd after pid check for >= DEAD_GRACE
        return "stalled", "stalled(dead-claim)"
    # R2 liveness-lost
    last_event_at = card.get("last_event_at")
    if last_event_at is not None:
        gap = now - int(last_event_at)
        if gap >= _th(thresholds, "LIVE_LOST"):
            return "stalled", f"stalled(liveness-lost {int(gap)}s)"
    # R3 silent
    # hjob active or recent api activity defers
    if card.get("hjob_active") and card.get("hjob_active_mtime"):
        if now - card["hjob_active_mtime"] < 300:
            return "waiting", "waiting(long-job)"
    if card.get("api_call_recent"):
        return "moving", "moving(api-recent)"
    last_progress_at = card.get("last_progress_at")
    # last_progress_at None means use last_event_at
    ref = last_progress_at if last_progress_at is not None else last_event_at
    if ref is not None:
        gap = now - int(ref)
        if gap >= _th(thresholds, "PROGRESS_STALL"):
            return "stalled", f"stalled(silent {int(gap)}s)"
    return "moving", "moving"


def _ready(card: dict, now: float, thresholds=None) -> tuple[str, str]:
    # R5 guard
    if card.get("guard_reason"):
        guard_since = card.get("guard_since")
        if guard_since is not None and (now - guard_since) >= GUARD_STALL:
            return "stalled", f"stalled(guard-held:{card['guard_reason']})"
        return "waiting", f"waiting(guard:{card['guard_reason']})"
    # R6 dead assignee
    if card.get("dead_assignee"):
        return "stalled", "stalled(dead-assignee)"
    # R7 unclaimed
    ready_since = card.get("status_since") or card.get("created_at")
    if ready_since is not None:
        age = now - int(ready_since)
        if age >= _th(thresholds, "READY_STALL"):
            return "stalled", f"stalled(unclaimed {int(age)}s)"
    return "moving", "moving(ready)"


def _todo(card: dict, now: float, thresholds=None) -> tuple[str, str]:
    parents_open = card.get("parents_open") or 0
    if parents_open > 0:
        if card.get("upstream_stalled"):
            return "stalled", f"stalled(upstream:{card.get('upstream_stalled')})"
        ids = card.get("parent_ids") or []
        suffix = f":{','.join(ids)}" if ids else ""
        return "waiting", f"waiting(parent{suffix})"
    # R9 unpromoted
    since = card.get("status_since") or card.get("created_at")
    # also check last_parent_done_at
    ref = card.get("last_parent_done_at") or since
    if ref is not None and (now - int(ref)) >= _th(thresholds, "PROMOTE_STALL"):
        return "stalled", f"stalled(unpromoted {int(now - int(ref))}s)"
    return "moving", "moving(todo)"


def _scheduled(card: dict, now: float, thresholds=None) -> tuple[str, str]:
    until = card.get("scheduled_until")
    if until is None:
        # try parse from block_reason
        br = card.get("block_reason") or ""
        m = re.search(r"SCHEDULED_UNTIL=([^\s]+)", br)
        if m:
            try:
                from datetime import datetime
                until = int(datetime.fromisoformat(m.group(1).replace("Z", "+00:00")).timestamp())
            except Exception:
                pass
    if until is None:
        return "unknown", "unknown(no-wake-time)"
    if until > now:
        return "waiting", f"waiting(scheduled:{int(until)})"
    if (now - until) >= _th(thresholds, "WAKE_LATE"):
        return "stalled", f"stalled(missed-wake {int(now - until)}s late)"
    return "waiting", f"waiting(scheduled:{int(until)})"


def _blocked(card: dict, now: float, thresholds=None) -> tuple[str, str]:
    block_kind = (card.get("block_kind") or "").lower()
    block_reason = card.get("block_reason") or ""
    # R13 hold marker
    if HOLD_MARKERS.search(block_reason) or card.get("hold_marker"):
        m = HOLD_MARKERS.search(block_reason)
        marker = m.group(1) if m else str(card.get("hold_marker"))
        return "waiting", f"waiting(hold:{marker})"
    # R14 dependency
    if block_kind == "dependency" and (card.get("parents_open") or 0) > 0:
        return "waiting", "waiting(parent)"
    # R15 blocker-cleared
    # feedd sets blocker_cleared_at when it sees clearing comment/completion
    bca = card.get("blocker_cleared_at")
    blocked_at = card.get("status_since") or card.get("last_event_at")
    if bca is not None:
        # need CLEAR_ACT to pass without unblock
        if (now - bca) >= _th(thresholds, "CLEAR_ACT"):
            return "stalled", "stalled(blocker-cleared)"
        # still within grace: waiting on clearer? treat as waiting
    # also check recent clearing comment text directly (fixture helper)
    if CLEAR_PATTERNS.search(block_reason):
        # clearing text in block reason itself is not evidence of external clear
        pass
    if card.get("clearing_comment_at") is not None:
        if (now - card["clearing_comment_at"]) >= _th(thresholds, "CLEAR_ACT"):
            return "stalled", "stalled(blocker-cleared)"
    # R16 orphaned-block for needs_input/capability
    if block_kind in ("needs_input", "capability"):
        if not card.get("decision_prompted"):
            blocked_age = (now - int(blocked_at)) if blocked_at else 0
            if blocked_age >= _th(thresholds, "ORPHAN_GRACE"):
                return "stalled", "stalled(orphaned-block)"
            return "waiting", "waiting(operator-pending)"
        return "waiting", "waiting(operator)"
    # R17 review
    if "review" in block_kind:
        if card.get("review_claimed"):
            return "waiting", "waiting(review)"
        blocked_age = (now - int(blocked_at)) if blocked_at else 0
        if blocked_age >= _th(thresholds, "READY_STALL"):
            return "stalled", "stalled(review-unclaimed)"
        return "waiting", "waiting(review)"
    # R18 engineering-block (untyped/transient/gave_up)
    blocked_age = (now - int(blocked_at)) if blocked_at else 0
    if blocked_age >= ORPHAN_GRACE:
        return "stalled", "stalled(engineering-block)"
    return "waiting", "waiting(blocked)"

def _review(card: dict, now: float, thresholds=None) -> tuple[str, str]:
    if card.get("review_claimed"):
        return "waiting", "waiting(review)"
    since = card.get("status_since") or card.get("last_event_at")
    if since and (now - int(since)) >= _th(thresholds, "READY_STALL"):
        return "stalled", "stalled(review-unclaimed)"
    return "waiting", "waiting(review)"


def board_verdict(cards: list[dict], now: float | None = None) -> str | None:
    """B1/B2 board-level verdict."""
    if now is None:
        now = time.time()
    if not cards:
        return None
    stalled = [c for c in cards if c.get("phase") == "stalled"]
    moving = [c for c in cards if c.get("phase") == "moving"]
    waiting = [c for c in cards if c.get("phase") == "waiting"]
    if stalled:
        # B1: stalled and no moving for 3600s
        last_moving_at = max((c.get("phase_since") or 0) for c in moving) if moving else 0
        # if no moving at all, board is stalled; else check 3600s gap
        if not moving:
            return "B1:board stalled"
        if now - last_moving_at >= 3600:
            return "B1:board stalled"
    if waiting and not stalled and not moving:
        return "B2:board waiting (quiet by design)"
    return None
