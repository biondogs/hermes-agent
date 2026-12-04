#!/usr/bin/env python3
"""digest: the steward's daily digest, computed from its own records. No AI, no model call.

    digest.py daily [--now ISO] [--print] [--force]   build, file and queue today's digest
    digest.py text  [--now ISO]                        print what the digest would say

The first line is always the steward health line (health.py, ADR 0025 A5).
Order (design 3.5): 1 refused attempts and failed after-checks; 2 what was fixed, decided
and ordered; 3 what is in the operator's queue; 4 the idle count; 5 the laptop.
In shadow mode the digest says plainly that nothing was acted on and lists what would have
been done in place of section 2.

The message goes out through the runner's sender: this program only writes a notice file
into ``out/notify/`` (kind ``digest``); ``sender.py sweep`` sends it (holding it over the
night). The notice id is ``digest-<UTC date>``: one digest per day, however often this runs.
The full text is always filed under ``out/digests/<date>.md``; when it does not fit one
Telegram message, the message ends in one line pointing at that file.
"""
import argparse
import json
import os
import re
import sys
import time
from datetime import datetime, timezone

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import common  # noqa: E402
import health  # noqa: E402
import records  # noqa: E402

LAPTOP_LINE = ("Laptop: partly visible. Only what this machine already holds about it "
               "(its last sync and version) can be seen; its boards and seats cannot yet.")
ITEM_STEPS = (12, 6, 3, 1, 0)           # items shown per list, tried in this order


# ------------------------------------------------------------------ gathering
CARD_ID = re.compile(r"\bt_[0-9a-f]{8}\b")
WORD = re.compile(r"^[a-z][a-z_-]*$")
PROGRAMS = ("kanban", "hermes", "steward")


def card_title(paths, card_id):
    """(board, title) of a card, read-only from the boards; None when it cannot be found."""
    for slug, db in common.board_dbs(paths):
        try:
            con = common.connect_ro(db)
        except Exception:
            continue
        try:
            row = con.execute("select title from tasks where id=?", (card_id,)).fetchone()
        except Exception:
            row = None
        finally:
            con.close()
        if row:
            return slug, common.plain(dict(row).get("title") or "", 80)
    return None


def _parse_argv(argv):
    """kanban [--board X] [--author Y] <verb> ... -> (verb words, board, card ids). Options and their
    values are skipped; '--opt=value' is one token; the first bare word is the verb."""
    board, verbs, ids, i = None, [], [], 0
    toks = [str(x) for x in argv]
    for tok in toks:
        ids += CARD_ID.findall(tok)
    while i < len(toks):
        tok = toks[i]
        if tok in PROGRAMS:
            pass
        elif tok == "--board" and i + 1 < len(toks):
            board = toks[i + 1]
            i += 1
        elif tok.startswith("-"):
            if tok in ("--author", "--reason", "--assignee") and i + 1 < len(toks):
                i += 1
        elif CARD_ID.fullmatch(tok):
            break
        elif WORD.match(tok):
            verbs.append(tok.replace("_", " ").replace("-", " "))
            if tok != "cron":
                break
        else:
            break
        i += 1
    return verbs, board, ids


def _card_phrase(paths, card, board):
    """' "<title>" on the <board> board' when the card can be read, else by board, else ' a card'."""
    found = card_title(paths, card) if (paths is not None and card) else None
    if found and found[1]:
        return ' "%s" on the %s board' % (found[1], found[0])
    if found:
        return " a card on the %s board" % found[0]
    return " a card" + (" on the %s board" % board if board else "")


