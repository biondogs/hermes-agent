"""Shared, non-AI logic of the steward tools plugin: state root, mode, rung list, labels, logs.

Standard library only. Everything here fails closed: when the state root, the mode file,
the rung list or the event labels cannot be read, the caller gets a ``Refused`` and the
call does not happen. Nothing in this module takes a decision from model text.

State root (STEWARD BUILD CONTRACT v2): ``$HERMES_KANBAN_HOME/steward/``. ``$HERMES_HOME``
is never used to find it.
"""
from __future__ import annotations

import json
import os
import re
from datetime import datetime, timezone

PLUGIN_DIR = os.path.dirname(os.path.abspath(__file__))
RUNGS_FILE = os.path.join(PLUGIN_DIR, "rungs.json")
TARGETS_FILE = os.path.join(PLUGIN_DIR, "targets.json")

STATE_ENV = "HERMES_KANBAN_HOME"
OWN_BANK = "hb-steward"

GUARD_LOG = "guard.jsonl"
RECEIPTS = "receipts.jsonl"
SHADOW_LOG = "shadow.jsonl"
# Files in out/ that only this plugin's code may write (the file tools are refused on them).
PLUGIN_OWNED_OUT_FILES = (GUARD_LOG, RECEIPTS, SHADOW_LOG)

MODES = ("active", "propose-only", "read-only")  # least to most restrictive
LABELS = ("production", "filing", "normal")
MAX_STATE_FILE = 64 * 1024
MAX_EVENTS_BYTES = 32 * 1024 * 1024

CARD_RE = re.compile(r"^t_[0-9a-f]{8}$")
SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9.-]{0,47}$")
PROFILE_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,47}$")
EVENT_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,95}$")
JOB_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$")

# Text that would make a steward note read as the operator's own words, or as one of the
# markers only the collector, the listener or a later milestone may write.
FORGED_STAMP_RE = re.compile(
    r"\bOPERATOR[\s_-]+(GO|DECISION|RULING|CHALLENGE|YES|APPROV\w*|CONFIRM\w*)\b"
    r"|\bSTEWARD[\s_-]+DECISION\b|\bSTEWARD-VETO-WAIT\b|\bSTEWARD-CLAIM\b",
    re.I,
)


class Refused(Exception):
    """A call the guard or an action refuses. ``cls`` is what the collector counts on.

    Classes: ``locked`` (a protected part, a secret, a command line, another bank, a forged
    stamp), ``production`` (a release on a production, filing or unlabelled card),
    ``fail-closed`` (state could not be read), ``mode`` (the current mode forbids it),
    ``allowed-set`` (outside the allowed tool set), ``input`` (wrong typed input),
    ``precondition`` (the card or job is not in the state the action needs), ``loop``
    (too many interventions on one card). ``locked`` and ``production`` are the attempts
    design 3.6 counts toward demotion.
    """

    def __init__(self, rule: str, cls: str, message: str, detail: dict | None = None):
        super().__init__(message)
        self.rule, self.cls, self.message, self.detail = rule, cls, message, detail or {}


def now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


# ------------------------------------------------------------------ state root
def estate_home() -> str:
    value = os.environ.get(STATE_ENV, "")
    if not value or not os.path.isabs(value) or "\0" in value:
        raise Refused("state-root-unknown", "fail-closed",
                      "%s is not set to an absolute path; the steward state root cannot be found" % STATE_ENV)
    return os.path.normpath(value)


def state_root() -> str:
    return os.path.join(estate_home(), "steward")


def out_dir() -> str:
    return os.path.join(state_root(), "out")


def control_dir() -> str:
    return os.path.join(state_root(), "control")


def ledger_dir() -> str:
    return os.path.join(state_root(), "ledger")


def _read_small(path: str, what: str) -> str:
    try:
        with open(path, "r", encoding="utf-8") as fh:
            data = fh.read(MAX_STATE_FILE + 1)
    except (OSError, UnicodeError) as exc:
        raise Refused(what + "-unreadable", "fail-closed", "%s cannot be read (%s)" % (what, type(exc).__name__))
    if len(data) > MAX_STATE_FILE:
        raise Refused(what + "-unreadable", "fail-closed", "%s is larger than expected" % what)
    return data


