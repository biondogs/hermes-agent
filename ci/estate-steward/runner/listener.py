#!/usr/bin/env python3
"""listener: reads the operator's replies to the steward bot and writes control state.

A small program with no AI in it (design 0, 3.5, 3.6; card t_d674f83d AC3):

  * accepts messages ONLY from STEWARD_OPERATOR_CHAT_ID; anything from another chat
    is ignored entirely (no read, no reply, no record);
  * text shaped like a key or token is checked FIRST, on the whole message, whatever
    command it is dressed as: it is dropped unsaved and answered with a reply that
    it was not stored and the key should be changed;
  * understands ``no <id>``, ``steward hold``, ``steward pause``, ``steward resume``,
    ``steward promote``, ``overturn <id>`` (case, extra spaces, a leading slash and
    trailing punctuation do not matter) and writes control/mode.json and
    control/veto.jsonl within seconds (poll interval 2 s by default);
  * the reply says what took effect, never more: a ``no <id>`` that matches no veto
    item sent to him says so; a resume or promote that was sent before the pause or
    demotion it would undo is not applied and says so;
  * any other text is saved to control/notes.jsonl and acknowledged in one line;
  * ``no <id>`` is answered as a veto only for a notice that was sent as veto-able;
  * a message that cannot be handled is answered as such and skipped: it never
    holds up the messages behind it.

Acks go through the sender module — the sender is the only path to the bot.
The bot token comes from the environment only and is never logged.
Python 3 standard library only. No model call.
"""
import argparse
import json
import re
import sys
import time

import runner_common as rc
from sender import Sender

ID_RE = r"([A-Za-z0-9][A-Za-z0-9_.:-]{0,63})"
NO_RE = re.compile(r"^no " + ID_RE + r"$", re.I)
OVERTURN_RE = re.compile(r"^overturn " + ID_RE + r"$", re.I)
COMMANDS_HELP = "steward hold | steward pause | steward resume | steward promote"

# text shaped like a key or token -> dropped unsaved (design 3.5; AC5)
TOKEN_PATTERNS = (
    re.compile(r"\bsk-[A-Za-z0-9_\-]{16,}"),                       # OpenAI/Anthropic style
    re.compile(r"\bgh[pousr]_[A-Za-z0-9]{20,}"),                   # GitHub
    re.compile(r"\bgithub_pat_[A-Za-z0-9_]{20,}"),                 # GitHub fine-grained
    re.compile(r"\bhf_[A-Za-z0-9]{20,}"),                          # Hugging Face
    re.compile(r"(?<![0-9A-Za-z])\d{6,12}:[A-Za-z0-9_\-]{30,}"),   # Telegram bot token
    re.compile(r"\bxox[baprs]-[A-Za-z0-9\-]{10,}"),                # Slack
    re.compile(r"\bAKIA[0-9A-Z]{16}\b"),                           # AWS access key id
    re.compile(r"\bAIza[0-9A-Za-z_\-]{30,}"),                      # Google API key
    re.compile(r"\beyJ[A-Za-z0-9_\-]{8,}\.[A-Za-z0-9_\-]{8,}"),    # JWT segment pair
    re.compile(r"\bglpat-[A-Za-z0-9_\-]{16,}"),                    # GitLab
    re.compile(r"(?i)\b(api[ _-]?key|apikey|access[ _-]?token|secret|client[ _-]?secret|"
               r"passw(?:or)?d|passwd|private[ _-]?key|bot[ _-]?token)\b\s*[:=]\s*\S{8,}"),
    re.compile(r"(?i)-----BEGIN\s+[A-Z ]*PRIVATE KEY-----"),
    re.compile(r"(?i)-----BEGIN PGP MESSAGE-----"),
    re.compile(r"\b[A-Za-z0-9+/]{40,}={0,2}"),                     # long opaque blob
    re.compile(r"\b[A-Fa-f0-9]{32,}\b"),                           # long hex blob
)
NOT_STORED = ("not stored: that looked like a key or token. It was not saved "
              "anywhere; please change that key.")


def looks_like_secret(text):
    return any(p.search(text) for p in TOKEN_PATTERNS)


def normalize(text):
    """The message as a command would be read: one space between words, no leading
    slash, no trailing punctuation. Case is kept (ids are matched without it)."""
    words = " ".join(text.split())
    return words.lstrip("/").rstrip(" .!?,;:").strip()