def _describe_shadow(rec, paths=None):
    """One would-do item in words: what would be done and the card it concerns, by its board title
    when that can be read, else by its board, else 'a card'. Never a raw command line."""
    would = rec.get("would")
    why = common.plain(rec.get("why") or "", 100)
    because = " (because: %s)" % why if why else ""
    head = would[0] if isinstance(would, list) and would else would
    if isinstance(head, str) and head.strip():
        return common.plain(head, 110) + because          # already a sentence
    argv = [str(x) for x in head] if isinstance(head, (list, tuple)) else []
    args = rec.get("args") if isinstance(rec.get("args"), dict) else {}
    action = re.sub(r"^(steward_|kanban_)", "", str(rec.get("action") or ""))
    board = args.get("board") if isinstance(args.get("board"), str) else None
    card = args.get("card") if isinstance(args.get("card"), str) else None
    verbs, abord, ids = _parse_argv(argv)
    board = board or abord
    card = card or (ids[0] if ids else None) or (args.get("task_id") if isinstance(args.get("task_id"), str) else None)
    card_phrase = None
    if action == "card_unstick":
        text = "retry a stuck run" if args.get("method") == "reclaim" else "unblock"
    elif action == "card_archive_done":
        cards = args.get("cards") if isinstance(args.get("cards"), list) else []
        n = len(cards) or len(ids)
        return common.plain("archive %s finished card%s%s" % (n or "some", "" if n == 1 else "s",
                            " on the %s board" % board if board else ""), 110) + because
    elif action == "job_rerun":
        return "run a failed scheduled job again" + because
    elif action == "card_close_duplicate":
        text = "close as a duplicate"
    elif action == "card_fix":
        text = "reroute" if args.get("fix") == "reroute" else "add a note to"
        if text == "reroute":
            card_phrase = _card_phrase(paths, card, board)
            return common.plain(text + card_phrase + (" to %s" % args["assignee"] if args.get("assignee") else ""), 110) + because
    elif verbs[:1] == ["cron"]:
        return "run a scheduled job" + because
    elif verbs:
        text = " ".join(verbs)
    else:
        text = (action or "an action").replace("_", " ")
    if card:
        text += _card_phrase(paths, card, board)
    elif board:
        text += " on the %s board" % board
    return common.plain(text, 110) + because


_WHAT = re.compile(r"^steward_(\w+) (\S+): (.*)$")
_INCOMPLETE = re.compile(r"\s*\(INCOMPLETE: stopped after (\d+) of (\d+) steps?\)\s*$")


def describe_what(what):
    """A receipt's 'what' in words: the tool name becomes a phrase, ids and home paths are dropped."""
    what = str(what or "a change")
    inc = _INCOMPLETE.search(what)
    if inc:
        what = what[:inc.start()]
    m = _WHAT.match(what.strip())
    if not m:
        text = common.plain(what, 110)
    else:
        tool, target, rest = m.groups()
        board = target.split("/")[0] if not target.startswith("job:") and "/" in target else None
        on = " on %s" % board if board else ""
        if tool == "card_unstick":
            text = ("retried a stuck run" if rest.startswith("reclaim") else "unblocked a stuck card") + on
        elif tool == "card_archive_done":
            n = re.search(r"archived (\d+)", rest)
            n = int(n.group(1)) if n else len([x for x in target.split(",") if x])
            text = "archived %d finished card%s%s" % (n, "" if n == 1 else "s", on)
        elif tool == "job_rerun":
            st = re.search(r"last status ([\w-]+)", rest)
            text = "set a failed scheduled job to run again" + (" (last status %s)" % st.group(1) if st else "")
        elif tool == "card_close_duplicate":
            text = "closed a duplicate card" + on
        elif tool == "card_fix":
            r = re.match(r"rerouted from (\S+) to (\S+)", rest)
            text = ("rerouted a card%s from %s to %s" % (on, r.group(1), r.group(2)) if r
                    else "added a note to a card" + on)
        else:
            text = tool.replace("_", " ") + on + (": " + rest if rest else "")
        text = common.plain(text, 110)
    if inc:
        text += " - stopped partway, after %s of %s steps" % (inc.group(1), inc.group(2))
    return text


def _describe_receipt(rec):
    what = describe_what(rec.get("what"))
    why = common.plain(rec.get("why") or "", 100)
    return what + (" (because: %s)" % why if why else "")


def _describe_refusal(rec, locked):
    tool = str(rec.get("tool") or "an action").replace("steward_", "").replace("_", " ")
    msg = common.plain(rec.get("message") or "", 120)
    if locked:
        kind = "locked or production"
    elif records.refusal_kind(rec) == "limited":
        kind = "while paused or limited"
    else:
        kind = "refused for another reason"
    return "tried to %s (%s)%s" % (tool, kind, ": " + msg if msg else "")


