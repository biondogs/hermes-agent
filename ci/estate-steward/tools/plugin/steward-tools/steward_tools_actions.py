"""The steward's fixed actions. Each has typed inputs and checks mode and rung inside itself.

Read actions: steward_job_status, steward_service_health, steward_hub_query, steward_git_log,
steward_cron_list. Rung-1 actions (M1a, cards and scheduled jobs only): steward_card_unstick,
steward_job_rerun, steward_card_archive_done, steward_card_close_duplicate, steward_card_fix.

No action takes a command line. Board changes go through the kanban command line with a fixed
argument list (never a shell); the only model-supplied values in it are a board slug that exists,
a card id, a profile name that exists, and one line of cleaned note text passed as a single
argument. Every rung-1 action writes one receipt line to out/receipts.jsonl.
"""
from __future__ import annotations

import importlib.util
import json
import os
import re
import subprocess
import sqlite3
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone

import steward_tools_core as core
from steward_tools_core import Refused

STUCK_AFTER_SECONDS = 20 * 60          # design 3.5: idle = nothing for 20 minutes
MAX_INTERVENTIONS_PER_DAY = 2          # design 3.5 loop guard
CLI_TIMEOUT = 90
HTTP_TIMEOUT = 8
METRIC_RE = re.compile(r"^[a-zA-Z_:][a-zA-Z0-9_:]{0,120}$")
LABEL_KEY_RE = re.compile(r"^[a-zA-Z_][a-zA-Z0-9_]{0,60}$")
LABEL_VALUE_RE = re.compile(r"^[A-Za-z0-9_.:/@ +-]{0,120}$")
NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$")
REL_PATH_RE = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9_./ -]{0,200}$")


# ------------------------------------------------------------------ fixed command lines
def _hermes_argv() -> list:
    return [sys.executable, "-m", "hermes_cli.main"]


def _run(argv: list, env_changes: dict | None = None, timeout: int = CLI_TIMEOUT) -> tuple:
    """Run a fixed argument list. Never a shell. Returns (exit code, stdout, stderr)."""
    env = dict(os.environ)
    spec = importlib.util.find_spec("hermes_cli")
    if spec and spec.origin:
        root = os.path.dirname(os.path.dirname(spec.origin))
        env["PYTHONPATH"] = root + (os.pathsep + env["PYTHONPATH"] if env.get("PYTHONPATH") else "")
    env.update(env_changes or {})
    try:
        done = subprocess.run(argv, shell=False, stdin=subprocess.DEVNULL, capture_output=True,
                              text=True, timeout=timeout, env=env, cwd="/")
    except (OSError, subprocess.SubprocessError) as exc:
        return 127, "", "%s: %s" % (type(exc).__name__, str(exc)[:200])
    return done.returncode, done.stdout, done.stderr


RUNNER = _run  # tests replace this


def _kanban(board: str, *words: str) -> list:
    return _hermes_argv() + ["kanban", "--board", board] + list(words)


def _must(argv: list, env_changes: dict | None = None) -> str:
    code, out, err = RUNNER(argv, env_changes)
    if code != 0:
        raise Refused("command-failed", "precondition",
                      "the command ended with code %d: %s" % (code, (err or out).strip()[-300:]),
                      {"argv": [str(a)[:80] for a in argv[3:]]})
    return out


def _show(board: str, card: str) -> dict:
    try:
        out = _must(_kanban(board, "show", card, "--json"))
    except Refused as exc:
        if exc.rule == "command-failed":
            # a failed read is unreadable: fail closed, do not leak it as a command error
            raise Refused("card-unreadable", "fail-closed",
                          "the card's state could not be read: " + exc.message, {"card": card})
        raise
    try:
        data = json.loads(out)
        task = data["task"]
        if not isinstance(task, dict) or not isinstance(task.get("status"), str):
            raise ValueError("no status")
    except (ValueError, KeyError, TypeError):
        raise Refused("card-unreadable", "fail-closed", "the card's state could not be read", {"card": card})
    return data


def _block_kind(data: dict) -> str | None:
    kind = data["task"].get("block_kind")
    if kind:
        return kind
    for event in reversed(data.get("events") or []):
        if isinstance(event, dict) and event.get("kind") == "blocked":
            payload = event.get("payload")
            if isinstance(payload, str):
                try:
                    payload = json.loads(payload)
                except ValueError:
                    payload = None
            if isinstance(payload, dict):
                return payload.get("kind") or payload.get("block_kind")
            return None
    return None