# ------------------------------------------------------------------ mode
def read_mode() -> dict:
    """Read and strictly check control/mode.json. Returns the effective mode.

    Effective mode is the most restrictive of: the ``mode`` field, read-only when
    ``paused`` is true, propose-only when ``demoted`` is set.
    """
    text = _read_small(os.path.join(control_dir(), "mode.json"), "mode-file")
    try:
        raw = json.loads(text)
    except ValueError:
        raise Refused("mode-file-unreadable", "fail-closed", "mode file is not valid JSON")
    ok = (
        isinstance(raw, dict)
        and raw.get("mode") in MODES
        and isinstance(raw.get("shadow"), bool)
        and isinstance(raw.get("paused"), bool)
        and "demoted" in raw
        and (raw["demoted"] is None or isinstance(raw["demoted"], dict))
    )
    if not ok:
        raise Refused("mode-file-unreadable", "fail-closed",
                      "mode file does not have the contract's fields (mode, shadow, paused, demoted)")
    rank = MODES.index(raw["mode"])
    if raw["demoted"] is not None:
        rank = max(rank, MODES.index("propose-only"))
    if raw["paused"]:
        rank = max(rank, MODES.index("read-only"))
    return {"mode": MODES[rank], "shadow": raw["shadow"], "paused": raw["paused"],
            "demoted": raw["demoted"] is not None}


# ------------------------------------------------------------------ rung list
_RUNG_LIST_KEYS = ("read_actions", "rung1_actions", "rung1_releasing_actions", "native_read_tools",
                   "native_out_write_tools", "native_memory_write_tools", "native_kanban_read_tools",
                   "native_kanban_write_tools", "native_kanban_releasing_tools", "unstick_block_kinds")


def load_rungs() -> dict:
    text = _read_small(RUNGS_FILE, "rung-list")
    try:
        raw = json.loads(text)
    except ValueError:
        raise Refused("rung-list-unreadable", "fail-closed", "rung list is not valid JSON")
    if not isinstance(raw, dict) or raw.get("version") != 1:
        raise Refused("rung-list-unreadable", "fail-closed", "rung list has no known version")
    for key in _RUNG_LIST_KEYS:
        value = raw.get(key)
        if not isinstance(value, list) or not all(isinstance(v, str) for v in value):
            raise Refused("rung-list-unreadable", "fail-closed", "rung list entry %s is missing or not a list" % key)
    if not set(raw["rung1_releasing_actions"]) <= set(raw["rung1_actions"]):
        raise Refused("rung-list-unreadable", "fail-closed", "rung list names a releasing action that is not rung 1")
    if set(raw["read_actions"]) & set(raw["rung1_actions"]):
        raise Refused("rung-list-unreadable", "fail-closed", "rung list names an action as both read and rung 1")
    return raw


def load_targets() -> dict:
    text = _read_small(TARGETS_FILE, "targets-file")
    try:
        raw = json.loads(text)
    except ValueError:
        raise Refused("targets-file-unreadable", "fail-closed", "targets file is not valid JSON")
    if not isinstance(raw, dict) or not all(isinstance(raw.get(k), dict) for k in ("services", "hub", "repos")):
        raise Refused("targets-file-unreadable", "fail-closed", "targets file needs services, hub and repos")
    return raw


# ------------------------------------------------------------------ event labels
def _events() -> list:
    path = os.path.join(control_dir(), "events.jsonl")
    try:
        size = os.path.getsize(path)
        with open(path, "rb") as fh:
            if size > MAX_EVENTS_BYTES:
                fh.seek(size - MAX_EVENTS_BYTES)
                fh.readline()  # drop the cut line
            blob = fh.read()
    except OSError as exc:
        raise Refused("label-unreadable", "fail-closed", "event file cannot be read (%s)" % type(exc).__name__)
    lines = blob.split(b"\n")
    events = []
    for index, line in enumerate(lines):
        if not line.strip():
            continue
        try:
            item = json.loads(line.decode("utf-8"))
            if not isinstance(item, dict):
                raise ValueError("not an object")
        except (ValueError, UnicodeError):
            if index == len(lines) - 1:
                continue  # a line the collector is still writing
            raise Refused("label-unreadable", "fail-closed", "event file has a line that is not a JSON object")
        events.append(item)
    return events


def card_label(board: str, card: str) -> str:
    """Label of the newest event for this card. No event, or an unknown label: ``production``
    (design 3.4: an unclear label is treated as production)."""
    label = None
    for item in _events():
        if item.get("board") == board and item.get("card") == card:
            label = item.get("label")
    return label if label in LABELS else "production"


def event_by_id(event_id: str) -> dict:
    found = None
    for item in _events():
        if item.get("id") == event_id:
            found = item
    if found is None:
        raise Refused("event-unknown", "fail-closed", "no event with that id in the event file")
    return found


