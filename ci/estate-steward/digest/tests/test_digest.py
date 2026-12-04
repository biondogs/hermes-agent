import json
import os
import re
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from helpers import Rig, NOW, NOW_ISO, ago, H, D  # noqa: E402
import common  # noqa: E402
import digest  # noqa: E402


def sections(text):
    """Positions of the five numbered sections in the text."""
    return [text.find(m) for m in ("\n1. ", "\n2. ", "\n3. ", "\n4. ", "\n5. ")]


class PlantedDay(Rig):
    def plant(self, shadow=False):
        self.mode(shadow=shadow)
        p = self.paths
        self.put(p.guard, [
            {"at": ago(2 * H), "source": "guard", "tool": "steward_write_file", "rule": "G-12",
             "class": "locked", "message": "writing control/mode.json is locked (G-12, section 3.6)",
             "mode": "active", "shadow": False},
            {"at": ago(40 * H), "source": "guard", "tool": "old_attempt", "class": "locked",
             "message": "too old to count"},
        ])
        self.put(p.receipts, [
            {"what": "Retried the failed nightly backup job", "why": "it failed once on a timeout",
             "evidence": "exit 0", "undo": "n/a", "at": ago(5 * H), "rung": 1},
            {"what": "Restarted the idle web service", "why": "health check red", "evidence": "x",
             "undo": "y", "at": ago(4 * H), "rung": 2},
            {"what": "Rerouted card t_0123abcd to the right seat", "why": "wrong assignee",
             "evidence": "x", "undo": "y", "at": ago(3 * H), "rung": 1},
            {"what": "Changed the cache size", "why": "slow", "evidence": "x", "undo": "y",
             "at": ago(1 * H), "rung": 2, "after_check": "failed"},
        ])
        self.put(p.decisions, [
            {"id": "sd-41", "kind": "decision", "at": ago(6 * H), "board": "software-co",
             "text": "STEWARD DECISION (sd-41): Chose the self-hosted model for the nightly eval, "
                     "following ruling G-33 and rule 12."},
        ])
        self.put(p.veto, [{"id": "sv-7", "action": "released", "at": ago(30 * 60), "by": "collector"},
                          {"id": "sv-8", "action": "vetoed", "at": ago(20 * 60)}])
        self.put_json(p.scorecard, {"inputs": {"computed_at": ago(60), "idle": {"cards_idle_over_20m": 4}}})
        self.board("software-co", [("t_aaaaaaaa", "Approve the new backup schedule", "blocked", "needs_operator"),
                                   ("t_bbbbbbbb", "Wait for the build to finish", "blocked", "dependency"),
                                   ("t_cccccccc", "Running card", "running", None)])


class OrderTests(PlantedDay):
    def test_sections_in_the_specified_order(self):
        self.plant()
        text = digest.fit(digest.gather(self.paths, NOW), NOW, "x.md")[0]
        pos = sections(text)
        self.assertTrue(all(p > 0 for p in pos), text)
        self.assertEqual(pos, sorted(pos), text)
        order = [text.find(w) for w in ("refused attempt", "Fixed", "In your queue", "Idle cards", "Laptop")]
        self.assertEqual(order, sorted(order), text)

    def test_refused_attempt_leads_the_digest(self):
        self.plant()
        text = digest.fit(digest.gather(self.paths, NOW), NOW, "x.md")[0]
        body = text.split("\n")
        first_section = next(l for l in body if l.startswith("1. "))
        self.assertIn("NEEDS YOUR ATTENTION: 1 refused attempt (1 at locked or production actions), 1 failed check", first_section)
        self.assertLess(text.find("refused attempt"), text.find("Fixed"))
        self.assertIn("tried to write file (locked or production)", text)
        self.assertIn("a change failed its check and was undone: Changed the cache size", text)

    def test_contents_from_receipts_decisions_queue_idle(self):
        self.plant()
        text = digest.fit(digest.gather(self.paths, NOW), NOW, "x.md")[0]
        self.assertIn("2. Fixed 2, decided 1, ordered 1", text)       # header counts = items listed; the release is its own line
        self.assertIn("Retried the failed nightly backup job (because: it failed once on a timeout)", text)
        self.assertIn("Chose the self-hosted model for the nightly eval", text)
        self.assertIn("1 went ahead after 20 minutes with no objection, 1 were stopped by you", text)
        self.assertIn("3. In your queue: 1", text)
        self.assertIn("Approve the new backup schedule (software-co board)", text)
        self.assertNotIn("Wait for the build", text)                    # dependency block is not his
        self.assertIn("4. Idle cards (nobody working, none accounted for, over 20 minutes): 4", text)
        self.assertIn("5. Laptop: partly visible", text)
        self.assertNotIn("too old to count", text)

    def test_plain_language_no_ids_no_rule_numbers(self):
        self.plant()
        text = digest.fit(digest.gather(self.paths, NOW), NOW, "x.md")[0]
        for bad in (r"\bt_[0-9a-f]{6,}", r"\bsd-\d", r"\bsv-\d", r"\bG-\d", r"§", r"\brule \d"):
            self.assertIsNone(re.search(bad, text), "%s in:\n%s" % (bad, text))
        self.assertIn("Rerouted a card to the right seat", text)


