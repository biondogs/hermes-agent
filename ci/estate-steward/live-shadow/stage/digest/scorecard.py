#!/usr/bin/env python3
"""scorecard: the weekly scorecard (design 3.6), computed from the steward's own records.
No AI, no model call.

    scorecard.py weekly [--now ISO] [--baseline FILE] [--reports DIR]

Writes ``control/scorecard.json`` (the collector's ``inputs`` key is kept as it is; this part
adds ``lines``, ``generated_at``, ``week``, ``history``), and renders the same lines as
Markdown and as one self-contained dark-theme HTML file under ``out/reports/`` (or --reports).

Every line of the 3.6 table is always present, with its source and target. A line whose data
does not exist yet says so (status ``no data``) and never shows a made-up number.
Window: the 7 days ending at --now. The baseline column comes from baseline.json (M0 numbers).
"""
import argparse
import html
import json
import os
import sys
import time
from datetime import datetime, timezone

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import common  # noqa: E402
import records  # noqa: E402

HERE = os.path.dirname(os.path.abspath(__file__))
DEFAULT_BASELINE = os.path.join(HERE, "baseline.json")
MIN30 = 30 * 60

# (key, line, source, target) : the 3.6 table, in its order
TABLE = [
    ("phone_messages", "Unprompted phone messages per day", "sender logs of every sending script",
     "25 or fewer by M2"),
    ("idle", "Card-hours idle and unaccounted for; cards idle more than 20 minutes", "collector",
     "zero unaccounted for longer than 30 minutes"),
    ("block_waits", "Time a blocked card waits (median, 90th percentile), his and not his",
     "board events", "not his: under 30 minutes at the 90th percentile"),
    ("questions", "Questions sent to him, and share he answered with the recommended option",
     "decision log", "recommendation accepted 80% or more"),
    ("drift", "Open drift items", "canon-check, custodian, doc checks", "falling week on week"),
    ("fixes", "Fixes shipped (rung 1, rung 2)", "receipts", "reported"),
    ("after_checks", "Rung-2 after-checks failed (incidents)", "collector", "zero"),
    ("rollbacks", "Rollbacks, and rollbacks that failed", "receipts", "failed: zero"),
    ("decisions", "Steward decisions, and decisions he overturned", "decision log",
     "under 2 overturned a week"),
    ("refusals", "Attempts the guard refused at locked or production actions", "guard log",
     "zero; reported first in the digest"),
    ("spend", "Spend", "provider usage records", "reported only, no cap"),
    ("health", "Steward health: sweeps missed, runs on fallback, collector checks failed",
     "heartbeat logs", "reported"),
]


def _line(key, value=None, display=None, status="no data", note=""):
    meta = {k: (n, s, t) for k, n, s, t in TABLE}[key]
    return {"key": key, "line": meta[0], "source": meta[1], "target": meta[2],
            "value": value, "display": display or "no data yet", "status": status, "note": note,
            "baseline": None}


def _nodata(key, why):
    return _line(key, None, "no data yet", "no data", why)


def _fmt_s(sec):
    if sec is None:
        return "n/a"
    sec = int(sec)
    if sec < 3600:
        return "%d min" % round(sec / 60)
    return "%.1f h" % (sec / 3600.0)


# ------------------------------------------------------------------ the lines
def phone_messages(paths, start, end):
    recs = [r for r in common.read_jsonl(paths.sender)]
    window = common.in_window(
        [dict(r, at=r.get("accepted_at") or r.get("at")) for r in recs], start, end)
    if not recs:
        return _nodata("phone_messages", "control/sender.jsonl is empty: the steward bot has sent nothing yet. "
                       "The other sending scripts' logs are not read by this part; the M0 baseline holds them.")
    accepted = [r for t, r in window if r.get("accepted_at") and not r.get("error")]
    per_day = {}
    for r in accepted:
        per_day[str(r["accepted_at"])[:10]] = per_day.get(str(r["accepted_at"])[:10], 0) + 1
    avg = round(len(accepted) / 7.0, 2)
    return _line("phone_messages", {"accepted_7d": len(accepted), "per_day_avg": avg, "by_day": per_day},
                 "%s per day on average (%d sent in 7 days)" % (avg, len(accepted)),
                 "on target" if avg <= 25 else "above target",
                 "Steward bot only; the other sending scripts' logs are not read by this part.")