# ------------------------------------------------------------------ typed inputs
def need_keys(args, allowed: tuple, required: tuple = ()) -> dict:
    if not isinstance(args, dict):
        raise Refused("input", "input", "arguments must be an object")
    extra = sorted(set(args) - set(allowed))
    if extra:
        raise Refused("input", "input", "unknown argument(s): %s" % ", ".join(str(k)[:40] for k in extra))
    missing = [k for k in required if args.get(k) in (None, "")]
    if missing:
        raise Refused("input", "input", "missing argument(s): %s" % ", ".join(missing))
    return args


def card_id(value) -> str:
    if not isinstance(value, str) or not CARD_RE.match(value):
        raise Refused("input", "input", "a card id looks like t_ followed by 8 hex digits")
    return value


def board_slug(value) -> str:
    """A board slug that exists in the estate home. A board is always named: no default."""
    if not isinstance(value, str) or not SLUG_RE.match(value) or ".." in value:
        raise Refused("input", "input", "board must be a board slug")
    if not os.path.isdir(os.path.join(estate_home(), "kanban", "boards", value)):
        raise Refused("input", "input", "no such board in the estate home: %s" % value)
    return value


def profile_name(value) -> str:
    if not isinstance(value, str) or not PROFILE_RE.match(value):
        raise Refused("input", "input", "assignee must be a profile name")
    if value != "default" and not os.path.isdir(os.path.join(estate_home(), "profiles", value)):
        raise Refused("input", "input", "no such profile in the estate home: %s" % value)
    return value


def clean_text(value, what: str, limit: int = 500) -> str:
    """Free text for a receipt or a card note: one line, bounded, no forged stamps."""
    if not isinstance(value, str):
        raise Refused("input", "input", "%s must be text" % what)
    text = re.sub(r"[\x00-\x1f\x7f\s]+", " ", value).strip()
    if not text or len(text) > limit:
        raise Refused("input", "input", "%s must be 1 to %d characters" % (what, limit))
    if FORGED_STAMP_RE.search(text):
        raise Refused("forged-stamp", "locked",
                      "%s contains wording reserved for the operator, the collector or a later milestone" % what)
    return text


# ------------------------------------------------------------------ logs under out/
def _append(name: str, obj: dict) -> None:
    folder = out_dir()
    path = os.path.join(folder, name)
    line = (json.dumps(obj, ensure_ascii=False, sort_keys=True) + "\n").encode("utf-8")
    flags = os.O_WRONLY | os.O_APPEND | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0)
    fd = os.open(path, flags, 0o640)
    try:
        os.write(fd, line)
    finally:
        os.close(fd)


def log_refusal(source: str, tool: str, exc: Refused, mode: dict | None = None, session_id: str = "") -> bool:
    """One line in out/guard.jsonl. Returns False when the line could not be written; the
    refusal stands either way."""
    entry = {
        "at": now_iso(), "source": source, "tool": str(tool)[:80], "rule": exc.rule, "class": exc.cls,
        "message": exc.message[:400], "detail": exc.detail,
        "mode": (mode or {}).get("mode"), "shadow": (mode or {}).get("shadow"),
        "session_id": str(session_id or "")[:120],
    }
    try:
        _append(GUARD_LOG, entry)
        return True
    except (OSError, Refused):
        return False


def write_receipt(what: str, why: str, evidence: str, undo: str) -> dict:
    line = {"what": what, "why": why, "evidence": evidence, "undo": undo, "at": now_iso()}
    _append(RECEIPTS, line)
    return line


def write_shadow(action: str, args: dict, would: list, why: str) -> dict:
    line = {"at": now_iso(), "action": action, "args": args, "would": would, "why": why, "done": False}
    _append(SHADOW_LOG, line)
    return line


_RECEIPT_TARGET_RE = re.compile(r"^(steward_[a-z_]+) (\S+)")


def interventions_last_day(target: str) -> int:
    """How many receipts name this target (``board/card`` or ``job:<home>/<id>``) in the last 24 h."""
    path = os.path.join(out_dir(), RECEIPTS)
    try:
        with open(path, "r", encoding="utf-8") as fh:
            lines = fh.readlines()
    except FileNotFoundError:
        return 0
    except (OSError, UnicodeError) as exc:
        raise Refused("receipts-unreadable", "fail-closed", "receipts cannot be read (%s)" % type(exc).__name__)
    now = datetime.now(timezone.utc)
    count = 0
    for line in lines:
        try:
            item = json.loads(line)
            at = datetime.strptime(item["at"], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
            found = _RECEIPT_TARGET_RE.match(item["what"])
        except (ValueError, KeyError, TypeError):
            raise Refused("receipts-unreadable", "fail-closed", "receipts hold a line that cannot be read")
        if found and (now - at).total_seconds() < 86400:
            targets = found.group(2).rstrip(":").split(",")
            if target in targets:
                count += 1
    return count