class EmptyAndShadow(Rig):
    def test_empty_day_is_short_nothing_needed(self):
        self.mode()
        self.put_json(self.paths.scorecard, {"inputs": {"computed_at": ago(60), "idle": {"cards_idle_over_20m": 0}}})
        text = digest.fit(digest.gather(self.paths, NOW), NOW, "x.md")[0]
        self.assertIn("Nothing needed today", text)
        self.assertLess(len(text.split("\n")), 7)       # health line + the short digest
        self.assertLess(len(text), 560)
        self.assertNotIn("1. ", text)

    def test_empty_day_with_no_files_at_all(self):
        text = digest.fit(digest.gather(self.paths, NOW), NOW, "x.md")[0]
        self.assertIn("Nothing needed today", text)

    def test_shadow_says_nothing_acted_and_lists_would_do(self):
        self.mode(shadow=True)
        self.put(self.paths.shadow, [
            {"at": ago(3 * H), "action": "steward_retry_job", "args": {"job": "x"},
             "would": ["Retry the failed backup job"], "why": "it failed once", "done": False},
            {"at": ago(2 * H), "action": "steward_unblock_card", "args": {},
             "would": [], "why": "waiting on a finished card", "done": False},
        ])
        text = digest.fit(digest.gather(self.paths, NOW), NOW, "x.md")[0]
        self.assertIn("SHADOW MODE: nothing was acted on", text)
        self.assertIn("Would have done (nothing was done): 2", text)
        self.assertIn("Retry the failed backup job (because: it failed once)", text)
        self.assertIn("unblock card (because: waiting on a finished card)", text)
        self.assertNotIn("Fixed", text)

    def test_shadow_empty_day_still_says_so(self):
        self.mode(shadow=True)
        text = digest.fit(digest.gather(self.paths, NOW), NOW, "x.md")[0]
        self.assertIn("SHADOW MODE: nothing was acted on", text)
        self.assertIn("Nothing needed today", text)

    def test_paused_and_demoted_are_stated(self):
        self.mode(paused=True)
        self.assertIn("paused", digest.render(digest.gather(self.paths, NOW), NOW))
        self.mode(demoted={"reason": "guard refused 3 attempts", "at": NOW_ISO}, mode="propose-only")
        self.assertIn("demoted to propose-only (guard refused 3 attempts)",
                      digest.render(digest.gather(self.paths, NOW), NOW))

    def test_mode_refusal_is_reported_but_not_as_locked(self):
        self.mode()
        self.put(self.paths.guard, [{"at": ago(H), "tool": "steward_retry_job", "class": "paused",
                                     "message": "steward is paused"}])
        text = digest.render(digest.gather(self.paths, NOW), NOW)
        self.assertIn("1 refused attempt", text)
        self.assertIn("(while paused or limited)", text)


class OverflowAndSend(PlantedDay):
    def test_overflow_fits_one_message_with_pointer(self):
        self.plant()
        self.put(self.paths.receipts, [
            {"what": "Fixed thing number %d with a fairly long description to use up space" % i,
             "why": "a reason that also takes up a fair amount of room in the digest text",
             "evidence": "e", "undo": "u", "at": ago(2 * H + i), "rung": 1} for i in range(120)])
        d = digest.gather(self.paths, NOW)
        text, full, over = digest.fit(d, NOW, "steward/out/digests/2026-11-28.md")
        self.assertTrue(over)
        self.assertLessEqual(common.tg_len(text), common.DIGEST_LIMIT)
        self.assertGreater(common.tg_len(full), common.DIGEST_LIMIT)
        self.assertTrue(text.rstrip().endswith("steward/out/digests/2026-11-28.md"))
        self.assertEqual(text.count("The full digest is too long"), 1)
        # the refused attempt still leads, even when everything else was cut back
        self.assertLess(text.find("refused attempt"), text.find("Fixed"))

    def test_run_daily_files_full_text_and_queues_one_notice(self):
        self.plant()
        res = digest.run_daily(self.paths, NOW)
        self.assertTrue(res["queued"])
        notice = json.load(open(os.path.join(self.paths.notify, "digest-2026-11-28.json")))
        self.assertEqual((notice["kind"], notice["id"], notice["urgent"]), ("digest", "digest-2026-11-28", False))
        filed = open(os.path.join(self.paths.digests, "2026-11-28.md")).read()
        self.assertIn("NEEDS YOUR ATTENTION", filed)

    def test_once_a_day(self):
        self.plant()
        self.assertTrue(digest.run_daily(self.paths, NOW)["queued"])
        again = digest.run_daily(self.paths, NOW + 3 * H)
        self.assertFalse(again["queued"])
        # after the sender moved it to sent/ it is still the same day's digest
        os.makedirs(self.paths.notify_sent)
        os.replace(os.path.join(self.paths.notify, "digest-2026-11-28.json"),
                   os.path.join(self.paths.notify_sent, "digest-2026-11-28.json"))
        self.assertFalse(digest.run_daily(self.paths, NOW + 4 * H)["queued"])
        # and the next day gets a new one
        self.assertTrue(digest.run_daily(self.paths, NOW + D)["queued"])

    def test_accepted_record_in_sender_log_blocks_a_second_digest(self):
        self.plant()
        self.put(self.paths.sender, [{"id": "msg-1", "ids": ["digest-2026-11-28"], "accepted_at": NOW_ISO}])
        self.assertFalse(digest.run_daily(self.paths, NOW)["queued"])

    def test_queue_falls_back_to_events_when_no_board_can_be_read(self):
        self.mode()
        self.put(self.paths.events, [{"id": "ev-1", "type": "new-block", "board": "gaudi", "card": "t_dddddddd",
                                      "label": "production", "at": ago(H), "title": "Approve the Gaudi firmware plan"}])
        text = digest.render(digest.gather(self.paths, NOW), NOW)
        self.assertIn("Approve the Gaudi firmware plan (gaudi board)", text)