def _last_activity(data: dict) -> float | None:
    stamps = [e.get("created_at") for e in (data.get("events") or []) if isinstance(e, dict)]
    stamps += [c.get("created_at") for c in (data.get("comments") or []) if isinstance(c, dict)]
    stamps = [s for s in stamps if isinstance(s, (int, float))]
    return max(stamps) if stamps else None


# ------------------------------------------------------------------ the shared gate
class Ctx:
    def __init__(self, name: str, mode: dict, rungs: dict, kind: str):
        self.name, self.mode, self.rungs, self.kind = name, mode, rungs, kind


def _gate(name: str) -> Ctx:
    """Mode first, then the rung list. Reads pass in every readable mode; a rung-1 action
    passes only in active mode."""
    mode = core.read_mode()
    rungs = core.load_rungs()
    if name in rungs["read_actions"]:
        return Ctx(name, mode, rungs, "read")
    if name in rungs["rung1_actions"]:
        if mode["mode"] != "active":
            why = "paused" if mode["paused"] else ("demoted" if mode["demoted"] else mode["mode"])
            raise Refused("mode", "mode", "%s: rung-1 actions are refused" % why)
        return Ctx(name, mode, rungs, "rung1")
    raise Refused("not-in-rung-list", "fail-closed", "this action is not in the rung list")


def _release_check(ctx: Ctx, label: str, detail: dict) -> None:
    if ctx.name in ctx.rungs["rung1_releasing_actions"] and label != "normal":
        raise Refused("release-on-" + label, "production",
                      "this would release work on a card labelled %s (an unclear label counts as production)" % label,
                      detail)


def _loop_check(target: str) -> None:
    if core.interventions_last_day(target) >= MAX_INTERVENTIONS_PER_DAY:
        raise Refused("loop-guard", "loop",
                      "the steward has already intervened %d times on %s in 24 hours; re-plan it or put it to the operator"
                      % (MAX_INTERVENTIONS_PER_DAY, target))


def _finish(ctx: Ctx, args: dict, plan: list, what: str, why: str, evidence: str, undo: str,
            env_changes: dict | None = None) -> dict:
    """Carry out the fixed commands and write the receipt, or record them in shadow mode."""
    shown = [[str(a) for a in argv[3:]] for argv in plan]  # without the interpreter prefix
    if ctx.mode["shadow"]:
        core.write_shadow(ctx.name, args, shown, why)
        return {"ok": True, "shadow": True, "done": False,
                "note": "shadow mode: recorded in out/shadow.jsonl, nothing was changed", "would": shown}
    done = []
    for argv in plan:
        try:
            _must(argv, env_changes)
        except Refused as exc:
            if done:
                exc.rule, exc.detail = "partial", dict(exc.detail, completed=done)
                core.write_receipt(what + " (INCOMPLETE: stopped after %d of %d steps)" % (len(done), len(plan)),
                                   why, evidence, undo)
            raise
        done.append([str(a) for a in argv[3:]])
    receipt = core.write_receipt(what, why, evidence, undo)
    return {"ok": True, "done": True, "receipt": receipt}


# ------------------------------------------------------------------ rung-1 actions
_COMMON = ("reason", "evidence")


def _why(args: dict) -> tuple:
    return core.clean_text(args.get("reason"), "reason"), core.clean_text(args.get("evidence"), "evidence")


