import json
import os
import re
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from helpers import Rig, NOW, ago, H, D  # noqa: E402
import common  # noqa: E402
import scorecard  # noqa: E402

KEYS = [k for k, _, _, _ in scorecard.TABLE]


def by_key(sc):
    return {ln["key"]: ln for ln in sc["lines"]}


class Planted(Rig):
    """Week of 2026-11-21T12:00Z .. 2026-11-28T12:00Z; every expected number is worked out by
    hand in the comments."""

    def plant(self):
        p = self.paths
        # phone: 7 accepted in window + 7 more accepted in window = 14; 1 failed; 1 accepted 8 days ago
        sends = []
        for day in range(7):
            sends.append({"id": "m%da" % day, "ids": [], "accepted_at": ago(day * D + 1 * H)})
            sends.append({"id": "m%db" % day, "ids": [], "accepted_at": ago(day * D + 2 * H)})
        sends.append({"id": "mfail", "error": "HTTP 500", "at": ago(3 * H)})
        sends.append({"id": "mold", "ids": [], "accepted_at": ago(8 * D)})
        self.put(p.sender, sends)                                  # => 14 / 7 = 2.0 a day
        self.put_json(p.scorecard, {
            "inputs": {
                "computed_at": ago(60),
                "idle": {"cards_idle_over_20m": 3, "oldest_idle_since": ago(H),   # waited 60 min > 30: above target
                         "unaccounted_card_minutes_by_day": {
                             common.iso(NOW - 1 * D)[:10]: 60, common.iso(NOW - 2 * D)[:10]: 120,
                             common.iso(NOW - 3 * D)[:10]: 30, common.iso(NOW - 20 * D)[:10]: 999}},
                # (60 + 120 + 30) / 60 = 3.5 card-hours; the 20-day-old day is outside the window
                "block_wait_7d": {"his": {"count": 4, "open_now": 1, "median_s": 3600, "p90_s": 7200},
                                  "not_his": {"count": 10, "open_now": 0, "median_s": 600, "p90_s": 1500}},
                "open_drift_items": 2, "collector_checks_failed_24h": 2, "steward_heartbeat_age_s": 120},
            "history": [{"week": "2026-W46", "open_drift": 5, "at": ago(7 * D)}]})
        self.put(p.receipts, [
            {"what": "A", "why": "w", "evidence": "e", "undo": "u", "at": ago(5 * H), "rung": 1},
            {"what": "B", "why": "w", "evidence": "e", "undo": "u", "at": ago(5 * H), "rung": 1},
            {"what": "C", "why": "w", "evidence": "e", "undo": "u", "at": ago(2 * D), "rung": 2},
            {"what": "D", "why": "w", "evidence": "e", "undo": "u", "at": ago(2 * D)},            # rung not stated
            {"what": "E", "why": "w", "evidence": "e", "undo": "u", "at": ago(3 * D), "rung": 2,
             "after_check": "failed"},
            {"what": "Rolled back the cache change", "why": "w", "evidence": "e", "undo": "u",
             "at": ago(3 * D), "rung": 1},
            {"what": "G", "why": "w", "evidence": "e", "undo": "u", "at": ago(4 * D), "rung": 1,
             "undo_failed": True},
            {"what": "too old", "why": "w", "evidence": "e", "undo": "u", "at": ago(10 * D), "rung": 1},
        ])
        # => total 7; rung 1: A B rollback G = 4; rung 2: C E = 2; not stated 1.
        #    after-checks failed 1 (E); rollbacks 1, failed undo 1 (G)
        self.put(p.decisions, [
            {"id": "sd-1", "kind": "decision", "at": ago(1 * D), "text": "one"},
            {"id": "sd-2", "kind": "decision", "at": ago(2 * D), "text": "two"},
            {"id": "sd-3", "kind": "decision", "at": ago(3 * D), "text": "three"},
            {"id": "sd-0", "kind": "decision", "at": ago(9 * D), "text": "old"},
            {"id": "x", "kind": "claim", "at": ago(1 * D), "text": "not a decision"}])
        self.put(p.overturns, [{"action": "overturn", "decision": "sd-2", "at": ago(1 * H)},
                               {"action": "overturn", "decision": "sd-2", "at": ago(2 * H)}])  # same decision once
        self.put(p.guard, [
            {"at": ago(1 * D), "class": "locked", "tool": "t1", "message": "m"},
            {"at": ago(2 * D), "class": "production", "tool": "t2", "message": "m"},
            {"at": ago(2 * D), "class": "paused", "tool": "t3", "message": "m"},
            {"at": ago(9 * D), "class": "locked", "tool": "t4", "message": "old"}])
        # => locked or production 2; all refusals 3


