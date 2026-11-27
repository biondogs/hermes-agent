"""Checks that read the board databases (read-only): idle cards, new blocks, the
steward's decision comments, and the release of veto-waiting cards."""
import json
import os
import re

from .. import boards, common

BENIGN_VETO_ACTIONS = ("announce", "announced", "pending", "wait", "waiting", "notice", "released", "")
VETO_ACTIONS = ("veto", "vetoed", "no")
HOLD_ACTIONS = ("hold", "steward hold", "steward-hold")


def _each_board(ctx):
    for slug, db in boards.board_dbs(ctx.paths, ctx.cfg):
        con = boards.connect_ro(db)
        try:
            if boards.has_tasks(con):
                yield slug, con
        finally:
            con.close()


RESUME_RE = re.compile(r"\b(resum\w*|unst[iu]ck\w*|retr(y|ied|ying)|re-?r[ua]n\w*|unblock\w*|nudg\w*|"
                       r"restart\w*|promot\w*|reclaim\w*)\b", re.I)


def interventions(paths, card, now, window=common.DAY):
    """The steward's interventions on one card inside the window, oldest first:
    [(time, resumed)]. Sources: its receipts (out/receipts.jsonl) and its claims
    (control/claims.jsonl, which the collector copies from the card stamps).
    ``resumed`` is True when a receipt says the card was set going again. Entries
    less than 30 minutes apart count as one intervention."""
    found = []
    for rec in common.read_jsonl(paths.receipts):
        text = " ".join(str(rec.get(k, "")) for k in ("card", "what", "why", "evidence", "undo"))
        if card in common.CARD_ID_RE.findall(text):
            t = common.rec_time(rec)
            if t is not None:
                found.append((t, bool(RESUME_RE.search("%s %s" % (rec.get("what", ""), rec.get("action", ""))))))
    for rec in common.read_jsonl(paths.claims):
        if rec.get("card") == card:
            t = common.rec_time(rec)
            if t is not None:
                found.append((t, False))
    merged = []
    for t, resumed in sorted(f for f in found if 0 <= now - f[0] < window):
        if merged and t - merged[-1][0] < common.CLAIM_SECONDS:
            merged[-1] = (merged[-1][0], merged[-1][1] or resumed)
        else:
            merged.append((t, resumed))
    return merged


def loop_guard(cfg, acts):
    """Design 3.5 loop guards. The name of the guard that holds a nudge, or None."""
    if len(acts) >= cfg.get("max_interventions_per_day", 2):
        return "intervention-limit"
    if any(resumed for _, resumed in acts):
        return "stopped-again-within-24h"
    return None


# ---------------------------------------------------------------- card idle

def card_idle(ctx):
    cfg, now = ctx.cfg, ctx.now
    seen = set(ctx.state.get("_seen") or [])      # ids this run has already written
    queue = boards.operator_queue(ctx.paths)
    events, idle_now = [], []
    guard_lines, guarded = [], set(ctx.state.get("guarded") or [])
    counts = {}
    for board, con in _each_board(ctx):
        for card in boards.open_cards(con):
            state, since = boards.account_for(con, ctx.paths, board, card, now, queue)
            counts[state] = counts.get(state, 0) + 1
            if state != "idle":
                continue
            key = "%s/%s" % (board, card["id"])
            idle_now.append({"board": board, "card": card["id"], "status": card["status"],
                             "idle_since": common.iso(since)})
            episode = common.make_event("card-idle", now, board, card["id"], "normal", key=str(since))
            if episode["id"] in seen:          # id is fixed by (card, episode), not by the label
                continue                       # this idle episode is already on file
            acts = interventions(ctx.paths, card["id"], now, cfg.get("renudge_quiet_seconds", common.DAY))
            guard = loop_guard(cfg, acts)
            if guard and episode["id"] not in guarded:
                guard_lines.append({"at": common.iso(now), "board": board, "card": card["id"],
                                    "guard": guard, "interventions_24h": len(acts),
                                    "idle_since": common.iso(since),
                                    "outcome": "no nudge event; re-plan the card or put it to the operator"})
                guarded.add(episode["id"])
                continue
            label, why = boards.label_card(con, board, card, cfg)
            episode["label"] = label
            episode.update(idle_since=common.iso(since), status=card["status"], label_why=why,
                           title=(card.get("title") or "")[:80])
            events.append(episode)
    common.append_jsonl(ctx.paths.loop_guard, guard_lines)
    # unaccounted card-minutes per UTC day, for the scorecard
    last = ctx.state.get("last_run")
    step = min(300.0, max(0.0, now - last)) / 60.0 if last else 1.0
    day = common.iso(now)[:10]
    minutes = ctx.state.get("idle_card_minutes", {})
    minutes[day] = round(minutes.get(day, 0.0) + step * len(idle_now), 2)
    ctx.state.update({"guarded": sorted(guarded)[-2000:], "last_run": now, "idle_now": idle_now, "counts": counts,
                      "idle_card_minutes": {d: m for d, m in sorted(minutes.items())[-14:]}})
    return {"events": events,
            "notes": ["%d idle, %d new events, %d held by loop guards" % (len(idle_now), len(events), len(guard_lines))]}