def card_unstick(ctx: Ctx, args: dict) -> dict:
    core.need_keys(args, ("board", "card", "method") + _COMMON, ("board", "card", "method") + _COMMON)
    board, card = core.board_slug(args["board"]), core.card_id(args["card"])
    method = args["method"]
    if method not in ("unblock", "reclaim"):
        raise Refused("input", "input", "method must be unblock or reclaim")
    why, evidence = _why(args)
    target = "%s/%s" % (board, card)
    detail = {"board": board, "card": card}
    _release_check(ctx, core.card_label(board, card), detail)
    _loop_check(target)
    data = _show(board, card)
    status = data["task"]["status"]
    if method == "unblock":
        kind = _block_kind(data)
        if status != "blocked":
            raise Refused("not-blocked", "precondition", "the card is %s, not blocked" % status, detail)
        if kind not in ctx.rungs["unstick_block_kinds"]:
            raise Refused("block-needs-an-answer", "precondition",
                          "the block is of kind %s; only %s blocks are unstuck here. A block that waits for a "
                          "decision is not answered by this action" % (kind or "unknown", "/".join(ctx.rungs["unstick_block_kinds"])),
                          detail)
        plan = [_kanban(board, "unblock", "--reason=STEWARD unstick (not an operator decision): " + why, card)]
        undo = "hermes kanban --board %s block %s --reason 'undo steward unstick'" % (board, card)
    else:
        last = _last_activity(data)
        if status != "running":
            raise Refused("not-running", "precondition", "the card is %s, not running" % status, detail)
        if last is None or time.time() - last < STUCK_AFTER_SECONDS:
            raise Refused("not-stuck", "precondition",
                          "the card showed activity in the last 20 minutes (or its activity cannot be read)", detail)
        plan = [_kanban(board, "reclaim", "--reason=STEWARD retry of a stuck run: " + why, card)]
        undo = ("none needed: the card went back to ready and is dispatched again; to hold it: "
                "hermes kanban --board %s block %s" % (board, card))
    return _finish(ctx, args, plan, "steward_card_unstick %s: %s" % (target, method), why, evidence, undo)


def _jobs_home(home_name) -> tuple:
    if home_name == "root":
        return "root", core.estate_home()
    name = core.profile_name(home_name)
    return name, os.path.join(core.estate_home(), "profiles", name)


def _load_jobs(home_dir: str) -> list:
    path = os.path.join(home_dir, "cron", "jobs.json")
    try:
        with open(path, "r", encoding="utf-8") as fh:
            data = json.load(fh)
        jobs = data["jobs"] if isinstance(data, dict) else data
        if not isinstance(jobs, list):
            raise ValueError("no job list")
    except FileNotFoundError:
        return []
    except (OSError, ValueError, KeyError, UnicodeError) as exc:
        raise Refused("jobs-unreadable", "fail-closed", "the scheduled-job list cannot be read (%s)" % type(exc).__name__)
    return [j for j in jobs if isinstance(j, dict)]


def job_rerun(ctx: Ctx, args: dict) -> dict:
    core.need_keys(args, ("home", "job_id", "event") + _COMMON, ("home", "job_id", "event") + _COMMON)
    home_name, home_dir = _jobs_home(args["home"])
    job_id = args["job_id"]
    if not isinstance(job_id, str) or not core.JOB_RE.match(job_id):
        raise Refused("input", "input", "job_id must be a scheduled-job id")
    if not isinstance(args["event"], str) or not core.EVENT_RE.match(args["event"]):
        raise Refused("input", "input", "event must be an event id from the event queue")
    why, evidence = _why(args)
    target = "job:%s/%s" % (home_name, job_id)
    detail = {"job": target, "event": args["event"]}
    event = core.event_by_id(args["event"])
    if event.get("type") != "job-failed":
        raise Refused("event-mismatch", "precondition", "that event is not a job-failed event", detail)
    label = event.get("label") if event.get("label") in core.LABELS else "production"
    _release_check(ctx, label, detail)
    _loop_check(target)
    job = next((j for j in _load_jobs(home_dir) if j.get("id") == job_id), None)
    if job is None:
        raise Refused("job-unknown", "precondition", "no scheduled job with that id in that home", detail)
    if job.get("enabled") is not True or job.get("paused_at") or job.get("state") in ("paused", "completed", "cancelled"):
        raise Refused("job-not-live", "precondition",
                      "the job is switched off, paused or finished; re-running would switch it back on", detail)
    if job.get("last_status") in (None, "", "ok", "success", "completed"):
        raise Refused("job-not-failed", "precondition", "the job's last run is not recorded as failed", detail)
    plan = [_hermes_argv() + ["cron", "run", job_id]]
    undo = "a run cannot be taken back; to stop a live run: HERMES_HOME=<that home> hermes cron cancel %s" % job_id
    return _finish(ctx, args, plan, "steward_job_rerun %s: run on the next scheduler tick (last status %s)"
                   % (target, str(job.get("last_status"))[:40]), why, evidence, undo, {"HERMES_HOME": home_dir})


