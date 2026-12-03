"""Shared plumbing for the estate-steward collector: paths, time, files, config.

Python 3 standard library only. No model call anywhere in this package.

State root (steward build contract v2): ``$HERMES_KANBAN_HOME/steward/``.
``$HERMES_HOME`` is never used to find it.
"""
import calendar
import contextlib
import copy
import fcntl
import hashlib
import json
import os
import re
import tempfile
import time

IDLE_SECONDS = 20 * 60          # design 3.5: card idle 20 minutes
VETO_SECONDS = 20 * 60          # design 3.3: veto window
CLAIM_SECONDS = 30 * 60         # design 3.4: a claim is live for 30 minutes
DAY = 24 * 3600
WEEK = 7 * DAY

EVENT_TYPES = ("card-idle", "new-block", "job-failed", "alert", "drift",
               "gateway-restart", "watchlist", "hourly", "card-stall")
LABELS = ("production", "filing", "normal")

CARD_ID_RE = re.compile(r"\bt_[0-9a-f]{8}\b")

DEFAULT_CONFIG = {
    # per-check time limit in seconds, and how often a check runs (minutes)
    "check_timeout_s": 20,
    "check_timeouts": {"drift": 45, "veto-release": 45},
    "check_every_min": {"drift": 15, "watchlist": 15, "scorecard": 5},
    "disabled_checks": [],
    # design 3.4 label rule
    "known_boards": ["default", "gargantua01", "gargantua02", "gaudi", "skipjack",
                     "skipjack-prototype", "software-co"],
    "production_boards": ["skipjack"],
    # regular expressions; a card whose title or body matches one names a machine
    # with the production lock. Filled from the hardware inventory at go-live.
    "production_machine_patterns": [],
    # a card that says "production" without matching a known machine is unclear
    "production_hint_pattern": r"\b(production|prod)\b",
    "submit_seats": ["gaudi-liaison", "sw-devops", "default"],
    "filing_patterns": [
        r"\bpublic[- ]filing\b", r"\bG-0?6\b", r"\bG-46\b", r"\bG-34\b",
        r"\bupstream (PR|issue|filing|comment)\b", r"\bsubmit seat\b",
        r"\bvendor (support )?case\b", r"\bfinal GO\b", r"\bOPERATOR GO\b",
    ],
    "filing_chain_depth": 6,
    "skip_boards": [],
    # sources
    "cron_dbs": ["{home}/cron/executions.db", "{home}/profiles/*/cron/executions.db"],
    "cron_failed_statuses": ["failed", "missed"],
    "hjobs_dir": "{home}/hjobs",
    "cron_running_s": 7200,            # a scheduled job still "running" after 2 hours
    "long_job_s": 6 * 3600,            # a long job that ran six hours without an exit file
    "recurring_marker_pattern": r"SCHEDULED_UNTIL=\S+",
    "retire_token": "RETIRE",
    "alertmanager_url": "",          # or env STEWARD_ALERTMANAGER_URL
    "alerts_file": "",               # JSON list in Alertmanager v2 shape (twin, tests)
    "drift_sources": [
        {"name": "canon-check", "argv": ["python3", "{home}/scripts/canon-check.py"]},
    ],
    "gateway_heartbeat": "{home}/state/gateway.heartbeat",
    "watchlist_file": "{estate}/docs/TECH-WATCHLIST.md",
    # steward records (relative to the state root)
    "guard_logs": ["out/guard.jsonl", "out/guard-log.jsonl", "control/guard.jsonl"],
    "overturn_logs": ["control/overturns.jsonl", "control/veto.jsonl", "ledger/decisions.jsonl"],
    "incident_logs": ["control/incidents.jsonl"],
    "locked_patterns": [
        r"litellm/config\.yaml", r"(^|/)\.env\b", r"/secrets/", r"steward/control\b",
        r"steward/ledger\b", r"GOVERNANCE\.md",
    ],
    "sender_fail_seconds": 15 * 60,
    "refusals_to_demote": 3,
    "overturns_to_demote": 2,
    # loop guards (design 3.5)
    "max_interventions_per_day": 2,
    "renudge_quiet_seconds": DAY,
    # board changes
    "kanban_cmd": ["hermes"],       # or env STEWARD_KANBAN_CMD (shell-split)
    "kanban_timeout_s": 30,
    # direct mode: argv of the sender; the message is given on stdin
    "sender_cmd": [],               # or env STEWARD_SENDER_CMD (shell-split)
    # stall detection (ADR 0025 A2)
    "stall": {
        "defaults": {
            "ready-unclaimed": 900,
            "running-no-heartbeat": 1200,
            "running-no-note": 2700,
            "dead-claim": 300,
            "promotable-todo": 600,
            "blocker-cleared": 3600,
            "clear_patterns": [
                r"\\bUNBLOCK RELAY\\b",
                r"\\bROUTE READY\\b",
                r"\\bOPERATOR RULING\\b",
                r"\\bOPERATOR GO\\b",
                r"\\bRESOLVED\\b",
                r"Work it was waiting for is DONE",
                r"New input posted on a stopped card",
            ],
        },
        "boards": {
            "gaudi": {"running-no-note": 5400},
        },
    },
}


def kanban_home():
    """The estate home. Contract v2: HERMES_KANBAN_HOME, never HERMES_HOME."""
    home = os.environ.get("HERMES_KANBAN_HOME", "").strip()
    if not home:
        raise SystemExit("collector: HERMES_KANBAN_HOME is not set (contract v2: the state "
                         "root is $HERMES_KANBAN_HOME/steward/)")
    return os.path.abspath(os.path.expanduser(home))


