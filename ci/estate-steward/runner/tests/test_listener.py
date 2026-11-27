import json
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from helpers import RunnerCase, OPERATOR  # noqa: E402
import listener as listener_mod  # noqa: E402
import runner_common as rc  # noqa: E402


class ListenerTest(RunnerCase):
    def listener(self):
        return listener_mod.Listener(self.paths)

    def send_and_poll(self, text, chat_id=OPERATOR):
        self.tg.inject(text, chat_id=chat_id)
        n = self.listener().poll_once()
        return n

    def test_pause_writes_mode_within_one_poll(self):
        n = self.send_and_poll("steward pause")
        self.assertEqual(n, 1)
        mode = rc.read_mode(self.paths)
        self.assertTrue(mode["paused"])
        self.assertEqual(mode["updated_by"], "operator-listener")
        self.assertTrue(any("paused" in t for t in self.tg.texts()))

    def test_resume_clears_pause(self):
        self.send_and_poll("steward pause")
        self.send_and_poll("steward resume")
        self.assertFalse(rc.read_mode(self.paths)["paused"])

    def test_promote_lifts_demotion(self):
        rc.update_mode(self.paths, "collector", demoted={"reason": "guard-refusals",
                                                         "at": rc.now_iso()})
        self.send_and_poll("steward promote")
        self.assertIsNone(rc.read_mode(self.paths)["demoted"])

    def test_veto_and_hold_records(self):
        self.send_and_poll("no sv-104")
        self.send_and_poll("steward hold")
        recs = rc.read_jsonl(self.paths.veto)
        self.assertEqual([r["action"] for r in recs], ["veto", "hold"])
        self.assertEqual(recs[0]["id"], "sv-104")

    def test_overturn_recorded(self):
        self.send_and_poll("overturn sd-0421")
        recs = rc.read_jsonl(self.paths.overturns)
        self.assertEqual(recs[0]["target"], "sd-0421")

    def test_other_text_saved_as_note_with_one_line_ack(self):
        n = self.send_and_poll("push the qa branch tonight, then archive the spike cards")
        self.assertEqual(n, 1)
        notes = rc.read_jsonl(self.paths.notes)
        self.assertEqual(len(notes), 1)
        self.assertIn("archive the spike cards", notes[0]["text"])
        self.assertEqual(len(self.tg.texts()), 1)            # one line, one message
        self.assertNotIn("\n", self.tg.texts()[0].strip())

    def test_token_shaped_text_dropped_unsaved(self):
        secret = "sk-ABCDEFGHIJKLMNOPQRSTUVWXYZ01234567890"
        n = self.send_and_poll("save this: %s" % secret)
        self.assertEqual(n, 1)
        self.assertEqual(rc.read_jsonl(self.paths.notes), [])
        blob = self.state_files_text()
        self.assertNotIn(secret, blob)                       # nowhere in the state root
        reply = self.tg.texts()[0]
        self.assertIn("not stored", reply.lower())
        self.assertIn("change", reply.lower())

    def test_token_shapes_variants(self):
        for text in ("ghp_" + "A1" * 20,
                     "AKIA" + "ABCD1234EFGH5678",
                     "api_key = supersecretvalue123",
                     "xoxb-1234567890abcdef",
                     "A" * 48,
                     "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjM0NTY3ODkwIn0.sig"):
            self.assertTrue(listener_mod.looks_like_secret(text), text)

    def test_plain_notes_are_not_secret_shaped(self):
        for text in ("steward looks good today",
                     "the collector ran 42 times this hour on board software-co",
                     "close card t_12345678 and archive the rest"):
            self.assertFalse(listener_mod.looks_like_secret(text), text)

    def test_other_chat_id_ignored_entirely(self):
        n = self.send_and_poll("steward pause", chat_id=999999)
        self.assertEqual(n, 0)
        self.assertFalse(rc.read_mode(self.paths)["paused"])
        self.assertEqual(self.tg.texts(), [])                # no reply either
        self.assertEqual(rc.read_jsonl(self.paths.notes), [])

    def test_offset_persisted_old_updates_not_replayed(self):
        self.send_and_poll("steward pause")
        self.send_and_poll("steward resume")
        # a fresh listener must not re-handle the pause (offset state)
        fresh = listener_mod.Listener(self.paths)
        n = fresh.poll_once()
        self.assertEqual(n, 0)
        self.assertFalse(rc.read_mode(self.paths)["paused"])

    def test_commands_case_and_space_tolerant(self):
        self.send_and_poll("  Steward PAUSE  ")
        self.assertTrue(rc.read_mode(self.paths)["paused"])


if __name__ == "__main__":
    unittest.main()
