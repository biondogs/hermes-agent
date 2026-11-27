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
import shlex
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
        self.notify_sent = os.path.join(self.notify, "sent")
        self.notify_rejected = os.path.join(self.notify, "rejected")
        self.events = os.path.join(self.control, "events.jsonl")
        self.mode = os.path.join(self.control, "mode.json")
        # ONE lock file for every writer of mode.json: the collector's path
        # (collector control_checks.demotion: file_lock(paths.mode + ".lock")).
        self.mode_lock = self.mode + ".lock"
        self.veto = os.path.join(self.control, "veto.jsonl")
        self.notes = os.path.join(self.control, "notes.jsonl")
        self.overturns = os.path.join(self.control, "overturns.jsonl")
        self.sender = os.path.join(self.control, "sender.jsonl")
        self.sender_state = os.path.join(self.control, "sender-state.json")
        self.sender_lock = os.path.join(self.control, "sender.lock")
        self.heartbeat_steward = os.path.join(self.control, "heartbeat-steward")
        self.heartbeat_collector = os.path.join(self.control, "heartbeat-collector")
        self.listener_state = os.path.join(self.control, "listener-state.json")
        # The launcher's own files are NOT under control/ (orchestrator ruling of
        # 2026-11-27 on review round 2: the launcher runs under the steward's own
        # account and the only control/ file it writes is heartbeat-steward). They
        # live in the launcher's own folder, set by set_launcher_dir().
        self.launcher_dir = None
        self.launcher_lock = None
        self.launcher_state = None
        self.launcher_runs = None
        self.launcher_run_dir = None
        self.launcher_jobs = None

    def set_launcher_dir(self, launcher_dir, jobs_dir=None):
        """Where the launcher keeps its lock, state, run records and run logs
        (default: <steward home>/launcher). ``jobs_dir``: where the records of runs
        that did not end ok are written in the long-job shape the collector's
        job-failed check reads (default: <launcher dir>/jobs)."""
        self.launcher_dir = launcher_dir or None
        if not launcher_dir:
            self.launcher_lock = self.launcher_state = self.launcher_runs = None
            self.launcher_run_dir = self.launcher_jobs = None
            return self
        self.launcher_lock = os.path.join(launcher_dir, "launcher.lock")
        self.launcher_state = os.path.join(launcher_dir, "launcher-state.json")
        self.launcher_runs = os.path.join(launcher_dir, "launcher-runs.jsonl")
        self.launcher_run_dir = os.path.join(launcher_dir, "runs")
        self.launcher_jobs = jobs_dir or os.path.join(launcher_dir, "jobs")
        return self

    def ensure(self):
        """Folders of the state root. For the parts that may write there (sender,
        listener, steward-ctl); the launcher never calls this."""
        for d in (self.control, self.ledger, self.out, self.notify):
            os.makedirs(d, exist_ok=True)


# ------------------------------------------------------------------ time
def now_iso():
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_iso(text):
    """Epoch seconds from the contract's UTC ISO-8601 text, or None."""
    try:
        return datetime.strptime(str(text), "%Y-%m-%dT%H:%M:%SZ").replace(
            tzinfo=timezone.utc).timestamp()
    except (ValueError, TypeError):
        return None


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
    """Design 3.3 quiet hours: 23:00 -> 07:00 Eastern. Takes an EASTERN datetime
    (eastern_now(...)); never pass a UTC one."""
    ny_dt = ny_dt or eastern_now()
    return ny_dt.hour >= 23 or ny_dt.hour < 7


# ------------------------------------------------------------------ files
# Files this part writes under control/ are read by other parts and, in the approved
# profile layout, by another account (the guard reads mode.json before every call).
# mkstemp makes them 0600; they get the bits the collector gives the same files
# (collector common.write_json_atomic: 0644), whatever the umask.
SHARED_FILE_MODE = 0o644


def atomic_write(path, text):
    d = os.path.dirname(path)
    os.makedirs(d, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=d, prefix=".tmp-")
    try:
        with os.fdopen(fd, "w") as fh:
            fh.write(text)
            os.fchmod(fh.fileno(), SHARED_FILE_MODE)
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
                rec = json.loads(line)
            except ValueError:
                continue
            if isinstance(rec, dict):         # a line that is not an object is not a record
                out.append(rec)
    if limit:
        out = out[-limit:]
    return out


