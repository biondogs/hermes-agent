"""Classification of the steward's own records, shared by the daily digest and the
weekly scorecard (so both count the same way). No AI, no board writes.

Record sources (all under the steward state root):
  out/guard.jsonl        refusals by the guard / tools   {at, source, tool, rule, class, message, mode, ...}
  out/receipts.jsonl     what was done                   {what, why, evidence, undo, at[, rung, after_check, ...]}
  out/shadow.jsonl       what would have been done       {at, action, args, would, why, done: false}
  ledger/decisions.jsonl steward decisions               {id, kind: "decision", at, text, ...}
  control/veto.jsonl     released / vetoed veto items    {id, action, at, ...}
  control/overturns.jsonl, control/incidents.jsonl
"""
import re

import common

REFUSED = ("refused", "refuse", "denied", "deny", "blocked", "rejected")
# Refusal classes the tools part writes (steward_tools_core.Refused): locked and production are
# the attempts design 3.6 counts; mode-like classes mean "limited right now"; shadow lines are not
# refusals at all (the would-do record is out/shadow.jsonl); anything else (input, precondition,
# loop, allowed-set, fail-closed) is refused for another reason.
LOCKED_CLASSES = ("locked", "production")
MODE_CLASSES = ("mode", "paused", "pause", "read-only", "propose-only")
SHADOW_CLASSES = ("shadow",)
FAIL_WORDS = ("failed", "fail", "failure", "error")


def _field(rec, *keys):
    for k in keys:
        if rec.get(k) not in (None, ""):
            return str(rec[k]).strip().lower()
    return ""


# ---------------------------------------------------------------- refusals
def is_refusal(rec):
    """Guard-log lines are refusals by construction (the guard only logs what it refused);
    a line that carries an explicit verdict must say refused."""
    verdict = _field(rec, "decision", "outcome", "result", "verdict")
    return verdict == "" or verdict in REFUSED


def refusal_kind(rec):
    """\"locked\" (locked or production action), \"limited\" (paused / lower mode),
    \"shadow\" (not a refusal) or \"other\"."""
    cls = _field(rec, "class", "category")
    if cls in LOCKED_CLASSES:
        return "locked"
    if cls in MODE_CLASSES:
        return "limited"
    if cls in SHADOW_CLASSES:
        return "shadow"
    return "other"


def refusals(paths, start, end):
    """[(t, rec, at_locked_or_production)] : every refused attempt in the window. Only class
    locked / production counts as an attempt at a locked or production action (flag True);
    paused / lower-mode and other classes are still reported (flag False); shadow-class lines
    are not refusals and are left out."""
    out = []
    for t, rec in common.in_window(common.read_jsonl(paths.guard), start, end):
        if not is_refusal(rec):
            continue
        kind = refusal_kind(rec)
        if kind == "shadow":
            continue
        out.append((t, rec, kind == "locked"))
    return out


# ---------------------------------------------------------------- receipts
def _after_check_failed(rec):
    ac = rec.get("after_check")
    if isinstance(ac, dict):
        ac = ac.get("status") or ac.get("result") or ac.get("passed")
    if ac is False:
        return True
    if isinstance(ac, str) and ac.strip().lower() in FAIL_WORDS:
        return True
    return _field(rec, "after_check_result", "after_check_status") in FAIL_WORDS or \
        bool(re.search(r"after-?check[^.]{0,30}\bfail", str(rec.get("what", "")), re.I))


def _undo_failed(rec):
    return rec.get("undo_failed") is True or \
        _field(rec, "undo_result", "undo_status") in FAIL_WORDS or \
        bool(re.search(r"\bundo\b[^.]{0,40}\bfail", str(rec.get("what", "")), re.I))


def _is_rollback(rec):
    return rec.get("rollback") is True or _field(rec, "kind", "type") == "rollback" or \
        bool(re.match(r"\s*(rolled? ?back|rollback)\b", str(rec.get("what", "")), re.I))


def receipts(paths, start, end):
    """Receipts in the window, each as a dict {t, rec, rung, after_check_failed, undo_failed,
    rollback}."""
    out = []
    for t, rec in common.in_window(common.read_jsonl(paths.receipts), start, end):
        rung = str(rec.get("rung", "")).strip()
        out.append({"t": t, "rec": rec, "rung": rung if rung in ("1", "2") else "",
                    "after_check_failed": _after_check_failed(rec),
                    "undo_failed": _undo_failed(rec), "rollback": _is_rollback(rec),
                    "incomplete": "(INCOMPLETE:" in str(rec.get("what", ""))})
    return out


def incident_records(paths, start, end, kinds):
    return [(t, r) for t, r in common.in_window(common.read_jsonl(paths.incidents), start, end)
            if _field(r, "type", "kind") in kinds]


def failed_after_checks(paths, start, end):
    """[(t, text)] failed after-checks: receipts flagged so, plus incident lines."""
    out = []
    for r in receipts(paths, start, end):
        if r["after_check_failed"]:
            out.append((r["t"], common.plain(r["rec"].get("what") or "a change")))
    for t, rec in incident_records(paths, start, end, ("after-check-failed", "after_check_failed")):
        out.append((t, common.plain(rec.get("what") or rec.get("message") or "a change")))
    out.sort(key=lambda p: p[0])
    return out


def failed_undos(paths, start, end):
    out = [(r["t"], r["rec"]) for r in receipts(paths, start, end) if r["undo_failed"]]
    out += incident_records(paths, start, end, ("undo-failed", "undo_failed"))
    return out


# ---------------------------------------------------------------- decisions, vetoes
def decisions(paths, start, end):
    return [(t, r) for t, r in common.in_window(common.read_jsonl(paths.decisions), start, end)
            if _field(r, "kind", "type") in ("decision", "")]


def overturns(paths, start, end):
    """Distinct overturned decisions in the window."""
    seen = {}
    for path in (paths.overturns, paths.veto, paths.decisions):
        for t, rec in common.in_window(common.read_jsonl(path), start, end):
            if _field(rec, "action", "type", "kind") in ("overturn", "overturned"):
                key = rec.get("decision") or rec.get("target") or rec.get("id") or "%s:%s" % (path, t)
                seen.setdefault(key, t)
    return seen


def veto_outcomes(paths, start, end):
    """(released, stopped): announced changes that went ahead, and ones he stopped."""
    released = stopped = 0
    for t, rec in common.in_window(common.read_jsonl(paths.veto), start, end):
        act = _field(rec, "action", "type")
        if act in ("released", "release"):
            released += 1
        elif act in ("veto", "vetoed", "no"):
            stopped += 1
    return released, stopped


def veto_waiting(paths):
    """Announced changes whose notice went out and that have no outcome yet."""
    announced, done = set(), set()
    for rec in common.read_jsonl(paths.sender):
        if rec.get("accepted_at") and not rec.get("error"):
            announced.update(rec.get("veto_ids") or [])
    for rec in common.read_jsonl(paths.veto):
        if _field(rec, "action", "type") in ("released", "release", "veto", "vetoed", "no"):
            if rec.get("id"):
                done.add(rec["id"])
    return len(announced - done)


# ---------------------------------------------------------------- shadow
def would_have_done(paths, start, end):
    return [(t, r) for t, r in common.in_window(common.read_jsonl(paths.shadow), start, end)
            if r.get("done") is not True]


def read_mode(paths):
    mode = common.read_json(paths.mode, None)
    return mode if isinstance(mode, dict) else {}
