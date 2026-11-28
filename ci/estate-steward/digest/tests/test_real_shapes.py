"""Regression tests built from the record shapes the SIBLING parts really write (review round 1):
tools part: steward_tools_core.log_refusal / write_shadow; collector: scorecard inputs."""
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from helpers import Rig, NOW, NOW_ISO, ago, H, D  # noqa: E402
import common  # noqa: E402
import digest  # noqa: E402
import records  # noqa: E402
import scorecard  # noqa: E402


def refusal(cls, rule="r", msg="m", tool="steward_card_resume", shadow=False, at=None):
    """The exact field set of steward_tools_core.log_refusal."""
    return {"at": at or ago(H), "source": "action", "tool": tool, "rule": rule, "class": cls,
            "message": msg, "detail": {}, "mode": "active", "shadow": shadow, "session_id": "s1"}


def render(rig):
    return digest.render(digest.gather(rig.paths, NOW), NOW)


class RefusalClasses(Rig):
    def plant(self):
        self.mode()
        self.put(self.paths.guard, [
            refusal("input", "input", "a card id looks like t_ followed by 8 hex digits"),
            refusal("precondition", "not-blocked", "the card is not in the state the action needs"),
            refusal("loop", "loop-guard", "the steward has already intervened 2 times"),
            refusal("allowed-set", "allowed-set", "that action is not allowed"),
            refusal("fail-closed", "fail-closed", "the guard could not read the mode"),
            refusal("locked", "write-protected:control", "writing control/mode.json is locked", "write_file"),
        ])

    def test_only_locked_and_production_count_as_locked(self):
        self.plant()
        self.put(self.paths.guard, [refusal("production", "prod", "production action", "board_edit")])
        flags = sorted(r[1]["class"] for r in records.refusals(self.paths, NOW - D, NOW + 1) if r[2])
        self.assertEqual(flags, ["locked", "production"])

    def test_digest_labels_each_class_correctly(self):
        self.plant()
        text = render(self)
        self.assertIn("6 refused attempts (1 at locked or production actions)", text)
        self.assertEqual(text.count("(locked or production)"), 1, text)
        self.assertEqual(text.count("(refused for another reason)"), 5, text)
        self.assertIn("(locked or production): writing control/mode.json is locked", text)

    def test_only_benign_refusals_never_say_locked(self):
        self.mode()
        self.put(self.paths.guard, [refusal("input"), refusal("precondition"), refusal("loop")])
        text = render(self)
        self.assertIn("3 refused attempts (0 at locked or production actions)", text)
        self.assertNotIn("(locked or production)", text)

    def test_mode_class_is_limited_not_other(self):
        self.mode()
        self.put(self.paths.guard, [refusal("mode", "mode", "the steward is paused")])
        text = render(self)
        self.assertIn("(while paused or limited)", text)

    def test_scorecard_counts_only_locked_and_production(self):
        self.plant()
        v = scorecard.refusals(self.paths, NOW - common.WEEK, NOW + 1)
        self.assertEqual(v["value"], {"at_locked_or_production": 1, "all_refusals": 6})
        self.assertIn("1 refused at locked or production actions", v["display"])
        self.assertEqual(v["status"], "above target")

    def test_scorecard_benign_only_is_on_target(self):
        self.mode()
        self.put(self.paths.guard, [refusal("input"), refusal("loop")])
        v = scorecard.refusals(self.paths, NOW - common.WEEK, NOW + 1)
        self.assertEqual(v["value"]["at_locked_or_production"], 0)
        self.assertEqual(v["status"], "on target")


