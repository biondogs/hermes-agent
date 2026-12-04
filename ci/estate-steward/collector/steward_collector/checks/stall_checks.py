"""Stall detection on every board (ADR 0025 A2): the ``card-stall`` check.

Six classes, per-board thresholds, episodes that re-escalate at 1x, 4x and 12x
of the threshold (stage 1, 2, 3 — never more), and the parked-by-design
exclusions of the ADR. Board databases are only ever opened read-only.

The event carries: board, card, class, since, threshold_s, evidence (list of
{event_id|comment_id, at, text<=160}), label, label_why, stage.

Notices (A4) are a non-AI step the runner takes after this check with the
fresh events: ``queue_stall_notices`` below builds the plain sentences and
writes the ``out/notify/stall-<event id>.json`` files the sender sweeps.
"""
import json
import os
import re
import time

from .. import boards, common
from .board_checks import _each_board, interventions, loop_guard

CLASSES = ("ready-unclaimed", "running-no-heartbeat", "running-no-note",
           "dead-claim", "promotable-todo", "blocker-cleared")
STAGE_FACTOR = {1: 1, 2: 4, 3: 12}

# the board -> butler table from the governance registry (ADR 0025 A4)
BUTLERS = {"default": "default", "gargantua01": "g01-butler", "gargantua02": "g02-butler",
           "gaudi": "gaudi-butler", "skipjack": "skipjack-butler",
           "skipjack-prototype": "sjproto-butler", "software-co": "swco-butler"}

# a defer token counts only at the start of a line (the stall-sentinel notices
# mention "STALL-DEFER" mid-sentence; that is not somebody deferring the card)
DEFER_RE = re.compile(r"^\s*`?(STALL-DEFER|NUDGE-DEFER|OPERATOR HOLD)\b(.*)", re.M | re.I)
DUR_RE = re.compile(r"\b(\d+)\s*([hmd])\b", re.I)
READY_TRANSITIONS = ("promoted", "unblocked", "reclaimed")


def thresholds(cfg, board):
    """The class thresholds and clear_patterns for one board: defaults with the
    board's values merged key by key."""
    stall = cfg.get("stall") or {}
    t = dict(stall.get("defaults") or {})
    t.update((stall.get("boards") or {}).get(board) or {})
    return t


def _dur_s(text):
    """Seconds from a defer tail like '24h', '30m', '2d'; None for no duration
    (until-unblock, or nothing parseable — those hold until the card moves)."""
    m = DUR_RE.search(text or "")
    if not m:
        return None
    n = int(m.group(1))
    return n * {"h": 3600, "m": 60, "d": 86400}[m.group(2).lower()]


def _deferred(comments, now):
    """The reason token of the defer that still holds this card, or None.
    STALL-DEFER/NUDGE-DEFER with a duration expire; with no duration (or
    until-unblock) they hold while the card stays stopped."""
    holder = None
    for c in comments:
        for m in DEFER_RE.finditer(c.get("body") or ""):
            dur = _dur_s(m.group(2))
            until = float(c["created_at"]) + dur if dur else float("inf")
            if until > now:
                holder = m.group(1).upper()
    return holder


def _ev_text(row, limit=160):
    text = row.get("text") or row.get("body") or row.get("payload") or row.get("kind") or ""
    return re.sub(r"\s+", " ", str(text))[:limit]


def _evidence(kind, ts, text, comment_id=None, event_id=None):
    ev = {"at": common.iso(ts), "text": (text or "")[:160]}
    if comment_id is not None:
        ev["comment_id"] = comment_id
    if event_id is not None:
        ev["event_id"] = event_id
    return ev


def _local_boot_id():
    try:
        with open("/proc/sys/kernel/random/boot_id") as f:
            return f.read().strip()
    except OSError:
        return ""


def _proc_starttime(pid):
    """field 22 of /proc/<pid>/stat (start time in clock ticks); None if unreadable."""
    try:
        with open("/proc/%d/stat" % pid) as f:
            rest = f.read().rsplit(")", 1)[1].split()
        return int(rest[19])
    except (OSError, IndexError, ValueError):
        return None