# ---------------------------------------------------------------- new block

def new_block(ctx):
    cfg, now = ctx.cfg, ctx.now
    cursors = ctx.state.setdefault("cursors", {})
    events = []
    for board, con in _each_board(ctx):
        top = con.execute("select coalesce(max(id), 0) from task_events").fetchone()[0]
        if board not in cursors:               # first sight of a board: start from now
            cursors[board] = 0 if cfg.get("backfill_blocks") else top
        rows = con.execute("select id, task_id, payload, created_at from task_events "
                           "where kind='blocked' and id > ? order by id", (cursors[board],)).fetchall()
        for row in rows:
            card = con.execute("select * from tasks where id=?", (row["task_id"],)).fetchone()
            card = dict(card) if card else None
            if card and card["status"] not in ("blocked", "triage"):
                continue                       # already released, or parked as scheduled
            label, why = boards.label_card(con, board, card, cfg)
            try:
                payload = json.loads(row["payload"] or "{}")
            except ValueError:
                payload = {}
            extra = {}
            guard = loop_guard(cfg, interventions(ctx.paths, row["task_id"], now))
            if guard == "intervention-limit":
                extra = {"no_intervention": True, "guard": guard}
            events.append(common.make_event(
                "new-block", now, board, row["task_id"], label, key=str(row["id"]),
                label_why=why, block_event=row["id"], blocked_at=common.iso(row["created_at"]),
                title=((card or {}).get("title") or "")[:80] or None,
                block_kind=(card or {}).get("block_kind") or payload.get("kind"),
                reason=str(payload.get("reason") or "")[:200] or None, **extra))
        cursors[board] = max(cursors[board], top)
    return {"events": events, "notes": ["%d new blocks" % len(events)]}


# ---------------------------------------------------------------- decisions copy

def decisions_copy(ctx):
    """Copy each STEWARD DECISION card comment into ledger/decisions.jsonl, and each
    STEWARD-CLAIM stamp into control/claims.jsonl. Append only: lines already in
    either file are never rewritten or removed, so the steward cannot edit them."""
    cursors = ctx.state.setdefault("cursors", {})
    have = {(r.get("board"), r.get("comment_id")) for r in common.read_jsonl(ctx.paths.decisions)}
    have_claims = {(r.get("board"), r.get("comment_id")) for r in common.read_jsonl(ctx.paths.claims)}
    new, claims = [], []
    for board, con in _each_board(ctx):
        rows = con.execute("select id, task_id, author, body, created_at from task_comments "
                           "where id > ? and (body like '%STEWARD DECISION (sd-%' or body like '%STEWARD-CLAIM %') "
                           "order by id", (cursors.get(board, 0),)).fetchall()
        for row in rows:
            body = row["body"] or ""
            m = boards.DECISION_RE.search(body)
            if m and (board, row["id"]) not in have:
                new.append({"id": m.group(1), "kind": "decision", "board": board, "card": row["task_id"],
                            "comment_id": row["id"], "author": row["author"],
                            "at": common.iso(row["created_at"]), "text": body,
                            "source": "card-comment", "copied_at": common.iso(ctx.now)})
            c = boards.CLAIM_RE.search(body)
            if c and (board, row["id"]) not in have_claims:
                claims.append({"event": c.group(1), "board": board, "card": row["task_id"],
                               "comment_id": row["id"], "author": row["author"],
                               "at": common.iso(row["created_at"]), "stamp": c.group(0),
                               "source": "card-comment"})
        cursors[board] = con.execute("select coalesce(max(id), 0) from task_comments").fetchone()[0]
    common.append_jsonl(ctx.paths.decisions, new)
    common.append_jsonl(ctx.paths.claims, claims)
    return {"events": [], "notes": ["%d decisions and %d claims copied" % (len(new), len(claims))]}


# ---------------------------------------------------------------- veto release

def _action(rec):
    for k in ("action", "type", "kind", "status"):
        if rec.get(k):
            return str(rec[k]).strip().lower()
    return ""


def accepted_at(paths, sv):
    """When Telegram's server accepted the notice for this veto item (the sender's
    record). None = no accepted send on file, so the clock has not started."""
    best = None
    for rec in common.read_jsonl(paths.sender):
        ids = [rec.get("id")]
        for k in ("items", "veto_ids", "ids"):
            if isinstance(rec.get(k), list):
                ids.extend(rec[k])
        if sv in ids and rec.get("accepted_at") and not rec.get("error"):
            t = common.parse_time(rec["accepted_at"])
            if t is not None and (best is None or t < best):
                best = t
    return best


def veto_verdict(paths, sv, accepted):
    """'clear', or the reason this item must not be released."""
    for rec in common.read_jsonl(paths.veto):
        act = _action(rec)
        rid = rec.get("id") or rec.get("item")
        if act in HOLD_ACTIONS:
            t = common.rec_time(rec)
            if t is None or accepted is None or t >= accepted:
                return "hold on file"
        elif rid == sv:
            if act in VETO_ACTIONS:
                return "vetoed"
            if act not in BENIGN_VETO_ACTIONS:
                return "unclear veto record (%s)" % act
    return "clear"