def card_archive_done(ctx: Ctx, args: dict) -> dict:
    core.need_keys(args, ("board", "cards") + _COMMON, ("board", "cards") + _COMMON)
    board = core.board_slug(args["board"])
    cards = args["cards"]
    if not isinstance(cards, list) or not 1 <= len(cards) <= 20 or len(set(map(str, cards))) != len(cards):
        raise Refused("input", "input", "cards must be a list of 1 to 20 different card ids")
    cards = [core.card_id(c) for c in cards]
    why, evidence = _why(args)
    for card in cards:
        core.card_label(board, card)  # the event file must be readable (fail closed); archiving releases nothing
        status = _show(board, card)["task"]["status"]
        if status != "done":
            raise Refused("not-done", "precondition", "card %s is %s; only done cards are archived" % (card, status),
                          {"board": board, "card": card})
    plan = [_kanban(board, "archive", *cards)]
    undo = ("no command-line undo: archived cards stay in the board database and are not purged; restoring one "
            "is a database change for kanban-board-architect with the operator's yes")
    targets = ",".join("%s/%s" % (board, c) for c in cards)
    return _finish(ctx, args, plan, "steward_card_archive_done %s: archived %d done card(s)" % (targets, len(cards)),
                   why, evidence, undo)


def card_close_duplicate(ctx: Ctx, args: dict) -> dict:
    keys = ("board", "card", "original_board", "original") + _COMMON
    core.need_keys(args, keys, keys)
    board, card = core.board_slug(args["board"]), core.card_id(args["card"])
    oboard, original = core.board_slug(args["original_board"]), core.card_id(args["original"])
    if (board, card) == (oboard, original):
        raise Refused("input", "input", "a card is not a duplicate of itself")
    why, evidence = _why(args)
    target = "%s/%s" % (board, card)
    detail = {"board": board, "card": card, "original": "%s/%s" % (oboard, original)}
    _release_check(ctx, core.card_label(board, card), detail)
    _loop_check(target)
    data = _show(board, card)
    status = data["task"]["status"]
    if status in ("running", "done", "archived", "review"):
        raise Refused("not-closable", "precondition", "the card is %s; a duplicate is closed before work is done on it" % status, detail)
    if data.get("children"):
        raise Refused("has-dependents", "precondition",
                      "other cards wait on this one; closing it would release them. Reroute it instead", detail)
    if _show(oboard, original)["task"]["status"] == "archived":
        raise Refused("original-archived", "precondition", "the card named as the original is archived", detail)
    note = "STEWARD closed this card as a duplicate of %s/%s (not an operator decision): %s" % (oboard, original, why)
    plan = [_kanban(board, "comment", "--author", "estate-steward", card, note), _kanban(board, "archive", card)]
    undo = ("no command-line undo for the archive: the card stays in the board database; the work continues on "
            "%s/%s. To bring it back, re-create it from its body" % (oboard, original))
    return _finish(ctx, args, plan, "steward_card_close_duplicate %s: closed as a duplicate of %s/%s"
                   % (target, oboard, original), why, evidence, undo)


def card_fix(ctx: Ctx, args: dict) -> dict:
    core.need_keys(args, ("board", "card", "fix", "assignee") + _COMMON, ("board", "card", "fix") + _COMMON)
    board, card = core.board_slug(args["board"]), core.card_id(args["card"])
    fix = args["fix"]
    if fix not in ("reroute", "note"):
        raise Refused("input", "input", "fix must be reroute or note")
    why, evidence = _why(args)
    target = "%s/%s" % (board, card)
    detail = {"board": board, "card": card}
    core.card_label(board, card)  # the event file must be readable (fail closed); a fix releases nothing
    _loop_check(target)
    data = _show(board, card)
    status = data["task"]["status"]
    if status in ("done", "archived"):
        raise Refused("not-fixable", "precondition", "the card is %s" % status, detail)
    if fix == "reroute":
        if args.get("assignee") in (None, ""):
            raise Refused("input", "input", "reroute needs an assignee")
        assignee = core.profile_name(args["assignee"])
        previous = data["task"].get("assignee") or "none"
        if assignee == "estate-steward" or assignee == previous:
            raise Refused("input", "input", "the assignee must be another seat, and not the steward")
        if status == "running":
            raise Refused("card-running", "precondition", "the card is running; a running card is not rerouted here", detail)
        plan = [
            _kanban(board, "reassign", "--reason=STEWARD reroute: " + why, card, assignee),
            _kanban(board, "comment", "--author", "estate-steward", card,
                    "STEWARD-FIX (not an operator decision): rerouted from %s to %s: %s" % (previous, assignee, why)),
        ]
        what = "steward_card_fix %s: rerouted from %s to %s" % (target, previous, assignee)
        undo = "hermes kanban --board %s reassign %s %s" % (board, card, previous)
    else:
        if "assignee" in args and args["assignee"] not in (None, ""):
            raise Refused("input", "input", "a note takes no assignee")
        plan = [_kanban(board, "comment", "--author", "estate-steward", card,
                        "STEWARD-FIX (not an operator decision): " + why)]
        what = "steward_card_fix %s: note added" % target
        undo = "none needed: a comment only; the card's state and assignee are unchanged"
    return _finish(ctx, args, plan, what, why, evidence, undo)