def _worker_gone(pid, started_at, log):
    """(gone, why). The claim is held by nobody when the pid is absent or its
    start time no longer matches. A started_at token from another boot
    (different boot id) cannot be checked from here: report it unverifiable,
    never dead."""
    if not pid:
        return False, "no pid on file"
    token = str(started_at or "")
    ticks = None
    if "|" in token:
        head, _, tail = token.partition("|")
        boot = head.rsplit(":", 1)[0] if ":" in head else ""
        if boot and boot != _local_boot_id():
            return False, "worker ran on another boot or host"
        try:
            ticks = int(tail)
        except ValueError:
            ticks = None
    try:
        os.kill(int(pid), 0)
    except ProcessLookupError:
        return True, "the worker pid is gone"
    except (PermissionError, ValueError):
        return False, "cannot check the worker pid"
    if ticks is not None:
        now_ticks = _proc_starttime(int(pid))
        if now_ticks is None:
            return False, "cannot read the pid start time"
        if now_ticks != ticks:
            return True, "the pid belongs to another process now"
    return False, ""


def _linked_cards(con, tid):
    rows = con.execute("select parent_id, child_id from task_links where parent_id=? or child_id=?",
                       (tid, tid)).fetchall()
    out = set()
    for r in rows:
        out.update([r["parent_id"], r["child_id"]])
    out.discard(tid)
    return out


def _card_row(con, tid):
    row = con.execute("select id, title, status, completed_at from tasks where id=?", (tid,)).fetchone()
    return dict(row) if row else None


def _classify(con, card, board, now, th, cfg):
    """[(class, since, evidence-list)] for one open card. The exclusions run in
    the caller; this answers only 'which class does the shape of this card
    match, since when, on what evidence'. Everything is read as of ``now``:
    stamps after the clock do not exist (FakeClock and the fixture tests)."""
    tid = card["id"]
    out = []
    status = card["status"]

    def evs_upto(kinds, upto=None):
        q = ("select id, kind, payload, created_at from task_events where task_id=? "
             "and kind in (%s) and created_at <= ? order by id" % ",".join("?" * len(kinds)))
        return [dict(r) for r in con.execute(q, (tid,) + tuple(kinds) + (upto if upto is not None else now,))]

    if status == "ready":
        moves = evs_upto(READY_TRANSITIONS + ("created",))
        if moves:
            ready = moves[-1]
            since = float(ready["created_at"])
            claimed = con.execute("select id from task_events where task_id=? "
                                  "and kind='claimed' and created_at >= ? and created_at <= ? limit 1",
                                  (tid, since, now)).fetchone()
            if not claimed and now - since >= th["ready-unclaimed"]:
                out.append(("ready-unclaimed", since,
                            [_evidence("ready", since, "became %s" % ready["kind"],
                                       event_id=ready["id"])]))

    if status == "running":
        hbs = evs_upto(("heartbeat",))
        hb = hbs[-1] if hbs else None
        hb_ts = max([float(x) for x in (hb["created_at"] if hb else 0,
                                        card.get("last_heartbeat_at") or 0) if x] or [0])
        ref = hb_ts or float(card.get("started_at") or card.get("created_at"))
        if now - ref >= th["running-no-heartbeat"]:
            out.append(("running-no-heartbeat", ref,
                        [_evidence("heartbeat", hb_ts, "last heartbeat", event_id=hb["id"] if hb else None)]
                        if hb_ts else
                        [_evidence("started", ref, "started, never heartbeated")]))
        else:
            # heartbeats arrive: the note clock is the last comment or noted
            # heartbeat (a heartbeat whose payload carries a note counts).
            note = float(con.execute(
                "select coalesce(max(created_at), 0) from task_comments where task_id=? and created_at <= ?",
                (tid, now)).fetchone()[0])
            for row in reversed(hbs):
                try:
                    has_note = bool((json.loads(row["payload"] or "{}") or {}).get("note"))
                except ValueError:
                    has_note = False
                if has_note:
                    note = max(note, float(row["created_at"]))
                    break
            last_note = note or float(card.get("started_at") or card.get("created_at"))
            if now - last_note >= th["running-no-note"]:
                out.append(("running-no-note", last_note,
                            [_evidence("note", last_note, "last comment or progress note")]))
        wbs = evs_upto(("worker_bound",))
        wb = wbs[-1] if wbs else None
        payload = {}
        if wb and wb["payload"]:
            try:
                payload = json.loads(wb["payload"]) or {}
            except ValueError:
                payload = {}
        pid, started_at = payload.get("pid"), payload.get("started_at")
        if pid is None:
            pid, started_at = card.get("worker_pid"), card.get("worker_started_at")
        if pid and now - (hb_ts or ref) >= th["dead-claim"]:
            gone, why = _worker_gone(pid, started_at, None)
            if gone:
                out.append(("dead-claim", hb_ts or ref,
                            [_evidence("worker_bound", float(wb["created_at"]) if wb else ref, why,
                                       event_id=wb["id"] if wb else None)]))

    if status == "todo":
        parents = con.execute("select l.parent_id, t.status, t.completed_at from task_links l "
                              "join tasks t on t.id = l.parent_id where l.child_id=?", (tid,)).fetchall()
        if parents and all(p["status"] in ("done", "archived") for p in parents):
            done_ts = max(float(p["completed_at"] or 0) for p in parents)
            since = done_ts or float(card["created_at"])
            if done_ts and done_ts > now:
                return out                            # the parent "finished" after the clock
            if now - since >= th["promotable-todo"]:
                out.append(("promotable-todo", since,
                            [_evidence("parent-done", done_ts,
                                       "parent finished (%s)" % ", ".join(sorted(p["parent_id"] for p in parents)))
                             ] if done_ts else
                            [_evidence("created", since, "todo with done parents, never promoted")]))

    if status == "blocked":
        blocks = evs_upto(("blocked",))
        if blocks:
            blocked = blocks[-1]
            bts = float(blocked["created_at"])
            later_unblock = con.execute("select id from task_events where task_id=? and kind='unblocked' "
                                        "and created_at > ? and created_at <= ? limit 1",
                                        (tid, bts, now)).fetchone()
            if not later_unblock:
                ev = []
                # (a) a parent or linked card finished after the block
                for other in sorted(_linked_cards(con, tid)):
                    oc = _card_row(con, other)
                    if oc and oc["status"] in ("done", "archived") \
                            and bts < (oc.get("completed_at") or 0) <= now:
                        ev.append(_evidence("linked-done", float(oc["completed_at"]),
                                            "%s finished" % other))
                # (b) another author posted clearing text after the block
                for c in boards.comments(con, tid):
                    if not (bts < float(c["created_at"]) <= now) or c["author"] == card.get("assignee"):
                        continue
                    hit = boards._matches(th.get("clear_patterns"), c["body"] or "")
                    if hit:
                        ev.append(_evidence("comment", float(c["created_at"]),
                                            "%s: %s" % (c["author"], _ev_text(c, 120)),
                                            comment_id=c["id"]))
                if ev:
                    since = min(common.parse_time(e["at"]) or now for e in ev)
                    out.append(("blocker-cleared", since, ev))
                    # carry block_kind through for would-do rendering (report-only)
                    card["_stall_block_kind"] = card.get("block_kind")
    return out


