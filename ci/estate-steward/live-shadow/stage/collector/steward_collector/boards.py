"""Read-only access to the board databases, and the two rules the design puts in
the collector's hands: what counts as idle (3.5, with "accounted for" from section 0)
and the block label (3.4).

Board databases are only ever opened read-only (SQLite ``mode=ro`` plus
``PRAGMA query_only``). Every board change goes through the kanban command line.
"""
import glob
import os
import re
import shlex
import sqlite3
import subprocess

from . import common

OPEN_STATUSES = ("todo", "ready", "running", "blocked", "review", "triage", "scheduled")
WAITING_STATUSES = ("ready", "blocked", "review", "triage")   # "sitting ... with nobody acting"
VETO_WAIT_RE = re.compile(r"STEWARD-VETO-WAIT\s+(sv-[A-Za-z0-9_-]+)")
CLAIM_RE = re.compile(r"STEWARD-CLAIM\s+(\S+)\s+(\S+)")
DECISION_RE = re.compile(r"STEWARD DECISION \((sd-[A-Za-z0-9_-]+)\)")


def board_dbs(paths, cfg):
    """[(slug, db path)]. ``default`` is <home>/kanban.db; the others are
    <home>/kanban/boards/<slug>/kanban.db. Folders starting with ``_`` are skipped."""
    out = []
    default_db = os.path.join(paths.home, "kanban.db")
    if os.path.exists(default_db):
        out.append(("default", default_db))
    for db in sorted(glob.glob(os.path.join(paths.home, "kanban", "boards", "*", "kanban.db"))):
        slug = os.path.basename(os.path.dirname(db))
        if slug.startswith("_") or (slug == "default" and out and out[0][0] == "default"):
            continue
        out.append((slug, db))
    skip = set(cfg.get("skip_boards") or [])
    return [(s, d) for s, d in out if s not in skip]


def connect_ro(db_path):
    con = sqlite3.connect("file:%s?mode=ro" % db_path, uri=True, timeout=5)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA query_only = ON")
    return con


def has_tasks(con):
    return con.execute("select 1 from sqlite_master where type='table' and name='tasks'").fetchone() is not None


def open_cards(con):
    q = "select * from tasks where status in (%s)" % ",".join("?" * len(OPEN_STATUSES))
    return [dict(r) for r in con.execute(q, OPEN_STATUSES)]


def last_activity(con, card):
    """Latest heartbeat, comment or status change (every status change writes an event)."""
    tid = card["id"]
    ev = con.execute("select max(created_at) from task_events where task_id=?", (tid,)).fetchone()[0]
    cm = con.execute("select max(created_at) from task_comments where task_id=?", (tid,)).fetchone()[0]
    stamps = [card.get("last_heartbeat_at"), card.get("started_at"), card.get("created_at"), ev, cm]
    return max(float(s) for s in stamps if s)


def open_parents(con, tid):
    return [r[0] for r in con.execute(
        "select l.parent_id from task_links l join tasks t on t.id = l.parent_id "
        "where l.child_id=? and t.status not in ('done','archived')", (tid,))]


def comments(con, tid):
    return [dict(r) for r in con.execute(
        "select id, author, body, created_at from task_comments where task_id=? order by id", (tid,))]


def veto_wait_id(con, tid):
    """The sv id of the newest STEWARD-VETO-WAIT stamp on the card, or None."""
    found = None
    for c in comments(con, tid):
        m = VETO_WAIT_RE.search(c["body"] or "")
        if m:
            found = m.group(1)
    return found


def live_claim(con, paths, board, tid, now):
    """True when a STEWARD-CLAIM younger than 30 minutes covers the card: a stamp in
    a card comment, or a line of control/claims.jsonl."""
    for c in comments(con, tid):
        if CLAIM_RE.search(c["body"] or "") and now - float(c["created_at"]) < common.CLAIM_SECONDS:
            return True
    for rec in common.read_jsonl(paths.claims):
        if rec.get("card") != tid or rec.get("board", board) != board:
            continue
        if rec.get("released") or rec.get("action") == "release":
            continue
        t = common.rec_time(rec)
        if t is not None and now - t < common.CLAIM_SECONDS:
            return True
    return False


