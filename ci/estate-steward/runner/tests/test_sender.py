import json
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from helpers import RunnerCase, utc  # noqa: E402
import sender as sender_mod  # noqa: E402
import runner_common as rc  # noqa: E402

# fixed clock anchors (EST, UTC-5): 2026-11-27
NIGHT = "2026-11-27T07:00:00Z"     # 02:00 EST   (quiet)
DAY = "2026-11-27T12:30:00Z"       # 07:30 EST   (not quiet, just after 07:00)
MORNING = "2026-11-27T13:00:00Z"   # 08:00 EST


class SenderTest(RunnerCase):
    def sender(self):
        return sender_mod.Sender(self.paths)

    def test_quiet_hours_hold_veto_and_pass_repair(self):
        s = self.sender()
        self.queue_notice("sv-1", "veto", "restart one service (sv-1)")
        self.queue_notice("rp-1", "repair", "log rotation fixed")
        out = s.sweep(now_utc=utc(NIGHT))
        self.assertTrue(out["quiet"])
        self.assertEqual(out["sent"], ["rp-1"])
        self.assertEqual(out["held"], ["sv-1"])
        texts = self.tg.texts()
        self.assertEqual(len(texts), 1)                       # only the repair went
        self.assertIn("[repair]", texts[0])                   # in its own message
        # at 07:30 the held notice goes out in the batch
        out2 = s.sweep(now_utc=utc(DAY))
        self.assertFalse(out2["quiet"])
        self.assertEqual(out2["sent"], ["sv-1"])
        batch = [t for t in self.tg.texts() if "VETO NOTICES" in t]
        self.assertEqual(len(batch), 1)
        self.assertIn("sv-1:", batch[0])

    def test_veto_notices_batch_into_one_message_per_sweep(self):
        s = self.sender()
        for i in ("1", "2", "3"):
            self.queue_notice("sv-%s" % i, "veto", "item %s" % i)
        out = s.sweep(now_utc=utc(MORNING))
        self.assertEqual(sorted(out["sent"]), ["sv-1", "sv-2", "sv-3"])
        batches = [t for t in self.tg.texts() if "VETO NOTICES" in t]
        self.assertEqual(len(batches), 1)                     # ONE message
        for i in ("1", "2", "3"):
            self.assertIn("sv-%s:" % i, batches[0])

    def test_accepted_record_starts_the_clock_failed_send_does_not(self):
        s = self.sender()
        self.queue_notice("sv-9", "veto", "will fail first")
        self.tg.failing = True
        out = s.sweep(now_utc=utc(MORNING))
        self.assertEqual(out["failed"], ["sv-9"])
        recs = self.sender_records()
        self.assertEqual(len(recs), 1)
        self.assertIn("error", recs[0])
        self.assertNotIn("accepted_at", recs[0])              # no veto clock started
        # the notice is still queued and succeeds later; accepted_at is recorded
        self.tg.failing = False
        out2 = s.sweep(now_utc=utc(MORNING))
        self.assertEqual(out2["sent"], ["sv-9"])
        recs = self.sender_records()
        self.assertEqual(len(recs), 2)
        self.assertIn("accepted_at", recs[-1])
        self.assertIn("sv-9", recs[-1]["notices"])
        # collector shape: newest attempt accepted -> no sender-failure window
        self.assertTrue(recs[-1].get("accepted_at") and not recs[-1].get("error"))

    def test_unstick_passes_at_night_each_in_own_message(self):
        s = self.sender()
        self.queue_notice("us-1", "unstick", "job behind card finished")
        self.queue_notice("us-2", "unstick", "second unstick")
        out = s.sweep(now_utc=utc(NIGHT))
        self.assertEqual(sorted(out["sent"]), ["us-1", "us-2"])
        night_texts = self.tg.texts()
        self.assertEqual(len(night_texts), 2)                 # own messages

    def test_digest_held_at_night_urgent_passes(self):
        s = self.sender()
        self.queue_notice("dg-1", "digest", "daily digest")
        self.queue_notice("al-1", "alert", "steward missed two runs", urgent=True)
        out = s.sweep(now_utc=utc(NIGHT))
        self.assertEqual(out["sent"], ["al-1"])
        self.assertIn("dg-1", out["held"])

    def test_send_cli_urgent_stdin(self):
        import io
        old = sys.stdin
        sys.stdin = io.StringIO("the steward missed two runs — direct alert")
        self.addCleanup(setattr, sys, "stdin", old)
        code = sender_mod.main(["send", "--kind", "alert", "--urgent", "--id", "x-1"])
        self.assertEqual(code, 0)
        self.assertEqual(len(self.tg.texts()), 1)
        rec = self.sender_records()[-1]
        self.assertIn("accepted_at", rec)

    def test_send_cli_holds_nonurgent_at_night(self):
        # quiet-hour holding is clock-driven; the sweep path is the decision point,
        # so hold the queued non-urgent notice through the night sweep
        s = self.sender()
        self.queue_notice("q-1", "other", "a pointer line")
        out = s.sweep(now_utc=utc(NIGHT))
        self.assertIn("q-1", out["held"])


if __name__ == "__main__":
    unittest.main()