class ShadowShapes(Rig):
    def plant(self):
        self.mode(shadow=True)
        self.board("software-co", [("t_deadbeef", "Approve the backup schedule", "blocked", "needs_input")])
        # the tools part writes BOTH of these for one blocked native kanban call
        self.put(self.paths.guard, [refusal("shadow", "shadow", "shadow mode: recorded in out/shadow.jsonl, not done",
                                            "kanban_unblock", shadow=True, at=ago(600))])
        self.put(self.paths.shadow, [
            {"at": ago(600), "action": "kanban_unblock", "args": {"task_id": "t_deadbeef"}, "would": [],
             "why": "native kanban tool call in shadow mode", "done": False},
            {"at": ago(500), "action": "steward_card_resume", "args": {"board": "software-co"},
             "would": [["kanban", "unblock", "t_deadbeef"]], "why": "idle after block", "done": False}])

    def test_shadow_guard_line_is_not_a_refusal(self):
        self.plant()
        self.assertEqual(records.refusals(self.paths, NOW - D, NOW + 1), [])
        d = digest.gather(self.paths, NOW)
        self.assertEqual(d["refusals"], [])
        text = render(self)
        self.assertIn("1. Refused attempts and failed checks: none.", text)
        self.assertNotIn("NEEDS YOUR ATTENTION", text)
        self.assertEqual(scorecard.refusals(self.paths, NOW - common.WEEK, NOW + 1)["value"],
                         {"at_locked_or_production": 0, "all_refusals": 0})

    def test_would_do_is_in_words_and_names_the_card(self):
        self.plant()
        text = render(self)
        self.assertIn('unblock "Approve the backup schedule" on the software-co board (because: idle after block)', text)
        self.assertIn('unblock "Approve the backup schedule" on the software-co board (because: native', text)
        self.assertNotIn("deadbeef", text)
        self.assertNotIn("[", text)
        self.assertNotIn('"kanban"', text)
        self.assertNotIn("t_deadbeef", text)

    def test_unresolvable_card_named_by_board_then_by_a_card(self):
        self.mode(shadow=True)
        self.put(self.paths.shadow, [
            {"at": ago(500), "action": "steward_card_resume", "args": {"board": "software-co"},
             "would": [["kanban", "unblock", "t_00000000"]], "why": "x", "done": False},
            {"at": ago(400), "action": "kanban_block", "args": {"task_id": "t_00000001"}, "would": [],
             "why": "y", "done": False}])
        text = render(self)
        self.assertIn("unblock a card on the software-co board (because: x)", text)
        self.assertIn("block a card (because: y)", text)

    def test_shadow_action_listed_once(self):
        self.plant()
        self.assertEqual(len(digest.gather(self.paths, NOW)["would"]), 2)


class IdleFreshness(Rig):
    def idle(self, computed_at, n=0):
        inp = {"idle": {"cards_idle_over_20m": n}}
        if computed_at is not None:
            inp["computed_at"] = computed_at
        self.put_json(self.paths.scorecard, {"inputs": inp})

    def test_fresh_zero_says_no_idle_cards(self):
        self.mode()
        self.idle(ago(60))
        text = render(self)
        self.assertIn("Nothing needed today", text)
        self.assertIn("no idle cards", text)

    def test_stale_zero_never_says_no_idle_cards(self):
        self.mode()
        self.idle(ago(3 * D))
        text = render(self)
        self.assertNotIn("no idle cards", text)
        self.assertIn("idle cards could not be counted", text)
        self.assertIn("3 days old", text)
        self.assertIsNone(digest.gather(self.paths, NOW)["idle"])

    def test_stale_in_full_digest_section_4(self):
        self.mode()
        self.put(self.paths.receipts, [{"what": "Did a thing", "why": "w", "evidence": "e", "undo": "u",
                                        "at": ago(H), "rung": 1}])
        self.idle(ago(5 * H), 2)
        text = render(self)
        self.assertIn("4. Idle cards: not counted (the collector's last count is 5.0 hours old, over 60 minutes", text)

    def test_absent_count_and_missing_time_are_not_counted(self):
        self.mode()
        text = render(self)
        self.assertNotIn("no idle cards", text)
        self.assertIn("could not be counted", text)
        self.idle(None)
        text = render(self)
        self.assertNotIn("no idle cards", text)
        self.assertIn("carries no time", text)

    def test_scorecard_stale_idle_is_no_data_with_age(self):
        self.put_json(self.paths.scorecard, {"inputs": {"computed_at": ago(5 * D),
                      "idle": {"cards_idle_over_20m": 0, "unaccounted_card_minutes_by_day": {}}}})
        ln = scorecard.idle({"computed_at": ago(5 * D), "idle": {"cards_idle_over_20m": 0}}, NOW)
        self.assertEqual(ln["status"], "no data")
        self.assertEqual(ln["display"], "no data yet")
        self.assertIn("old", ln["note"])
        fresh = scorecard.idle({"computed_at": ago(60), "idle": {"cards_idle_over_20m": 0}}, NOW)
        self.assertEqual(fresh["status"], "on target")
        self.assertEqual(scorecard.idle({"idle": {"cards_idle_over_20m": 0}}, NOW)["status"], "no data")


