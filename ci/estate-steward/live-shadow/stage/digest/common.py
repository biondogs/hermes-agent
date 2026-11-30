"""Shared plumbing for the estate-steward digest part (daily digest, weekly scorecard).

Python 3 standard library only. No model call anywhere in this package.

State root (steward build contract v2): ``$HERMES_KANBAN_HOME/steward/``.
"""
import contextlib
import fcntl
import glob
import json
import os
import re
import sqlite3
import tempfile
from datetime import datetime, timedelta, timezone

DAY = 86400
WEEK = 7 * DAY
TG_LIMIT = 4096          # Bot API sendMessage limit (UTF-16 code units)
# The sender prefixes "[digest] <id>: " (about 40 chars) and clips at 4036; stay well inside.
DIGEST_LIMIT = 3800


# ------------------------------------------------------------------ paths
class Paths:
    def __init__(self, root=None, home=None):
        if root is None:
            home = home or os.environ.get("HERMES_KANBAN_HOME", "").strip()
            if not home:
                raise SystemExit("digest: HERMES_KANBAN_HOME is not set (contract v2: the state "
                                 "root is $HERMES_KANBAN_HOME/steward/)")
            self.home = os.path.abspath(os.path.expanduser(home))
            root = os.path.join(self.home, "steward")
        else:
            self.home = os.path.abspath(home) if home else os.path.dirname(os.path.abspath(root))
        self.root = os.path.abspath(root)
        self.control = os.path.join(self.root, "control")
        self.ledger = os.path.join(self.root, "ledger")
        self.out = os.path.join(self.root, "out")
        self.mode = os.path.join(self.control, "mode.json")
        self.events = os.path.join(self.control, "events.jsonl")
        self.veto = os.path.join(self.control, "veto.jsonl")
        self.overturns = os.path.join(self.control, "overturns.jsonl")
        self.incidents = os.path.join(self.control, "incidents.jsonl")
        self.sender = os.path.join(self.control, "sender.jsonl")
        self.scorecard = os.path.join(self.control, "scorecard.json")
        self.decisions = os.path.join(self.ledger, "decisions.jsonl")
        self.receipts = os.path.join(self.out, "receipts.jsonl")
        self.guard = os.path.join(self.out, "guard.jsonl")
        self.shadow = os.path.join(self.out, "shadow.jsonl")
        self.notify = os.path.join(self.out, "notify")
        self.notify_sent = os.path.join(self.notify, "sent")
        self.notify_rejected = os.path.join(self.notify, "rejected")
        self.digests = os.path.join(self.out, "digests")
        self.reports = os.path.join(self.out, "reports")


# ------------------------------------------------------------------ time
def parse_time(value):
    """Epoch seconds from an epoch number or ISO-8601 text; None when unreadable."""
    if value is None or value == "":
        return None
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return float(value)
    text = str(value).strip()
    try:
        return float(text)
    except ValueError:
        pass
    m = re.match(r"^(\d{4})-(\d\d)-(\d\d)[T ](\d\d):(\d\d):(\d\d)(\.\d+)?\s*(Z|[+-]\d\d:?\d\d)?$", text)
    if not m:
        return None
    y, mo, d, h, mi, s = (int(m.group(i)) for i in range(1, 7))
    try:
        dt = datetime(y, mo, d, h, mi, s, tzinfo=timezone.utc)
    except ValueError:
        return None
    tz = m.group(8)
    if tz and tz != "Z":
        sign = 1 if tz[0] == "+" else -1
        digits = tz[1:].replace(":", "")
        dt -= sign * timedelta(hours=int(digits[:2]), minutes=int(digits[2:]))
    return dt.timestamp()


