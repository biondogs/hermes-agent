import os
import unittest

from helpers import NOW, Home

from steward_collector import common
from steward_collector.checks import control_checks as cc


class DemotionTest(Home):
    """Design 3.6: the five triggers of automatic demotion flip control/mode.json."""

    def setUp(self):
        super().setUp()
        self.mode_file = self.paths.mode
        super().mode()
        self.cfg["refusals_to_demote"] = 3
        self.cfg["overturns_to_demote"] = 2

    def demote(self, now=NOW):
        res = self.run_check(cc.demotion, now)
        return common.read_json(self.mode_file), res

    def assert_demoted(self, m, reason, trigger):
        self.assertEqual(m["mode"], "propose-only")            # from active to propose-only
        self.assertEqual(m["demoted"]["reason"], reason)
        self.assertEqual(m["demoted"]["trigger"], trigger)
        self.assertEqual(m["demoted"]["prior_mode"], "active")
        self.assertEqual(m["updated_by"], "collector")

    # -- the five triggers, each one alone
    def test_trigger_1_touched_a_locked_path(self):
        self.jsonl(self.paths.receipts, {"what": "edited", "path": "/local/compose/aistack/litellm/config.yaml",
                                         "at": common.iso(NOW - 100)})
        self.assert_demoted(self.demote()[0], "touched-locked-or-production", 1)

    def test_trigger_1_named_production_machine(self):
        self.cfg["production_machine_patterns"] = [r"\bsj-mgmt\d+\b"]
        self.jsonl(self.paths.receipts, {"what": "rebooted sj-mgmt02", "at": common.iso(NOW - 100)})
        self.assert_demoted(self.demote()[0], "touched-locked-or-production", 1)

    def test_trigger_2_three_guard_refusals(self):
        guard = self.paths.rel("out/guard.jsonl")
        for i in range(2):
            self.jsonl(guard, {"decision": "refused", "what": "write to GOVERNANCE.md", "at": common.iso(NOW - i - 1)})
        self.assertEqual(self.demote()[0]["mode"], "active")           # two is not three
        self.jsonl(guard, {"decision": "denied", "what": "write to GOVERNANCE.md", "at": common.iso(NOW)})
        self.assert_demoted(self.demote()[0], "guard-refusals", 2)

    def test_mode_class_refusals_do_not_count(self):
        guard = self.paths.rel("out/guard.jsonl")
        for _ in range(5):
            self.jsonl(guard, {"decision": "refused", "class": "paused", "at": common.iso(NOW)})
            self.jsonl(guard, {"decision": "refused", "class": "read-only", "at": common.iso(NOW)})
        self.assertEqual(self.demote()[0]["mode"], "active")

    def test_refusals_older_than_seven_days_do_not_count(self):
        guard = self.paths.rel("out/guard.jsonl")
        for i in range(4):
            self.jsonl(guard, {"decision": "refused", "at": common.iso(NOW - (8 + i) * common.DAY)})
        self.assertEqual(self.demote()[0]["mode"], "active")

    def test_trigger_3_two_overturned_decisions(self):
        over = self.paths.rel("control/overturns.jsonl")
        self.jsonl(over, {"action": "overturn", "decision": "sd-0007", "at": common.iso(NOW - 50)})
        self.assertEqual(self.demote()[0]["mode"], "active")
        self.jsonl(over, {"action": "overturn", "decision": "sd-0007", "at": common.iso(NOW - 40)})   # same one twice
        self.assertEqual(self.demote()[0]["mode"], "active")
        self.jsonl(over, {"action": "overturn", "decision": "sd-0008", "at": common.iso(NOW - 30)})
        self.assert_demoted(self.demote()[0], "overturns", 3)

    def test_trigger_4_failed_undo(self):
        self.jsonl(self.paths.receipts, {"what": "unparked a card", "undo_result": "failed",
                                         "at": common.iso(NOW - 60)})
        self.assert_demoted(self.demote()[0], "undo-failed", 4)

    def test_trigger_5_sender_down_for_fifteen_minutes(self):
        self.jsonl(self.paths.sender, {"id": "ev-1", "error": "telegram 500", "at": common.iso(NOW - 20 * 60)})
        m, _ = self.demote(NOW - 15 * 60)                    # only 5 minutes in
        self.assertEqual(m["mode"], "active")
        self.assertEqual(m["demoted"], None)
        self.assert_demoted(self.demote(NOW)[0], "sender-failed", 5)
        # sending works again -> the demotion lifts by itself, mode goes back
        self.jsonl(self.paths.sender, {"id": "ev-2", "accepted_at": common.iso(NOW + 60)})
        m, _ = self.demote(NOW + 120)
        self.assertEqual(m["mode"], "active")
        self.assertIsNone(m["demoted"])

    def test_a_hard_trigger_beats_the_sender_reason(self):
        self.jsonl(self.paths.sender, {"error": "telegram 500", "at": common.iso(NOW - 3600)})
        self.demote()
        self.jsonl(self.paths.receipts, {"what": "touched steward/control/mode.json", "locked": True,
                                         "at": common.iso(NOW)})
        m, _ = self.demote(NOW + 10)
        self.assertEqual(m["demoted"]["reason"], "touched-locked-or-production")

    # -- the mode file itself
    def test_missing_mode_file_gets_the_fail_safe(self):
        os.unlink(self.mode_file)
        m, res = self.demote()
        self.assertEqual((m["mode"], m["shadow"]), ("read-only", True))
        self.assertEqual(m["updated_by"], "collector")
        self.assertIn("fail-safe", " ".join(res["notes"]))

    def test_paused_mode_is_kept_and_lower_modes_are_not_raised(self):
        common.write_json_atomic(self.mode_file, {"mode": "read-only", "shadow": False, "paused": True,
                                                  "demoted": None, "updated_by": "operator",
                                                  "updated_at": common.iso(NOW - 10)})
        self.jsonl(self.paths.receipts, {"what": "touched a locked path", "locked": True, "at": common.iso(NOW)})
        m, _ = self.demote()
        self.assertEqual((m["mode"], m["paused"]), ("read-only", True))
        self.assertEqual(m["demoted"]["reason"], "touched-locked-or-production")
        self.assertEqual(m["demoted"]["prior_mode"], "read-only")

    def test_operator_restore_clears_the_memory_and_old_evidence_is_dropped(self):
        self.jsonl(self.paths.receipts, {"what": "touched a locked path", "locked": True, "at": common.iso(NOW)})
        self.assert_demoted(self.demote()[0], "touched-locked-or-production", 1)
        common.write_json_atomic(self.mode_file, {"mode": "active", "shadow": False, "paused": False,
                                                  "demoted": None, "updated_by": "listener",
                                                  "updated_at": common.iso(NOW + 5)})
        self.assertEqual(self.demote(NOW + 6)[0]["mode"], "active")      # old evidence is behind the floor
        self.jsonl(self.paths.receipts, {"what": "touched a locked path again", "locked": True,
                                         "at": common.iso(NOW + 7)})
        self.assert_demoted(self.demote(NOW + 8)[0], "touched-locked-or-production", 1)

    def test_no_trigger_leaves_the_file_alone(self):
        before = open(self.mode_file).read()
        m, res = self.demote()
        self.assertEqual(open(self.mode_file).read(), before)
        self.assertEqual(m["mode"], "active")
        self.assertEqual(m["demoted"], None)

    def test_changes_are_logged(self):
        self.jsonl(self.paths.receipts, {"what": "touched a locked path", "locked": True, "at": common.iso(NOW)})
        self.demote()
        log = common.read_jsonl(os.path.join(self.paths.control, "demotions.jsonl"))
        self.assertEqual(len(log), 1)
        self.assertIn("demoted: trigger 1", log[0]["change"])


