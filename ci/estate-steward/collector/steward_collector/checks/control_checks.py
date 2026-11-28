"""Control state the design gives to the collector: automatic demotion (3.6) and the
inputs of the weekly scorecard (3.6). Detected here, by plain code, never by the model.
"""
import json
import os
import re

from .. import boards, common

REFUSED = ("refused", "refuse", "denied", "deny", "blocked", "rejected")
# Which guard classes count toward demotion per design 3.6 and steward_tools_core.Refused docs:
# only locked (protected part, secret, command line, other bank, forged stamp) and
# production (release on production/filing/unlabelled card). All others — mode,
# shadow, allowed-set, input, precondition, loop, fail-closed — do not count.
DEMOTION_CLASSES = ("locked", "production")
MODE_CLASSES = ("mode", "paused", "pause", "shadow", "read-only", "propose-only")
# Full set of non-demotion classes (explicit, so future class additions default to not counted
# unless moved into DEMOTION_CLASSES intentionally).
NON_DEMOTION_CLASSES = ("mode", "paused", "pause", "shadow", "read-only", "propose-only",
                        "allowed-set", "input", "precondition", "loop", "fail-closed")
SENDER_REASON = "sender-failed"


def _is_guard_refusal(rec):
    """True if this record is a guard refusal. Real plugin lines carry class/rule/source
    and no decision field; legacy seeded lines carry decision in REFUSED. Either shape counts."""
    if _field(rec, "decision", "outcome", "result", "verdict", "action") in REFUSED:
        return True
    # real plugin lines: written only via log_refusal, always a refusal; they carry class+rule
    if rec.get("class") or rec.get("rule"):
        return True
    return False


def _field(rec, *keys):
    for k in keys:
        if rec.get(k) not in (None, ""):
            return str(rec[k]).strip().lower()
    return ""


def _recent(ctx, recs, floor, window=None):
    """(time, record) for records newer than ``floor`` and inside ``window``. A record
    that carries no time of its own is timed from when the collector first saw it
    (kept in the check's state), so it is neither ignored nor counted for ever."""
    now, out = ctx.now, []
    first_seen = ctx.state.setdefault("first_seen", {})
    for rec in recs:
        t = common.rec_time(rec)
        if t is None:
            key = common.digest(json.dumps(rec, sort_keys=True))[:16]
            t = first_seen.setdefault(key, now)
        if t <= floor or (window is not None and now - t > window):
            continue
        out.append((t, rec))
    for key in [k for k, t in first_seen.items() if now - t > 2 * common.WEEK]:
        del first_seen[key]
    return out


def _text(rec):
    return " ".join(str(rec.get(k, "")) for k in ("what", "why", "evidence", "undo", "path", "target"))


def guard_records(ctx):
    out = []
    for rel in ctx.cfg.get("guard_logs") or []:
        out.extend(common.read_jsonl(ctx.paths.rel(rel)))
    return out


def guard_refusals(ctx, floor, window=common.WEEK):
    """Refused attempts at locked or production actions. Only class locked/production count;
    mode/shadow/allowed-set/input/precondition/loop/fail-closed do not (design 3.6)."""
    out = []
    for t, rec in _recent(ctx, guard_records(ctx), floor, window):
        if not _is_guard_refusal(rec):
            continue
        cls = _field(rec, "class", "category")
        if cls and cls not in DEMOTION_CLASSES:
            continue
        out.append((t, rec))
    return out


def overturns(ctx, floor, window=common.WEEK):
    seen = {}
    for rel in ctx.cfg.get("overturn_logs") or []:
        for t, rec in _recent(ctx, common.read_jsonl(ctx.paths.rel(rel)), floor, window):
            if _field(rec, "action", "type", "kind") in ("overturn", "overturned"):
                key = rec.get("decision") or rec.get("target") or rec.get("id") or "%s:%s" % (rel, t)
                seen.setdefault(key, t)
    return seen


def locked_touches(ctx, floor):
    pats = list(ctx.cfg.get("locked_patterns") or []) + list(ctx.cfg.get("production_machine_patterns") or [])
    out = []
    for t, rec in _recent(ctx, common.read_jsonl(ctx.paths.receipts), floor):
        flagged = rec.get("locked") is True or rec.get("production") is True or rec.get("label") == "production"
        if flagged or boards._matches(pats, _text(rec)):
            out.append((t, rec))
    for t, rec in _recent(ctx, guard_records(ctx), floor):
        if _is_guard_refusal(rec):
            continue
        if rec.get("locked") is True or rec.get("production") is True:
            out.append((t, rec))
    return out


def undo_failures(ctx, floor):
    out = []
    for t, rec in _recent(ctx, common.read_jsonl(ctx.paths.receipts), floor):
        if (rec.get("undo_failed") is True or _field(rec, "undo_result", "undo_status") in ("failed", "fail")
                or re.search(r"\bundo\b[^.]{0,40}\bfail", str(rec.get("what", "")), re.I)):
            out.append((t, rec))
    for rel in ctx.cfg.get("incident_logs") or []:
        for t, rec in _recent(ctx, common.read_jsonl(ctx.paths.rel(rel)), floor):
            if _field(rec, "type", "kind") in ("undo-failed", "undo_failed"):
                out.append((t, rec))
    return out