def card_stall(ctx):
    cfg, now = ctx.cfg, ctx.now
    seen = set(ctx.state.get("_seen") or [])
    emitted = ctx.state.setdefault("emitted", {})     # event key -> 1 (cap below)
    queue = boards.operator_queue(ctx.paths)
    decision_seats = set((cfg.get("stall") or {}).get("decision_seats")
                         or ["decision-desk", "decisions-lane"])
    events, counts = [], {}
    for board, con in _each_board(ctx):
        th = thresholds(cfg, board)
        for card in boards.open_cards(con):
            if card["status"] in ("scheduled", "triage"):
                counts["scheduled/triage"] = counts.get("scheduled/triage", 0) + 1
                continue
            cmts = boards.comments(con, card["id"])
            defer = _deferred(cmts, now)
            if defer:
                counts[defer.lower()] = counts.get(defer.lower(), 0) + 1
                continue
            if "(PARKED)" in (card.get("title") or ""):
                counts["parked-title"] = counts.get("parked-title", 0) + 1
                continue
            if card["status"] == "todo" and boards.open_parents(con, card["id"]):
                counts["open-parents"] = counts.get("open-parents", 0) + 1
                continue
            if card.get("assignee") in decision_seats or (card.get("title") or "").startswith("DECISION"):
                counts["decision-card"] = counts.get("decision-card", 0) + 1
                continue
            if (board, card["id"]) in queue:
                counts["operator-queue"] = counts.get("operator-queue", 0) + 1
                continue
            if boards.live_claim(con, ctx.paths, board, card["id"], now):
                counts["steward-claim"] = counts.get("steward-claim", 0) + 1
                continue
            for cls, since, ev in _classify(con, card, board, now, th, cfg):
                key = "%s/%s/%s/%d" % (board, card["id"], cls, int(since))
                stage = 0
                for s in (1, 2, 3):
                    if now - since >= STAGE_FACTOR[s] * th[cls]:
                        stage = s
                if not stage or emitted.get(key, 0) >= stage:
                    continue          # nothing said yet, or this stage was said already
                label, why = boards.label_card(con, board, card, cfg)
                guard = loop_guard(cfg, interventions(ctx.paths, card["id"], now))
                if guard:
                    counts["loop-guard"] = counts.get("loop-guard", 0) + 1
                    common.append_jsonl(ctx.paths.loop_guard, [{
                        "at": common.iso(now), "board": board, "card": card["id"],
                        "guard": guard, "stall_class": cls, "stage": stage,
                        "outcome": "no stall event; re-plan the card or put it to the operator"}])
                    continue
                event = common.make_event("card-stall", now, board, card["id"], label,
                                          key="%s/%d" % (key, stage), **{"class": cls})
                if event["id"] in seen:
                    continue
                seen.add(event["id"])
                evt_extra = dict(since=common.iso(since), threshold_s=th[cls], stage=stage,
                             label_why=why, evidence=ev,
                             title=(card.get("title") or "")[:80])
                if cls == "blocker-cleared" and card.get("_stall_block_kind"):
                    evt_extra["block_kind"] = card["_stall_block_kind"]
                event.update(evt_extra)
                events.append(event)
                emitted[key] = stage
    ctx.state["_seen"] = sorted(seen)[-4000:]
    if len(emitted) > 5000:                # keep the newest half
        ctx.state["emitted"] = dict(sorted(emitted.items())[-2500:])
    notes = ["%d stall events" % len(events)]
    notes += ["%d left alone because %s" % (n, r) for r, n in sorted(counts.items())]
    return {"events": events, "notes": notes}