class Listener:
    def __init__(self, paths, sender=None):
        self.paths = paths
        self.sender = sender or Sender(paths)
        self.operator = rc.operator_chat_id()

    # -- state -----------------------------------------------------------
    def _offset(self):
        return int((rc.read_json(self.paths.listener_state, {}) or {}).get("offset", 0))

    def _set_offset(self, offset):
        rc.atomic_write(self.paths.listener_state,
                        json.dumps({"offset": offset, "seen_at": rc.now_iso()}))

    def _ack(self, text):
        """One-line reply, sent immediately (an ack is an answer to his message, not
        a queued notice, so quiet hours never hold it)."""
        try:
            self.sender.send_text(text, kind="ack")
        except rc.TgError as exc:
            print("listener: ack failed: %s" % exc, file=sys.stderr)

    # -- veto items ----------------------------------------------------------
    def _veto_items(self):
        """({lower id: id as sent} of the veto-able notices sent to him, the same
        for the other notices sent to him, {id: released_at}) from the sender's
        accepted records and the collector's release records. A notice counts as
        veto-able when the sender listed it in ``veto_ids`` (records written before
        that key existed: when the message's kind was ``veto``)."""
        sent, other = {}, {}
        for rec in rc.read_jsonl(self.paths.sender):
            if rec.get("accepted_at") and not rec.get("error"):
                ids = rec.get("ids") if isinstance(rec.get("ids"), list) else []
                if isinstance(rec.get("veto_ids"), list):
                    vetoable = set(str(i) for i in rec["veto_ids"])
                else:
                    vetoable = set(str(i) for i in ids) if rec.get("kind") == "veto" else set()
                for nid in ids:
                    (sent if str(nid) in vetoable else other)[str(nid).lower()] = str(nid)
        for low in sent:
            other.pop(low, None)
        released = {}
        for rec in rc.read_jsonl(self.paths.veto):
            if str(rec.get("action", "")).lower() == "released" and rec.get("id"):
                released[str(rec["id"])] = rec.get("at", "?")
        return sent, other, released

    def _veto(self, typed):
        sent, other, released = self._veto_items()
        item = sent.get(typed.lower())
        rec = {"id": item or typed, "action": "veto", "at": rc.now_iso()}
        if item is None and typed.lower() in other:
            # sent to him, but not as something he can veto (a repair notice, a
            # digest): there is no waiting item behind it to stop
            rec.update({"id": other[typed.lower()], "matched": False, "not_veto_item": True})
            rc.append_jsonl(self.paths.veto, rec)
            return ("recorded, but %s is not a veto item: it was a notice with nothing "
                    "waiting behind it, so nothing was stopped." % other[typed.lower()])
        if item is None:
            rec["matched"] = False
            rc.append_jsonl(self.paths.veto, rec)
            waiting = [i for i in sent.values() if i not in released][-5:]
            return ("recorded, but '%s' matches no veto item sent to you: nothing was "
                    "stopped. Check the id%s." % (
                        typed, (" (sent and not yet released: %s)" % ", ".join(waiting))
                        if waiting else ""))
        if item in released:
            rec["late"] = True
            rc.append_jsonl(self.paths.veto, rec)
            return ("too late for %s: it was released at %s, after its 20 minutes. "
                    "This 'no' is recorded but stopped nothing." % (item, released[item]))
        rc.append_jsonl(self.paths.veto, rec)
        return "vetoed %s: it will not be released" % item

    # -- handling ----------------------------------------------------------
    def handle(self, text, sent_epoch=None):
        """Apply one operator message; returns the ack line. sent_epoch is when he
        sent it (Telegram's ``date``); None = just now."""
        if looks_like_secret(text):
            # FIRST, on the whole text, before any command is read: dropped unsaved,
            # never written to notes, veto, overturns or any log
            return NOT_STORED
        if sent_epoch is None:
            sent_epoch = time.time()
        norm = normalize(text)
        low = norm.lower()
        who = "operator-listener"
        if low == "steward pause" or low.startswith("steward pause "):
            # anything that starts as a pause is a pause: the safe reading
            raw, failsafe = rc.set_pause(self.paths, who, sent_epoch)
            return "paused: the steward is read-only until 'steward resume'%s" % (
                " (control/mode.json was missing or malformed: wrote the fail-safe, %s)"
                % rc.describe_mode(raw) if failsafe else "")
        if low == "steward resume":
            try:
                raw = rc.clear_pause(self.paths, who, sent_epoch)
            except rc.ModeError as exc:
                return str(exc)
            return "resumed: the pause is lifted; now %s" % rc.describe_mode(raw)
        if low == "steward promote":
            try:
                raw, lifted = rc.promote(self.paths, who, sent_epoch)
            except rc.ModeError as exc:
                return str(exc)
            if not lifted:
                return "nothing to promote: the steward is not demoted (%s)" % rc.describe_mode(raw)
            return "promoted: the demotion is lifted; now %s%s" % (
                rc.describe_mode(raw),
                " ('steward resume' lifts the pause)" if raw.get("paused") else "")
        if low == "steward hold":
            rc.append_jsonl(self.paths.veto, {"id": "hold", "action": "hold",
                                              "at": rc.now_iso()})
            return "hold recorded: no veto item pending now will be released"
        m = NO_RE.match(norm)
        if m:
            return self._veto(m.group(1))
        m = OVERTURN_RE.match(norm)
        if m:
            rc.append_jsonl(self.paths.overturns, {"action": "overturn",
                                                   "target": m.group(1),
                                                   "at": rc.now_iso()})
            return "overturn recorded for %s" % m.group(1)
        rc.append_jsonl(self.paths.notes, {"text": text.strip(), "from": "operator",
                                           "at": rc.now_iso()})
        if low == "steward" or low.startswith("steward "):
            return ("noted only: that is not a steward command, nothing was changed "
                    "(commands: %s)" % COMMANDS_HELP)
        # Honest ack (t_9a198935): while the steward is propose-only/shadow there
        # IS no acting run to "see it" — telling the operator "the next steward
        # run will see it" implies work will happen. Say what actually happens.
        try:
            raw = rc.read_mode(self.paths)
        except (OSError, ValueError):
            raw = None
        if raw and (raw.get("mode") != "active" or raw.get("shadow")):
            return ("noted and saved: the steward is %s — it records this and "
                    "changes nothing; acting needs the operator's yes."
                    % rc.describe_mode(raw))
        return "noted: the next steward run will see it"

    def poll_once(self):
        """Fetch and handle pending updates. Returns the number handled."""
        result = rc.bot_call("getUpdates", {"offset": self._offset() + 1, "timeout": 0})
        handled = 0
        max_seen = self._offset()
        for upd in result or []:
            uid = upd.get("update_id", 0)
            max_seen = max(max_seen, uid)
            msg = upd.get("message") or {}
            chat = (msg.get("chat") or {}).get("id")
            text = msg.get("text")
            if chat is None or int(chat) != self.operator or not text:
                # another chat, or no text: ignored entirely — no read, no reply
                continue
            date = msg.get("date")
            # no usable send time = treated as older than anything (resume and
            # promote are then not applied; pause, veto and notes always are)
            sent_epoch = float(date) if isinstance(date, (int, float)) and date > 0 else 0.0
            try:
                ack = self.handle(text, sent_epoch)
            except Exception as exc:
                # One message that cannot be handled must not stop the ones behind
                # it (a 'steward pause' may be next). Only the error's type is
                # shown: the message text is never echoed or logged.
                print("listener: a message could not be handled (%s)" % type(exc).__name__,
                      file=sys.stderr)
                ack = ("that message could not be handled (internal error: %s). Take it "
                       "as not applied; send it again, or use steward-ctl for pause and "
                       "resume." % type(exc).__name__)
            self._ack(ack)
            handled += 1
            # the offset moves with each message, so a later failure never makes
            # this one be read again
            if uid > self._offset():
                self._set_offset(uid)
        if max_seen > self._offset():
            self._set_offset(max_seen)
        return handled


