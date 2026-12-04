"""The card-stall check (ADR 0025 A2): six classes, the exclusions, the episode
stages 1->2->3 and the cap, plus the plain notice sentences of A4."""
import os
import unittest

from helpers import NOW, Home

from steward_collector import common
from steward_collector.checks import stall_checks as sc

M = 60
H = 3600


class StallTest(Home):
    """One class at a time: fires past its threshold, stays quiet inside it."""

    def stalls(self, now=NOW):
        res = self.run_check(sc.card_stall, now)
        for e in res["events"]:
            self.assertEqual(e["type"], "card-stall")
            self.assertIn(e["class"], sc.CLASSES)
        return sorted(res["events"], key=lambda e: (e["card"], e.get("stage")))

    def of(self, got, cls):
        return [e for e in got if e["class"] == cls]

    def running(self, board, tid, age=3 * H, hb_age=2 * M, note_age=10 * M):
        """A running card that heartbeats and posted a note note_age ago."""
        self.card(board, tid, "running", age=age, heartbeat_age=hb_age)
        self.comment(board, tid, "a progress note", age=note_age)

    # -- ready-unclaimed (900 s)
    def test_ready_unclaimed_fires_only_past_15_min(self):
        self.card("software-co", "t_11111112", "ready", age=14 * M, title="young")
        self.event("software-co", "t_11111112", "promoted", age=14 * M)
        self.card("software-co", "t_11111113", "ready", age=20 * M, title="feed check")
        self.event("software-co", "t_11111113", "promoted", age=20 * M)
        got = self.of(self.stalls(), "ready-unclaimed")
        self.assertEqual([e["card"] for e in got], ["t_11111113"])
        ev = got[0]
        self.assertEqual((ev["stage"], ev["threshold_s"]), (1, 900))
        self.assertTrue(ev["evidence"][0]["event_id"])
        self.assertEqual(ev["since"], common.iso(NOW - 20 * M))
        self.assertTrue(ev["label_why"])

    def test_a_claim_after_the_ready_move_silences_it(self):
        self.card("software-co", "t_11111115", "ready", age=H)
        self.event("software-co", "t_11111115", "promoted", age=H)
        self.event("software-co", "t_11111115", "claimed", age=H - 10)   # claimed seconds later
        self.assertEqual(self.stalls(), [])

    # -- running-no-heartbeat (1200 s)
    def test_running_without_heartbeat_fires_after_20_min(self):
        self.running("software-co", "t_22222221", hb_age=19 * M)
        self.assertEqual(self.of(self.stalls(), "running-no-heartbeat"), [])
        self.running("software-co", "t_22222222", hb_age=21 * M, note_age=5 * M)
        got = self.of(self.stalls(), "running-no-heartbeat")
        self.assertEqual([e["card"] for e in got], ["t_22222222"])

    def test_a_running_card_without_any_heartbeat_fires_from_start(self):
        self.card("software-co", "t_22222224", "running", age=H, started_age=H)
        self.comment("software-co", "t_22222224", "started", age=H)
        got = self.of(self.stalls(), "running-no-heartbeat")
        self.assertEqual([e["card"] for e in got], ["t_22222224"])
        self.assertEqual(got[0]["evidence"][0]["text"], "started, never heartbeated")

    # -- running-no-note (2700 s), the note clock is separate from the beat clock
    def test_running_no_note_fires_after_45_min_of_silent_beats(self):
        self.running("software-co", "t_33333331", note_age=44 * M)      # 44 min: not yet
        self.assertEqual(self.of(self.stalls(), "running-no-note"), [])
        self.running("software-co", "t_33333333", note_age=46 * M)
        got = self.of(self.stalls(), "running-no-note")
        self.assertEqual([e["card"] for e in got], ["t_33333333"])
        self.assertEqual(got[0]["threshold_s"], 2700)

    def test_a_noted_heartbeat_counts_as_progress(self):
        self.card("software-co", "t_33333334", "running", age=3 * H, heartbeat_age=1 * M)
        self.comment("software-co", "t_33333334", "a note", age=50 * M)
        self.event("software-co", "t_33333334", "heartbeat", age=10 * M, payload={"note": "halfway"})
        self.assertEqual(self.of(self.stalls(), "running-no-note"), [])

    def test_a_dead_beat_is_no_heartbeat_not_no_note(self):
        self.running("software-co", "t_33333335", hb_age=2 * H, note_age=3 * H)
        self.assertEqual({e["class"] for e in self.stalls()}, {"running-no-heartbeat"})

    # -- dead-claim (300 s): the bound worker pid is gone
    def dead_pid(self):
        import subprocess
        p = subprocess.Popen(["true"])
        p.wait()
        return p.pid

    def test_dead_claim_fires_when_the_worker_pid_is_gone(self):
        self.running("software-co", "t_44444441", hb_age=6 * M)
        self.event("software-co", "t_44444441", "worker_bound", age=H,
                   payload={"pid": self.dead_pid()})
        got = self.of(self.stalls(), "dead-claim")
        self.assertEqual([e["card"] for e in got], ["t_44444441"])
        self.assertIn("gone", got[0]["evidence"][0]["text"])

    def test_a_live_worker_pid_is_not_a_dead_claim(self):
        self.running("software-co", "t_44444442", hb_age=6 * M)
        self.event("software-co", "t_44444442", "worker_bound", age=H,
                   payload={"pid": os.getpid()})                          # this pid is alive
        self.assertEqual(self.of(self.stalls(), "dead-claim"), [])

    def test_a_recent_heartbeat_holds_the_dead_claim(self):
        self.running("software-co", "t_44444443", hb_age=2 * M)
        self.event("software-co", "t_44444443", "worker_bound", age=H, payload={"pid": self.dead_pid()})
        self.assertEqual(self.of(self.stalls(), "dead-claim"), [])

    def test_a_worker_bound_on_another_boot_is_not_marked_dead(self):
        self.running("software-co", "t_44444444", hb_age=6 * M)
        self.event("software-co", "t_44444444", "worker_bound", age=H,
                   payload={"pid": 4000002,
                            "started_at": "ffffffff-1111-2222-3333-444455556666:9|12345"})
        self.assertEqual(self.of(self.stalls(), "dead-claim"), [])

    # -- promotable-todo (600 s after the last parent finished)
    def test_promotable_todo_fires_10_min_after_the_parent_finished(self):
        self.card("software-co", "t_55555550", "done", age=5 * H)
        self.set_done("software-co", "t_55555550", done_age=9 * M)
        self.card("software-co", "t_55555551", "todo", age=5 * H, parents=["t_55555550"])
        self.assertEqual(self.of(self.stalls(), "promotable-todo"), [])
        self.card("software-co", "t_55555552", "done", age=6 * H)
        self.set_done("software-co", "t_55555552", done_age=11 * M)
        self.card("software-co", "t_55555553", "todo", age=6 * H, parents=["t_55555552"])
        got = self.of(self.stalls(), "promotable-todo")
        self.assertEqual([e["card"] for e in got], ["t_55555553"])
        self.assertEqual(got[0]["threshold_s"], 600)
        self.assertIn("parent finished (t_55555552)", got[0]["evidence"][0]["text"])

    def test_todo_with_an_open_parent_is_left_alone(self):
        self.running("software-co", "t_55555554")
        self.card("software-co", "t_55555555", "todo", age=5 * H, parents=["t_55555554"])
        self.assertEqual(self.stalls(), [])

    # -- blocker-cleared (3600 s after the clearing evidence)
    def blocked(self, board, tid, block_age=2 * H, assignee="g02-ops", title="the air-gap card"):
        self.card(board, tid, "blocked", age=block_age, block_kind="needs_input",
                  assignee=assignee, title=title)
        self.event(board, tid, "blocked", age=block_age, payload={"kind": "needs_input"})

    def test_blocker_cleared_by_a_clearing_comment_fires_after_60_min(self):
        self.blocked("gargantua02", "t_66666661")
        self.comment("gargantua02", "t_66666661",
                     "ROUTE READY (from kanban-board-architect, main-board card t_d65fedd7): "
                     "g02-ops can now restart services. Re-run this card.",
                     age=H + 30 * M, author="kanban-board-architect")
        self.blocked("gargantua02", "t_66666662")
        self.comment("gargantua02", "t_66666662", "UNBLOCK RELAY -> g02-butler: please unblock it.",
                     age=55 * M, author="kanban-board-architect")           # inside the hour
        got = self.of(self.stalls(), "blocker-cleared")
        self.assertEqual([e["card"] for e in got], ["t_66666661"])
        self.assertEqual(got[0]["threshold_s"], 3600)
        self.assertEqual(got[0]["since"], common.iso(NOW - (H + 30 * M)))
        self.assertIn("t_d65fedd7", got[0]["evidence"][0]["text"])
        self.assertEqual(got[0]["evidence"][0]["comment_id"] > 0, True)

    def test_a_clearing_comment_by_the_assignee_does_not_count(self):
        self.blocked("gargantua02", "t_66666663", assignee="g02-ops")
        self.comment("gargantua02", "t_66666663", "ROUTE READY", age=3 * H, author="g02-ops")
        self.assertEqual(self.of(self.stalls(), "blocker-cleared"), [])

    def test_a_clearing_comment_before_the_block_does_not_count(self):
        self.blocked("gargantua02", "t_66666664", block_age=H)
        self.comment("gargantua02", "t_66666664", "ROUTE READY", age=2 * H, author="default")
        self.assertEqual(self.of(self.stalls(), "blocker-cleared"), [])

    def test_a_linked_card_finished_after_the_block_clears_it(self):
        self.blocked("gargantua02", "t_66666665", block_age=90 * M)
        self.card("gargantua02", "t_66666666", "done", age=3 * H)
        self.set_done("gargantua02", "t_66666666", done_age=70 * M)
        self.link("gargantua02", "t_66666666", "t_66666665")
        got = self.of(self.stalls(), "blocker-cleared")
        self.assertEqual([e["card"] for e in got], ["t_66666665"])
        self.assertIn("t_66666666 finished", got[0]["evidence"][0]["text"])

    def test_a_reblock_makes_old_clearing_text_stale(self):
        self.blocked("gargantua02", "t_66666667", block_age=3 * H)
        self.comment("gargantua02", "t_66666667", "UNBLOCK RELAY", age=170 * M, author="default")
        self.event("gargantua02", "t_66666667", "unblocked", age=160 * M)
        self.event("gargantua02", "t_66666667", "blocked", age=2 * H)       # blocked again
        self.assertEqual(self.of(self.stalls(), "blocker-cleared"), [])

    # -- exclusions: parked by design, counted in the notes
    def test_every_exclusion_silences_its_card(self):
        self.card("gaudi", "t_77777701", "scheduled", age=5 * H)
        self.card("gaudi", "t_77777702", "triage", age=5 * H)
        cases = {
            "t_77777703": None,      # STALL-DEFER 24h: holds
            "t_77777704": None,      # NUDGE-DEFER 1h: inside, holds
            "t_77777705": "fires",   # NUDGE-DEFER 10m: expired, fires
            "t_77777706": None,      # OPERATOR HOLD: holds
        }
        for tid, defer in cases.items():
            self.card("gaudi", tid, "ready", age=5 * H)
            self.event("gaudi", tid, "promoted", age=5 * H)
        self.comment("gaudi", "t_77777703", "STALL-DEFER 24h", age=30 * M)
        self.comment("gaudi", "t_77777704", "NUDGE-DEFER 1h", age=30 * M)
        self.comment("gaudi", "t_77777705", "NUDGE-DEFER 10m", age=30 * M)
        self.comment("gaudi", "t_77777706", "OPERATOR HOLD (2026-12-01): wait for me", age=10 * M)
        self.card("gaudi", "t_77777707", "ready", age=5 * H, title="IDEA (PARKED) until spring")
        self.event("gaudi", "t_77777707", "promoted", age=5 * H)
        self.card("gaudi", "t_77777708", "ready", age=5 * H, assignee="decision-desk")
        self.event("gaudi", "t_77777708", "promoted", age=5 * H)
        self.card("gaudi", "t_77777709", "ready", age=5 * H, title="DECISION: which target")
        self.event("gaudi", "t_77777709", "promoted", age=5 * H)
        self.card("gaudi", "t_77777710", "ready", age=5 * H)
        self.event("gaudi", "t_77777710", "promoted", age=5 * H)
        self.jsonl(os.path.join(self.paths.control, "queue.jsonl"),
                   {"board": "gaudi", "card": "t_77777710"})
        self.card("gaudi", "t_77777711", "ready", age=5 * H)
        self.event("gaudi", "t_77777711", "promoted", age=5 * H)
        self.jsonl(self.paths.claims, {"board": "gaudi", "card": "t_77777711",
                                       "at": common.iso(NOW - 5 * M)})
        # the stall-sentinel notice mentions STALL-DEFER mid-sentence: not a defer
        self.card("gaudi", "t_77777712", "ready", age=5 * H)
        self.event("gaudi", "t_77777712", "promoted", age=5 * H)
        self.comment("gaudi", "t_77777712",
                     "STALL-SENTINEL: New input posted on a stopped card.\n"
                     "(snooze with a `STALL-DEFER 24h` comment.)", age=10 * M, author="stall-sentinel")
        got = [e["card"] for e in self.of(self.stalls(), "ready-unclaimed")]
        self.assertEqual(got, ["t_77777705", "t_77777712"])

    def test_exclusions_are_counted_in_the_notes(self):
        self.card("gaudi", "t_88888801", "scheduled", age=5 * H)
        self.card("gaudi", "t_88888802", "ready", age=5 * H, title="X (PARKED)")
        self.event("gaudi", "t_88888802", "promoted", age=5 * H)
        res = self.run_check(sc.card_stall)
        self.assertTrue(any("scheduled/triage" in n for n in res["notes"]), res["notes"])
        self.assertTrue(any("parked-title" in n for n in res["notes"]), res["notes"])

    # -- episodes: stage 1, 2, 3 at 1x, 4x, 12x — and never a fourth
    def test_episode_stages_1_2_3_and_the_cap(self):
        self.card("software-co", "t_99999991", "ready", age=2 * H, title="feed check")
        self.event("software-co", "t_99999991", "promoted", age=16 * M)  # 1x passed, 4x not yet
        got = self.stalls()
        self.assertEqual([(e["class"], e["stage"]) for e in got], [("ready-unclaimed", 1)])
        self.assertEqual(self.stalls(NOW + 5 * M), [])                   # stage 1 said once
        got = self.stalls(NOW + 60 * M)                                  # >= 4x900 s
        self.assertEqual([e["stage"] for e in got], [2])
        got = self.stalls(NOW + 3 * H)                                   # >= 12x900 s
        self.assertEqual([e["stage"] for e in got], [3])
        self.assertEqual(self.stalls(NOW + 3 * 86400), [])               # never a fourth

    def test_a_moving_card_starts_a_new_episode(self):
        self.card("software-co", "t_99999992", "ready", age=H, title="feed check")
        self.event("software-co", "t_99999992", "promoted", age=16 * M)
        self.assertEqual([e["stage"] for e in self.stalls()], [1])
        self.event("software-co", "t_99999992", "promoted", age=-60)     # NOW + 60: moved again
        got = [e for e in self.stalls(NOW + 60 + 16 * M) if e["card"] == "t_99999992"]
        self.assertEqual([e["stage"] for e in got], [1])
        self.assertEqual(got[0]["since"], common.iso(NOW + 60))

    # -- per-board thresholds
    def test_board_override_widens_the_threshold(self):
        self.running("gaudi", "t_aaaaaaa1", note_age=50 * M)             # 50 min: gaudi holds at 90
        self.assertEqual(self.of(self.stalls(), "running-no-note"), [])
        self.running("software-co", "t_aaaaaaa2", note_age=50 * M)       # default 45: fires
        self.assertEqual([e["card"] for e in self.of(self.stalls(), "running-no-note")],
                         ["t_aaaaaaa2"])

    # -- loop guard (the existing one) holds stall events too
    def test_two_interventions_in_a_day_hold_the_stall_event(self):
        self.card("software-co", "t_ccccccc1", "ready", age=H)
        self.event("software-co", "t_ccccccc1", "promoted", age=H)
        for h in (10, 3):
            self.jsonl(self.paths.receipts, {"what": "rerouted t_ccccccc1",
                                             "at": common.iso(NOW - h * 3600)})
        self.assertEqual(self.stalls(), [])
        guard = common.read_jsonl(self.paths.loop_guard)
        self.assertEqual([(g["card"], g["guard"]) for g in guard],
                         [("t_ccccccc1", "intervention-limit")])

    def test_the_board_database_stays_byte_identical(self):
        self.card("software-co", "t_bbbbbbb1", "ready", age=H)
        self.event("software-co", "t_bbbbbbb1", "promoted", age=H)
        with open(self.db("software-co"), "rb") as f:
            before = f.read()
        self.stalls()
        with open(self.db("software-co"), "rb") as f:
            self.assertEqual(f.read(), before)


