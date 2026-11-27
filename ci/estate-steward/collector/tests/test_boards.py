import hashlib
import os
import sqlite3
import sys
import unittest

from helpers import NOW, Home

from steward_collector import boards, common
from steward_collector.checks import board_checks as bc

M = 60


def read(path):
    with open(path) as f:
        return f.read()


def sha(path):
    with open(path, "rb") as f:
        return hashlib.sha256(f.read()).hexdigest()


class IdleTest(Home):
    """Design 3.5: idle = no heartbeat, comment or status change for 20 minutes, or
    sitting in ready, blocked or review with nobody acting."""

    def idle_cards(self, now=NOW):
        res = self.run_check(bc.card_idle, now)
        for e in res["events"]:
            self.assertEqual(e["type"], "card-idle")
        return sorted(e["card"] for e in res["events"])

    def test_heartbeating_running_card_is_never_idle(self):
        self.card("software-co", "t_00000001", "running", age=6 * 3600, heartbeat_age=45)
        self.assertEqual(self.idle_cards(), [])

    def test_running_card_without_heartbeat_for_20_minutes_is_idle(self):
        self.card("software-co", "t_00000002", "running", age=3600, heartbeat_age=21 * M)
        self.assertEqual(self.idle_cards(), ["t_00000002"])

    def test_the_20_minute_mark(self):
        for st in ("ready", "blocked", "review"):
            self.card("software-co", "t_1%07d" % len(st), st, age=19 * M + 30)
        self.assertEqual(self.idle_cards(NOW), [])                    # 19m30s: not yet
        self.assertEqual(len(self.idle_cards(NOW + 31)), 3)           # 20m01s: idle
        self.assertEqual(self.idle_cards(NOW + 91), [])               # same episode: said once

    def test_comment_restarts_the_clock_and_a_new_episode_is_a_new_event(self):
        self.card("gaudi", "t_00000003", "ready", age=3600)
        self.assertEqual(self.idle_cards(), ["t_00000003"])
        self.comment("gaudi", "t_00000003", "working on it", age=-60)   # at NOW+60
        self.assertEqual(self.idle_cards(NOW + 120), [])
        self.assertEqual(self.idle_cards(NOW + 60 + 21 * M), ["t_00000003"])

    def test_veto_wait_and_parked_cards_are_accounted_for(self):
        self.card("default", "t_00000004", "scheduled", age=5 * 3600)
        self.comment("default", "t_00000004", "STEWARD-VETO-WAIT sv-104", age=5 * 3600)
        self.card("default", "t_00000005", "scheduled", age=5 * 3600)
        self.assertEqual(self.idle_cards(), [])
        self.assertEqual(self.states["card-idle"]["counts"], {"veto-wait": 1, "parked": 1})

    def test_waiting_on_another_card_is_accounted_for(self):
        self.card("gaudi", "t_0000000a", "running", heartbeat_age=10)
        self.card("gaudi", "t_0000000b", "todo", age=7200, parents=["t_0000000a"])
        self.card("gaudi", "t_0000000c", "todo", age=7200)             # waits on nothing
        self.assertEqual(self.idle_cards(), ["t_0000000c"])

    def test_live_claim_and_operator_queue_are_accounted_for(self):
        self.card("gaudi", "t_00000006", "blocked", age=7200)
        self.comment("gaudi", "t_00000006", "STEWARD-CLAIM ev-1 2026-11-27T12:00:00Z", age=29 * M)
        self.card("gaudi", "t_00000007", "blocked", age=7200)
        self.jsonl(os.path.join(self.paths.control, "queue.jsonl"), {"board": "gaudi", "card": "t_00000007"})
        self.card("gaudi", "t_00000008", "blocked", age=7200)
        self.jsonl(self.paths.claims, {"board": "gaudi", "card": "t_00000008", "at": common.iso(NOW - 5 * M)})
        self.assertEqual(self.idle_cards(), [])
        self.assertEqual(self.idle_cards(NOW + 26 * M), ["t_00000006", "t_00000008"])   # both claims expired

    def test_event_shape(self):
        self.card("skipjack", "t_00000009", "ready", age=3600, title="check the feed")
        ev = self.run_check(bc.card_idle)["events"][0]
        self.assertEqual({"id", "type", "board", "card", "label", "at"} - set(ev), set())
        self.assertEqual((ev["board"], ev["card"], ev["label"]), ("skipjack", "t_00000009", "production"))
        self.assertRegex(ev["at"], r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ$")

    # loop guards, design 3.5
    def test_resumed_card_that_stops_again_within_24h_raises_no_nudge(self):
        self.card("gaudi", "t_0000000d", "ready", age=3600)
        self.jsonl(self.paths.receipts, {"what": "unstuck t_0000000d", "why": "idle", "evidence": "",
                                         "undo": "", "at": common.iso(NOW - 5 * 3600)})
        self.assertEqual(self.idle_cards(), [])
        guard = common.read_jsonl(self.paths.loop_guard)
        self.assertEqual([(g["card"], g["guard"]) for g in guard], [("t_0000000d", "stopped-again-within-24h")])
        self.idle_cards(NOW + 60)
        self.assertEqual(len(common.read_jsonl(self.paths.loop_guard)), 1)   # said once per episode

    def test_intervention_older_than_24h_does_not_hold_the_nudge(self):
        self.card("gaudi", "t_0000000e", "ready", age=3600)
        self.jsonl(self.paths.receipts, {"what": "unstuck t_0000000e", "at": common.iso(NOW - 25 * 3600)})
        self.assertEqual(self.idle_cards(), ["t_0000000e"])

    def test_one_claim_alone_does_not_hold_the_nudge(self):
        self.card("gaudi", "t_0000001a", "blocked", age=3600)
        self.jsonl(self.paths.claims, {"card": "t_0000001a", "at": common.iso(NOW - 2 * 3600)})
        self.assertEqual(self.idle_cards(), ["t_0000001a"])

    def test_two_interventions_in_a_day_is_the_limit(self):
        self.card("gaudi", "t_0000000f", "ready", age=3600)
        for h in (10, 3):
            self.jsonl(self.paths.receipts, {"what": "rerouted t_0000000f", "at": common.iso(NOW - h * 3600)})
        self.assertEqual(self.idle_cards(), [])
        self.assertEqual(common.read_jsonl(self.paths.loop_guard)[0]["guard"], "intervention-limit")


class BlockLabelTest(Home):
    """Design 3.4: production, filing or normal; unclear is production."""

    def setUp(self):
        super().setUp()
        for b in ("skipjack", "gaudi", "software-co"):
            self.card(b, "t_aaaaaaa0", "done")
        self.assertEqual(self.run_check(bc.new_block)["events"], [])     # first sight: baseline

    def block(self, board, tid, **kw):
        self.card(board, tid, "blocked", age=30, block_kind="needs_input", **kw)
        self.event(board, tid, "blocked", payload={"reason": "need a decision", "kind": "needs_input"})

    def labels(self):
        evs = self.run_check(bc.new_block)["events"]
        return {e["card"]: e["label"] for e in evs}, evs

    def test_production_board_filing_chain_and_normal_card(self):
        self.block("skipjack", "t_bbbbbbb1", title="feed is stale")
        self.card("gaudi", "t_bbbbbbb2", "todo", title="SUBMIT: upstream PR for the fix", assignee="gaudi-liaison")
        self.block("gaudi", "t_bbbbbbb3", title="gate the draft text", parents=["t_bbbbbbb4"])
        self.card("gaudi", "t_bbbbbbb4", "done", title="draft", parents=[])
        con = self.con("gaudi")
        con.execute("insert into task_links values ('t_bbbbbbb3', 't_bbbbbbb2')")
        con.commit()
        con.close()
        self.block("software-co", "t_bbbbbbb5", title="which size of fix to build")
        got, evs = self.labels()
        self.assertEqual(got, {"t_bbbbbbb1": "production", "t_bbbbbbb3": "filing", "t_bbbbbbb5": "normal"})
        for e in evs:
            self.assertEqual(e["type"], "new-block")
            self.assertIn(e["label"], common.LABELS)
            self.assertTrue(e["label_why"])
        self.assertEqual(self.labels()[0], {})                        # reported at once, and once

    def test_filing_by_submit_seat_and_by_marker(self):
        self.block("software-co", "t_ccccccc1", assignee="sw-devops")
        self.block("software-co", "t_ccccccc2", body="ready for operator final GO on the public filing")
        self.assertEqual(self.labels()[0], {"t_ccccccc1": "filing", "t_ccccccc2": "filing"})

    def test_unclear_is_production(self):
        self.block("gaudi", "t_ddddddd1", body="restart the production scheduler?")   # says production, no known machine
        self.card("mystery-board", "t_aaaaaaa0", "done")
        first = {e["card"]: e["label"] for e in self.run_check(bc.new_block)["events"]}
        self.block("mystery-board", "t_ddddddd2")                                      # board not in the table
        self.event("gaudi", "t_ddddddd3", "blocked")                                   # card row missing
        self.cfg["production_machine_patterns"] = ["(unclosed"]                        # unreadable rule
        self.block("software-co", "t_ddddddd4")
        got, _ = self.labels()
        got.update(first)
        self.assertEqual(set(got.values()), {"production"})
        self.assertEqual(len(got), 4)

    def test_named_production_machine(self):
        self.cfg["production_machine_patterns"] = [r"\bsj-mgmt\d+\b"]
        self.block("gargantua02", "t_eeeeeee1", body="reboot sj-mgmt02 after the patch")
        self.card("gargantua02", "t_aaaaaaa0", "done")
        self.assertEqual(self.labels()[0], {})        # board first seen this run: baseline
        self.block("gargantua02", "t_eeeeeee2", body="reboot sj-mgmt02 again")
        self.assertEqual(self.labels()[0], {"t_eeeeeee2": "production"})

    def test_released_block_and_veto_wait_raise_no_event(self):
        self.block("gaudi", "t_fffffff1")
        self.set_status("gaudi", "t_fffffff1", "scheduled")           # parked as a veto wait
        self.block("gaudi", "t_fffffff2")
        self.set_status("gaudi", "t_fffffff2", "ready")
        self.assertEqual(self.labels()[0], {})

    def test_intervention_limit_is_marked_on_the_event(self):
        self.block("gaudi", "t_fffffff3")
        self.jsonl(self.paths.receipts, {"what": "rerouted t_fffffff3", "at": common.iso(NOW - 9 * 3600)})
        self.jsonl(self.paths.claims, {"card": "t_fffffff3", "at": common.iso(NOW - 2 * 3600)})
        ev = self.labels()[1][0]
        self.assertEqual((ev["no_intervention"], ev["guard"]), (True, "intervention-limit"))


class VetoReleaseTest(Home):
    def setUp(self):
        super().setUp()
        self.calls = os.path.join(self.tmp, "kanban-calls.txt")
        fake = self.script("fake_kanban.py", "import sys\nopen(%r, 'a').write(' '.join(sys.argv[1:]) + '\\n')\n"
                           "sys.exit(int(open(%r).read()) if __import__('os').path.exists(%r) else 0)\n"
                           % (self.calls, self.calls + ".rc", self.calls + ".rc"))
        self.cfg["kanban_cmd"] = [sys.executable, fake]
        self.mode()
        self.card("default", "t_000000a1", "scheduled", age=3 * 3600)
        self.comment("default", "t_000000a1", "STEWARD-VETO-WAIT sv-104", age=3 * 3600)

    def accepted(self, minutes_ago, sv="sv-104", **kw):
        self.jsonl(self.paths.sender, dict({"id": sv, "accepted_at": common.iso(NOW - minutes_ago * M)}, **kw))

    def released(self):
        res = self.run_check(bc.veto_release)
        calls = read(self.calls).splitlines() if os.path.exists(self.calls) else []
        return calls, res

    def test_released_after_20_minutes_through_the_kanban_command_line(self):
        self.accepted(21)
        before = sha(self.db("default"))
        calls, res = self.released()
        self.assertEqual(calls, ["kanban --board default unblock t_000000a1"])
        self.assertEqual(sha(self.db("default")), before)
        line = common.read_jsonl(self.paths.veto)[-1]
        self.assertEqual((line["id"], line["action"], line["card"], line["by"]),
                         ("sv-104", "released", "t_000000a1", "collector"))
        self.assertNotIn("problem", res)

    def test_not_before_20_minutes(self):
        self.accepted(19)
        self.assertEqual(self.released()[0], [])

    def test_clock_starts_only_when_telegram_accepted_the_notice(self):
        self.assertEqual(self.released()[0], [])                      # nothing on file
        self.jsonl(self.paths.sender, {"id": "sv-104", "error": "HTTP 500", "at": common.iso(NOW - 3600)})
        self.assertEqual(self.released()[0], [])                      # a failed send starts no clock

    def test_batched_notice_lists_the_item(self):
        self.jsonl(self.paths.sender, {"id": "msg-9", "items": ["sv-103", "sv-104"],
                                       "accepted_at": common.iso(NOW - 25 * M)})
        self.assertEqual(len(self.released()[0]), 1)

    def test_veto_hold_and_pause_stop_the_release(self):
        self.accepted(30)
        for rec in ({"id": "sv-104", "action": "veto", "at": common.iso(NOW - 600)},
                    {"action": "hold", "at": common.iso(NOW - 600)},
                    {"id": "sv-104", "action": "something-new"}):
            open(self.paths.veto, "w").close()
            self.jsonl(self.paths.veto, rec)
            self.assertEqual(self.released()[0], [], rec)
        open(self.paths.veto, "w").close()
        self.jsonl(self.paths.veto, {"action": "hold", "at": common.iso(NOW - 3 * 3600)},   # before this notice
                   {"id": "sv-999", "action": "veto", "at": common.iso(NOW - 60)})          # another item
        for kw in ({"paused": True}, {"mode": "propose-only"}, {"mode": "read-only"}, {"shadow": True},
                   {"demoted": {"reason": "overturns", "at": common.iso(NOW)}}):
            self.mode(**kw)
            self.assertEqual(self.released()[0], [], kw)
        os.unlink(self.paths.mode)
        self.assertEqual(self.released()[0], [])                      # unreadable mode: no release
        self.mode()
        self.assertEqual(len(self.released()[0]), 1)                  # nothing on file any more

    def test_card_parked_for_another_reason_is_left_alone(self):
        self.card("default", "t_000000a2", "scheduled", age=3 * 3600)
        self.accepted(30, sv="sv-105")
        self.assertEqual(self.released()[0], [])

    def test_failed_kanban_command_is_a_reported_problem(self):
        self.accepted(30)
        self.script("kanban-calls.txt.rc", "3")
        calls, res = self.released()
        self.assertEqual(len(calls), 1)
        self.assertIn("kanban unblock exit 3", res["problem"])
        self.assertEqual(common.read_jsonl(self.paths.veto), [])


class DecisionsCopyTest(Home):
    TEXT = ('STEWARD DECISION (sd-0421), not an operator GO: build the small fix. Basis: G-30. '
            'Releases: the build card. Undo: revert. To reverse: reply "overturn sd-0421" to the steward bot.')

    def test_copied_once_and_append_only(self):
        self.jsonl(self.paths.decisions, {"id": "sd-0001", "kind": "decision", "text": "earlier line"})
        self.card("gaudi", "t_000000b1", "blocked")
        self.comment("gaudi", "t_000000b1", "an ordinary comment")
        self.comment("gaudi", "t_000000b1", self.TEXT, age=120)
        self.comment("gaudi", "t_000000b1", "STEWARD-CLAIM ev-12ab 2026-11-27T12:00:00Z", age=300)
        self.run_check(bc.decisions_copy)
        self.run_check(bc.decisions_copy)
        self.states.clear()                                           # even with its state lost
        self.run_check(bc.decisions_copy)
        lines = common.read_jsonl(self.paths.decisions)
        self.assertEqual([l["id"] for l in lines], ["sd-0001", "sd-0421"])
        self.assertEqual(len(common.read_jsonl(self.paths.claims)), 1)
        self.assertEqual(lines[0]["text"], "earlier line")
        d = lines[1]
        self.assertEqual((d["board"], d["card"], d["text"], d["author"]),
                         ("gaudi", "t_000000b1", self.TEXT, "estate-steward"))
        self.assertEqual(d["at"], common.iso(NOW - 120))


class ReadOnlyTest(Home):
    def test_board_database_cannot_be_written_through_the_collector_connection(self):
        self.card("gaudi", "t_000000c1", "ready")
        con = boards.connect_ro(self.db("gaudi"))
        with self.assertRaises(sqlite3.OperationalError):
            con.execute("update tasks set status='done'")
        con.close()

    def test_state_root_is_under_HERMES_KANBAN_HOME_never_HERMES_HOME(self):
        old = dict(os.environ)
        try:
            os.environ["HERMES_HOME"] = "/steward-home"
            os.environ["HERMES_KANBAN_HOME"] = self.home
            self.assertEqual(common.Paths().root, os.path.join(self.home, "steward"))
            del os.environ["HERMES_KANBAN_HOME"]
            with self.assertRaises(SystemExit):
                common.Paths()
        finally:
            os.environ.clear()
            os.environ.update(old)


if __name__ == "__main__":
    unittest.main()