# ---------------------------------------------------------------- notices (A4)

def _how_long(seconds):
    m = int(seconds // 60)
    if m < 60:
        return "%d min" % max(1, m)
    h = seconds / 3600.0
    if h < 48:
        return "%d h" % round(h)
    return "%d days" % round(h / 24.0)


def _hm_et(ts):
    """The clock time of a stamp in Eastern (the operator's zone); UTC-5 if the
    zone database is unavailable."""
    try:
        import datetime
        from zoneinfo import ZoneInfo
        return datetime.datetime.fromtimestamp(ts, ZoneInfo("America/New_York")).strftime("%H:%M")
    except Exception:
        return time.strftime("%H:%M", time.gmtime(ts - 5 * 3600))


# human words for the clearing evidence (no card ids, no rule numbers)
CLEAR_WORDS = [
    (re.compile(r"UNBLOCK RELAY", re.I), "an unblock relay"),
    (re.compile(r"ROUTE READY", re.I), "route ready"),
    (re.compile(r"OPERATOR RULING", re.I), "the operator ruled"),
    (re.compile(r"OPERATOR GO", re.I), "the operator gave the go"),
    (re.compile(r"RESOLVED", re.I), "a reply that it is resolved"),
    (re.compile(r"Work it was waiting for is DONE", re.I), "the work it waited for finished"),
    (re.compile(r"New input posted on a stopped card", re.I), "new input on it"),
]


def _clear_phrase(evidence, now):
    """'route ready 22:23' — the words for the earliest evidence, in Eastern."""
    if not evidence:
        return "no word since", 0
    first = min(evidence, key=lambda e: common.parse_time(e["at"]) or 0)
    ts = common.parse_time(first["at"]) or now
    text = first.get("text") or ""
    if "finished" in text:
        return "the card it waits on finished %s" % _hm_et(ts), ts
    for pat, words in CLEAR_WORDS:
        if pat.search(text):
            return "%s %s" % (words, _hm_et(ts)), ts
    return "a comment at %s" % _hm_et(ts), ts


def would_do_line(ev, blocked_reason=None):
    """Plain-language proposal for what the steward would do for this stall class.

    Report-only: no action is taken, this is for operator review. One line,
    always starting with ``I would:``. When *blocked_reason* is set (e.g. the
    intervention cap is already hit) the limit is echoed in the same line.
    """
    board = ev.get("board") or "a board"
    cls = ev.get("class")
    butler = BUTLERS.get(board, "the board's butler")
    title = (ev.get("title") or "a card")[:40]
    # Main board is always report-only (operator decision).
    if board == "default":
        line = "I would: nothing — report-only on the main board (no action on default)"
    elif cls == "dead-claim":
        line = "I would: reclaim the dead-claim run on '%s' so it can be retried" % title
    elif cls == "running-no-heartbeat":
        line = "I would: reclaim the run on '%s' that lost its heartbeat so it can be retried" % title
    elif cls == "blocker-cleared":
        # transient blocks would be released; anything else needs a handoff
        if (ev.get("block_kind") or "") == "transient":
            line = "I would: release this card (its block was transient and the blocker cleared)"
        else:
            line = "I would: file one handoff card to %s with this evidence" % butler
    elif cls == "promotable-todo":
        line = "I would: file one handoff card to %s — all its parents are done but it was never promoted" % butler
    elif cls == "ready-unclaimed":
        line = "I would: nothing — report-only for this class (dispatcher should pick it up)"
    elif cls == "running-no-note":
        line = "I would: nothing — report-only for this class (running but quiet; needs a human to ask for a status)"
    else:
        line = "I would: nothing — report-only for this class"
    if blocked_reason:
        line += " — but would be blocked by %s" % blocked_reason
    return line


def stall_sentence(ev):
    """One plain sentence per stall event: board, short title, how long, the
    evidence in words, and who should act. No card ids, no rule numbers.
    Appends the report-only ``I would:`` proposal line."""
    board = ev.get("board") or "a board"
    title = (ev.get("title") or "a card")[:60]
    butler = BUTLERS.get(board, "the board's butler")
    cls = ev.get("class")
    now = common.parse_time(ev.get("at")) or time.time()
    since = common.parse_time(ev.get("since")) or now
    dur = _how_long(max(0.0, now - since))
    if cls == "blocker-cleared":
        phrase, _ = _clear_phrase(ev.get("evidence"), now)
        base = ("%s: '%s' has been stuck %s after its blocker cleared (%s). "
                "I can't unblock this kind of stop; %s should unblock it."
                % (board, title, dur, phrase, butler))
    elif cls == "ready-unclaimed":
        base = ("%s: '%s' has sat ready and unclaimed for %s. "
                "The dispatcher or that worker profile needs a look; %s should chase it."
                % (board, title, dur, butler))
    elif cls == "running-no-heartbeat":
        base = ("%s: '%s' has been running with no heartbeat for %s. "
                "%s should reclaim or restart it." % (board, title, dur, butler))
    elif cls == "running-no-note":
        base = ("%s: '%s' is running with heartbeats but no progress note for %s. "
                "%s should ask it for a status." % (board, title, dur, butler))
    elif cls == "dead-claim":
        base = ("%s: '%s' still holds a claim whose worker process is gone (quiet %s). "
                "%s should reclaim it." % (board, title, dur, butler))
    elif cls == "promotable-todo":
        base = ("%s: '%s' is todo with all its parents done but was never promoted (%s). "
                "The dispatcher needs a look; %s should chase it."
                % (board, title, dur, butler))
    else:
        base = "%s: '%s' looks stuck (%s)." % (board, title, dur)
    would = ev.get("would_do") or would_do_line(ev, blocked_reason=ev.get("would_blocked"))
    return base + "\n" + would


def queue_stall_notices(paths, events, now):
    """Write the notice files for this tick's card-stall events (A4). One plain
    sentence per event; more than 5 in one tick becomes one batched item.
    Returns the paths written."""
    stalls = [e for e in events if e.get("type") == "card-stall"]
    if not stalls:
        return []
    notify = os.path.join(paths.out, "notify")
    written = []
    if len(stalls) > 5:
        body = "Stall watch: %d cards look stuck.\n" % len(stalls)
        body += "\n".join("- " + stall_sentence(e) for e in stalls[:20])
        if len(stalls) > 20:
            body += "\n- and %d more" % (len(stalls) - 20)
        key = common.digest(*sorted(e["id"] for e in stalls))[:12]
        nid = "stall-batch-" + key
        notice = {"id": nid, "kind": "alert", "text": body,
                  "at": common.iso(now), "urgent": False}
        path = os.path.join(notify, nid + ".json")
        if not os.path.exists(path):
            common.write_json_atomic(path, notice)
        written.append(path)
        return written
    for e in stalls:
        nid = "stall-" + e["id"]
        notice = {"id": nid, "kind": "alert", "text": stall_sentence(e),
                  "at": common.iso(now), "urgent": False}
        path = os.path.join(notify, nid + ".json")
        if not os.path.exists(path):
            common.write_json_atomic(path, notice)
        written.append(path)
    return written