def main(argv=None):
    ap = argparse.ArgumentParser(prog="listener",
                                 description="reads the operator's replies to the steward bot")
    ap.add_argument("--poll-s", type=float, default=2.0,
                    help="seconds between getUpdates polls (control writes land within one poll)")
    ap.add_argument("--max-seconds", type=float, default=0,
                    help="exit after this many seconds (0 = run forever; tests use a small value)")
    ap.add_argument("--once", action="store_true", help="poll one time and exit")
    args = ap.parse_args(argv)

    paths = rc.Paths()
    paths.ensure()
    listener = Listener(paths)
    deadline = time.monotonic() + args.max_seconds if args.max_seconds else None
    idle_errors = 0
    while True:
        try:
            listener.poll_once()
            idle_errors = 0
        except rc.TgError as exc:
            idle_errors += 1
            # a transient Telegram problem must not lose the loop; it is loud on stderr
            print("listener: %s" % exc, file=sys.stderr)
            if idle_errors in (30, 300):
                print("listener: still failing after %d polls" % idle_errors,
                      file=sys.stderr)
        except Exception as exc:
            # anything else in one poll (a reply of an unexpected shape) must not
            # end the loop either; type only, never the content
            idle_errors += 1
            print("listener: poll failed (%s)" % type(exc).__name__, file=sys.stderr)
        if args.once:
            return 0
        if deadline is not None and time.monotonic() >= deadline:
            return 0
        time.sleep(args.poll_s)


if __name__ == "__main__":
    sys.exit(main())