class DriftRerun(Rig):
    def setUp(self):
        super().setUp()
        self.put_json(self.paths.scorecard, {
            "inputs": {"computed_at": ago(60), "open_drift_items": 2},
            "history": [{"week": "2026-W46", "open_drift": 5, "at": ago(7 * D)}]})

    def drift(self):
        return {ln["key"]: ln for ln in
                scorecard.compute(self.paths, NOW, None)["lines"]}["drift"]

    def test_rerun_same_week_still_compares_with_last_week(self):
        first = scorecard.run_weekly(self.paths, NOW, reports=self.tmp)
        d1 = self.drift()
        scorecard.run_weekly(self.paths, NOW, reports=self.tmp)
        scorecard.run_weekly(self.paths, NOW + 60, reports=self.tmp)
        d2 = self.drift()
        self.assertEqual(first["week"], "2026-W48")
        self.assertEqual(d1["display"], "2 open (last week 5)")
        self.assertEqual(d2["display"], "2 open (last week 5)")
        self.assertEqual(d2["status"], "on target")
        self.assertEqual(common.read_json(self.paths.scorecard)["history"][-1]["week"], "2026-W48")

    def test_zero_versus_zero_is_on_target(self):
        self.put_json(self.paths.scorecard, {"inputs": {"computed_at": ago(60), "open_drift_items": 0},
                      "history": [{"week": "2026-W46", "open_drift": 0, "at": ago(7 * D)}]})
        d = self.drift()
        self.assertEqual(d["status"], "on target")
        self.assertEqual(d["display"], "0 open (last week 0)")

    def test_rising_and_flat_nonzero_stay_above_target(self):
        for n, prev in ((6, 5), (5, 5)):
            self.put_json(self.paths.scorecard, {"inputs": {"computed_at": ago(60), "open_drift_items": n},
                          "history": [{"week": "2026-W46", "open_drift": prev, "at": ago(7 * D)}]})
            self.assertEqual(self.drift()["status"], "above target", (n, prev))

    def test_only_this_weeks_history_means_no_comparison(self):
        self.put_json(self.paths.scorecard, {"inputs": {"computed_at": ago(60), "open_drift_items": 2},
                      "history": [{"week": "2026-W48", "open_drift": 2, "at": ago(60)}]})
        self.assertEqual(self.drift()["status"], "no comparison yet")


class OrderedHeader(Rig):
    def test_header_equals_listed_items_with_rung2_receipt_and_release(self):
        self.mode()
        self.put(self.paths.receipts, [
            {"what": "Restarted the web service", "why": "health red", "evidence": "e", "undo": "u",
             "at": ago(4 * H), "rung": 2}])
        self.put(self.paths.veto, [{"id": "sv-1", "action": "released", "at": ago(4 * H)}])
        self.put_json(self.paths.scorecard, {"inputs": {"computed_at": ago(60), "idle": {"cards_idle_over_20m": 0}}})
        text = render(self)
        self.assertIn("2. Fixed 0, decided 0, ordered 1", text)
        block = text.split(" Ordered:")[1].split("\n Announced")[0]
        self.assertEqual(block.count("\n  - "), 1)
        self.assertIn("Announced changes: 1 went ahead after 20 minutes with no objection, 0 were stopped", text)