def account_for(con, paths, board, card, now, queue_cards=()):
    """(state, since). ``state`` is 'idle' or the one known state the card is in
    (design section 0): running, waiting-on-card, parked, operator-queue,
    steward-claim, or fresh (activity inside the last 20 minutes)."""
    status = card["status"]
    since = last_activity(con, card)
    if status == "scheduled":
        return ("veto-wait" if veto_wait_id(con, card["id"]) else "parked"), since
    if status == "todo" and open_parents(con, card["id"]):
        return "waiting-on-card", since
    if (board, card["id"]) in queue_cards:
        return "operator-queue", since
    if status in WAITING_STATUSES and live_claim(con, paths, board, card["id"], now):
        return "steward-claim", since
    if now - since < common.IDLE_SECONDS:
        # a running card that still heartbeats always lands here: never idle
        return ("running" if status == "running" else "fresh"), since
    return "idle", since


def operator_queue(paths):
    """Cards the steward has put in the operator's queue (control/queue.jsonl, written
    by the listener or the collector's own tooling; absent file = empty queue)."""
    out = set()
    for rec in common.read_jsonl(os.path.join(paths.control, "queue.jsonl")):
        if rec.get("card") and not rec.get("answered"):
            out.add((rec.get("board"), rec["card"]))
    return out


# ---------------------------------------------------------------- label (3.4)

def _matches(patterns, text):
    for p in patterns or []:
        try:
            if re.search(p, text, re.I):
                return p
        except re.error:
            return "bad-pattern:" + p      # an unreadable rule is not a pass
    return None


def _chain(con, tid, depth):
    """The card's public-filing chain neighbourhood: ancestors and descendants."""
    seen, frontier = {tid}, [tid]
    for _ in range(max(0, int(depth))):
        nxt = []
        for t in frontier:
            for row in con.execute("select parent_id, child_id from task_links "
                                   "where parent_id=? or child_id=?", (t, t)):
                for other in (row[0], row[1]):
                    if other not in seen:
                        seen.add(other)
                        nxt.append(other)
        if not nxt or len(seen) > 400:
            break
        frontier = nxt
    seen.discard(tid)
    return seen


def label_card(con, board, card, cfg):
    """(label, why). Order: production, filing, normal. Anything unclear is production."""
    try:
        if not card or not card.get("id"):
            return "production", "unclear: card not readable"
        text = "%s\n%s" % (card.get("title") or "", card.get("body") or "")
        if board in (cfg.get("production_boards") or []):
            return "production", "board %s is a production board" % board
        hit = _matches(cfg.get("production_machine_patterns"), text)
        if hit:
            return "production", "names a machine with the production lock (%s)" % hit
        if board not in (cfg.get("known_boards") or []):
            return "production", "unclear: board %s is not in the board table" % board
        hint = cfg.get("production_hint_pattern")
        if hint and _matches([hint], text):
            return "production", "unclear: the card says production but names no known machine"
        seats = cfg.get("submit_seats") or []
        if card.get("assignee") in seats:
            return "filing", "held by submit seat %s" % card.get("assignee")
        pats = cfg.get("filing_patterns") or []
        hit = _matches(pats, text)
        if hit:
            return "filing", "public-filing marker on the card (%s)" % hit
        for other in sorted(_chain(con, card["id"], cfg.get("filing_chain_depth", 6))):
            row = con.execute("select title, body, assignee from tasks where id=?", (other,)).fetchone()
            if row is None:
                continue
            if row["assignee"] in seats:
                return "filing", "in a chain with %s, held by submit seat %s" % (other, row["assignee"])
            hit = _matches(pats, "%s\n%s" % (row["title"] or "", row["body"] or ""))
            if hit:
                return "filing", "in a public-filing chain with %s (%s)" % (other, hit)
        return "normal", "no production or filing mark"
    except Exception as exc:  # any doubt is production
        return "production", "unclear: %s: %s" % (type(exc).__name__, exc)


# ---------------------------------------------------------------- board changes

def kanban_argv(cfg):
    env = os.environ.get("STEWARD_KANBAN_CMD", "").strip()
    return shlex.split(env) if env else list(cfg.get("kanban_cmd") or ["hermes"])


def kanban(cfg, board, *args):
    """Run the kanban command line on one board. Returns (exit code, output).
    This is the only way the collector changes anything on a board."""
    argv = kanban_argv(cfg) + ["kanban", "--board", board] + list(args)
    try:
        p = subprocess.run(argv, capture_output=True, text=True, stdin=subprocess.DEVNULL,
                           timeout=cfg.get("kanban_timeout_s", 30))
        return p.returncode, (p.stdout + p.stderr).strip()
    except (OSError, subprocess.TimeoutExpired) as exc:
        return 127, "%s: %s" % (type(exc).__name__, exc)