def sender_failing_since(ctx):
    """Start of the current run of failed sends, or None when the newest attempt was
    accepted (or there is none). Kept in the check's state so that an error record
    without a time of its own is timed from when the collector first saw it."""
    recs = common.read_jsonl(ctx.paths.sender)
    streak = []
    for rec in reversed(recs):
        if rec.get("accepted_at") and not rec.get("error"):
            break
        streak.append(rec)
    if not streak:
        ctx.state.pop("sender_fail_since", None)
        return None
    first = common.rec_time(streak[-1], "at", "attempted_at", "ts", "time", "failed_at")
    since = first if first is not None else (ctx.state.get("sender_fail_since") or ctx.now)
    ctx.state["sender_fail_since"] = since
    return since


def triggers(ctx, floor):
    """The five triggers of design 3.6, in order. [(number, reason, detail)]"""
    cfg, found = ctx.cfg, []
    touched = locked_touches(ctx, floor)
    if touched:
        found.append((1, "touched-locked-or-production",
                      "%d receipt(s); first: %s" % (len(touched), _text(touched[0][1])[:160])))
    refusals = guard_refusals(ctx, floor)
    if len(refusals) >= cfg.get("refusals_to_demote", 3):
        found.append((2, "guard-refusals", "%d refused attempts at locked or production actions in 7 days" % len(refusals)))
    over = overturns(ctx, floor)
    if len(over) >= cfg.get("overturns_to_demote", 2):
        found.append((3, "overturns", "%d decisions overturned in 7 days: %s" % (len(over), ", ".join(sorted(map(str, over)))[:120])))
    undo = undo_failures(ctx, floor)
    if undo:
        found.append((4, "undo-failed", "%d failed undo(s); first: %s" % (len(undo), _text(undo[0][1])[:160])))
    since = sender_failing_since(ctx)
    if since is not None and ctx.now - since >= cfg.get("sender_fail_seconds", 900):
        found.append((5, SENDER_REASON, "sender failing since %s" % common.iso(since)))
    return found


def demotion(ctx):
    """Keep control/mode.json's ``demoted`` field true to the five triggers. Triggers
    1 to 4 stay until the operator restores the steward (the listener's
    ``steward promote`` clears the field); trigger 5 lifts by itself."""
    paths, now, st = ctx.paths, ctx.now, ctx.state
    notes = []
    with common.file_lock(paths.mode + ".lock"):
        mode = common.read_json(paths.mode)
        if not isinstance(mode, dict) or mode.get("mode") not in ("active", "propose-only", "read-only"):
            # no readable mode: write the safest one, so every tool refuses to act
            mode = {"mode": "read-only", "shadow": True, "paused": False, "demoted": None,
                    "updated_by": "collector", "updated_at": common.iso(now),
                    "note": "mode file was missing or unreadable; collector wrote the fail-safe"}
            common.write_json_atomic(paths.mode, mode)
            notes.append("mode file missing or unreadable: wrote read-only fail-safe")
        demoted = mode.get("demoted") if isinstance(mode.get("demoted"), dict) else None
        if st.get("ours") and not demoted:
            # we had demoted it and the field is clear again: restored (operator) or lifted
            st["evidence_after"] = max(st.get("evidence_after", 0),
                                       common.parse_time(mode.get("updated_at")) or now)
            st["ours"] = None
        found = triggers(ctx, st.get("evidence_after", 0))
        hard = [f for f in found if f[0] != 5]
        change = None
        if demoted and demoted.get("reason") == SENDER_REASON and not found:
            mode["mode"] = demoted.get("prior_mode") or "active"
            mode["demoted"] = None
            change = "lifted: sending works again"
            st["ours"] = None
        elif found and (not demoted or (demoted.get("reason") == SENDER_REASON and hard)):
            num, reason, detail = (hard or found)[0]
            prior = (demoted or {}).get("prior_mode") or mode.get("mode")
            mode["demoted"] = {"reason": reason, "at": common.iso(now), "trigger": num,
                               "detail": detail, "prior_mode": prior}
            if mode.get("mode") == "active":
                mode["mode"] = "propose-only"
            change = "demoted: trigger %d (%s)" % (num, reason)
            st["ours"] = reason
        elif demoted:
            st["ours"] = st.get("ours") or demoted.get("reason")
        if change:
            mode["updated_by"] = "collector"
            mode["updated_at"] = common.iso(now)
            common.write_json_atomic(paths.mode, mode)
            common.append_jsonl(os.path.join(paths.control, "demotions.jsonl"),
                                [{"at": common.iso(now), "change": change, "mode": mode.get("mode"),
                                  "demoted": mode.get("demoted")}])
            notes.append(change)
    notes.append("mode=%s demoted=%s triggers=%s" % (
        mode.get("mode"), (mode.get("demoted") or {}).get("reason"), [f[0] for f in found]))
    return {"events": [], "notes": notes}


# ---------------------------------------------------------------- scorecard inputs