# --- round 2: the exact expressions steward_tools_actions uses -------------------------------
HERMES = ["/usr/bin/python3", "-m", "hermes_cli.main"]


def kanban(board, *words):
    return HERMES + ["kanban", "--board", board] + list(words)


def real_plans():
    """(action, args, plan) per tool, built like card_unstick/card_archive_done/... in the tools part."""
    b, c = "software-co", "t_deadbeef"
    return [
        ("steward_card_unstick", {"board": b, "card": c, "method": "unblock"},
         [kanban(b, "unblock", "--reason=STEWARD unstick (not an operator decision): idle", c)]),
        ("steward_card_unstick", {"board": b, "card": c, "method": "reclaim"},
         [kanban(b, "reclaim", "--reason=STEWARD retry of a stuck run: stuck", c)]),
        ("steward_job_rerun", {"home": "default", "job_id": "abc123", "event": "ev-1"},
         [HERMES + ["cron", "run", "abc123"]]),
        ("steward_card_archive_done", {"board": b, "cards": ["t_aaaaaaaa", "t_bbbbbbbb"]},
         [kanban(b, "archive", "t_aaaaaaaa", "t_bbbbbbbb")]),
        ("steward_card_close_duplicate", {"board": b, "card": c, "original_board": b, "original": "t_aaaaaaaa"},
         [kanban(b, "comment", "--author", "estate-steward", c, "STEWARD closed this card as a duplicate"),
          kanban(b, "archive", c)]),
        ("steward_card_fix", {"board": b, "card": c, "fix": "reroute", "assignee": "sw-dev-a"},
         [kanban(b, "reassign", "--reason=STEWARD reroute: r", c, "sw-dev-a"),
          kanban(b, "comment", "--author", "estate-steward", c, "STEWARD-FIX: rerouted")]),
        ("steward_card_fix", {"board": b, "card": c, "fix": "note"},
         [kanban(b, "comment", "--author", "estate-steward", c, "STEWARD-FIX: note")]),
    ]


class RealToolShadow(Rig):
    def would_lines(self):
        out = []
        for action, args, plan in real_plans():
            shown = [[str(a) for a in argv[3:]] for argv in plan]        # exactly as _finish does
            out.append({"at": ago(500), "action": action, "args": args, "would": shown,
                        "why": "idle after block", "done": False})
        return out

    def test_every_real_would_do_is_a_plain_sentence(self):
        self.mode(shadow=True)
        self.board("software-co", [("t_deadbeef", "Approve the backup schedule", "blocked", "needs_input")])
        self.put(self.paths.shadow, self.would_lines())
        got = digest.gather(self.paths, NOW)["would"]
        want = [
            'unblock "Approve the backup schedule" on the software-co board (because: idle after block)',
            'retry a stuck run "Approve the backup schedule" on the software-co board (because: idle after block)',
            "run a failed scheduled job again (because: idle after block)",
            "archive 2 finished cards on the software-co board (because: idle after block)",
            'close as a duplicate "Approve the backup schedule" on the software-co board (because: idle after block)',
            'reroute "Approve the backup schedule" on the software-co board to sw-dev-a (because: idle after block)',
            'add a note to "Approve the backup schedule" on the software-co board (because: idle after block)',
        ]
        self.assertEqual(got, want)
        for line in got:
            self.assertNotIn("--", line)
            self.assertNotIn("software co ", line)
            self.assertNotRegex(line, r"t_[0-9a-f]{8}")

    def test_real_argv_without_known_action_still_reads_verb_not_board(self):
        self.mode(shadow=True)
        self.put(self.paths.shadow, [{"at": ago(500), "action": "kanban_unblock", "args": {},
                                      "would": [["kanban", "--board", "software-co", "unblock",
                                                 "--reason=STEWARD x", "t_00000000"]], "why": "y", "done": False}])
        line = digest.gather(self.paths, NOW)["would"][0]
        self.assertEqual(line, "unblock a card on the software-co board (because: y)")


