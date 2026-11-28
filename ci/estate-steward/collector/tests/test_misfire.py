"""The recurring-card misfire check (folds recur-misfire-sentinel.py) and a scheduled
job that is still running two hours later."""
import os
import sqlite3

from helpers import NOW, Home

from steward_collector import common
from steward_collector.checks import board_checks as bc, source_checks as sc

M = 60
H = 3600


class MisfireTest(Home):
    RUNS = ("create table task_runs (id integer primary key autoincrement, task_id text, status text,"
            " outcome text, summary text, started_at integer, ended_at integer);")

    def setUp(self):
        super().setUp()
        con = self.con("gaudi")
        con.executescript(self.RUNS)
        con.commit()
        con.close()

    def add_run(self, board, tid, outcome, summary="", age=3600, status="done"):
        con = self.con(board)
        con.execute("insert into task_runs (task_id, status, outcome, summary, started_at, ended_at)"
                    " values (?,?,?,?,?,?)",
                    (tid, status, outcome, summary, NOW - age - 600, NOW - age))
        con.commit()
        con.close()

    def types(self):
        res = self.run_check(bc.recurring_misfire)
        return [(e["type"], e["source"], e["card"], e["status"]) for e in res["events"]], res

    def test_a_recurring_card_finished_by_complete_instead_of_schedule(self):
        self.assertEqual(self.types()[0], [])                         # first sight: nothing on the boards
        self.card("gaudi", "t_000000aa", "done", age=7200)
        self.add_run("gaudi", "t_000000aa", "scheduled", "waiting", age=9000)
        self.add_run("gaudi", "t_000000aa", "completed", "all done SCHEDULED_UNTIL=2026-12-01T00:00:00Z",
                     age=7200)
        evs, res = self.types()
        self.assertEqual(evs, [("job-failed", "recurring-card", "t_000000aa", "misfired")])
        ev = res["events"][0]
        self.assertIn("SCHEDULED_UNTIL=2026-12-01T00:00:00Z", ev["detail"])
        self.assertEqual(ev["at"], common.iso(NOW))
        self.assertEqual(self.types()[0], [])                         # said once per terminal run
        self.add_run("gaudi", "t_000000aa", "completed", "again SCHEDULED_UNTIL=2026-12-05T00:00:00Z", age=60)
        self.assertEqual(len(self.types()[0]), 1)                     # a new terminal run: said again

    def test_a_misfire_already_on_file_at_first_sight_is_not_spammed(self):
        self.card("gaudi", "t_000000af", "done", age=7200)
        self.add_run("gaudi", "t_000000af", "scheduled", "waiting", age=9000)
        self.add_run("gaudi", "t_000000af", "completed", "SCHEDULED_UNTIL=2026-12-01T00:00:00Z", age=7200)
        self.assertEqual(self.types()[0], [])                         # baseline
        self.assertEqual(self.types()[0], [])

    def test_an_ordinary_card_and_an_ordinary_retire_are_quiet(self):
        self.card("gaudi", "t_000000ab", "done", age=7200)            # never recurring
        self.add_run("gaudi", "t_000000ab", "completed", "shipped", age=7200)
        self.card("gaudi", "t_000000ac", "done", age=7200)
        self.add_run("gaudi", "t_000000ac", "scheduled", "waiting", age=9000)
        self.add_run("gaudi", "t_000000ac", "completed", "SCHEDULED_UNTIL=2026-12-01T00:00:00Z", age=7200)
        self.comment("gaudi", "t_000000ac", "RETIRE: the lane moved to another board", age=3600)
        self.assertEqual(self.types()[0], [])
        self.assertEqual(self.types()[0], [])

    def test_a_card_still_scheduled_is_quiet(self):
        self.card("gaudi", "t_000000ad", "scheduled", age=7200)
        self.add_run("gaudi", "t_000000ad", "scheduled", "SCHEDULED_UNTIL=2026-12-01T00:00:00Z", age=7200)
        self.assertEqual(self.types()[0], [])

    def test_a_board_without_the_runs_table_is_noted(self):
        self.card("default", "t_000000ae", "done")
        evs, res = self.types()
        self.assertEqual(evs, [])
        self.assertIn("default: OperationalError", " ".join(res["notes"]))


class LongRunningCronTest(Home):
    def setUp(self):
        super().setUp()
        self.cron_db = os.path.join(self.home, "cron", "executions.db")
        os.makedirs(os.path.dirname(self.cron_db), exist_ok=True)
        con = sqlite3.connect(self.cron_db)
        con.executescript("create table executions (id integer primary key, job_id text, status text,"
                          " claimed_at text, started_at text, finished_at text, error text);")
        con.commit()
        con.close()
        self.cfg["cron_dbs"] = [self.cron_db]
        self.cfg["hjobs_dir"] = ""

    def running(self, job, hours, started=True):
        con = sqlite3.connect(self.cron_db)
        con.execute("insert into executions (job_id, status, claimed_at, started_at) values (?,?,?,?)",
                    (job, "running", common.iso(NOW - hours * H),
                     common.iso(NOW - hours * H) if started else None))
        con.commit()
        con.close()

    def statuses(self):
        return [(e["job"], e["status"]) for e in self.run_check(sc.job_failed)["events"]]

    def test_a_two_hour_running_job_is_reported_once(self):
        self.assertEqual(self.statuses(), [])                          # prime
        self.running("crawl", 3)
        self.running("quick", 1)                                       # under the limit
        self.running("no-start", 4, started=False)                     # clocked from its claim
        self.assertEqual(sorted(self.statuses()), [("crawl", "long-running"), ("no-start", "long-running")])
        self.assertEqual(self.statuses(), [])
        self.running("crawl", 3)                                       # the next occurrence
        self.assertEqual(self.statuses(), [("crawl", "long-running")])


if __name__ == "__main__":
    unittest.main()