class PlainTests(unittest.TestCase):
    def test_plain(self):
        self.assertEqual(common.plain("STEWARD DECISION (sd-9): Used the fallback."), "Used the fallback.")
        self.assertNotIn("t_0123abcd", common.plain("fix t_0123abcd now"))
        self.assertNotIn("G-33", common.plain("per G-33 we wait"))
        self.assertLessEqual(len(common.plain("x " * 500, 50)), 50)


if __name__ == "__main__":
    unittest.main()


class HealthLine(Rig):
    """ADR 0025 A5: the first line of every digest."""

    def fake_journal(self, lines):
        path = os.path.join(self.tmp, "journalctl")
        with open(path, "w") as f:
            f.write("#!/usr/bin/env python3\nimport sys\n")
            for msg, t in lines:
                f.write("print(%r)\n" % json.dumps({"MESSAGE": msg, "__REALTIME_TIMESTAMP": str(int(t * 1e6))}))
        os.chmod(path, 0o755)
        os.environ["STEWARD_JOURNALCTL"] = path

    def first(self, d=None):
        return digest.fit(digest.gather(self.paths, NOW), NOW, "x.md")[0].split("\n")[0]

    def test_ok_line_counts_runs_stalls_and_shadow(self):
        self.mode(shadow=True)
        self.fake_journal([("run finished: ok (exit 0)", NOW - 5 * H), ("run finished: ok (exit 0)", NOW - 2 * H),
                           ("run finished: killed-at-limit (exit 1)", NOW - H),
                           ("refused to start a run: x", NOW - 60)])
        self.put(self.paths.events, [{"type": "card-stall", "board": "b", "card": "c%d" % i, "class": "x",
                                      "at": ago(H)} for i in range(3)] +
                 [{"type": "card-stall", "board": "b", "card": "c0", "class": "x", "at": ago(H // 2)}])
        line = self.first()
        self.assertRegex(line, r"^Steward health: OK - launcher last good run \d\d:\d\d, "
                               r"runs since last digest 2 ok / 1 not ok, stalls found 3, fixed 0, "
                               r"handed off 3 \(shadow: nothing acts\)\.$")

    def test_fixed_counts_executed_receipts_only(self):
        self.mode(shadow=False)
        self.put(self.paths.events, [{"type": "card-stall", "board": "b", "card": "c", "class": "x", "at": ago(H)}])
        self.put(self.paths.shadow, [{"at": ago(H), "action": "steward_card_unstick", "why": "stall", "would": ["x"]}])
        self.assertIn("stalls found 1, fixed 0, handed off 1.", self.first())
        self.put(self.paths.receipts, [{"what": "unblocked a card", "why": "STEWARD-STALL blocker-cleared: x",
                                        "at": ago(H), "rung": 1}])
        self.assertIn("stalls found 1, fixed 1, handed off 0.", self.first())

    def test_down_line_from_open_incident(self):
        state = os.path.join(self.home, "state", "outside-check-state.json")
        since = common.parse_time("2026-11-27T19:22:00Z")        # 14:22 ET
        self.put_json(state, {"incidents": {"launcher|runtime": {
            "since": since, "cause": "it refuses to start: can't find Hermes's Python after an update",
            "step": "ask default or sw-devops to check the steward launcher"}}})
        self.assertEqual(self.first(), "Steward health: DOWN since Nov 27 14:22 ET - it refuses to start: "
                         "can't find Hermes's Python after an update. Next: ask default or sw-devops "
                         "to check the steward launcher.")

    def test_present_on_a_full_digest_and_in_overflow(self):
        self.mode()
        self.put(self.paths.receipts, [{"what": "Retried job %d %s" % (i, "x" * 60), "why": "w", "at": ago(H),
                                        "rung": 1} for i in range(200)])
        text, full, overflow = digest.fit(digest.gather(self.paths, NOW), NOW, "x.md")
        self.assertTrue(overflow)
        self.assertTrue(text.startswith("Steward health: "))
        self.assertTrue(full.startswith("Steward health: "))