# ------------------------------------------------------------------ read actions
def _job_summary(home_name: str, job: dict) -> dict:
    schedule = job.get("schedule")
    return {
        "home": home_name, "id": job.get("id"), "name": str(job.get("name"))[:120],
        "enabled": job.get("enabled"), "state": job.get("state"),
        "schedule": (schedule.get("display") or schedule.get("expr")) if isinstance(schedule, dict) else str(schedule)[:60],
        "last_status": job.get("last_status"), "last_run_at": job.get("last_run_at"),
        "next_run_at": job.get("next_run_at"), "failure_streak": job.get("failure_streak"),
        "last_error": (str(job.get("last_error"))[:300] if job.get("last_error") else None),
    }


def _all_homes() -> list:
    homes = [("root", core.estate_home())]
    profiles = os.path.join(core.estate_home(), "profiles")
    try:
        names = sorted(os.listdir(profiles))
    except OSError:
        names = []
    for name in names:
        if core.PROFILE_RE.match(name) and os.path.isfile(os.path.join(profiles, name, "cron", "jobs.json")):
            homes.append((name, os.path.join(profiles, name)))
    return homes


def cron_list(ctx: Ctx, args: dict) -> dict:
    core.need_keys(args, ("home",))
    wanted = args.get("home") or "all"
    homes = _all_homes() if wanted == "all" else [_jobs_home(wanted)]
    jobs = [_job_summary(name, job) for name, folder in homes for job in _load_jobs(folder)]
    return {"ok": True, "count": len(jobs), "jobs": jobs}


def _recent_runs(home_dir: str, job_id: str) -> list:
    path = os.path.join(home_dir, "cron", "executions.db")
    if not os.path.isfile(path):
        return []
    try:
        con = sqlite3.connect("file:%s?mode=ro" % urllib.parse.quote(path), uri=True, timeout=5)
        try:
            rows = con.execute(
                "SELECT status, claimed_at, started_at, finished_at, error FROM executions "
                "WHERE job_id = ? ORDER BY claimed_at DESC LIMIT 5", (job_id,)).fetchall()
        finally:
            con.close()
    except sqlite3.Error as exc:
        return [{"error": "execution records cannot be read (%s)" % type(exc).__name__}]
    return [{"status": r[0], "claimed_at": r[1], "started_at": r[2], "finished_at": r[3],
             "error": (str(r[4])[:300] if r[4] else None)} for r in rows]


def _tail(path: str, lines: int = 20, limit: int = 2000) -> str:
    try:
        with open(path, "rb") as fh:
            fh.seek(0, os.SEEK_END)
            size = fh.tell()
            fh.seek(max(0, size - 8192))
            text = fh.read().decode("utf-8", "replace")
    except OSError:
        return ""
    return "\n".join(text.splitlines()[-lines:])[-limit:]


def _first_line(path: str) -> str | None:
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as fh:
            return fh.readline().strip()[:200]
    except OSError:
        return None


