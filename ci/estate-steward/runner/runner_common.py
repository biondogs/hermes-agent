"""Shared plumbing for the estate-steward runner parts (launcher, sender, listener, steward-ctl).

Python 3 standard library only. No model call anywhere in this package.

State root (steward build contract v2): ``$HERMES_KANBAN_HOME/steward/``.
``$HERMES_HOME`` is never used to find it; HERMES_KANBAN_HOME is set to the estate
home for every steward part.

The bot token is read from the environment (STEWARD_BOT_TOKEN) only and is never
written to any log, record, or exception message.
"""
import fcntl
import json
import os
import re
import shlex
import subprocess
import tempfile
import time
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone

DEFAULT_TG_API = "https://api.telegram.org"
MODES = ("active", "propose-only", "read-only")


# ------------------------------------------------------------------ state root
def kanban_home():
    """The estate home. Contract v2: HERMES_KANBAN_HOME, never HERMES_HOME."""
    home = os.environ.get("HERMES_KANBAN_HOME", "").strip()
    if not home:
        raise SystemExit("runner: HERMES_KANBAN_HOME is not set (contract v2: the state "
                         "root is $HERMES_KANBAN_HOME/steward/)")
    return os.path.abspath(os.path.expanduser(home))


class Paths:
    def __init__(self, home=None):
        self.home = home or kanban_home()
        self.root = os.path.join(self.home, "steward")
        self.control = os.path.join(self.root, "control")
        self.ledger = os.path.join(self.root, "ledger")
        self.out = os.path.join(self.root, "out")        # steward's writable dir; these parts
        self.notify = os.path.join(self.out, "notify")   # only use it as a queue to read
        self.events = os.path.join(self.control, "events.jsonl")
        self.mode = os.path.join(self.control, "mode.json")
        self.mode_lock = os.path.join(self.control, ".mode.lock")
        self.veto = os.path.join(self.control, "veto.jsonl")
        self.notes = os.path.join(self.control, "notes.jsonl")
        self.overturns = os.path.join(self.control, "overturns.jsonl")
        self.sender = os.path.join(self.control, "sender.jsonl")
        self.sender_state = os.path.join(self.control, "sender-state.json")
        self.heartbeat_steward = os.path.join(self.control, "heartbeat-steward")
        self.heartbeat_collector = os.path.join(self.control, "heartbeat-collector")
        self.launcher_lock = os.path.join(self.control, "launcher.lock")
        self.launcher_state = os.path.join(self.control, "launcher-state.json")
        self.launcher_runs = os.path.join(self.control, "launcher-runs.jsonl")
        self.launcher_run_dir = os.path.join(self.control, "launcher-runs")
        self.listener_state = os.path.join(self.control, "listener-state.json")

    def ensure(self):
        for d in (self.control, self.ledger, self.out, self.notify, self.launcher_run_dir):
            os.makedirs(d, exist_ok=True)


# ------------------------------------------------------------------ time
def now_iso():
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def eastern_now(utc_dt=None):
    """Current time in America/New_York. Uses zoneinfo when tzdata is present and
    falls back to the legal DST rule (second Sunday of March 02:00 local to the first
    Sunday of November 02:00 local) so the quiet-hour rule never depends on a data
    package that a slim container image might lack."""
    utc_dt = utc_dt or datetime.now(timezone.utc)
    if utc_dt.tzinfo is None:
        utc_dt = utc_dt.replace(tzinfo=timezone.utc)
    try:
        from zoneinfo import ZoneInfo
        return utc_dt.astimezone(ZoneInfo("America/New_York"))
    except Exception:
        offset, name = _eastern_rule_offset(utc_dt)
        return utc_dt.astimezone(timezone(offset, name))


def _eastern_rule_offset(utc_dt):
    """(offset, tzname) for a UTC instant under the EST/EDT rule, no tzdata needed."""
    year = utc_dt.year
    march_first = datetime(year, 3, 1)
    second_sun = 8 + ((6 - march_first.weekday()) % 7)       # second Sunday of March
    nov_first = datetime(year, 11, 1)
    first_sun = 1 + ((6 - nov_first.weekday()) % 7)          # first Sunday of November
    # transitions at 02:00 local: 07:00 UTC into EDT, 06:00 UTC back into EST
    start = datetime(year, 3, second_sun, 7, tzinfo=timezone.utc)
    end = datetime(year, 11, first_sun, 6, tzinfo=timezone.utc)
    if start <= utc_dt < end:
        return timedelta(hours=-4), "EDT"
    return timedelta(hours=-5), "EST"


def is_quiet_hours(ny_dt=None):
    """Design 3.3 quiet hours: 23:00 -> 07:00 Eastern."""
    ny_dt = ny_dt or eastern_now()
    return ny_dt.hour >= 23 or ny_dt.hour < 7