class ScorecardNumbers(Planted):
    def setUp(self):
        super().setUp()
        self.plant()
        self.sc = scorecard.compute(self.paths, NOW, None)
        self.ln = by_key(self.sc)

    def test_every_line_of_the_table_is_present_in_order_with_source_and_target(self):
        self.assertEqual([l["key"] for l in self.sc["lines"]], KEYS)
        self.assertEqual(len(KEYS), 12)
        for l in self.sc["lines"]:
            self.assertTrue(l["source"] and l["target"] and l["display"], l)

    def test_phone_messages(self):
        v = self.ln["phone_messages"]["value"]
        self.assertEqual((v["accepted_7d"], v["per_day_avg"]), (14, 2.0))
        self.assertEqual(self.ln["phone_messages"]["status"], "on target")

    def test_idle(self):
        l = self.ln["idle"]
        self.assertEqual((l["value"]["card_hours_7d"], l["value"]["cards_idle_now"]), (3.5, 3))
        self.assertEqual(l["status"], "above target")                # oldest idle card waited 60 min > 30

    def test_block_waits(self):
        l = self.ln["block_waits"]
        self.assertEqual(l["value"]["not_his"]["p90_s"], 1500)
        self.assertEqual(l["status"], "on target")                   # 1500 s < 1800 s
        self.assertIn("his: median 1.0 h, 90th 2.0 h (4); not his: median 10 min, 90th 25 min (10)", l["display"])

    def test_drift_falling(self):
        l = self.ln["drift"]
        self.assertEqual((l["value"]["open"], l["value"]["previous_week"], l["value"]["trend"]), (2, 5, "falling"))
        self.assertEqual(l["status"], "on target")

    def test_fixes(self):
        self.assertEqual(self.ln["fixes"]["value"], {"total": 7, "rung1": 4, "rung2": 2, "rung_not_stated": 1})

    def test_after_checks_rollbacks(self):
        self.assertEqual(self.ln["after_checks"]["value"]["failed_7d"], 1)
        self.assertEqual(self.ln["after_checks"]["status"], "above target")
        self.assertEqual(self.ln["rollbacks"]["value"], {"rollbacks": 1, "failed": 1})
        self.assertEqual(self.ln["rollbacks"]["status"], "above target")

    def test_decisions_and_overturns(self):
        self.assertEqual(self.ln["decisions"]["value"], {"decisions": 3, "overturned": 1})
        self.assertEqual(self.ln["decisions"]["status"], "on target")      # 1 < 2

    def test_refusals(self):
        self.assertEqual(self.ln["refusals"]["value"], {"at_locked_or_production": 2, "all_refusals": 3})
        self.assertEqual(self.ln["refusals"]["status"], "above target")

    def test_health(self):
        v = self.ln["health"]["value"]
        self.assertEqual((v["collector_checks_failed_24h"], v["steward_heartbeat_age_s"]), (2, 120))
        self.assertIn("2 collector checks failed", self.ln["health"]["display"])

    def test_lines_with_no_data_say_so(self):
        for key in ("questions", "spend"):
            l = self.ln[key]
            self.assertEqual((l["status"], l["display"], l["value"]), ("no data", "no data yet", None), l)
            self.assertTrue(l["note"])

    def test_questions_computed_when_recorded(self):
        self.put(self.paths.decisions, [
            {"id": "q1", "kind": "question", "at": ago(H), "answered": True, "recommended_accepted": True},
            {"id": "q2", "kind": "question", "at": ago(H), "answered": True, "recommended_accepted": True},
            {"id": "q3", "kind": "question", "at": ago(H), "answered": True, "recommended_accepted": False},
            {"id": "q4", "kind": "question", "at": ago(H), "answered": True, "recommended_accepted": True},
            {"id": "q5", "kind": "question", "at": ago(H)}])
        l = by_key(scorecard.compute(self.paths, NOW, None))["questions"]
        self.assertEqual((l["value"]["sent"], l["value"]["answered"], l["value"]["share_pct"]), (5, 4, 75.0))
        self.assertEqual(l["status"], "below target")                      # 3 of 4 = 75% < 80%
        # questions are not decisions
        self.assertEqual(by_key(scorecard.compute(self.paths, NOW, None))["decisions"]["value"]["decisions"], 3)

    def test_spend_computed_when_recorded(self):
        self.put(os.path.join(self.paths.control, "spend.jsonl"), [
            {"at": ago(H), "cost_usd": 1.25}, {"at": ago(2 * D), "cost_usd": 0.5}, {"at": ago(9 * D), "cost_usd": 99}])
        l = by_key(scorecard.compute(self.paths, NOW, None))["spend"]
        self.assertEqual(l["value"]["cost_usd_7d"], 1.75)

    def test_drift_first_week_has_no_comparison(self):
        card = json.load(open(self.paths.scorecard))
        card["history"] = []
        self.put_json(self.paths.scorecard, card)
        l = by_key(scorecard.compute(self.paths, NOW, None))["drift"]
        self.assertEqual(l["status"], "no comparison yet")


