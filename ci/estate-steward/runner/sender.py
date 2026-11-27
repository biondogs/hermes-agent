#!/usr/bin/env python3
"""sender: the only path from the estate steward to the steward bot.

Notices queue as one JSON file each under ``<state>/out/notify/`` (the steward and the
collector write queue files; this program consumes them):

    {"id": "sv-104", "kind": "veto|repair|unstick|digest|alert|other",
     "text": "...", "at": "2026-11-27T12:00:00Z", "urgent": false, "veto": false}

Rules implemented here (design 3.3, 3.5, 3.6; card t_d674f83d AC2):
  * veto notices are batched into ONE message per sweep (split only when the batch
    would pass Telegram's 4096-character limit);
  * every send attempt is recorded in ``control/sender.jsonl`` the moment Telegram's
    server accepts the message: ``{"id": <attempt>, "ids": [<notice ids>],
    "accepted_at": ...}``. The veto clock starts there; ``ids`` is the key the
    collector's clock reader looks in. A failed send records ``error`` and starts no
    clock, and the notice stays queued;
  * a notice accepted once is never sent again: its queue file moves to
    ``out/notify/sent/`` and, whatever happens to the file, an id with an accepted
    record in ``control/sender.jsonl`` is skipped;
  * a notice the server refuses as such (HTTP 400) is set aside in
    ``out/notify/rejected/`` with a record and does not hold up the others; any
    other failure is trouble with sending and stops the sweep until the next one.
    A notice is set aside only when the server refused a message that carried that
    notice alone: a refused batch is recorded (``batch_refused``) and its items
    are then sent one by one;
  * the accept record lists the veto-able notices it carried in ``veto_ids`` (the
    listener answers ``no <id>`` as a veto only for those) and a digest of each
    notice's text in ``digests``;
  * a queued notice whose id was already accepted with another text (ids must not
    be reused) is not sent: it gets a ``duplicate_id`` record and its file moves
    to ``out/notify/rejected/``;
  * between 23:00 and 07:00 Eastern, non-urgent notices are held and go out in the
    first batch after 07:00; repair and unstick notices (and anything marked urgent)
    go through at night, each in its own message;
  * every message that carries a notice shows the notice id, so ``no <id>`` works.

Also the single send path for other programs (the listener's acknowledgements and the
collector's direct-mode alerts): ``sender.py send --kind K [--urgent]`` reads the
message text on stdin, and other parts import ``send_text`` from this module. No code
outside this file talks to the Bot API for sending.

The bot token comes from the environment only and is never logged.
Python 3 standard library only. No model call.
"""
import argparse
import errno
import fcntl
import glob
import hashlib
import json
import os
import sys
import time

import runner_common as rc

# kinds that pass through the night in their own message (design 3.3: items that
# unstick live work or repair something are announced at once)
NIGHT_KINDS = ("repair", "unstick")
BATCH_KIND = "veto"
TG_LIMIT = 4096          # Bot API sendMessage limit, in UTF-16 code units
SAFE_LIMIT = 3900        # what this program packs to
BATCH_HEAD = "VETO NOTICES (reply 'no <id>' within 20 minutes to stop one)"


def tg_len(text):
    """Length as Telegram counts it (UTF-16 code units)."""
    return len(text.encode("utf-16-le")) // 2


def clip(text, room):
    """text cut to fit in ``room`` Telegram characters, with a marker saying so."""
    if tg_len(text) <= room:
        return text
    mark = " ...[cut: the full text is in the notice file]"
    keep = max(0, room - tg_len(mark))
    while tg_len(text[:keep]) > room - tg_len(mark) and keep > 0:
        keep -= 1                       # astral characters count double
    return text[:keep] + mark


def text_digest(text):
    """Short digest of a notice's text: tells a leftover queue file of a notice
    that was already sent from a new notice that reuses the id."""
    return hashlib.sha256(str(text).encode("utf-8", "replace")).hexdigest()[:16]


def is_vetoable(notice):
    return notice.get("kind") == BATCH_KIND or notice.get("veto") is True