def write_heartbeat(path):
    """Epoch seconds as text (contract: heartbeat files hold epoch text).

    An existing file is written in place and keeps its owner and bits: the
    launcher's account is granted this one file, not the folder, so it cannot
    replace it. The text has a fixed length and is written over the old value
    before anything is cut, so a reader never sees an empty or partial value. A
    missing file is created (0644, as the collector writes its own), which only an
    account that may write control/ can do; any other account gets the OSError."""
    data = str(int(time.time())).encode()
    try:
        fd = os.open(path, os.O_WRONLY)
    except FileNotFoundError:
        atomic_write(path, data.decode())
        return
    try:
        os.pwrite(fd, data, 0)
        os.ftruncate(fd, len(data))
    finally:
        os.close(fd)


# ------------------------------------------------------------------ mode file
class ModeError(Exception):
    """A mode change that was refused; the message says why (shown to the operator)."""


def validate_mode(raw):
    """Strict contract check (the same fields the guard insists on). Returns the
    parsed dict or raises ValueError."""
    if not isinstance(raw, dict):
        raise ValueError("mode file is not a JSON object")
    if raw.get("mode") not in MODES:
        raise ValueError("mode field is not one of %s" % (MODES,))
    if not isinstance(raw.get("shadow"), bool) or not isinstance(raw.get("paused"), bool):
        raise ValueError("shadow and paused must be booleans")
    if "demoted" not in raw:
        raise ValueError("demoted field is missing")
    if not (raw.get("demoted") is None or isinstance(raw.get("demoted"), dict)):
        raise ValueError("demoted must be null or an object")
    return raw


# Test fixture only. No program path falls back to this: a missing or not-strict
# mode file is never replaced by a permissive one.
DEFAULT_MODE = {"mode": "active", "shadow": False, "paused": False, "demoted": None,
                "updated_by": "bootstrap", "updated_at": "1970-01-01T00:00:00Z"}


def read_mode(paths):
    """Read control/mode.json strictly; raise OSError/ValueError when unreadable or
    malformed (the launcher refuses to start a run then; the guard fails closed too)."""
    with open(paths.mode) as fh:
        raw = json.load(fh)
    return validate_mode(raw)


class _ModeLock:
    """Exclusive flock on the collector's lock file, held across read-modify-write."""

    def __init__(self, paths):
        self.path = paths.mode_lock
        self.fd = -1

    def __enter__(self):
        os.makedirs(os.path.dirname(self.path), exist_ok=True)
        self.fd = os.open(self.path, os.O_RDWR | os.O_CREAT, 0o644)
        fcntl.flock(self.fd, fcntl.LOCK_EX)        # waits while the collector writes
        return self

    def __exit__(self, *exc):
        os.close(self.fd)


def _failsafe_paused(paths, now):
    """What pause writes when the mode file cannot be trusted: keep every field that
    is valid, replace the rest with the most restrictive value. Never active, never
    shadow false, never a cleared demotion."""
    raw = read_json(paths.mode, None)
    raw = dict(raw) if isinstance(raw, dict) else {}
    if raw.get("mode") not in MODES:
        raw["mode"] = "read-only"
    if not isinstance(raw.get("shadow"), bool):
        raw["shadow"] = True
    if not isinstance(raw.get("demoted"), dict):
        raw["demoted"] = {"reason": "mode-file-unreadable", "at": now,
                          "prior_mode": "read-only",
                          "detail": "pause found control/mode.json missing or not "
                                    "strict and wrote the fail-safe"}
    return raw


def set_pause(paths, updated_by, sent_epoch=None):
    """Pause always lands. On a missing or not-strict file it writes a fail-safe
    paused state. ``paused_at`` is when the newest pause command was given (the
    message's send time for the listener, now for steward-ctl): it is what a queued
    resume is measured against. Returns (mode dict, failsafe_written)."""
    with _ModeLock(paths):
        now = now_iso()
        try:
            raw = dict(read_mode(paths))
            failsafe = False
        except (OSError, ValueError):
            raw = _failsafe_paused(paths, now)
            failsafe = True
        given = now
        if sent_epoch:
            given = min(now, datetime.fromtimestamp(float(sent_epoch), timezone.utc)
                        .strftime("%Y-%m-%dT%H:%M:%SZ"))
        earlier = raw.get("paused_at") if raw.get("paused") is True else None
        raw["paused_at"] = max(given, earlier) if parse_iso(earlier) is not None else given
        raw["paused"] = True
        validate_mode(raw)
        raw["updated_by"] = updated_by
        raw["updated_at"] = now
        atomic_write(paths.mode, json.dumps(raw))
        return raw, failsafe


