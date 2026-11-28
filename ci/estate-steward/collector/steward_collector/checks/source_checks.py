"""Checks that read sources other than the boards: scheduled-job and long-job
records, Alertmanager, drift checkers, the gateway's boot identity, the watchlist
and the clock. Every source is read; none is written."""
import glob
import json
import os
import re
import sqlite3
import subprocess
import urllib.request

from .. import common


def _first_run(ctx):
    first = not ctx.state.get("primed")
    ctx.state["primed"] = True
    return first


# ---------------------------------------------------------------- failed jobs

def _cron_failures(ctx):
    statuses = list(ctx.cfg.get("cron_failed_statuses") or ["failed"])
    out = []
    for pattern in ctx.cfg.get("cron_dbs") or []:
        for db in sorted(glob.glob(common.expand(pattern, ctx.paths))):
            con = sqlite3.connect("file:%s?mode=ro" % db, uri=True, timeout=5)
            try:
                q = ("select id, job_id, status, claimed_at, finished_at, error from executions "
                     "where status in (%s)" % ",".join("?" * len(statuses)))
                for rid, job, status, claimed, finished, error in con.execute(q, statuses):
                    t = common.parse_time(finished) or common.parse_time(claimed)
                    if t is not None and ctx.now - t > common.DAY:
                        continue
                    out.append({"key": "cron:%s:%s" % (db, rid), "source": "scheduled-job", "job": job,
                                "status": status, "detail": str(error or "")[:200] or None,
                                "where": os.path.relpath(db, ctx.paths.home)})
                for rid, job, claimed in con.execute(
                        "select id, job_id, claimed_at from executions where status='running'"):
                    t = common.parse_time(claimed)        # claimed_at is always set; started_at is not
                    limit = ctx.cfg.get("cron_running_s", 7200)
                    if t is not None and ctx.now - t > limit:
                        out.append({"key": "cron-long:%s:%s" % (db, rid), "source": "scheduled-job",
                                    "job": job, "status": "long-running",
                                    "detail": "still running after %d min" % int((ctx.now - t) // 60),
                                    "where": os.path.relpath(db, ctx.paths.home)})
            finally:
                con.close()
    return out


def _hjob_failures(ctx):
    root = common.expand(ctx.cfg.get("hjobs_dir") or "", ctx.paths)
    out = []
    for path in glob.glob(os.path.join(root, "*", "*", "exit")) if root else []:
        try:
            if ctx.now - os.path.getmtime(path) > common.DAY:
                continue
            with open(path, encoding="utf-8", errors="replace") as f:
                code = f.read(32).strip()
        except OSError:
            continue
        if code in ("", "0"):
            continue
        job_dir = os.path.dirname(path)
        owner = os.path.basename(os.path.dirname(job_dir))
        out.append({"key": "hjob:%s:%s" % (job_dir, int(os.path.getmtime(path))), "source": "long-job",
                    "job": "%s/%s" % (owner, os.path.basename(job_dir)), "status": "exit %s" % code,
                    "card": owner if common.CARD_ID_RE.fullmatch(owner) else None})
    return out


def job_failed(ctx):
    found = _cron_failures(ctx) + _hjob_failures(ctx)
    seen = set(ctx.state.get("seen", []))
    first = _first_run(ctx)
    events = []
    for f in found:
        if f["key"] in seen or first:
            continue
        events.append(common.make_event(
            "job-failed", ctx.now, None, f.get("card"), "normal", key=f["key"], source=f["source"],
            job=f["job"], status=f["status"], detail=f.get("detail"), where=f.get("where")))
    ctx.state["seen"] = sorted(f["key"] for f in found)
    return {"events": events, "notes": ["%d failed in the last day, %d new" % (len(found), len(events))]}


# ---------------------------------------------------------------- alerts

def _alerts(ctx):
    path = common.expand(ctx.cfg.get("alerts_file") or "", ctx.paths)
    if path:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    url = os.environ.get("STEWARD_ALERTMANAGER_URL", "").strip() or ctx.cfg.get("alertmanager_url")
    if not url:
        return None
    full = url.rstrip("/") + "/api/v2/alerts?active=true&silenced=false&inhibited=false"
    with urllib.request.urlopen(full, timeout=8) as resp:
        return json.loads(resp.read().decode("utf-8"))


def alert(ctx):
    data = _alerts(ctx)
    if data is None:
        return {"events": [], "notes": ["no alert source configured"]}
    if not isinstance(data, list):
        raise ValueError("alert source did not return a list")
    firing = {}
    for a in data:
        if not isinstance(a, dict):
            continue
        if (a.get("status") or {}).get("state", "active") != "active":
            continue
        labels = a.get("labels") or {}
        fp = a.get("fingerprint") or common.digest(json.dumps(labels, sort_keys=True))[:16]
        firing[fp] = a
    before = set(ctx.state.get("firing", []))
    events = []
    for fp, a in sorted(firing.items()):
        if fp in before:
            continue
        labels, ann = a.get("labels") or {}, a.get("annotations") or {}
        events.append(common.make_event(
            "alert", ctx.now, None, None, "normal", key="%s:%s" % (fp, a.get("startsAt")),
            source="alertmanager", alertname=labels.get("alertname"), severity=labels.get("severity"),
            detail=str(ann.get("summary") or ann.get("description") or "")[:200] or None))
    ctx.state["firing"] = sorted(firing)
    return {"events": events, "notes": ["%d firing, %d new" % (len(firing), len(events))]}


# ---------------------------------------------------------------- drift

def _drift_items(ctx, src):
    if src.get("file"):
        path = common.expand(src["file"], ctx.paths)
        if not os.path.exists(path):
            return None
        with open(path, encoding="utf-8", errors="replace") as f:
            text = f.read()
    else:
        argv = [common.expand(a, ctx.paths) for a in src.get("argv") or []]
        if not argv or (len(argv) > 1 and argv[1].startswith("/") and not os.path.exists(argv[1])):
            return None
        p = subprocess.run(argv, capture_output=True, text=True, stdin=subprocess.DEVNULL,
                           timeout=src.get("timeout_s", 30))
        text = p.stdout
        if p.returncode != 0 and not text.strip():
            raise RuntimeError("drift source %s: exit %s: %s" % (src.get("name"), p.returncode, p.stderr[-200:]))
    return [ln.strip() for ln in text.splitlines() if ln.strip()]


def drift(ctx):
    open_items = ctx.state.setdefault("open", {})
    first = _first_run(ctx)
    events, notes, errors = [], [], []
    for src in ctx.cfg.get("drift_sources") or []:
        name = src.get("name") or "drift"
        try:
            items = _drift_items(ctx, src)
        except Exception as exc:
            errors.append("%s: %s: %s" % (name, type(exc).__name__, exc))
            continue
        if items is None:
            notes.append("%s: source not present" % name)
            continue
        now_open = {common.digest(i)[:16]: i for i in items}
        new = [d for d in now_open if d not in set(open_items.get(name, []))]
        if not first:
            for d in new[:20]:
                events.append(common.make_event("drift", ctx.now, None, None, "normal", key="%s:%s" % (name, d),
                                                source=name, detail=now_open[d][:300]))
            if len(new) > 20:
                events.append(common.make_event("drift", ctx.now, None, None, "normal",
                                                key="%s:more:%s" % (name, common.digest(*sorted(new))[:12]),
                                                source=name, detail="%d more new drift items" % (len(new) - 20)))
        open_items[name] = sorted(now_open)
        notes.append("%s: %d open, %d new" % (name, len(now_open), len(new)))
    ctx.state["open_count"] = sum(len(v) for v in open_items.values())
    res = {"events": events, "notes": notes}
    if errors:
        res["problem"] = "; ".join(errors)[:600]
    return res


# ---------------------------------------------------------------- gateway restart

def gateway_restart(ctx):
    path = common.expand(ctx.cfg.get("gateway_heartbeat") or "", ctx.paths)
    hb = common.read_json(path)
    if not isinstance(hb, dict) or not hb.get("pid") or not hb.get("start_time"):
        return {"events": [], "notes": ["no gateway boot identity on file"]}
    ident = "%s:%d" % (hb["pid"], int(float(hb["start_time"])))
    before = ctx.state.get("identity")
    ctx.state["identity"] = ident
    if before is None or before == ident:
        return {"events": [], "notes": ["boot identity %s" % ident]}
    ev = common.make_event("gateway-restart", ctx.now, None, None, "normal", key=ident, source="gateway",
                           boot=ident, previous_boot=before,
                           booted_at=common.iso(float(hb["start_time"])))
    return {"events": [ev], "notes": ["new boot identity %s (was %s)" % (ident, before)]}


# ---------------------------------------------------------------- watchlist

ITEM_RE = re.compile(r"^\s*([-*]\s+|\d+\.\s+|#{1,6}\s+|\|(?![\s:|-]*$))")


def watchlist(ctx):
    path = common.expand(ctx.cfg.get("watchlist_file") or "", ctx.paths)
    if not path or not os.path.exists(path):
        return {"events": [], "notes": ["no watchlist file"]}
    with open(path, encoding="utf-8", errors="replace") as f:
        items = {common.digest(ln.strip())[:16]: ln.strip() for ln in f if ITEM_RE.match(ln)}
    seen = set(ctx.state.get("seen", []))
    first = _first_run(ctx)
    new = [d for d in items if d not in seen]
    events = []
    if not first:
        for d in new[:10]:
            events.append(common.make_event("watchlist", ctx.now, None, None, "normal", key=d,
                                            source=os.path.basename(path), detail=items[d][:200]))
    ctx.state["seen"] = sorted(seen | set(items))[-5000:]
    return {"events": events, "notes": ["%d items, %d new" % (len(items), len(new))]}


# ---------------------------------------------------------------- hourly

def hourly(ctx):
    hour = common.iso(ctx.now)[:13]
    if ctx.state.get("last") == hour:
        return {"events": [], "notes": ["hour %s already marked" % hour]}
    ctx.state["last"] = hour
    return {"events": [common.make_event("hourly", ctx.now, None, None, "normal", key=hour)],
            "notes": ["hour %s" % hour]}