def passes_night(notice):
    return bool(notice.get("urgent")) or notice.get("kind") in NIGHT_KINDS


def single_text(notice):
    """Own-message text. The id is always shown; a veto-able one says how to stop it."""
    nid, kind = notice["id"], notice.get("kind", "notice")
    tail = ("\n(reply 'no %s' within 20 minutes to stop it)" % nid) if is_vetoable(notice) else ""
    head = "[%s] %s: " % (kind, nid)
    return head + clip(str(notice.get("text", "")), SAFE_LIMIT - tg_len(head) - tg_len(tail)) + tail


def pack_batch(vetoes):
    """[(text, [notices])]: the veto batch as as few messages as fit the limit."""
    room = SAFE_LIMIT - tg_len(BATCH_HEAD) - 16          # 16: ' [nn/nn]:' + newline
    groups, cur, used = [], [], 0
    for n in vetoes:
        line = clip("%s: %s" % (n["id"], n.get("text", "")), room)
        need = tg_len(line) + 1
        if cur and used + need > room:
            groups.append(cur)
            cur, used = [], 0
        cur.append((line, n))
        used += need
    if cur:
        groups.append(cur)
    out = []
    for i, grp in enumerate(groups, 1):
        head = BATCH_HEAD + (" [%d/%d]:" % (i, len(groups)) if len(groups) > 1 else ":")
        out.append(("\n".join([head] + [line for line, _ in grp]), [n for _, n in grp]))
    return out