def _strict_or_refuse(paths, what):
    try:
        return dict(read_mode(paths))
    except (OSError, ValueError) as exc:
        reason = (exc.strerror or "unreadable") if isinstance(exc, OSError) else str(exc)
        raise ModeError("%s not applied: control/mode.json is missing or malformed (%s); "
                        "the steward stays stopped until that file is repaired"
                        % (what, reason)) from None


def _stale(sent_epoch, mark_iso):
    """True when a command sent at sent_epoch is older than the state it would undo."""
    if sent_epoch is None:
        return False
    mark = parse_iso(mark_iso)
    return mark is not None and float(sent_epoch) < mark


def clear_pause(paths, updated_by, sent_epoch=None):
    """Resume. Refuses (ModeError) on an unreadable file, and refuses a command that
    was sent before the pause it would lift (an old queued 'steward resume').
    sent_epoch None = given right now (steward-ctl)."""
    with _ModeLock(paths):
        raw = _strict_or_refuse(paths, "resume")
        mark = raw.get("paused_at") or raw.get("updated_at")
        if raw["paused"] and _stale(sent_epoch, mark):
            raise ModeError("resume not applied: that message was sent before the pause "
                            "of %s. Send it again if you still want to resume." % mark)
        raw["paused"] = False
        raw.pop("paused_at", None)
        raw["updated_by"] = updated_by
        raw["updated_at"] = now_iso()
        atomic_write(paths.mode, json.dumps(raw))
        return raw


def promote(paths, updated_by, sent_epoch=None):
    """Lift a demotion the way the collector lifts its own: mode goes back to the
    demotion record's prior_mode. The pause flag is left alone. Returns
    (mode dict, True when a demotion was lifted)."""
    with _ModeLock(paths):
        raw = _strict_or_refuse(paths, "promote")
        demoted = raw.get("demoted")
        if not isinstance(demoted, dict):
            return raw, False
        if _stale(sent_epoch, demoted.get("at")):
            raise ModeError("promote not applied: that message was sent before the "
                            "demotion of %s. Send it again if you still want to promote."
                            % demoted.get("at"))
        if demoted.get("prior_mode") in MODES:
            raw["mode"] = demoted["prior_mode"]
        raw["demoted"] = None
        raw["updated_by"] = updated_by
        raw["updated_at"] = now_iso()
        atomic_write(paths.mode, json.dumps(raw))
        return raw, True


def describe_mode(raw):
    """One honest clause about what the mode file now says."""
    bits = ["mode %s" % raw.get("mode")]
    if raw.get("shadow"):
        bits.append("shadow")
    if raw.get("paused"):
        bits.append("paused")
    if isinstance(raw.get("demoted"), dict):
        bits.append("demoted (%s)" % raw["demoted"].get("reason", "?"))
    return ", ".join(bits)


# ------------------------------------------------------------------ telegram
class TgError(Exception):
    """A failed Bot API call. ``code`` is the HTTP status (or the API's error_code)
    when the server answered, else None (no answer)."""

    def __init__(self, message, code=None):
        super().__init__(message)
        self.code = code

    @property
    def rejected(self):
        """True when the server refused THIS message (HTTP 400: too long, cannot be
        parsed). Everything else (401/403/404 bot or chat trouble, 429, 5xx, no
        answer) is trouble with sending as such and is retried."""
        return self.code == 400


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
        raise TgError("telegram %s: HTTP %s" % (method, exc.code), code=exc.code) from None
    except Exception:
        raise TgError("telegram %s: transport error" % method) from None
    try:
        parsed = json.loads(body)
    except ValueError:
        raise TgError("telegram %s: non-JSON response" % method) from None
    if not parsed.get("ok"):
        code = parsed.get("error_code")
        raise TgError("telegram %s: rejected (%s)" % (method, parsed.get("description", "?")),
                      code=code if isinstance(code, int) else None)
    return parsed.get("result")


def shell_split(raw):
    return shlex.split(raw) if raw else []