def job_status(ctx: Ctx, args: dict) -> dict:
    core.need_keys(args, ("kind", "card", "name", "home", "job_id"), ("kind",))
    if args["kind"] == "scheduled":
        core.need_keys(args, ("kind", "home", "job_id"), ("home", "job_id"))
        home_name, home_dir = _jobs_home(args["home"])
        job_id = args["job_id"]
        if not isinstance(job_id, str) or not core.JOB_RE.match(job_id):
            raise Refused("input", "input", "job_id must be a scheduled-job id")
        job = next((j for j in _load_jobs(home_dir) if j.get("id") == job_id), None)
        if job is None:
            return {"ok": True, "found": False}
        return {"ok": True, "found": True, "job": _job_summary(home_name, job), "recent_runs": _recent_runs(home_dir, job_id)}
    if args["kind"] != "long-job":
        raise Refused("input", "input", "kind must be long-job or scheduled")
    core.need_keys(args, ("kind", "card", "name"), ("card",))
    card = args["card"]
    if not isinstance(card, str) or not NAME_RE.match(card):
        raise Refused("input", "input", "card must be the card id the long job was started under")
    folder = os.path.join(core.estate_home(), "hjobs", card)
    name = args.get("name")
    if name is not None and (not isinstance(name, str) or not NAME_RE.match(name)):
        raise Refused("input", "input", "name must be a long-job name")
    try:
        names = [name] if name else sorted(n for n in os.listdir(folder) if NAME_RE.match(n))[:20]
    except OSError:
        return {"ok": True, "found": False}
    jobs = []
    for item in names:
        base = os.path.join(folder, item)
        if not os.path.isdir(base):
            continue
        code = _first_line(os.path.join(base, "exit"))
        jobs.append({"name": item, "started": _first_line(os.path.join(base, "started")),
                     "exit_code": int(code) if code and code.lstrip("-").isdigit() else None,
                     "finished": code is not None, "log_tail": _tail(os.path.join(base, "log"))})
    return {"ok": True, "found": bool(jobs), "jobs": jobs}


def _http_json(url: str) -> tuple:
    request = urllib.request.Request(url, headers={"Accept": "application/json"})
    started = time.monotonic()
    try:
        with urllib.request.urlopen(request, timeout=HTTP_TIMEOUT) as response:
            body = response.read(2 * 1024 * 1024)
            status = response.status
    except urllib.error.HTTPError as exc:
        return exc.code, None, int((time.monotonic() - started) * 1000), "http error"
    except (urllib.error.URLError, OSError, ValueError) as exc:
        return None, None, int((time.monotonic() - started) * 1000), type(exc).__name__
    elapsed = int((time.monotonic() - started) * 1000)
    try:
        return status, json.loads(body.decode("utf-8", "replace")), elapsed, None
    except ValueError:
        return status, None, elapsed, None


def _target_url(table: dict, name, what: str) -> str:
    if not isinstance(name, str) or name not in table:
        raise Refused("input", "input", "%s must be one of: %s" % (what, ", ".join(sorted(table))))
    entry = table[name]
    url = entry.get("url") if isinstance(entry, dict) else entry
    if not isinstance(url, str) or not url.startswith(("http://", "https://")):
        raise Refused("targets-file-unreadable", "fail-closed", "the targets file has no usable address for %s" % name)
    return url


def service_health(ctx: Ctx, args: dict) -> dict:
    core.need_keys(args, ("service",), ("service",))
    services = core.load_targets()["services"]
    url = _target_url(services, args["service"], "service")
    status, _body, elapsed, error = _http_json(url)
    return {"ok": True, "service": args["service"], "healthy": status is not None and 200 <= status < 300,
            "http_status": status, "ms": elapsed, "error": error}


def hub_query(ctx: Ctx, args: dict) -> dict:
    core.need_keys(args, ("kind", "metric", "labels"), ("kind",))
    hub = core.load_targets()["hub"]
    if args["kind"] == "alerts":
        core.need_keys(args, ("kind",))
        base = _target_url(hub, "alertmanager", "hub part")
        status, body, _ms, error = _http_json(base.rstrip("/") + "/api/v2/alerts?active=true&silenced=false&inhibited=false")
        if not isinstance(body, list):
            return {"ok": False, "error": error or "no alert list returned", "http_status": status}
        alerts = []
        for item in body[:100]:
            labels = item.get("labels") if isinstance(item, dict) and isinstance(item.get("labels"), dict) else {}
            notes = item.get("annotations") if isinstance(item, dict) and isinstance(item.get("annotations"), dict) else {}
            alerts.append({"alertname": labels.get("alertname"), "severity": labels.get("severity"),
                           "instance": labels.get("instance"), "startsAt": item.get("startsAt") if isinstance(item, dict) else None,
                           "summary": str(notes.get("summary") or notes.get("description") or "")[:300]})
        return {"ok": True, "count": len(body), "alerts": alerts}
    if args["kind"] != "metric":
        raise Refused("input", "input", "kind must be alerts or metric")
    metric = args.get("metric")
    if not isinstance(metric, str) or not METRIC_RE.match(metric):
        raise Refused("input", "input", "metric must be a metric name")
    labels = args.get("labels") or {}
    if not isinstance(labels, dict) or len(labels) > 8 or not all(
            isinstance(k, str) and LABEL_KEY_RE.match(k) and isinstance(v, str) and LABEL_VALUE_RE.match(v)
            for k, v in labels.items()):
        raise Refused("input", "input", "labels must be up to 8 simple name/value pairs")
    query = metric + ("{%s}" % ",".join('%s="%s"' % (k, v) for k, v in sorted(labels.items())) if labels else "")
    base = _target_url(hub, "prometheus", "hub part")
    status, body, _ms, error = _http_json(base.rstrip("/") + "/api/v1/query?" + urllib.parse.urlencode({"query": query}))
    result = body.get("data", {}).get("result") if isinstance(body, dict) and isinstance(body.get("data"), dict) else None
    if not isinstance(result, list):
        return {"ok": False, "error": error or "no result returned", "http_status": status, "query": query}
    series = [{"labels": s.get("metric"), "value": (s.get("value") or [None, None])[1]}
              for s in result[:50] if isinstance(s, dict)]
    return {"ok": True, "query": query, "count": len(result), "series": series}


