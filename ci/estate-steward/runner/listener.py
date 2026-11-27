#!/usr/bin/env python3
"""listener: reads the operator's replies to the steward bot and writes control state.

A small program with no AI in it (design 0, 3.5, 3.6; card t_d674f83d AC3):

  * accepts messages ONLY from STEWARD_OPERATOR_CHAT_ID; anything from another chat
    is ignored entirely (no read, no reply, no record);
  * understands ``no <id>``, ``steward hold``, ``steward pause``, ``steward resume``,
    ``steward promote``, ``overturn <id>`` and writes control/mode.json and
    control/veto.jsonl within seconds (poll interval 2 s by default);
  * any other text is saved to control/notes.jsonl and acknowledged in one line,
    EXCEPT text shaped like a key or token, which is dropped unsaved and answered
    with a reply that it was not stored and the key should be changed.

Acks go through the sender module — the sender is the only path to the bot.
The bot token comes from the environment only and is never logged.
Python 3 standard library only. No model call.
"""
import argparse
import json
import os
import re
import sys
import time

import runner_common as rc
from sender import Sender

NO_RE = re.compile(r"^no\s+([A-Za-z0-9][A-Za-z0-9_.:-]{0,63})$", re.I)
OVERTURN_RE = re.compile(r"^overturn\s+([A-Za-z0-9][A-Za-z0-9_.:-]{0,63})$", re.I)
STEWARD_CMDS = {
    "steward hold": "hold",
    "steward pause": "pause",
    "steward resume": "resume",
    "steward promote": "promote",
}

# text shaped like a key or token -> dropped unsaved (design 3.5; AC5)
TOKEN_PATTERNS = (
    re.compile(r"\bsk-[A-Za-z0-9_\-]{16,}"),                       # OpenAI/Anthropic style
    re.compile(r"\bgh[pousr]_[A-Za-z0-9]{20,}"),                   # GitHub
    re.compile(r"\bxox[baprs]-[A-Za-z0-9\-]{10,}"),                # Slack
    re.compile(r"\bAKIA[0-9A-Z]{16}\b"),                           # AWS access key id
    re.compile(r"\bAIza[0-9A-Za-z_\-]{30,}"),                      # Google API key
    re.compile(r"\beyJ[A-Za-z0-9_\-]{8,}\.[A-Za-z0-9_\-]{8,}"),    # JWT segment pair
    re.compile(r"\bglpat-[A-Za-z0-9_\-]{16,}"),                    # GitLab
    re.compile(r"(?i)\b(api[ _-]?key|apikey|access[ _-]?token|secret|client[ _-]?secret|"
               r"passw(?:or)?d|passwd|private[ _-]?key|bot[ _-]?token)\b\s*[:=]\s*\S{8,}"),
    re.compile(r"(?i)-----BEGIN\s+[A-Z ]*PRIVATE KEY-----"),
    re.compile(r"(?i)-----BEGIN PGP MESSAGE-----"),
    re.compile(r"\b[A-Za-z0-9+/]{40,}={0,2}\b"),                   # long opaque blob
    re.compile(r"\b[A-Fa-f0-9]{32,}\b"),                           # long hex blob
)


def looks_like_secret(text):
    return any(p.search(text) for p in TOKEN_PATTERNS)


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

    # -- handling ----------------------------------------------------------
    def handle(self, text):
        """Apply one operator message; returns the ack line."""
        stripped = text.strip()
        cmd = STEWARD_CMDS.get(stripped.lower())
        if cmd == "pause":
            rc.update_mode(self.paths, "operator-listener", paused=True)
            return "paused: the steward is read-only until 'steward resume'"
        if cmd == "resume":
            rc.update_mode(self.paths, "operator-listener", paused=False)
            return "resumed: the steward is active again"
        if cmd == "promote":
            rc.update_mode(self.paths, "operator-listener", demoted=None, paused=False)
            return "promoted: demotion lifted, steward restored"
        if cmd == "hold":
            rc.append_jsonl(self.paths.veto, {"id": "hold", "action": "hold",
                                              "at": rc.now_iso()})
            return "held: every pending veto item is stopped"
        m = NO_RE.match(stripped)
        if m:
            rc.append_jsonl(self.paths.veto, {"id": m.group(1), "action": "veto",
                                              "at": rc.now_iso()})
            return "vetoed %s: it will not be carried out" % m.group(1)
        m = OVERTURN_RE.match(stripped)
        if m:
            rc.append_jsonl(self.paths.overturns, {"action": "overturn",
                                                   "target": m.group(1),
                                                   "at": rc.now_iso()})
            return "overturned %s: the reversal is being applied" % m.group(1)
        if looks_like_secret(stripped):
            # dropped unsaved — never written to notes, veto or any log
            return ("not stored: that looked like a key or token. It was not saved "
                    "anywhere; please change that key.")
        rc.append_jsonl(self.paths.notes, {"text": stripped, "from": "operator",
                                           "at": rc.now_iso()})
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
            ack = self.handle(text)
            self._ack(ack)
            handled += 1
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
        if args.once:
            return 0
        if deadline is not None and time.monotonic() >= deadline:
            return 0
        time.sleep(args.poll_s)


if __name__ == "__main__":
    sys.exit(main())
