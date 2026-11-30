import json
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from helpers import RunnerCase, OPERATOR  # noqa: E402
import listener as listener_mod  # noqa: E402
import runner_common as rc  # noqa: E402


class HonestAckTest(RunnerCase):
    """t_9a198935: a note ack must state what the steward will actually do.

    While the control file says propose-only and/or shadow, an ack like
    "the next steward run will see it" implies pending action. It must say
    the task changes nothing until the operator's yes.
    """

    def set_mode(self, mode, shadow):
        rc.atomic_write(self.paths.mode, json.dumps({
            "mode": mode, "shadow": shadow, "paused": False, "demoted": None,
            "updated_by": "test", "updated_at": "2026-11-30T00:00:00Z"}))

    def poll_note(self):
        self.tg.inject("sweep the reply-probe boards tonight", chat_id=OPERATOR)
        self.assertEqual(listener_mod.Listener(self.paths).poll_once(), 1)
        return self.tg.texts()[0]

    def test_propose_only_shadow_ack_says_nothing_will_act(self):
        self.set_mode("propose-only", True)
        ack = self.poll_note()
        self.assertIn("propose-only", ack)
        self.assertIn("shadow", ack)
        self.assertNotIn("the next steward run will see it", ack)
        self.assertTrue(ack.strip().startswith("noted"))
        self.assertNotIn("\n", ack.strip())          # still one line

    def test_active_unshadowed_ack_promises_the_run(self):
        self.set_mode("active", False)
        ack = self.poll_note()
        self.assertIn("the next steward run will see it", ack)

    def test_unreadable_mode_keeps_plain_ack(self):
        os.remove(self.paths.mode)
        ack = self.poll_note()
        self.assertIn("the next steward run will see it", ack)


if __name__ == "__main__":
    unittest.main()