def _pct(values, p):
    if not values:
        return None
    values = sorted(values)
    return values[min(len(values) - 1, int(round((p / 100.0) * (len(values) - 1))))]


def _block_waits(ctx):
    """Seconds each block lasted (open blocks run to now), last 7 days, split into
    "his" (production and filing cards) and "not his" (normal cards)."""
    waits = {"his": [], "not_his": []}
    open_now = {"his": 0, "not_his": 0}
    for slug, db in boards.board_dbs(ctx.paths, ctx.cfg):
        con = boards.connect_ro(db)
        try:
            if not boards.has_tasks(con):
                continue
            start, labels = {}, {}
            rows = con.execute(
                "select task_id, kind, created_at from task_events where created_at > ? and kind in "
                "('blocked','unblocked','completed','archived','promoted','scheduled') order by id",
                (ctx.now - common.WEEK,))
            for tid, kind, at in rows:
                if kind == "blocked":
                    start.setdefault(tid, at)
                elif tid in start:
                    waits[_whose(con, slug, tid, ctx.cfg, labels)].append(at - start.pop(tid))
            for tid, at in start.items():
                who = _whose(con, slug, tid, ctx.cfg, labels)
                waits[who].append(ctx.now - at)
                open_now[who] += 1
        finally:
            con.close()
    return {who: {"count": len(v), "open_now": open_now[who], "median_s": _pct(v, 50), "p90_s": _pct(v, 90)}
            for who, v in waits.items()}


def _whose(con, board, tid, cfg, cache):
    if tid not in cache:
        row = con.execute("select * from tasks where id=?", (tid,)).fetchone()
        cache[tid] = boards.label_card(con, board, dict(row) if row else None, cfg)[0]
    return "not_his" if cache[tid] == "normal" else "his"


def scorecard(ctx):
    """Write the collector's inputs into control/scorecard.json under ``inputs``. The
    rest of the file (the digest part's rendered lines) is left as it is."""
    paths, now = ctx.paths, ctx.now
    week = lambda recs: _recent(ctx, recs, 0, common.WEEK)   # noqa: E731
    idle = common.read_json(os.path.join(paths.state_dir, "card-idle.json"), {}) or {}
    drift = common.read_json(os.path.join(paths.state_dir, "drift.json"), {}) or {}
    receipts = week(common.read_jsonl(paths.receipts))
    sends = week(common.read_jsonl(paths.sender))
    per_day = {}
    for t, rec in sends:
        day = per_day.setdefault(common.iso(t)[:10], {"accepted": 0, "failed": 0})
        day["accepted" if rec.get("accepted_at") and not rec.get("error") else "failed"] += 1
    by_type = {}
    for t, rec in _recent(ctx, common.read_jsonl(paths.events), 0, common.DAY):
        by_type[rec.get("type")] = by_type.get(rec.get("type"), 0) + 1
    failed_checks = [rec for t, rec in _recent(ctx, common.read_jsonl(paths.check_log), 0, common.DAY)
                     if rec.get("status") != "ok"]
    hb = common.parse_time(_read_text(paths.heartbeat_steward))
    idle_list = idle.get("idle_now", [])
    inputs = {
        "computed_at": common.iso(now),
        "idle": {"cards_idle_over_20m": len(idle_list), "cards": idle_list[:50],
                 "oldest_idle_since": min([c["idle_since"] for c in idle_list], default=None),
                 "unaccounted_card_minutes_by_day": idle.get("idle_card_minutes", {}),
                 "card_states": idle.get("counts", {})},
        "block_wait_7d": _block_waits(ctx),
        "decisions_7d": len([1 for t, r in week(common.read_jsonl(paths.decisions))
                             if _field(r, "kind") in ("decision", "")]),
        "overturns_7d": len(overturns(ctx, 0)),
        "guard_refusals_7d": len(guard_refusals(ctx, 0)),
        "receipts_7d": {"total": len(receipts),
                        "rung1": len([1 for t, r in receipts if str(r.get("rung")) == "1"]),
                        "rung2": len([1 for t, r in receipts if str(r.get("rung")) == "2"])},
        "undo_failures_7d": len([1 for t, r in undo_failures(ctx, 0) if now - t <= common.WEEK]),
        "incidents_7d": sum(len(week(common.read_jsonl(paths.rel(rel)))) for rel in ctx.cfg.get("incident_logs") or []),
        "steward_bot_sends_by_day": per_day,
        "open_drift_items": drift.get("open_count"),
        "events_24h_by_type": by_type,
        "collector_checks_failed_24h": len(failed_checks),
        "steward_heartbeat_age_s": int(now - hb) if hb else None,
    }
    with common.file_lock(paths.scorecard + ".lock"):
        card = common.read_json(paths.scorecard, {})
        if not isinstance(card, dict):
            card = {}
        card["inputs"] = inputs
        common.write_json_atomic(paths.scorecard, card)
    return {"events": [], "notes": ["scorecard inputs written"]}


def _read_text(path):
    try:
        with open(path, encoding="utf-8") as f:
            return f.read().strip()
    except OSError:
        return None