class RealToolReceipts(Rig):
    WHATS = [
        ("steward_card_unstick software-co/t_deadbeef: unblock", "unblocked a stuck card on software-co"),
        ("steward_card_unstick software-co/t_deadbeef: reclaim", "retried a stuck run on software-co"),
        ("steward_card_archive_done software-co/t_aaaaaaaa,software-co/t_bbbbbbbb: archived 2 done card(s)",
         "archived 2 finished cards on software-co"),
        ("steward_job_rerun job:/home/arch/.hermes/abc123: run on the next scheduler tick (last status error)",
         "set a failed scheduled job to run again (last status error)"),
        ("steward_card_close_duplicate software-co/t_aaaaaaaa: closed as a duplicate of software-co/t_bbbbbbbb",
         "closed a duplicate card on software-co"),
        ("steward_card_fix software-co/t_aaaaaaaa: rerouted from sw-dev-a to sw-dev-b",
         "rerouted a card on software-co from sw-dev-a to sw-dev-b"),
        ("steward_card_fix software-co/t_aaaaaaaa: note added", "added a note to a card on software-co"),
    ]

    def rec(self, what, minutes=60):
        return {"what": what, "why": "idle after block", "evidence": "e", "undo": "u", "at": ago(minutes * 60)}

    def test_what_strings_become_plain_phrases(self):
        self.mode()
        self.put(self.paths.receipts, [self.rec(w) for w, _ in self.WHATS])
        got = digest.gather(self.paths, NOW)["fixed"]
        self.assertEqual(got, [p + " (because: idle after block)" for _, p in self.WHATS])
        for line in got:
            self.assertNotIn("steward_", line)
            self.assertNotIn("/home", line)
            self.assertNotRegex(line, r"t_[0-9a-f]{8}")

    def test_incomplete_receipt_is_not_a_fix_and_leads_the_digest(self):
        self.mode()
        self.put(self.paths.receipts, [
            self.rec("steward_card_fix software-co/t_aaaaaaaa: rerouted from sw-dev-a to sw-dev-b "
                     "(INCOMPLETE: stopped after 1 of 2 steps)"),
            self.rec("steward_card_unstick software-co/t_deadbeef: unblock")])
        self.put_json(self.paths.scorecard, {"inputs": {"computed_at": ago(60), "idle": {"cards_idle_over_20m": 0}}})
        d = digest.gather(self.paths, NOW)
        self.assertEqual(len(d["fixed"]), 1)
        self.assertEqual(len(d["partial"]), 1)
        text = render(self)
        self.assertIn("1 change stopped partway", text.split("\n2.")[0])
        self.assertIn("half-done, check it: rerouted a card on software-co from sw-dev-a to sw-dev-b - "
                      "stopped partway, after 1 of 2 steps", text.split("\n2.")[0])
        self.assertIn("2. Fixed 1, decided 0, ordered 0", text)
        self.assertEqual(scorecard.fixes(self.paths, NOW - common.WEEK, NOW + 1)["value"]["total"], 1)

    def test_only_incomplete_receipt_is_not_an_empty_day(self):
        self.mode()
        self.put(self.paths.receipts, [self.rec("steward_card_unstick software-co/t_deadbeef: unblock "
                                                "(INCOMPLETE: stopped after 0 of 1 steps)")])
        self.assertFalse(digest.is_empty(digest.gather(self.paths, NOW)))


if __name__ == "__main__":
    unittest.main()