class NoticeTest(unittest.TestCase):
    """A4: one plain sentence per event — no card ids, no rule numbers, the
    butler named, the evidence in words."""

    def base(self, **kw):
        ev = {"id": "ev-abc123def456", "type": "card-stall", "board": "gargantua02",
              "card": "t_2d3eecf1", "label": "filing", "at": "2026-12-02T04:23:30Z",
              "class": "blocker-cleared", "since": "2026-12-02T03:23:03Z", "threshold_s": 3600,
              "stage": 1, "title": "G02-AIRGAP-PACKAGE-BUILD: refresh the air-gap deployment "
                                   "package for the 6-node assembly",
              "evidence": [{"comment_id": 2520, "at": "2026-12-02T03:23:03Z",
                            "text": "kanban-board-architect: ROUTE READY from main-board card"}]}
        ev.update(kw)
        return ev

    def test_blocker_cleared_sentence(self):
        text = sc.stall_sentence(self.base())
        self.assertTrue(text.startswith("gargantua02: 'G02-AIRGAP-PACKAGE-BUILD"), text)
        self.assertIn("stuck 1 h after its blocker cleared", text)
        self.assertIn("route ready 22:23", text)
        self.assertIn("I can't unblock this kind of stop; g02-butler should unblock it", text)
        self.assertNotIn("t_2d3eecf1", text)                    # no card ids
        self.assertLessEqual(len(text.split("'")[1]), 60)       # title clipped to 60

    def test_other_classes_name_the_butler(self):
        for cls, board, needle in (("ready-unclaimed", "software-co", "swco-butler"),
                                   ("running-no-heartbeat", "gaudi", "gaudi-butler"),
                                   ("running-no-note", "default", "default"),
                                   ("dead-claim", "skipjack", "skipjack-butler"),
                                   ("promotable-todo", "skipjack-prototype", "sjproto-butler")):
            text = sc.stall_sentence(self.base(board=board, **{"class": cls}))
            self.assertIn(needle, text, "%s -> %s" % (cls, text))
            self.assertNotIn("t_2d3eecf1", text)

    def test_duration_words(self):
        self.assertEqual(sc._how_long(45), "1 min")
        self.assertEqual(sc._how_long(3600), "1 h")
        self.assertEqual(sc._how_long(3 * 86400), "3 days")

    def test_more_than_five_stalls_in_one_tick_become_one_item(self):
        import shutil
        import tempfile
        from steward_collector import common as c
        tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp, True)
        paths = c.Paths(tmp)
        paths.ensure()
        os.makedirs(paths.out, exist_ok=True)
        events = [self.base(id="ev-%012d" % i, board="gaudi") for i in range(7)]
        written = sc.queue_stall_notices(paths, events, 1796185410)
        files = [f for f in os.listdir(os.path.join(paths.out, "notify")) if f.endswith(".json")]
        self.assertEqual(len(files), 1)
        self.assertTrue(files[0].startswith("stall-batch-"))
        self.assertEqual(len(written), 1)
        item = c.read_json(os.path.join(paths.out, "notify", files[0]))
        self.assertIn("7 cards look stuck", item["text"])
        # each stall now carries an "I would:" line that may also name the butler
        self.assertGreaterEqual(item["text"].count("gaudi-butler"), 7)
        # a second tick with the same events writes nothing new
        self.assertEqual(sc.queue_stall_notices(paths, events, 1796185470), written)
        self.assertEqual(len(os.listdir(os.path.join(paths.out, "notify"))), 1)