class Paths:
    def __init__(self, home=None):
        self.home = home or kanban_home()
        self.root = os.path.join(self.home, "steward")
        self.control = os.path.join(self.root, "control")
        self.ledger = os.path.join(self.root, "ledger")
        self.out = os.path.join(self.root, "out")   # read only, never written here
        self.state_dir = os.path.join(self.control, "collector-state")
        self.events = os.path.join(self.control, "events.jsonl")
        self.mode = os.path.join(self.control, "mode.json")
        self.veto = os.path.join(self.control, "veto.jsonl")
        self.claims = os.path.join(self.control, "claims.jsonl")
        self.sender = os.path.join(self.control, "sender.jsonl")
        self.scorecard = os.path.join(self.control, "scorecard.json")
        self.heartbeat = os.path.join(self.control, "heartbeat-collector")
        self.heartbeat_steward = os.path.join(self.control, "heartbeat-steward")
        self.status = os.path.join(self.control, "collector-status.json")
        self.check_log = os.path.join(self.control, "collector-checks.jsonl")
        self.loop_guard = os.path.join(self.control, "loop-guard.jsonl")
        self.direct_flag = os.path.join(self.control, "direct-mode.json")
        self.direct_sent = os.path.join(self.control, "direct-sent.jsonl")
        self.decisions = os.path.join(self.ledger, "decisions.jsonl")
        self.receipts = os.path.join(self.out, "receipts.jsonl")

    def ensure(self):
        for d in (self.control, self.ledger, self.state_dir):
            os.makedirs(d, exist_ok=True)

    def rel(self, relpath):
        return os.path.join(self.root, relpath)


def load_config(paths, path=None):
    cfg = copy.deepcopy(DEFAULT_CONFIG)
    path = path or os.environ.get("STEWARD_COLLECTOR_CONFIG", "").strip()
    if not path:
        here = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        cand = os.path.join(here, "collector.json")
        path = cand if os.path.exists(cand) else ""
    if path:
        with open(path, encoding="utf-8") as f:
            user = json.load(f)
        if not isinstance(user, dict):
            raise ValueError("collector config must be a JSON object: %s" % path)
        cfg.update(user)
    cfg["_path"] = path
    return cfg


def expand(value, paths):
    estate = os.environ.get("STEWARD_ESTATE_REPO", os.path.expanduser("~/hermes-estate"))
    return value.replace("{home}", paths.home).replace("{estate}", estate)


# ---------------------------------------------------------------- time

def iso(ts=None):
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() if ts is None else ts))


def parse_time(value):
    """Epoch seconds from epoch numbers or ISO-8601 text; None when unreadable."""
    if value is None or value == "":
        return None
    if isinstance(value, (int, float)):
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
    ts = calendar.timegm((y, mo, d, h, mi, s, 0, 0, 0))
    tz = m.group(8)
    if tz and tz != "Z":
        sign = 1 if tz[0] == "+" else -1
        digits = tz[1:].replace(":", "")
        ts -= sign * (int(digits[:2]) * 3600 + int(digits[2:4]))
    return float(ts)


def rec_time(rec, *keys):
    for k in keys or ("at", "ts", "time", "created_at"):
        t = parse_time(rec.get(k))
        if t is not None:
            return t
    return None


# ---------------------------------------------------------------- files

def read_json(path, default=None):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return default


def write_json_atomic(path, data):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".tmp-", dir=os.path.dirname(path))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=1, sort_keys=True)
            f.write("\n")
        os.chmod(tmp, 0o644)
        os.replace(tmp, path)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(tmp)
        raise


def write_text_atomic(path, text):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".tmp-", dir=os.path.dirname(path))
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(text)
    os.chmod(tmp, 0o644)
    os.replace(tmp, path)


def read_jsonl(path):
    """Every JSON-object line of a file. A missing file or a broken line is skipped."""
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


def append_jsonl(path, records):
    """Append whole lines under an exclusive lock (other writers append too)."""
    if not records:
        return
    os.makedirs(os.path.dirname(path), exist_ok=True)
    data = "".join(json.dumps(r, sort_keys=True, ensure_ascii=False) + "\n" for r in records)
    fd = os.open(path, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o644)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        os.write(fd, data.encode("utf-8"))
    finally:
        os.close(fd)


@contextlib.contextmanager
def file_lock(path, blocking=True):
    """Exclusive lock on ``path``. Yields False when non-blocking and already held."""
    os.makedirs(os.path.dirname(path), exist_ok=True)
    fd = os.open(path, os.O_RDWR | os.O_CREAT, 0o644)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | (0 if blocking else fcntl.LOCK_NB))
        except OSError:
            yield False
            return
        yield True
    finally:
        os.close(fd)


def digest(*parts):
    h = hashlib.sha1()
    for p in parts:
        h.update(str(p).encode("utf-8", "replace"))
        h.update(b"\x00")
    return h.hexdigest()


def make_event(etype, now, board=None, card=None, label="normal", key="", **extra):
    """One line of control/events.jsonl. The id is stable for the same occurrence
    (type, board, card, key), so a repeated write of one occurrence is recognisable."""
    if etype not in EVENT_TYPES:
        raise ValueError("unknown event type %r" % etype)
    if label not in LABELS:
        label = "production"            # unclear is production
    ev = {"id": "ev-" + digest(etype, board, card, key)[:12], "type": etype,
          "board": board, "card": card, "label": label, "at": iso(now)}
    for k, v in extra.items():
        if v is not None and k not in ev:
            ev[k] = v
    return ev