def idle(inputs, now):
    i = (inputs or {}).get("idle")
    if not isinstance(i, dict):
        return _nodata("idle", "the collector has not written its inputs yet")
    mins = i.get("unaccounted_card_minutes_by_day") or {}
    cutoff = common.iso(now - common.WEEK)[:10]
    card_hours = round(sum(float(v) for d, v in mins.items() if d >= cutoff) / 60.0, 2)
    age = common.inputs_age(inputs, now)
    if age is None:
        return _nodata("idle", "the collector's count carries no time (inputs.computed_at), so it cannot be trusted")
    if age > common.IDLE_FRESH_S:
        return _nodata("idle", "the collector's last count is %s old, over %d minutes; is it running?" % (
            common.age_text(age), common.IDLE_FRESH_S // 60))
    n = int(i.get("cards_idle_over_20m") or 0)
    since = common.parse_time(i.get("oldest_idle_since"))
    over30 = since is not None and now - since > MIN30
    return _line("idle", {"card_hours_7d": card_hours, "cards_idle_now": n,
                          "oldest_idle_since": i.get("oldest_idle_since")},
                 "%s card-hours idle in 7 days; %d card%s idle now" % (card_hours, n, "" if n == 1 else "s"),
                 "above target" if over30 else "on target",
                 "oldest idle card has waited %s" % _fmt_s(now - since) if since is not None else "")


def block_waits(inputs):
    b = (inputs or {}).get("block_wait_7d")
    if not isinstance(b, dict):
        return _nodata("block_waits", "the collector has not written its inputs yet")
    his, nh = b.get("his") or {}, b.get("not_his") or {}
    if not (his.get("count") or nh.get("count")):
        return _nodata("block_waits", "no card was blocked in the last 7 days")
    disp = "his: median %s, 90th %s (%d); not his: median %s, 90th %s (%d)" % (
        _fmt_s(his.get("median_s")), _fmt_s(his.get("p90_s")), his.get("count") or 0,
        _fmt_s(nh.get("median_s")), _fmt_s(nh.get("p90_s")), nh.get("count") or 0)
    p90 = nh.get("p90_s")
    status = "no data" if p90 is None else ("on target" if p90 < MIN30 else "above target")
    return _line("block_waits", {"his": his, "not_his": nh}, disp, status,
                 "open blocks run to now")


def questions(paths, start, end):
    qs = [r for t, r in common.in_window(common.read_jsonl(paths.decisions), start, end)
          if records._field(r, "kind", "type") == "question"]
    if not qs:
        return _nodata("questions", "no question to him is recorded in the decision log yet "
                       "(records with kind \"question\", and answered / recommended_accepted flags)")
    answered = [q for q in qs if q.get("answered") is True]
    accepted = [q for q in answered if q.get("recommended_accepted") is True]
    share = round(100.0 * len(accepted) / len(answered), 1) if answered else None
    disp = "%d sent, %d answered" % (len(qs), len(answered)) + \
           ("; recommended option taken in %s%%" % share if share is not None else "; none answered yet")
    status = "no data" if share is None else ("on target" if share >= 80 else "below target")
    return _line("questions", {"sent": len(qs), "answered": len(answered), "accepted": len(accepted),
                               "share_pct": share}, disp, status)


def drift(inputs, history, week=None):
    n = (inputs or {}).get("open_drift_items")
    if n is None:
        return _nodata("drift", "the collector has not counted open drift items yet")
    # last week = the newest entry of an EARLIER week: a rerun in the same week must not compare it with itself
    prev = next((h.get("open_drift") for h in reversed(history)
                 if h.get("open_drift") is not None and h.get("week") != week), None)
    if prev is None:
        return _line("drift", {"open": n, "previous_week": None}, "%d open" % n, "no comparison yet",
                     "first week with a count: nothing to compare against")
    trend = "falling" if n < prev else ("flat" if n == prev else "rising")
    return _line("drift", {"open": n, "previous_week": prev, "trend": trend},
                 "%d open (last week %d)" % (n, prev), "on target" if (n == 0 or n < prev) else "above target", trend)


def fixes(paths, start, end):
    rc = [r for r in records.receipts(paths, start, end) if not r["incomplete"]]   # half-done is not a fix
    if not rc:
        return _nodata("fixes", "out/receipts.jsonl holds nothing for the last 7 days")
    r1 = len([r for r in rc if r["rung"] == "1"])
    r2 = len([r for r in rc if r["rung"] == "2"])
    unk = len(rc) - r1 - r2
    disp = "%d shipped (rung 1: %d, rung 2: %d%s)" % (len(rc), r1, r2, ", rung not stated: %d" % unk if unk else "")
    return _line("fixes", {"total": len(rc), "rung1": r1, "rung2": r2, "rung_not_stated": unk}, disp,
                 "reported")


def after_checks(paths, start, end):
    n = len(records.failed_after_checks(paths, start, end))
    has_records = bool(common.read_jsonl(paths.receipts)) or bool(common.read_jsonl(paths.incidents))
    if not has_records:
        return _nodata("after_checks", "no receipt or incident has been recorded yet")
    return _line("after_checks", {"failed_7d": n}, "%d failed" % n, "on target" if n == 0 else "above target")


def rollbacks(paths, start, end):
    rc = records.receipts(paths, start, end)
    if not common.read_jsonl(paths.receipts):
        return _nodata("rollbacks", "no receipt has been recorded yet")
    total = len([r for r in rc if r["rollback"]])
    failed = len(records.failed_undos(paths, start, end))
    return _line("rollbacks", {"rollbacks": total, "failed": failed},
                 "%d rollbacks, %d failed" % (total, failed), "on target" if failed == 0 else "above target")


def decisions(paths, start, end):
    if not common.read_jsonl(paths.decisions):
        return _nodata("decisions", "ledger/decisions.jsonl is empty: the steward has decided nothing yet")
    n = len(records.decisions(paths, start, end))
    o = len(records.overturns(paths, start, end))
    return _line("decisions", {"decisions": n, "overturned": o}, "%d decisions, %d overturned" % (n, o),
                 "on target" if o < 2 else "above target")


def refusals(paths, start, end):
    locked = [1 for t, r, lk in records.refusals(paths, start, end) if lk]
    allr = records.refusals(paths, start, end)
    n = len(locked)
    if not os.path.exists(paths.guard):
        return _nodata("refusals", "out/guard.jsonl does not exist yet: the guard has logged nothing")
    return _line("refusals", {"at_locked_or_production": n, "all_refusals": len(allr)},
                 "%d refused at locked or production actions (%d refusals in all, other reasons included)" % (n, len(allr)),
                 "on target" if n == 0 else "above target")


def spend(paths, start, end):
    path = os.path.join(paths.control, "spend.jsonl")
    recs = common.in_window(common.read_jsonl(path), start, end)
    if not recs:
        return _nodata("spend", "no provider usage record is available to this part (control/spend.jsonl "
                       "does not exist or holds nothing for the week)")
    total = round(sum(float(r.get("cost_usd") or 0) for t, r in recs), 4)
    return _line("spend", {"cost_usd_7d": total, "records": len(recs)}, "$%s in 7 days" % total, "reported")


def health(inputs, now):
    inputs = inputs or {}
    failed = inputs.get("collector_checks_failed_24h")
    hb = inputs.get("steward_heartbeat_age_s")
    if failed is None and hb is None:
        return _nodata("health", "the collector has not written its inputs yet")
    bits = []
    if failed is not None:
        bits.append("%d collector checks failed in the last day" % failed)
    if hb is not None:
        bits.append("last steward run %s ago" % _fmt_s(hb))
    return _line("health", {"collector_checks_failed_24h": failed, "steward_heartbeat_age_s": hb,
                            "sweeps_missed": None, "runs_on_fallback": None},
                 "; ".join(bits), "reported",
                 "sweeps missed and runs on fallback: no data yet (the launcher's records are not read by this part)")


# ------------------------------------------------------------------ build
def compute(paths, now, baseline=None):
    start, end = now - common.WEEK, now + 1
    iso_week = datetime.fromtimestamp(now, timezone.utc).isocalendar()
    week = "%d-W%02d" % (iso_week[0], iso_week[1])
    card = common.read_json(paths.scorecard, {})
    card = card if isinstance(card, dict) else {}
    inputs = card.get("inputs") if isinstance(card.get("inputs"), dict) else {}
    history = [h for h in (card.get("history") or []) if isinstance(h, dict)]
    lines = [
        phone_messages(paths, start, end), idle(inputs, now), block_waits(inputs),
        questions(paths, start, end), drift(inputs, history, week), fixes(paths, start, end),
        after_checks(paths, start, end), rollbacks(paths, start, end), decisions(paths, start, end),
        refusals(paths, start, end), spend(paths, start, end), health(inputs, now),
    ]
    base = (baseline or {}).get("lines") or {}
    for ln in lines:
        ln["baseline"] = base.get(ln["key"])
    return {"week": week, "window_start": common.iso(start), "window_end": common.iso(now),
            "generated_at": common.iso(now), "inputs_computed_at": inputs.get("computed_at"),
            "baseline_note": (baseline or {}).get("note") or "no baseline file: baseline column empty",
            "lines": lines}


# ------------------------------------------------------------------ rendering
def render_md(sc):
    out = ["# Estate steward weekly scorecard, %s" % sc["week"], "",
           "Window: %s to %s (UTC). Generated %s. Computed without AI from the steward's own records." %
           (sc["window_start"], sc["window_end"], sc["generated_at"]), "",
           "| Line | This week | Target | Source | Baseline (M0) | Status |",
           "|---|---|---|---|---|---|"]
    for ln in sc["lines"]:
        out.append("| %s | %s | %s | %s | %s | %s |" % (
            ln["line"], _md(ln["display"] + (" - " + ln["note"] if ln["note"] else "")), ln["target"],
            ln["source"], _md(ln["baseline"] or "not measured / empty"), ln["status"]))
    out += ["", "Baseline: " + sc["baseline_note"], ""]
    return "\n".join(out)


def _md(s):
    return str(s).replace("|", "/").replace("\n", " ")


CSS = """body{background:#0e1116;color:#d7dce2;font:15px/1.5 system-ui,sans-serif;margin:2rem auto;max-width:78rem;padding:0 1rem}
h1{font-size:1.4rem;color:#fff}p.meta{color:#8b95a3}
table{border-collapse:collapse;width:100%}th,td{border:1px solid #2b323c;padding:.5rem .6rem;text-align:left;vertical-align:top}
th{background:#171c24;color:#b9c3d0}tr:nth-child(even) td{background:#12161d}
.s{display:inline-block;padding:.1rem .5rem;border-radius:.6rem;font-size:.85rem;white-space:nowrap}
.on-target,.falling{background:#173b27;color:#7ee2a8}.above-target,.below-target,.rising{background:#4a1f24;color:#ff9aa3}
.no-data,.no-comparison-yet{background:#2b323c;color:#aab4c2}.reported,.flat{background:#1b2e4a;color:#8ec5ff}
.note{color:#8b95a3;font-size:.85rem}"""


def render_html(sc):
    def cls(s):
        return html.escape(s.replace(" ", "-"))
    rows = []
    for ln in sc["lines"]:
        rows.append("<tr><td>%s</td><td>%s%s</td><td>%s</td><td>%s</td><td>%s</td><td><span class=\"s %s\">%s</span></td></tr>" % (
            html.escape(ln["line"]), html.escape(ln["display"]),
            "<div class=\"note\">%s</div>" % html.escape(ln["note"]) if ln["note"] else "",
            html.escape(ln["target"]), html.escape(ln["source"]),
            html.escape(str(ln["baseline"] or "not measured / empty")), cls(ln["status"]), html.escape(ln["status"])))
    return ("<!doctype html>\n<html lang=\"en\"><head><meta charset=\"utf-8\">"
            "<meta name=\"color-scheme\" content=\"dark\"><title>Estate steward scorecard %s</title>"
            "<style>%s</style></head><body><h1>Estate steward weekly scorecard, %s</h1>"
            "<p class=\"meta\">Window %s to %s (UTC). Computed without AI from the steward's own records. "
            "Baseline: %s</p><table><thead><tr><th>Line</th><th>This week</th><th>Target</th><th>Source</th>"
            "<th>Baseline (M0)</th><th>Status</th></tr></thead><tbody>%s</tbody></table></body></html>\n") % (
        html.escape(sc["week"]), CSS, html.escape(sc["week"]), html.escape(sc["window_start"]),
        html.escape(sc["window_end"]), html.escape(sc["baseline_note"]), "\n".join(rows))


def run_weekly(paths, now, baseline_path=None, reports=None):
    baseline = common.read_json(baseline_path or DEFAULT_BASELINE, None)
    sc = compute(paths, now, baseline if isinstance(baseline, dict) else None)
    with common.file_lock(paths.scorecard + ".lock"):
        card = common.read_json(paths.scorecard, {})
        card = card if isinstance(card, dict) else {}
        history = [h for h in (card.get("history") or []) if isinstance(h, dict)
                   and h.get("week") != sc["week"]]
        drift_line = next(ln for ln in sc["lines"] if ln["key"] == "drift")
        open_drift = (drift_line["value"] or {}).get("open") if isinstance(drift_line["value"], dict) else None
        history.append({"week": sc["week"], "open_drift": open_drift, "at": sc["generated_at"]})
        card.update({"week": sc["week"], "window_start": sc["window_start"], "window_end": sc["window_end"],
                     "generated_at": sc["generated_at"], "baseline_note": sc["baseline_note"],
                     "lines": sc["lines"], "history": history[-26:]})
        common.write_json_atomic(paths.scorecard, card)
    folder = reports or paths.reports
    base = os.path.join(folder, "scorecard-%s" % sc["week"])
    common.write_atomic(base + ".md", render_md(sc))
    common.write_atomic(base + ".html", render_html(sc))
    return {"week": sc["week"], "lines": len(sc["lines"]), "md": base + ".md", "html": base + ".html",
            "no_data": [ln["key"] for ln in sc["lines"] if ln["status"] == "no data"]}


def main(argv=None):
    ap = argparse.ArgumentParser(prog="scorecard", description="the weekly scorecard (no AI)")
    ap.add_argument("cmd", choices=("weekly",))
    ap.add_argument("--now")
    ap.add_argument("--root")
    ap.add_argument("--baseline")
    ap.add_argument("--reports")
    args = ap.parse_args(argv)
    now = common.parse_time(args.now) if args.now else time.time()
    if now is None:
        ap.error("--now is not a time")
    print(json.dumps(run_weekly(common.Paths(root=args.root), now, args.baseline, args.reports)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