def operator_queue(paths, events):
    """[(board, title)] blocked cards waiting on the operator. His = the block asks a human
    (needs_operator / needs_input), or the collector labelled the card production or filing.
    Boards are opened read-only; a board that cannot be read falls back to the collector's
    new-block events (which carry the title)."""
    his_cards = {(e.get("board"), e.get("card")): e for e in events
                 if e.get("type") == "new-block" and e.get("label") in ("production", "filing")}
    out, seen, unread = [], set(), False
    for slug, db in common.board_dbs(paths):
        try:
            con = common.connect_ro(db)
        except Exception:
            unread = True
            continue
        try:
            try:
                rows = con.execute("select id, title, block_kind from tasks where status='blocked'").fetchall()
            except Exception:
                rows = [dict(r, block_kind=None) for r in
                        con.execute("select id, title from tasks where status='blocked'").fetchall()]
            for r in rows:
                r = dict(r)
                if str(r.get("block_kind") or "") in ("needs_operator", "needs_input") or \
                        (slug, r["id"]) in his_cards:
                    out.append((slug, common.plain(r.get("title") or "a card without a title", 90)))
                    seen.add((slug, r["id"]))
        except Exception:
            unread = True
        finally:
            con.close()
    if unread or not common.board_dbs(paths):
        for (board, card), e in his_cards.items():
            if (board, card) not in seen:
                out.append((board or "?", common.plain(e.get("title") or "a card without a title", 90)))
    return out