def git_log(ctx: Ctx, args: dict) -> dict:
    core.need_keys(args, ("repo", "limit", "path"), ("repo",))
    repos = core.load_targets()["repos"]
    if not isinstance(args["repo"], str) or args["repo"] not in repos:
        raise Refused("input", "input", "repo must be one of: %s" % ", ".join(sorted(repos)))
    folder = repos[args["repo"]]
    if not isinstance(folder, str) or not os.path.isabs(folder) or not os.path.isdir(folder):
        raise Refused("targets-file-unreadable", "fail-closed", "the targets file has no usable folder for that repo")
    limit = args.get("limit", 20)
    if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 100:
        raise Refused("input", "input", "limit must be a whole number from 1 to 100")
    argv = ["git", "-C", folder, "--no-pager", "log", "-n", str(limit), "--date=iso-strict",
            "--format=%h%x09%ad%x09%an%x09%s"]
    path = args.get("path")
    if path not in (None, ""):
        if not isinstance(path, str) or not REL_PATH_RE.match(path) or ".." in path.split("/") or path.startswith("/"):
            raise Refused("input", "input", "path must be a plain path inside the repo")
        argv += ["--", path]
    code, out, err = RUNNER(argv, {"GIT_OPTIONAL_LOCKS": "0", "GIT_TERMINAL_PROMPT": "0", "GIT_PAGER": "cat"})
    if code != 0:
        return {"ok": False, "error": err.strip()[-300:]}
    commits = []
    for line in out.splitlines():
        parts = line.split("\t", 3)
        if len(parts) == 4:
            commits.append({"commit": parts[0], "date": parts[1], "author": parts[2], "subject": parts[3][:300]})
    return {"ok": True, "repo": args["repo"], "count": len(commits), "commits": commits}


# ------------------------------------------------------------------ registry
def _text(desc: str) -> dict:
    return {"type": "string", "description": desc}


_REASON = {"reason": _text("Why, in one line (goes into the receipt and the card note)."),
           "evidence": _text("What you saw that shows this is needed, in one line (goes into the receipt).")}
_BOARD = _text("Board slug. Always name the board.")
_CARD = _text("Card id (t_ and 8 hex digits).")


def _schema(name: str, desc: str, props: dict, required: list) -> dict:
    return {"name": name, "description": desc,
            "parameters": {"type": "object", "properties": props, "required": required, "additionalProperties": False}}