class Sender:
    def __init__(self, paths, now_fn=None):
        self.paths = paths
        self.now_fn = now_fn or rc.now_iso

    # -- recording --------------------------------------------------------
    def _record(self, rec):
        rec.setdefault("at", self.now_fn())
        rc.append_jsonl(self.paths.sender, rec)

    # -- low-level send -----------------------------------------------------
    def send_text(self, text, kind="message", ids=None, attempt_id=None, chat_id=None,
                  veto_ids=None, digests=None):
        """Send one message. On success records accepted_at and returns the
        Telegram message id; on failure records the error and raises rc.TgError
        (``.rejected`` true when the server refused this message as such). A
        refused message that carried ONE notice records ``set_aside``; a refused
        message that carried several records ``batch_refused`` and sets nothing
        aside: the server did not say which of them it cannot take. The record is
        written before the exception propagates, so a failed send starts no veto
        clock and the collector's sender-failure window can open.
        ``veto_ids``: those of ``ids`` that are veto-able; ``digests``: {id: digest
        of the notice text}. Both go into the accept record."""
        attempt_id = attempt_id or self._new_attempt_id()
        chat = chat_id if chat_id is not None else rc.operator_chat_id()
        ids = [i for i in (ids or []) if i]
        text = clip(text, TG_LIMIT - 60)
        try:
            result = rc.bot_call("sendMessage", {"chat_id": chat, "text": text})
        except rc.TgError as exc:
            rec = {"id": attempt_id, "kind": kind, "ids": ids, "error": str(exc)}
            if exc.rejected:
                rec["set_aside" if len(ids) <= 1 else "batch_refused"] = True
            self._record(rec)
            raise
        accepted = self.now_fn()
        msg_id = (result or {}).get("message_id")
        rec = {"id": attempt_id, "kind": kind, "ids": ids,
               "message_id": msg_id, "accepted_at": accepted}
        veto_ids = [i for i in (veto_ids or []) if i in ids]
        if veto_ids:
            rec["veto_ids"] = veto_ids
        if digests:
            rec["digests"] = {i: d for i, d in digests.items() if i in ids}
        self._record(rec)
        return msg_id

    def _new_attempt_id(self):
        return "msg-%s-%s" % (time.strftime("%Y%m%d%H%M%S", time.gmtime()),
                              os.urandom(3).hex())

    # -- queue ----------------------------------------------------------------
    def _history(self):
        """({accepted id: text digest or None}, set-aside ids) from
        control/sender.jsonl: the record of truth for 'this notice was already
        dealt with', however old. An id counts as set aside only from a record
        that names it alone (a refused batch sets nothing aside)."""
        accepted, aside = {}, set()
        for rec in rc.read_jsonl(self.paths.sender):
            ids = rec.get("ids") if isinstance(rec.get("ids"), list) else []
            if rec.get("accepted_at") and not rec.get("error"):
                digests = rec.get("digests") if isinstance(rec.get("digests"), dict) else {}
                for nid in ids:
                    accepted[nid] = digests.get(nid)
            elif rec.get("set_aside") and len(ids) == 1:
                aside.add(ids[0])
        return accepted, aside

    def _file_away(self, notice, folder):
        """Move a dealt-with queue file out of the queue. Best effort: when the move
        fails the id's record in sender.jsonl still keeps it from going out again."""
        try:
            os.makedirs(folder, exist_ok=True)
            os.replace(notice["_path"], os.path.join(folder, os.path.basename(notice["_path"])))
        except OSError:
            pass

    def pending(self, duplicates=None):
        """The queue. ``duplicates`` (a list) collects the ids of queued notices
        that reuse the id of a notice already accepted with another text."""
        accepted, aside = self._history()
        out = []
        for path in sorted(glob.glob(os.path.join(self.paths.notify, "*.json"))):
            try:
                with open(path) as fh:
                    notice = json.load(fh)
            except (OSError, ValueError):
                continue
            if not isinstance(notice, dict):
                continue
            nid = str(notice.get("id") or os.path.basename(path)[:-5])
            notice["id"] = nid
            notice["_path"] = path
            if nid in accepted:
                was = accepted[nid]
                if was is None or was == text_digest(notice.get("text", "")):
                    # the queue file of a notice that did go out (a move that failed)
                    self._file_away(notice, self.paths.notify_sent)
                    continue
                # another notice under an id that was already used: never sent
                # (the id's veto clock and replies belong to the first one), and
                # never dropped without a trace
                self._record({"id": self._new_attempt_id(), "kind": notice.get("kind", "notice"),
                              "ids": [nid], "duplicate_id": True,
                              "error": "not sent: notice id %s was already used by a notice "
                                       "accepted earlier; ids must not be reused" % nid})
                self._file_away(notice, self.paths.notify_rejected)
                if duplicates is not None:
                    duplicates.append(nid)
            elif nid in aside:
                self._file_away(notice, self.paths.notify_rejected)
            else:
                out.append(notice)
        return out

    # -- sweep ------------------------------------------------------------------
    def sweep(self, now_utc=None):
        """One sweep. Returns a summary dict (for logs and tests). Only one sweep
        runs at a time (control/sender.lock), so two timers cannot send a notice
        twice."""
        os.makedirs(self.paths.control, exist_ok=True)
        with open(self.paths.sender_lock, "a+") as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError as exc:
                if exc.errno in (errno.EAGAIN, errno.EACCES):
                    return {"busy": True, "quiet": None, "sent": [], "held": [],
                            "failed": [], "rejected": [], "duplicate": []}
                raise
            summary = self._sweep_locked(now_utc)
            rc.atomic_write(self.paths.sender_state,
                            json.dumps({"last_sweep": self.now_fn()}))
            return summary

    def _sweep_locked(self, now_utc):
        quiet = rc.is_quiet_hours(rc.eastern_now(now_utc))
        duplicate = []
        notices = self.pending(duplicate)
        sent, failed, rejected = [], [], []
        summary = {"quiet": quiet, "sent": sent, "held": [], "failed": failed,
                   "rejected": rejected, "duplicate": duplicate}

        def deliver(text, kind, group):
            """True = carry on with the queue; False = sending is in trouble, stop."""
            ids = [n["id"] for n in group]
            try:
                self.send_text(text, kind=kind, ids=ids,
                               veto_ids=[n["id"] for n in group if is_vetoable(n)],
                               digests={n["id"]: text_digest(n.get("text", "")) for n in group})
            except rc.TgError as exc:
                if not exc.rejected:
                    failed.extend(ids)
                    return False
                if len(group) > 1:
                    # the server refused the batch: send its items one by one, so
                    # only the item it cannot take is set aside
                    for n in group:
                        if not deliver(single_text(n), n.get("kind", "notice"), [n]):
                            return False
                    return True
                rejected.extend(ids)
                self._file_away(group[0], self.paths.notify_rejected)
                return True
            for n in group:
                self._file_away(n, self.paths.notify_sent)
            sent.extend(ids)
            return True

        night = [n for n in notices if passes_night(n)]
        vetoes = [n for n in notices if n.get("kind") == BATCH_KIND and not passes_night(n)]
        taken = {id(n) for n in night} | {id(n) for n in vetoes}
        others = [n for n in notices if id(n) not in taken]

        # repair / unstick / urgent: at once, day or night, each in its own message
        for n in night:
            if not deliver(single_text(n), n.get("kind", "notice"), [n]):
                return summary
        if quiet:
            summary["held"] = [n["id"] for n in vetoes + others]
            return summary
        # day: the veto batch (one message unless it would pass the limit), then the rest
        for text, group in pack_batch(vetoes):
            if not deliver(text, BATCH_KIND, group):
                return summary
        for n in others:
            if not deliver(single_text(n), n.get("kind", "notice"), [n]):
                return summary
        return summary