def iso(t):
    return datetime.fromtimestamp(t, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def rec_time(rec):
    for k in ("at", "ts", "time", "created_at", "accepted_at"):
        t = parse_time(rec.get(k))
        if t is not None:
            return t
    return None


def in_window(recs, start, end):
    """Records whose own time lies in [start, end). A record with no readable time is left out."""
    out = []
    for rec in recs:
        t = rec_time(rec)
        if t is not None and start <= t < end:
            out.append((t, rec))
    out.sort(key=lambda p: p[0])
    return out


# ------------------------------------------------------------------ files
def read_json(path, default=None):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return default


def read_jsonl(path):
    out = []
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    rec = json.loads(line)
                except ValueError:
                    continue
                if isinstance(rec, dict):
                    out.append(rec)
    except OSError:
        pass
    return out


def write_atomic(path, text, mode=0o644):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".tmp-", dir=os.path.dirname(path))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(text)
        os.chmod(tmp, mode)
        os.replace(tmp, path)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(tmp)
        raise


def write_json_atomic(path, data):
    write_atomic(path, json.dumps(data, indent=1, sort_keys=True, ensure_ascii=False) + "\n")


@contextlib.contextmanager
def file_lock(path):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    fd = os.open(path, os.O_RDWR | os.O_CREAT, 0o644)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        os.close(fd)


def tg_len(text):
    """Length as Telegram counts it (UTF-16 code units)."""
    return len(text.encode("utf-16-le")) // 2


# ------------------------------------------------------------------ plain language
_ID_PATTERNS = [
    (re.compile(r"\b(?:cards?\s+)?t_[0-9a-f]{6,}\b", re.I), "a card"),
    (re.compile(r"\b(?:ruling|rule)\s+G-\d+[a-z]?\b", re.I), "a standing rule"),
    (re.compile(r"\b(?:sd|sv|ev|msg)-[A-Za-z0-9][A-Za-z0-9-]*\b"), ""),
    (re.compile(r"\bG-\d+[a-z]?\b"), ""),
    (re.compile(r"\b(?:NO|ER|P)-?\d+(?:/\d+)?\b"), ""),
    (re.compile(r"§\s*[\d.]+"), ""),
    (re.compile(r"\bsection\s+\d+(?:\.\d+)*", re.I), ""),
    (re.compile(r"\brule\s+(?:row\s+)?#?\d+\b", re.I), "a rule"),
]


def plain(text, limit=160):
    """One line of plain language: no card ids, decision ids, rule numbers; bounded."""
    text = str(text or "")
    text = re.sub(r"^\s*STEWARD DECISION\s*(\([^)]*\))?\s*:?\s*", "", text)
    text = re.sub(r"\s+", " ", text).strip()
    for pat, repl in _ID_PATTERNS:
        text = pat.sub(repl, text)
    text = re.sub(r"\(\s*[,;]?\s*\)", "", text)
    text = re.sub(r"\(\s*[,;]\s*", "(", text)
    text = re.sub(r"\s*[,;]\s*\)", ")", text)
    text = re.sub(r"\s+([,.;:])", r"\1", text)
    text = re.sub(r"\s{2,}", " ", text).strip(" -:;,")
    if len(text) > limit:
        text = text[:limit - 1].rstrip() + "…"
    return text


# ------------------------------------------------------------------ boards (read-only)
def board_dbs(paths):
    """[(slug, path)] of every board database under the estate home."""
    dbs = []
    main = os.path.join(paths.home, "kanban.db")
    if os.path.isfile(main):
        dbs.append(("default", main))
    for p in sorted(glob.glob(os.path.join(paths.home, "kanban", "boards", "*", "kanban.db"))):
        dbs.append((os.path.basename(os.path.dirname(p)), p))
    return dbs


def connect_ro(path):
    con = sqlite3.connect("file:%s?mode=ro" % path, uri=True, timeout=5)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA query_only=1")
    return con


IDLE_FRESH_S = 3600      # the collector writes every minute; its count older than this is not trusted


def inputs_age(inputs, now):
    """Seconds since the collector computed ``inputs`` (None when it says nothing)."""
    t = parse_time((inputs or {}).get("computed_at")) if isinstance(inputs, dict) else None
    return None if t is None else max(0, now - t)


def age_text(age):
    """Plain words for an age in seconds: minutes, hours (under two days) or days."""
    if age < 3600:
        return "%d minutes" % round(age / 60)
    if age < 2 * DAY:
        return "%.1f hours" % (age / 3600.0)
    return "%d days" % round(age / DAY)