class ScorecardEmpty(Rig):
    def test_every_line_present_and_says_no_data_on_an_empty_estate(self):
        sc = scorecard.compute(self.paths, NOW, None)
        self.assertEqual([l["key"] for l in sc["lines"]], KEYS)
        for l in sc["lines"]:
            self.assertEqual((l["status"], l["display"]), ("no data", "no data yet"), l)
            self.assertTrue(l["note"], l)


class WeeklyFiles(Planted):
    def test_writes_json_md_html_and_keeps_collector_inputs(self):
        self.plant()
        base = os.path.join(self.tmp, "baseline.json")
        self.put_json(base, {"note": "M0 test baseline", "lines": {"phone_messages": "47 a day"}})
        res = scorecard.run_weekly(self.paths, NOW, base)
        self.assertEqual(res["lines"], 12)
        card = json.load(open(self.paths.scorecard))
        self.assertEqual(card["inputs"]["open_drift_items"], 2)           # the collector's part is untouched
        self.assertEqual([l["key"] for l in card["lines"]], KEYS)
        self.assertEqual(card["week"], "2026-W48")
        self.assertEqual(card["lines"][0]["baseline"], "47 a day")
        self.assertEqual([h["week"] for h in card["history"]], ["2026-W46", "2026-W48"])
        self.assertEqual(card["history"][-1]["open_drift"], 2)
        md = open(res["md"]).read()
        self.assertEqual(len([l for l in md.splitlines() if l.startswith("| ") and "---" not in l]) - 1, 12)
        self.assertIn("47 a day", md)
        self.assertIn("no data yet", md)
        page = open(res["html"]).read()
        self.assertIn("<!doctype html>", page)
        self.assertIn("#0e1116", page)                                    # dark theme
        self.assertIn("color-scheme", page)
        self.assertEqual(len(re.findall(r"<tr><td>", page)), 12)
        self.assertNotRegex(page, r"(?i)(src|href)=[\"']https?://|<link |<script")   # self-contained
        self.assertEqual(set(res["no_data"]), {"questions", "spend"})

    def test_rerun_same_week_replaces_not_duplicates_history(self):
        self.plant()
        scorecard.run_weekly(self.paths, NOW, None)
        scorecard.run_weekly(self.paths, NOW + H, None)
        card = json.load(open(self.paths.scorecard))
        self.assertEqual([h["week"] for h in card["history"]], ["2026-W46", "2026-W48"])

    def test_baseline_default_file_loads(self):
        self.plant()
        sc = scorecard.compute(self.paths, NOW, json.load(open(scorecard.DEFAULT_BASELINE)))
        self.assertIn("mean about 47", by_key(sc)["phone_messages"]["baseline"])
        self.assertIsNone(by_key(sc)["spend"]["baseline"])

    def test_html_escapes(self):
        self.plant()
        sc = scorecard.compute(self.paths, NOW, {"note": "<b>x</b>", "lines": {}})
        self.assertNotIn("<b>x</b>", scorecard.render_html(sc))


if __name__ == "__main__":
    unittest.main()