# ------------------------------------------------------------------ files
def atomic_write(path, text):
    d = os.path.dirname(path)
    os.makedirs(d, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=d, prefix=".tmp-")
    try:
        with os.fdopen(fd, "w") as fh:
            fh.write(text)
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


def read_json(path, default=None):
    try:
        with open(path) as fh:
            return json.load(fh)
    except (OSError, ValueError):
        return default


def append_jsonl(path, record):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    line = json.dumps(record, separators=(",", ":"), ensure_ascii=False)
    with open(path, "a") as fh:
        fcntl.flock(fh, fcntl.LOCK_EX)
        fh.write(line + "\n")
        fh.flush()
        os.fsync(fh.fileno())


def read_jsonl(path, limit=None):
    if not os.path.exists(path):
        return []
    out = []
    with open(path, errors="replace") as fh:
        for line in fh:
            line = line.strip()
            if not line:
                continue
            try:
                out.append(json.loads(line))
            except ValueError:
                continue
    if limit:
        out = out[-limit:]
    return out


def write_heartbeat(path):
    """Epoch seconds as text, atomically (contract: heartbeat files hold epoch text)."""
    atomic_write(path, str(int(time.time())))


# ------------------------------------------------------------------ mode file
def validate_mode(raw):
    """Strict contract check. Returns the parsed dict or raises ValueError."""
    if not isinstance(raw, dict):
        raise ValueError("mode file is not a JSON object")
    if raw.get("mode") not in MODES:
        raise ValueError("mode field is not one of %s" % (MODES,))
    if not isinstance(raw.get("shadow"), bool) or not isinstance(raw.get("paused"), bool):
        raise ValueError("shadow and paused must be booleans")
    if not (raw.get("demoted") is None or isinstance(raw.get("demoted"), dict)):
        raise ValueError("demoted must be null or an object")
    return raw


DEFAULT_MODE = {"mode": "active", "shadow": False, "paused": False, "demoted": None,
                "updated_by": "bootstrap", "updated_at": "1970-01-01T00:00:00Z"}


def read_mode(paths):
    """Read control/mode.json strictly; raise ValueError when unreadable or malformed
    (launcher refuses to start a run in that case; the guard fails closed likewise)."""
    with open(paths.mode) as fh:
        raw = json.load(fh)
    return validate_mode(raw)


def update_mode(paths, updated_by, **changes):
    """Locked read-modify-write of control/mode.json. Same file and fields as the
    collector and the listener write, so any of the three may flip pause/mode."""
    os.makedirs(paths.control, exist_ok=True)
    with open(paths.mode_lock, "a+") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        try:
            try:
                raw = read_mode(paths)
            except (OSError, ValueError):
                raw = dict(DEFAULT_MODE)
            raw.update(changes)
            validate_mode(raw)
            raw["updated_by"] = updated_by
            raw["updated_at"] = now_iso()
            atomic_write(paths.mode, json.dumps(raw))
            return raw
        finally:
            fcntl.flock(lock, fcntl.LOCK_UN)


# ------------------------------------------------------------------ telegram
class TgError(Exception):
    pass


def bot_token():
    tok = os.environ.get("STEWARD_BOT_TOKEN", "").strip()
    if not tok:
        raise TgError("STEWARD_BOT_TOKEN is not set (read from the environment only)")
    return tok


def operator_chat_id():
    raw = os.environ.get("STEWARD_OPERATOR_CHAT_ID", "").strip()
    if not raw:
        raise TgError("STEWARD_OPERATOR_CHAT_ID is not set")
    try:
        return int(raw)
    except ValueError:
        raise TgError("STEWARD_OPERATOR_CHAT_ID is not an integer")


def tg_api():
    return (os.environ.get("STEWARD_TG_API", "").strip() or DEFAULT_TG_API).rstrip("/")


def bot_call(method, payload=None, timeout=10):
    """POST one Bot API method. Returns the parsed 'result'. Raises TgError on any
    failure. The token is never included in an exception message or log line."""
    url = "%s/bot%s/%s" % (tg_api(), bot_token(), method)
    data = json.dumps(payload or {}).encode()
    req = urllib.request.Request(url, data=data,
                                 headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            body = resp.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as exc:
        raise TgError("telegram %s: HTTP %s" % (method, exc.code)) from None
    except Exception:
        raise TgError("telegram %s: transport error" % method) from None
    try:
        parsed = json.loads(body)
    except ValueError:
        raise TgError("telegram %s: non-JSON response" % method) from None
    if not parsed.get("ok"):
        raise TgError("telegram %s: rejected (%s)" % (method, parsed.get("description", "?")))
    return parsed.get("result")


def shell_split(raw):
    return shlex.split(raw) if raw else []