class WouldDoTest(unittest.TestCase):
    """Every card-stall notice carries exactly one 'I would:' line (report-only)."""

    def base(self, **kw):
        ev = {"id": "ev-abc123def456", "type": "card-stall", "board": "gargantua02",
              "card": "t_2d3eecf1", "label": "normal",
              "at": "2026-12-02T04:23:30Z", "class": "blocker-cleared",
              "since": "2026-12-02T03:23:03Z", "threshold_s": 3600,
              "stage": 1, "title": "G02-AIRGAP-PACKAGE-BUILD: refresh the air-gap package",
              "evidence": [{"comment_id": 1, "at": "2026-12-02T03:23:03Z", "text": "ROUTE READY"}]}
        ev.update(kw)
        return ev

    def test_each_class_carries_one_would_line(self):
        for cls, needle in (
            ("dead-claim", "I would: reclaim"),
            ("running-no-heartbeat", "I would: reclaim"),
            ("blocker-cleared", "I would: file one handoff card to"),
            ("promotable-todo", "I would: file one handoff card to"),
            ("ready-unclaimed", "I would: nothing"),
            ("running-no-note", "I would: nothing"),
        ):
            ev = self.base(board="gargantua02", **{"class": cls})
            text = sc.stall_sentence(ev)
            self.assertEqual(text.count("I would:"), 1, f"{cls} missing I would: line: {text}")
            self.assertIn(needle, text, f"{cls}: {text}")
            self.assertNotIn("t_2d3eecf1", text)

    def test_transient_blocker_cleared_says_release(self):
        ev = self.base(board="software-co", **{"class": "blocker-cleared", "block_kind": "transient"})
        text = sc.stall_sentence(ev)
        self.assertIn("I would: release", text)

    def test_handoff_class_names_the_butler(self):
        for board, butler in (("gargantua02", "g02-butler"), ("gaudi", "gaudi-butler"),
                              ("software-co", "swco-butler")):
            ev = self.base(board=board, **{"class": "blocker-cleared"})
            self.assertIn(butler, sc.stall_sentence(ev), board)
            ev2 = self.base(board=board, **{"class": "promotable-todo"})
            self.assertIn(butler, sc.stall_sentence(ev2), board)

    def test_main_board_is_report_only(self):
        for cls in sc.CLASSES:
            ev = self.base(board="default", **{"class": cls})
            text = sc.stall_sentence(ev)
            self.assertIn("I would: nothing", text, cls)
            self.assertIn("main board", text.lower(), cls)

    def test_limits_echo_when_capped(self):
        ev = self.base(board="software-co", **{"class": "dead-claim"})
        line = sc.would_do_line(ev, blocked_reason="the 2/card/day cap (already 2 interventions today)")
        self.assertIn("I would: reclaim", line)
        self.assertIn("would be blocked by the 2/card/day cap", line)

    def test_limits_echo_in_sentence(self):
        ev = self.base(board="software-co", **{"class": "dead-claim",
                         "would_blocked": "the 2/card/day cap"})
        text = sc.stall_sentence(ev)
        self.assertIn("would be blocked by the 2/card/day cap", text)
        self.assertEqual(text.count("I would:"), 1)

    def test_notices_stay_plain_english(self):
        for cls in sc.CLASSES:
            ev = self.base(**{"class": cls})
            text = sc.stall_sentence(ev)
            # no card ids in the visible text
            self.assertNotIn("t_2d3eecf1", text)
            # no raw rule numbers like G-06
            self.assertNotIn("G-", text)


if __name__ == "__main__":
    unittest.main()
