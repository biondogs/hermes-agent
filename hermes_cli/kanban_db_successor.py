"""Successor guard for ``kanban_db.complete_task``: completion-time follow-through.

* **Gate** (:func:`gate_successor`) refuses a completion that declared a successor
  obligation (body line ``SUCCESSOR: required`` or metadata ``successor_spec`` /
  ``downstream_action``) without discharging it (verified ``created_cards``, a live
  child, or ``metadata.no_successor``). Runs before the write txn; ``force`` never
  bypasses it.
* **Wake** (:func:`maybe_wake_successor`) is the post-commit keyword fallback: one
  ``[SUCCESSOR-WAKE]`` routing card for an undeclared completion that names a next
  step. Fail-open: errors become an event, never an exception.

Config: ``kanban.successor_guard`` (``config_defaults.py``). Design:
``docs/SUCCESSOR-GUARD-DESIGN-2026-11-19.md`` §3-6.
"""

from __future__ import annotations

import logging
import re
import sqlite3
import time
from typing import Any, Optional

logger = logging.getLogger(__name__)

WAKE_CREATOR = "kanban-successor-guard"
WAKE_TITLE_PREFIX = "[SUCCESSOR-WAKE]"
_BODY_DECLARATION_RE = re.compile(r"^SUCCESSOR:\s*required\b", re.M)
_DECLARATION_KEYS = ("successor_spec", "downstream_action")
_WAIVER_MIN_CHARS = 12
_QUEUED_STATUSES = ("todo", "ready", "running", "triage")


def guard_config() -> dict:
    """``kanban.successor_guard`` merged over the code defaults."""
    from hermes_cli.config_defaults import DEFAULT_CONFIG

    cfg = dict(DEFAULT_CONFIG["kanban"]["successor_guard"])
    try:
        from hermes_cli.config import load_config_readonly
        user = ((load_config_readonly() or {}).get("kanban") or {}).get("successor_guard")
    except Exception:
        user = None
    if isinstance(user, dict):
        cfg.update(user)
    return cfg


def _non_empty(value: Any) -> bool:
    if isinstance(value, str):
        return bool(value.strip())
    if isinstance(value, (list, tuple, dict, set)):
        return bool(value)
    return False


def declared_metadata_keys(metadata: Any) -> list[str]:
    if not isinstance(metadata, dict):
        return []
    return [k for k in _DECLARATION_KEYS if _non_empty(metadata.get(k))]


def waiver_reason(metadata: Any) -> Optional[str]:
    """``metadata.no_successor`` when it is a string of >= 12 chars after strip."""
    if not isinstance(metadata, dict):
        return None
    raw = metadata.get("no_successor")
    if isinstance(raw, str) and len(raw.strip()) >= _WAIVER_MIN_CHARS:
        return raw.strip()
    return None


def has_live_child(conn: sqlite3.Connection, task_id: str) -> bool:
    """True when ``task_id`` has at least one non-archived linked child."""
    return conn.execute(
        "SELECT 1 FROM task_links l JOIN tasks c ON c.id = l.child_id "
        "WHERE l.parent_id = ? AND c.status != 'archived' LIMIT 1",
        (task_id,),
    ).fetchone() is not None


def _discharged(conn: sqlite3.Connection, task_id: str, verified_cards: list[str]) -> bool:
    return bool(verified_cards) or has_live_child(conn, task_id)