def idle_count(paths, now):
    """(count, note). The count is trusted only when the collector computed it within
    common.IDLE_FRESH_S; otherwise count is None and the note says why."""
    card = common.read_json(paths.scorecard, {})
    inputs = (card or {}).get("inputs") if isinstance(card, dict) else None
    idle = inputs.get("idle") if isinstance(inputs, dict) else None
    if not isinstance(idle, dict) or idle.get("cards_idle_over_20m") is None:
        return None, "the collector has not written its count yet"
    age = common.inputs_age(inputs, now)
    if age is None:
        return None, "the collector's count carries no time, so it cannot be trusted"
    if age > common.IDLE_FRESH_S:
        return None, "the collector's last count is %s old, over %d minutes; is it running?" % (
            common.age_text(age), common.IDLE_FRESH_S // 60)
    return int(idle["cards_idle_over_20m"]), ""


def gather(paths, now):
    start = now - common.DAY
    mode = records.read_mode(paths)
    ref = records.refusals(paths, start, now + 1)
    afc = records.failed_after_checks(paths, start, now + 1)
    undo = records.failed_undos(paths, start, now + 1)
    rcp = records.receipts(paths, start, now + 1)
    decs = records.decisions(paths, start, now + 1)
    rel, stopped = records.veto_outcomes(paths, start, now + 1)
    events = common.read_jsonl(paths.events)
    idle, idle_note = idle_count(paths, now)
    return {
        "mode": mode, "shadow": bool(mode.get("shadow")),
        "refusals": [(t, _describe_refusal(r, locked), locked) for t, r, locked in ref],
        "after_checks": [d for _, d in afc],
        "undo_failed": [common.plain(r.get("what") or "a change", 110) for _, r in undo],
        "partial": [_describe_receipt(r["rec"]) for r in rcp if r["incomplete"]],
        "fixed": [_describe_receipt(r["rec"]) for r in rcp
                  if not r["after_check_failed"] and not r["undo_failed"] and not r["incomplete"]
                  and r["rung"] != "2"],
        "ordered": [_describe_receipt(r["rec"]) for r in rcp
                    if not r["after_check_failed"] and not r["undo_failed"] and not r["incomplete"]
                    and r["rung"] == "2"],
        "decided": [common.plain(r.get("text") or r.get("what") or "a decision", 140) for _, r in decs],
        "veto_released": rel, "veto_stopped": stopped,
        "veto_waiting": records.veto_waiting(paths),
        "would": [_describe_shadow(r, paths) for _, r in records.would_have_done(paths, start, now + 1)],
        "queue": operator_queue(paths, events),
        "idle": idle, "idle_note": idle_note,
        "health": health.health_line(paths, now, bool(mode.get("shadow"))),
    }


# ------------------------------------------------------------------ rendering
def _items(lines, n, noun):
    """Bullet lines, at most n; the rest as one counted line."""
    if n <= 0:
        return ["  (%d %s: see the full digest)" % (len(lines), noun)] if lines else []
    out = ["  - " + x for x in lines[:n]]
    if len(lines) > n:
        out.append("  ...and %d more" % (len(lines) - n))
    return out


def is_empty(d):
    return not (d["refusals"] or d["after_checks"] or d["undo_failed"] or d["partial"] or d["fixed"] or d["ordered"]
                or d["decided"] or d["veto_released"] or d["veto_stopped"] or d["veto_waiting"]
                or d["would"] or d["queue"] or d["idle"])


def render(d, now, per_list=ITEM_STEPS[0]):
    date = datetime.fromtimestamp(now, timezone.utc).strftime("%a %d %b %Y")
    shadow = d["shadow"]
    mode = d["mode"]
    head = [d["health"], "Steward daily digest, %s" % date]
    if shadow:
        head.append("SHADOW MODE: nothing was acted on. Everything below that says \"would\" "
                    "is what the steward would have done.")
    if mode.get("paused"):
        head.append("The steward is paused: it only reads and reports.")
    elif mode.get("demoted"):
        head.append("The steward is demoted to propose-only (%s)." %
                    common.plain((mode.get("demoted") or {}).get("reason") or "no reason on file", 80))
    elif mode.get("mode") in ("propose-only", "read-only"):
        head.append("The steward is in %s mode." % mode["mode"])

    if is_empty(d):
        idle_said = ("no idle cards (counted within the last hour)." if d["idle"] == 0 else
                     "idle cards could not be counted (%s)." % d["idle_note"])
        lines = head + ["Nothing needed today: nothing refused, nothing failed, nothing for you to decide, "
                        + idle_said + (" (Shadow mode: nothing would have been done either.)"
                                       if shadow else ""),
                        LAPTOP_LINE]
        return "\n".join(lines)

    lines = list(head)
    # 1. refused attempts and failed after-checks (always first)
    lines.append("")
    n_ref, n_fail = len(d["refusals"]), len(d["after_checks"]) + len(d["undo_failed"])
    n_part = len(d["partial"])
    if n_ref or n_fail or n_part:
        n_lock = len([x for x in d["refusals"] if x[2]])
        lines.append("1. NEEDS YOUR ATTENTION: %d refused attempt%s%s, %d failed check%s" % (
            n_ref, "" if n_ref == 1 else "s",
            " (%d at locked or production actions)" % n_lock if n_ref else "",
            n_fail, "" if n_fail == 1 else "s") +
            (", %d change%s stopped partway" % (n_part, "" if n_part == 1 else "s") if n_part else ""))
        locked = [x[1] for x in d["refusals"] if x[2]]
        other = [x[1] for x in d["refusals"] if not x[2]]
        lines += _items(locked, per_list, "refused at locked or production actions")
        lines += _items(other, per_list, "refused for other reasons (paused, limited, bad input)")
        lines += _items(["a change failed its check and was undone: " + x for x in d["after_checks"]],
                        per_list, "failed checks")
        lines += _items(["a change could not be undone: " + x for x in d["undo_failed"]],
                        per_list, "undo failures")
        lines += _items(["half-done, check it: " + x for x in d["partial"]], per_list, "half-done changes")
    else:
        lines.append("1. Refused attempts and failed checks: none.")

    # 2. fixed, decided, ordered (or would-have-been, in shadow)
    lines.append("")
    if shadow:
        lines.append("2. Would have done (nothing was done): %d" % len(d["would"]))
        lines += _items(d["would"], per_list, "would-do items")
        if d["decided"]:
            lines.append("   Decisions it would have given in your place: %d" % len(d["decided"]))
            lines += _items(d["decided"], per_list, "decisions")
    else:
        lines.append("2. Fixed %d, decided %d, ordered %d" % (
            len(d["fixed"]), len(d["decided"]), len(d["ordered"])))
        if d["fixed"]:
            lines.append(" Fixed:")
            lines += _items(d["fixed"], per_list, "fixes")
        if d["decided"]:
            lines.append(" Decided in your place:")
            lines += _items(d["decided"], per_list, "decisions")
        if d["ordered"]:
            lines.append(" Ordered:")
            lines += _items(d["ordered"], per_list, "orders")
        if d["veto_released"] or d["veto_stopped"]:
            lines.append(" Announced changes: %d went ahead after 20 minutes with no objection, "
                         "%d were stopped by you." % (d["veto_released"], d["veto_stopped"]))
    if d["veto_waiting"]:
        lines.append(" %d announced change%s still waiting for you to say no." % (
            d["veto_waiting"], "" if d["veto_waiting"] == 1 else "s"))

    # 3. the operator's queue
    lines.append("")
    if d["queue"]:
        lines.append("3. In your queue: %d" % len(d["queue"]))
        lines += _items(["%s (%s board)" % (t, b) for b, t in d["queue"]], per_list, "queued items")
    else:
        lines.append("3. In your queue: nothing.")

    # 4. idle count
    lines.append("")
    if d["idle"] is None:
        lines.append("4. Idle cards: not counted (%s)." % d["idle_note"])
    else:
        lines.append("4. Idle cards (nobody working, none accounted for, over 20 minutes): %d" % d["idle"])

    # 5. laptop
    lines.append("")
    lines.append("5. " + LAPTOP_LINE)
    return "\n".join(lines)


def fit(d, now, rel_path):
    """(message_text, full_text, overflowed). The message fits one Telegram message; when
    the full text does not, lists shrink step by step and the message ends in one line
    pointing at the file."""
    full = render(d, now, per_list=10 ** 6)
    if common.tg_len(full) <= common.DIGEST_LIMIT:
        return full, full, False
    pointer = "The full digest is too long for one message: it is in %s" % rel_path
    for n in ITEM_STEPS:
        text = render(d, now, per_list=n) + "\n\n" + pointer
        if common.tg_len(text) <= common.DIGEST_LIMIT:
            return text, full, True
    cut = render(d, now, per_list=0)
    room = common.DIGEST_LIMIT - common.tg_len(pointer) - 4
    while common.tg_len(cut) > room:
        cut = cut[:int(len(cut) * 0.9)]
    return cut.rstrip() + "\n...\n" + pointer, full, True


# ------------------------------------------------------------------ filing and queueing
def already_done(paths, nid):
    if os.path.exists(os.path.join(paths.notify, nid + ".json")) or \
            os.path.exists(os.path.join(paths.notify_sent, nid + ".json")) or \
            os.path.exists(os.path.join(paths.notify_rejected, nid + ".json")):
        return True
    for rec in common.read_jsonl(paths.sender):
        if nid in (rec.get("ids") or []) and rec.get("accepted_at") and not rec.get("error"):
            return True
    return False


def run_daily(paths, now, force=False):
    day = datetime.fromtimestamp(now, timezone.utc).strftime("%Y-%m-%d")
    nid = "digest-" + day
    if not force and already_done(paths, nid):
        return {"id": nid, "queued": False, "reason": "already queued or sent today"}
    d = gather(paths, now)
    rel = "steward/out/digests/%s.md" % day
    text, full, overflow = fit(d, now, rel)
    common.write_atomic(os.path.join(paths.digests, day + ".md"), full + "\n")
    notice = {"id": nid, "kind": "digest", "text": text, "at": common.iso(now), "urgent": False}
    common.write_atomic(os.path.join(paths.notify, nid + ".json"), json.dumps(notice))
    return {"id": nid, "queued": True, "overflow": overflow, "shadow": d["shadow"],
            "empty": is_empty(d), "chars": common.tg_len(text), "file": rel}


def main(argv=None):
    ap = argparse.ArgumentParser(prog="digest", description="the steward's daily digest (no AI)")
    ap.add_argument("cmd", choices=("daily", "text"))
    ap.add_argument("--now", help="override 'now' (UTC ISO) - tests only")
    ap.add_argument("--root", help="state root (default $HERMES_KANBAN_HOME/steward)")
    ap.add_argument("--force", action="store_true", help="queue again even if today's was queued")
    args = ap.parse_args(argv)
    now = common.parse_time(args.now) if args.now else time.time()
    if now is None:
        ap.error("--now is not a time")
    paths = common.Paths(root=args.root)
    if args.cmd == "text":
        text, _, _ = fit(gather(paths, now), now, "steward/out/digests/%s.md" %
                         datetime.fromtimestamp(now, timezone.utc).strftime("%Y-%m-%d"))
        print(text)
        return 0
    print(json.dumps(run_daily(paths, now, force=args.force)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