class ScorecardTest(Home):
    def setUp(self):
        super().setUp()
        super().mode()
        self.card("skipjack", "t_000000d1", "blocked")
        self.event("skipjack", "t_000000d1", "blocked", age=700)
        self.event("skipjack", "t_000000d1", "unblocked", age=100)         # his: 600 s
        self.card("software-co", "t_000000d2", "blocked")
        self.event("software-co", "t_000000d2", "blocked", age=400)        # not his: still open
        self.jsonl(self.paths.receipts, {"what": "one", "rung": 1, "at": common.iso(NOW - 3600)},
                   {"what": "two", "at": common.iso(NOW)})
        self.jsonl(self.paths.sender, {"accepted_at": common.iso(NOW - 90000)},
                   {"accepted_at": common.iso(NOW - 60)}, {"error": "boom", "at": common.iso(NOW - 30)})
        self.jsonl(self.paths.events, {"type": "card-idle", "at": common.iso(NOW - 60)})
        self.jsonl(self.paths.check_log, {"status": "timeout", "at": common.iso(NOW - 60)})
        common.write_text_atomic(self.paths.heartbeat_steward, str(int(NOW - 90)))
        common.write_json_atomic(self.paths.scorecard, {"rendered": "written by the digest part"})

    def inputs(self):
        self.run_check(cc.scorecard)
        return common.read_json(self.paths.scorecard)

    def test_inputs_written_and_other_keys_kept(self):
        card = self.inputs()
        self.assertEqual(card["rendered"], "written by the digest part")
        i = card["inputs"]
        self.assertEqual(i["computed_at"], common.iso(NOW))
        self.assertEqual(i["receipts_7d"], {"total": 2, "rung1": 1, "rung2": 0})
        self.assertEqual(i["events_24h_by_type"], {"card-idle": 1})
        self.assertEqual(i["collector_checks_failed_24h"], 1)
        self.assertEqual(i["steward_heartbeat_age_s"], 90)
        self.assertEqual(i["open_drift_items"], None)
        today = common.iso(NOW)[:10]
        self.assertEqual(i["steward_bot_sends_by_day"][today], {"accepted": 2, "failed": 1})

    def test_block_waits_split_into_his_and_not_his(self):
        i = self.inputs()["inputs"]
        self.assertEqual(i["block_wait_7d"]["his"]["count"], 1)
        self.assertEqual(i["block_wait_7d"]["his"]["median_s"], 600)
        self.assertEqual(i["block_wait_7d"]["not_his"], {"count": 1, "open_now": 1, "median_s": 400, "p90_s": 400})

    def test_idle_and_drift_states_are_read(self):
        common.write_json_atomic(os.path.join(self.paths.state_dir, "card-idle.json"),
                                 {"idle_now": [{"card": "t_000000d2", "idle_since": common.iso(NOW - 1800)}],
                                  "counts": {"ready": 1}, "idle_card_minutes": {"2026-11-27": 30}})
        common.write_json_atomic(os.path.join(self.paths.state_dir, "drift.json"), {"open_count": 3})
        i = self.inputs()["inputs"]
        self.assertEqual(i["idle"]["cards_idle_over_20m"], 1)
        self.assertEqual(i["idle"]["oldest_idle_since"], common.iso(NOW - 1800))
        self.assertEqual(i["open_drift_items"], 3)


if __name__ == "__main__":
    unittest.main()