def gate_successor(
    conn: sqlite3.Connection, task_id: str, *, metadata: Any, verified_cards: list[str],
    summary: Optional[str], result: Optional[str],
) -> None:
    """Raise :class:`~hermes_cli.kanban_db.MissingSuccessorError` for an undischarged
    declaration, after recording ``completion_blocked_missing_successor``. No-op when
    ``kanban.successor_guard.gate`` is false or nothing was declared."""
    from hermes_cli import kanban_db as kb

    if not guard_config().get("gate", True):
        return
    row = conn.execute("SELECT body FROM tasks WHERE id = ?", (task_id,)).fetchone()
    if row is None:
        return
    body_declared = bool(_BODY_DECLARATION_RE.search(row["body"] or ""))
    keys = declared_metadata_keys(metadata)
    if not (body_declared or keys):
        return
    if _discharged(conn, task_id, verified_cards):
        return
    waiver = waiver_reason(metadata)
    contradiction = bool(waiver and keys)
    if waiver and not keys:
        return
    source = "body" if body_declared else "metadata"
    with kb.write_txn(conn):
        kb._append_event(
            conn, task_id, "completion_blocked_missing_successor",
            {
                "source": source, "keys": keys, "contradiction": contradiction,
                "summary_preview": kb._first_line(summary or result, 200) or None,
            },
        )
    raise kb.MissingSuccessorError(task_id, source, keys, contradiction=contradiction)


def record_waiver(
    conn: sqlite3.Connection, task_id: str, run_id: Optional[int], metadata: Any,
) -> None:
    """Inside the completion txn: audit a used ``metadata.no_successor`` waiver."""
    from hermes_cli import kanban_db as kb

    reason = waiver_reason(metadata)
    if reason:
        kb._append_event(conn, task_id, "successor_waived", {"reason": reason}, run_id=run_id)


# --- wake --------------------------------------------------------------------


def _flatten_strings(value: Any, out: list[str], depth: int = 0) -> None:
    if depth > 6:
        return
    if isinstance(value, str):
        out.append(value)
    elif isinstance(value, dict):
        for v in value.values():
            _flatten_strings(v, out, depth + 1)
    elif isinstance(value, (list, tuple)):
        for v in value:
            _flatten_strings(v, out, depth + 1)


def _completion_text(summary: Optional[str], result: Optional[str], metadata: Any) -> str:
    parts: list[str] = [p for p in (summary, result) if p]
    _flatten_strings(metadata, parts)
    return "\n".join(parts)


def _matched_pattern(text: str, patterns: Any) -> Optional[str]:
    if isinstance(patterns, str):
        patterns = [patterns]
    for pattern in patterns or []:
        try:
            if re.search(str(pattern), text, re.I):
                return str(pattern)
        except re.error:
            logger.warning("successor_guard: invalid wake pattern %r", pattern)
    return None


def _fresh_queued(conn: sqlite3.Connection, task_id: str, window_s: int, now: int) -> list[str]:
    """Other queued cards created, or whose current run started, within the window."""
    cutoff = now - int(window_s)
    marks = ",".join("?" * len(_QUEUED_STATUSES))
    rows = conn.execute(
        f"SELECT t.id FROM tasks t LEFT JOIN task_runs r ON r.id = t.current_run_id "
        f"WHERE t.id != ? AND t.status IN ({marks}) "
        f"AND (t.created_at >= ? OR r.started_at >= ?) ORDER BY t.id LIMIT 10",
        (task_id, *_QUEUED_STATUSES, cutoff, cutoff),
    ).fetchall()
    return [r["id"] for r in rows]


def _wake_assignee(cfg: dict, board: str) -> Optional[str]:
    """Router for ``board``, else ``kanban.orchestrator_profile``; must be a live profile."""
    from hermes_cli.profiles import profile_exists

    routers = cfg.get("routers") if isinstance(cfg.get("routers"), dict) else {}
    candidates = [routers.get(board)]
    try:
        from hermes_cli.config import load_config_readonly
        candidates.append(((load_config_readonly() or {}).get("kanban") or {}).get("orchestrator_profile"))
    except Exception:
        pass
    for cand in candidates:
        name = str(cand).strip() if cand else ""
        if name and profile_exists(name):
            return name
    return None