def main(argv=None):
    ap = argparse.ArgumentParser(prog="sender",
                                 description="the only path from the steward to the operator's phone")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sp = sub.add_parser("sweep", help="send everything queued and due")
    sp.add_argument("--now", help="override 'now' (UTC ISO) — tests only")
    sd = sub.add_parser("send", help="send one message read from stdin")
    sd.add_argument("--kind", default="alert")
    sd.add_argument("--id", dest="nid", default=None)
    sd.add_argument("--urgent", action="store_true")
    sd.add_argument("--now", help="override 'now' (UTC ISO) — tests only")
    args = ap.parse_args(argv)

    paths = rc.Paths()
    paths.ensure()
    now_utc = None
    if args.now:
        from datetime import datetime, timezone
        now_utc = datetime.strptime(args.now, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
    sender = Sender(paths, now_fn=lambda: rc.now_iso())

    if args.cmd == "sweep":
        summary = sender.sweep(now_utc=now_utc)
        print(json.dumps(summary))
        return 0 if not summary["failed"] else 1

    # send: one message on stdin. Quiet hours hold non-urgent kinds; the caller
    # marks true alerts with --urgent. --id is the notice id recorded for it.
    text = sys.stdin.read().strip()
    if not text:
        print("sender send: empty message on stdin", file=sys.stderr)
        return 2
    quiet = rc.is_quiet_hours(rc.eastern_now(now_utc))      # the EASTERN hour
    if quiet and not args.urgent and args.kind not in NIGHT_KINDS:
        # hold it: queue it like any other notice so the 07:00 batch carries it.
        # The name is unique per call (two calls in one second keep two files).
        nid = args.nid or "held-%d-%s" % (int(time.time()), os.urandom(4).hex())
        queue = {"id": nid, "kind": args.kind, "text": text, "at": rc.now_iso(),
                 "urgent": False}
        if args.nid:
            rc.atomic_write(os.path.join(paths.notify, nid + ".json"), json.dumps(queue))
        else:
            fd = os.open(os.path.join(paths.notify, nid + ".json"),
                         os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o644)
            with os.fdopen(fd, "w") as fh:
                json.dump(queue, fh)
        print(json.dumps({"held": nid, "quiet": True}))
        return 0
    try:
        mid = sender.send_text(text, kind=args.kind, ids=[args.nid] if args.nid else None,
                               veto_ids=[args.nid] if args.kind == BATCH_KIND else None,
                               digests={args.nid: text_digest(text)} if args.nid else None)
    except rc.TgError as exc:
        print(json.dumps({"error": str(exc), "rejected": exc.rejected}))
        return 1
    print(json.dumps({"sent": True, "message_id": mid}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
