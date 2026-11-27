#!/usr/bin/env python3
"""sender: the only path from the estate steward to the steward bot.

Notices queue as one JSON file each under ``<state>/out/notify/`` (the steward and the
collector write queue files; this program consumes them):

    {"id": "sv-104", "kind": "veto|repair|unstick|digest|alert|other",
     "text": "...", "at": "2026-11-27T12:00:00Z", "urgent": false}

Rules implemented here (design 3.3, 3.5, 3.6; card t_d674f83d AC2):
  * veto notices are batched into ONE message per sweep;
  * every send attempt is recorded in ``control/sender.jsonl`` the moment Telegram's
    server accepts the message (``accepted_at``) — the veto clock starts there; a
    failed send records ``error`` and starts no clock, and the notice stays queued;
  * between 23:00 and 07:00 Eastern, non-urgent notices are held and go out in the
    first batch after 07:00; repair and unstick notices (and anything marked urgent)
    go through at night, each in its own message.

Also the single send path for other programs (the listener's acknowledgements and the
collector's direct-mode alerts): ``sender.py send --kind K [--urgent]`` reads the
message text on stdin, and other parts import ``send_text`` from this module. No code
outside this file talks to the Bot API for sending.

The bot token comes from the environment only and is never logged.
Python 3 standard library only. No model call.
"""
import argparse
import glob
import json
import os
import sys
import time

import runner_common as rc

# kinds that pass through the night in their own message (design 3.3: items that
# unstick live work or repair something are announced at once)
NIGHT_KINDS = ("repair", "unstick")
BATCH_KIND = "veto"


class Sender:
    def __init__(self, paths, now_fn=None):
        self.paths = paths
        self.now_fn = now_fn or rc.now_iso

    # -- recording --------------------------------------------------------
    def _record(self, rec):
        rec.setdefault("at", self.now_fn())
        rc.append_jsonl(self.paths.sender, rec)

    # -- low-level send -----------------------------------------------------
    def send_text(self, text, kind="message", notices=None, attempt_id=None,
                  chat_id=None):
        """Send one message. On success records accepted_at and returns the
        Telegram message id; on failure records the error and raises rc.TgError.
        The record is written before the exception propagates, so a failed send
        starts no veto clock and the collector's sender-failure window can open."""
        attempt_id = attempt_id or self._new_attempt_id()
        chat = chat_id if chat_id is not None else rc.operator_chat_id()
        try:
            result = rc.bot_call("sendMessage", {"chat_id": chat, "text": text})
        except rc.TgError as exc:
            self._record({"id": attempt_id, "kind": kind, "notices": notices or [],
                          "error": str(exc)})
            raise
        accepted = self.now_fn()
        msg_id = (result or {}).get("message_id")
        self._record({"id": attempt_id, "kind": kind, "notices": notices or [],
                      "message_id": msg_id, "accepted_at": accepted})
        return msg_id

    def _new_attempt_id(self):
        return "msg-%s-%04d" % (time.strftime("%Y%m%d%H%M%S", time.gmtime()),
                                int(time.time() * 1000) % 10000)

    # -- queue sweep ----------------------------------------------------------
    def pending(self):
        state = rc.read_json(self.paths.sender_state, {}) or {}
        sent = set(state.get("sent_ids", []))
        out = []
        for path in sorted(glob.glob(os.path.join(self.paths.notify, "*.json"))):
            try:
                with open(path) as fh:
                    notice = json.load(fh)
            except (OSError, ValueError):
                continue
            nid = notice.get("id") or os.path.basename(path)[:-5]
            notice["id"] = nid
            notice["_path"] = path
            if nid not in sent:
                out.append(notice)
        return out

    def _mark_sent(self, nid):
        state = rc.read_json(self.paths.sender_state, {}) or {}
        sent = state.get("sent_ids", [])
        if nid not in sent:
            sent.append(nid)
        rc.atomic_write(self.paths.sender_state,
                        json.dumps({"sent_ids": sent[-2000:],
                                    "last_sweep": self.now_fn()}))

    def sweep(self, now_utc=None):
        """One sweep. Returns a summary dict (for logs and tests)."""
        ny = rc.eastern_now(now_utc)
        quiet = rc.is_quiet_hours(ny)
        notices = self.pending()
        sent_msgs, held, failed = [], [], []
        vetoes = [n for n in notices if n.get("kind") == BATCH_KIND and not n.get("urgent")]
        veto_ids = {n["id"] for n in vetoes}
        singles = [n for n in notices if n["id"] not in veto_ids]

        def send_one(notice):
            text = "[%s] %s" % (notice.get("kind", "notice"), notice.get("text", ""))
            try:
                self.send_text(text, kind=notice.get("kind", "notice"),
                               notices=[notice["id"]])
                self._mark_sent(notice["id"])
                sent_msgs.append(notice["id"])
                return True
            except rc.TgError:
                failed.append(notice["id"])
                return False

        # night pass: repair/unstick/urgent first, each in its own message
        for notice in singles:
            if notice.get("urgent") or notice.get("kind") in NIGHT_KINDS:
                if not send_one(notice):
                    break                       # server trouble: stop, retry next sweep
        if quiet:
            held = [n["id"] for n in vetoes] + \
                   [n["id"] for n in singles
                    if not n.get("urgent") and n.get("kind") not in NIGHT_KINDS]
            held = [i for i in held if i not in sent_msgs]
            return {"quiet": True, "sent": sent_msgs, "held": held, "failed": failed}

        # day: one batched message for all pending veto notices, then the rest
        if vetoes:
            lines = ["VETO NOTICES (reply 'no <id>' within 20 minutes to stop one):"]
            lines += ["%s: %s" % (n["id"], n.get("text", "")) for n in vetoes]
            try:
                self.send_text("\n".join(lines), kind=BATCH_KIND,
                               notices=[n["id"] for n in vetoes])
                for n in vetoes:
                    self._mark_sent(n["id"])
                    sent_msgs.append(n["id"])
            except rc.TgError:
                failed += [n["id"] for n in vetoes]
                return {"quiet": False, "sent": sent_msgs, "held": [], "failed": failed}
        for notice in singles:
            if notice.get("urgent") or notice.get("kind") in NIGHT_KINDS:
                continue                        # already tried in the night pass
            if not send_one(notice):
                break
        return {"quiet": False, "sent": sent_msgs, "held": [], "failed": failed}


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
    quiet = rc.is_quiet_hours(now_utc)
    if quiet and not args.urgent and args.kind not in NIGHT_KINDS:
        # hold it: queue it like any other notice so the 07:00 batch carries it
        nid = args.nid or "held-%s" % int(time.time())
        queue = {"id": nid, "kind": args.kind, "text": text, "at": rc.now_iso(),
                 "urgent": False}
        rc.atomic_write(os.path.join(paths.notify, nid + ".json"), json.dumps(queue))
        print(json.dumps({"held": nid, "quiet": True}))
        return 0
    try:
        mid = sender.send_text(text, kind=args.kind,
                               notices=[args.nid] if args.nid else None)
    except rc.TgError as exc:
        print(json.dumps({"error": str(exc)}))
        return 1
    print(json.dumps({"sent": True, "message_id": mid}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