def _wake_body(task: Any, summary: Optional[str], result: Optional[str], matched: str, metadata: Any) -> str:
    tid = task["id"]
    keys = sorted(metadata) if isinstance(metadata, dict) else []
    return (
        f"## CONTEXT\n"
        f"Card {tid} ({task['title']}) was completed without a successor card, but its completion "
        f"text names a next step.\n"
        f"- Summary: {(summary or result or '').strip() or '(none)'}\n"
        f"- Matched pattern: `{matched}`\n"
        f"- Metadata keys: {', '.join(keys) or '(none)'}\n\n"
        f"## OBJECTIVE\nRoute the next step named by {tid}.\n\n"
        f"## ACCEPTANCE\nEither `kanban_create` the successor with the right specialist and "
        f"`parents=[\"{tid}\"]` and list it in `created_cards`, or close with "
        f"`metadata.no_successor=\"<reason>\"` if no successor is needed.\n\n"
        f"## CONSTRAINTS\nYou are a router: route, never implement the work yourself.\n\n"
        f"## EXPECTED HANDOFF\n`created_cards` with the successor id, or the `no_successor` waiver."
    )


def _wake_event(conn: sqlite3.Connection, task_id: str, run_id: Optional[int], kind: str, payload: dict) -> None:
    from hermes_cli import kanban_db as kb

    with kb.write_txn(conn):
        kb._append_event(conn, task_id, kind, payload, run_id=run_id)


def maybe_wake_successor(
    conn: sqlite3.Connection, task_id: str, run_id: Optional[int], *,
    summary: Optional[str], result: Optional[str], metadata: Any, verified_cards: list[str],
) -> None:
    """Post-commit keyword fallback; never raises."""
    try:
        _maybe_wake(conn, task_id, run_id, summary, result, metadata, verified_cards)
    except Exception as exc:
        logger.warning("successor_guard wake failed for %s: %s", task_id, exc, exc_info=True)
        try:
            _wake_event(conn, task_id, run_id, "successor_wake_skipped",
                        {"reason": "error", "error": str(exc)[:200]})
        except Exception:
            pass


def _maybe_wake(conn, task_id, run_id, summary, result, metadata, verified_cards) -> None:
    from hermes_cli import kanban_db as kb

    cfg = guard_config()
    if not cfg.get("wake", False):
        return
    task = conn.execute(
        "SELECT id, title, priority, created_by FROM tasks WHERE id = ?", (task_id,)
    ).fetchone()
    if task is None:
        return
    if task["created_by"] == WAKE_CREATOR or (task["title"] or "").startswith(WAKE_TITLE_PREFIX):
        return
    matched = _matched_pattern(_completion_text(summary, result, metadata), cfg.get("wake_patterns"))
    if matched is None:
        return
    if waiver_reason(metadata) or _discharged(conn, task_id, verified_cards):
        return  # discharged: nothing to wake (silent; the waiver has its own event)
    key = f"successor-wake:{task_id}"
    if conn.execute(
        "SELECT 1 FROM tasks WHERE idempotency_key = ? AND status != 'archived' LIMIT 1", (key,)
    ).fetchone():
        return
    if cfg.get("wake_require_idle_queue", True):
        queued = _fresh_queued(conn, task_id, int(cfg.get("fresh_window_s", 21600)), int(time.time()))
        if queued:
            _wake_event(conn, task_id, run_id, "successor_wake_skipped",
                        {"reason": "fresh_work_queued", "queued": queued})
            return
    board = kb.get_current_board()
    assignee = _wake_assignee(cfg, board)
    if assignee is None:
        _wake_event(conn, task_id, run_id, "successor_wake_unroutable", {"board": board, "matched": matched})
        return
    wake_id = kb.create_task(
        conn, title=f"{WAKE_TITLE_PREFIX} {(task['title'] or '')[:80]}",
        body=_wake_body(task, summary, result, matched, metadata),
        assignee=assignee, created_by=WAKE_CREATOR, priority=task["priority"] or 0,
        parents=[task_id], idempotency_key=key,
    )
    _wake_event(conn, task_id, run_id, "successor_wake_fired", {"wake_task": wake_id, "matched": matched})