def veto_release(ctx):
    """Release a card parked as ``scheduled`` with a STEWARD-VETO-WAIT stamp once 20
    minutes have passed since Telegram accepted its notice and no veto, hold or pause
    is on file. The release is one kanban command; nothing is written to the board
    database from here and no comment is added to the card."""
    cfg, now = ctx.cfg, ctx.now
    mode = common.read_json(ctx.paths.mode)
    waiting, released, problems, notes = 0, [], [], []
    if not isinstance(mode, dict):
        gate = "mode file unreadable"
    elif mode.get("paused"):
        gate = "pause on file"
    elif mode.get("mode") != "active" or mode.get("demoted") or mode.get("shadow"):
        gate = "steward not active (mode=%s shadow=%s demoted=%s)" % (
            mode.get("mode"), bool(mode.get("shadow")), bool(mode.get("demoted")))
    else:
        gate = None
    for board, con in _each_board(ctx):
        rows = [dict(r) for r in con.execute("select * from tasks where status='scheduled'")]
        for card in rows:
            sv = boards.veto_wait_id(con, card["id"])
            if not sv:
                continue                       # parked for another reason: not ours
            waiting += 1
            acc = accepted_at(ctx.paths, sv)
            if acc is None:
                notes.append("%s %s: no accepted notice, clock not started" % (sv, card["id"]))
                continue
            if now - acc < common.VETO_SECONDS:
                continue
            why = gate or veto_verdict(ctx.paths, sv, acc)
            if why != "clear":
                notes.append("%s %s: held (%s)" % (sv, card["id"], why))
                continue
            rc, out = boards.kanban(cfg, board, "unblock", card["id"])
            if rc != 0:
                problems.append("%s %s: kanban unblock exit %s: %s" % (sv, card["id"], rc, out[-200:]))
                continue
            released.append({"id": sv, "action": "released", "board": board, "card": card["id"],
                             "at": common.iso(now), "by": "collector",
                             "accepted_at": common.iso(acc), "waited_s": int(now - acc)})
    common.append_jsonl(ctx.paths.veto, released)
    notes.insert(0, "%d waiting, %d released" % (waiting, len(released)))
    res = {"events": [], "notes": notes[:12]}
    if problems:
        res["problem"] = "; ".join(problems)[:600]
    return res


MISFIRE_SQL = """
select t.id as tid, t.title as title, r.id as run_id, r.summary as summary, r.ended_at as ended_at
from tasks t
join task_runs r
  on r.task_id = t.id
 and r.id = (select r2.id from task_runs r2 where r2.task_id = t.id
             order by coalesce(r2.ended_at, r2.started_at, 0) desc, r2.id desc limit 1)
where t.status = 'done' and r.status = 'done' and r.outcome = 'completed'
  and r.summary like '%SCHEDULED_UNTIL=%'
  and exists (select 1 from task_runs s where s.task_id = t.id and s.outcome = 'scheduled')
"""


def recurring_misfire(ctx):
    """A self-recurring card whose last run completed with a SCHEDULED_UNTIL marker
    in its summary instead of scheduling itself: the recurrence died silently
    (the watch died with it). One job-failed event per terminal run; a comment
    carrying the word RETIRE on that card says the ending was deliberate."""
    pat = ctx.cfg.get("recurring_marker_pattern") or r"SCHEDULED_UNTIL=\S+"
    token = ctx.cfg.get("retire_token", "RETIRE")
    first = not ctx.state.get("primed")
    ctx.state["primed"] = True
    old_seen = set(ctx.state.get("seen", []))
    seen = set(old_seen)
    events, notes = [], []
    for board, con in _each_board(ctx):
        try:
            rows = con.execute(MISFIRE_SQL).fetchall()
        except Exception as exc:                       # no task_runs table: not this shape
            notes.append("%s: %s" % (board, type(exc).__name__))
            continue
        for row in rows:
            key = "%s/%s:%s" % (board, row["tid"], row["run_id"])
            seen.add(key)
            retired = con.execute("select 1 from task_comments where task_id=? and body like ? limit 1",
                                  (row["tid"], "%" + token + "%")).fetchone()
            if retired:
                continue
            marker = re.search(pat, row["summary"] or "")
            if first or key in old_seen:
                continue
            events.append(common.make_event(
                "job-failed", ctx.now, board, row["tid"], "normal", key=key, source="recurring-card",
                job=row["tid"], status="misfired",
                detail='card is done but its last run says %s; nothing will wake it again'
                       % (marker.group(0)[:60] if marker else "SCHEDULED_UNTIL"),
                title=(row["title"] or "")[:80], ended_at=common.iso(row["ended_at"])
                if row["ended_at"] else None))
    ctx.state["seen"] = sorted(seen)[-2000:]
    return {"events": events, "notes": notes or ["no misfired recurring cards"]}