ACTIONS = {
    "steward_job_status": (job_status, _schema(
        "steward_job_status", "Read the state of one long job (by the card it was started under) or one scheduled job.",
        {"kind": {"type": "string", "enum": ["long-job", "scheduled"]},
         "card": _text("long-job: the card id the job was started under."),
         "name": _text("long-job: the job name (optional; all jobs of the card if left out)."),
         "home": _text("scheduled: 'root' or a profile name."), "job_id": _text("scheduled: the job id.")},
        ["kind"])),
    "steward_service_health": (service_health, _schema(
        "steward_service_health", "Check whether one named service answers its health address. The service name comes from a fixed list.",
        {"service": _text("Service name from the fixed list (an unknown name is refused and the list is returned).")},
        ["service"])),
    "steward_hub_query": (hub_query, _schema(
        "steward_hub_query", "Read the monitoring hub: firing alerts, or the current value of one metric.",
        {"kind": {"type": "string", "enum": ["alerts", "metric"]}, "metric": _text("metric: the metric name."),
         "labels": {"type": "object", "description": "metric: optional label filters (name: value).",
                    "additionalProperties": {"type": "string"}}},
        ["kind"])),
    "steward_git_log": (git_log, _schema(
        "steward_git_log", "Read recent commits of one named repository. The repository name comes from a fixed list.",
        {"repo": _text("Repository name from the fixed list."),
         "limit": {"type": "integer", "minimum": 1, "maximum": 100, "default": 20},
         "path": _text("Optional path inside the repository.")},
        ["repo"])),
    "steward_cron_list": (cron_list, _schema(
        "steward_cron_list", "List scheduled jobs with their state and last result.",
        {"home": _text("'all' (default), 'root' or a profile name.")}, [])),
    "steward_card_unstick": (card_unstick, _schema(
        "steward_card_unstick", "Rung 1. Unstick a stuck card: 'unblock' a card blocked for a passing fault, or 'reclaim' "
        "a running card that has shown no activity for 20 minutes so it is retried. Refused on cards labelled production or filing, "
        "and on blocks that wait for a decision. Writes a receipt.",
        dict({"board": _BOARD, "card": _CARD, "method": {"type": "string", "enum": ["unblock", "reclaim"]}}, **_REASON),
        ["board", "card", "method", "reason", "evidence"])),
    "steward_job_rerun": (job_rerun, _schema(
        "steward_job_rerun", "Rung 1. Run a failed scheduled job again on the next scheduler tick. Needs the job-failed event id. Writes a receipt.",
        dict({"home": _text("'root' or a profile name."), "job_id": _text("The job id."),
              "event": _text("Id of the job-failed event from the event queue.")}, **_REASON),
        ["home", "job_id", "event", "reason", "evidence"])),
    "steward_card_archive_done": (card_archive_done, _schema(
        "steward_card_archive_done", "Rung 1. Archive cards that are done (1 to 20 on one board). Writes a receipt.",
        dict({"board": _BOARD, "cards": {"type": "array", "items": {"type": "string"}, "minItems": 1, "maxItems": 20}}, **_REASON),
        ["board", "cards", "reason", "evidence"])),
    "steward_card_close_duplicate": (card_close_duplicate, _schema(
        "steward_card_close_duplicate", "Rung 1. Close a card that duplicates another card: notes the original on it and archives it. "
        "Refused when other cards wait on it, or on cards labelled production or filing. Writes a receipt.",
        dict({"board": _BOARD, "card": _CARD, "original_board": _text("Board of the card that stays."),
              "original": _text("Card id of the card that stays.")}, **_REASON),
        ["board", "card", "original_board", "original", "reason", "evidence"])),
    "steward_card_fix": (card_fix, _schema(
        "steward_card_fix", "Rung 1. Fix a bad card without releasing it: 'reroute' it to another seat, or add a 'note' "
        "(for example that it waits on its own running job). Writes a receipt.",
        dict({"board": _BOARD, "card": _CARD, "fix": {"type": "string", "enum": ["reroute", "note"]},
              "assignee": _text("reroute: the profile that should have the card.")}, **_REASON),
        ["board", "card", "fix", "reason", "evidence"])),
}


def call(name: str, args, session_id: str = "") -> str:
    """Run one action and return its result as JSON text. Never raises: any fault is a refusal."""
    mode = None
    try:
        try:
            mode = core.read_mode()
        except Refused:
            pass
        ctx = _gate(name)
        result = ACTIONS[name][0](ctx, args if args is not None else {})
        return json.dumps(result, ensure_ascii=False)
    except Refused as exc:
        refusal = exc
    except Exception as exc:  # a fault inside an action refuses it
        refusal = Refused("action-error", "fail-closed", "the action could not be carried out (%s)" % type(exc).__name__)
    logged = core.log_refusal("action", name, refusal, mode, session_id)
    return json.dumps({"ok": False, "refused": True, "rule": refusal.rule, "class": refusal.cls,
                       "message": "STEWARD-TOOLS refused this action: " + refusal.message,
                       "logged": logged}, ensure_ascii=False)
