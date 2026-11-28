import json
import os
import sqlite3
import unittest

from helpers import NOW, Home

from steward_collector import common
from steward_collector.checks import source_checks as sc

M = 60
H = 3600
D = 24 * H


class JobTest(Home):
    """Design 3.5: a scheduled job that failed, or a long job that failed."""

    def setUp(self):
        super().setUp()
        self.cron_db = os.path.join(self.home, "cron", "executions.db")
        os.makedirs(os.path.dirname(self.cron_db), exist_ok=True)
        con = sqlite3.connect(self.cron_db)
        con.executescript("create table executions (id integer primary key, job_id text, status text,"
                          " claimed_at text, finished_at text, error text);")
        con.commit()
        con.close()
        self.cfg["cron_dbs"] = [self.cron_db]
        self.cfg["hjobs_dir"] = os.path.join(self.home, "hjobs")

    def run_row(self, job, status, age=600, error="boom"):
        con = sqlite3.connect(self.cron_db)
        con.execute("insert into executions (job_id, status, claimed_at, finished_at, error) values (?,?,?,?,?)",
                    (job, status, common.iso(NOW - age - 60), common.iso(NOW - age), error))
        con.commit()
        con.close()

    def hjob(self, owner, name, code, age=600):
        d = os.path.join(self.home, "hjobs", owner, name)
        os.makedirs(d, exist_ok=True)
        path = os.path.join(d, "exit")
        with open(path, "w") as f:
            f.write(str(code))
        os.utime(path, (NOW - age, NOW - age))

    def types(self, now=NOW):
        res = self.run_check(sc.job_failed, now)
        return [(e["type"], e["source"], e.get("job"), e.get("card")) for e in res["events"]]

    def test_first_run_only_reads_the_baseline(self):
        self.run_row("board-sweep", "failed")
        self.assertEqual(self.types(), [])                        # first sight: baseline
        self.assertEqual(self.types(), [])                        # nothing new the next minute

    def test_failed_job_and_a_card_long_job(self):
        self.assertEqual(self.types(), [])                        # prime
        self.run_row("board-sweep", "failed", error="traceback")
        self.run_row("wake-census", "ok", age=2 * D)              # older than a day
        self.run_row("old-job", "failed", age=2 * D)
        self.hjob("t_0000abcd", "crawl", 7)
        self.hjob("operator", "backup", 0)
        self.hjob("t_0000ffff", "long-thing", 2, age=2 * D)
        self.assertEqual(sorted(self.types()),
                         [("job-failed", "long-job", "t_0000abcd/crawl", "t_0000abcd"),
                          ("job-failed", "scheduled-job", "board-sweep", None)])
        self.assertEqual(self.types(), [])                        # said once
        self.hjob("t_0000abcd", "crawl", 9, age=-5)               # a newer failure of the same job
        self.assertEqual([j for t_, src, j, c in self.types() if src == "long-job"], ["t_0000abcd/crawl"])
        self.assertEqual(self.types(), [])

    def test_same_hjob_exit_file_is_said_once(self):
        self.assertEqual(self.types(), [])
        self.hjob("t_0000abcd", "crawl", 1)
        self.assertEqual(len(self.types()), 1)
        self.assertEqual(self.types(), [])                        # unchanged mtime, no repeat

    def test_unreadable_cron_database_is_reported(self):
        self.cfg["cron_dbs"] = ["{home}/cron/nope.db"]            # glob matches nothing: skipped
        self.assertEqual(self.run_check(sc.job_failed)["events"], [])
        self.cfg["cron_dbs"] = ["{home}/not-json.db"]
        with open(os.path.join(self.home, "not-json.db"), "w") as f:
            f.write("not a database")
        with self.assertRaises(sqlite3.DatabaseError):
            self.run_check(sc.job_failed)                         # parent reports it as a failing check


class AlertTest(Home):
    def setUp(self):
        super().setUp()
        self.file = os.path.join(self.tmp, "alerts.json")
        self.cfg["alerts_file"] = self.file
        self.alerts()                                             # an empty, readable source

    def alerts(self, *records):
        with open(self.file, "w") as f:
            json.dump(list(records), f)

    def names(self):
        return sorted(e["alertname"] for e in self.run_check(sc.alert)["events"])

    def test_firing_once_per_fingerprint(self):
        self.assertEqual(self.names(), [])                        # prime with no alerts
        self.alerts({"fingerprint": "fp-a", "labels": {"alertname": "DiskFull", "severity": "warning"},
                     "status": {"state": "active"}, "startsAt": common.iso(NOW - 300),
                     "annotations": {"summary": "/ is full"}})
        self.assertEqual(self.names(), ["DiskFull"])              # a new firing alert is an event
        self.alerts({"fingerprint": "fp-a", "labels": {"alertname": "DiskFull"}, "status": {"state": "active"}},
                    {"fingerprint": "fp-b", "labels": {"alertname": "NodeDown"}, "status": {"state": "active"},
                     "annotations": {"description": "node b is not ready"}},
                    {"fingerprint": "fp-c", "labels": {"alertname": "Old"}, "status": {"state": "suppressed"}})
        self.assertEqual(self.names(), ["NodeDown"])
        self.assertEqual(self.names(), [])                        # same fingerprint: said once
        self.alerts({"fingerprint": "fp-c", "labels": {"alertname": "Old"}, "status": {"state": "suppressed"}})
        self.assertEqual(self.names(), [])                        # resolved: no event
        self.alerts({"fingerprint": "fp-a", "labels": {"alertname": "DiskFull"}, "status": {"state": "active"}})
        self.assertEqual(self.names(), ["DiskFull"])              # fires again after a gap

    def test_event_fields(self):
        self.assertEqual(self.names(), [])
        self.alerts({"fingerprint": "fp-a", "labels": {"alertname": "DiskFull", "severity": "critical"},
                     "status": {"state": "active"}, "annotations": {"summary": "/ is full"}})
        ev = self.run_check(sc.alert)["events"][0]
        self.assertEqual((ev["type"], ev["label"], ev["severity"], ev["detail"], ev["board"]),
                         ("alert", "normal", "critical", "/ is full", None))

    def test_no_source_configured(self):
        self.cfg["alerts_file"] = ""
        self.cfg["alertmanager_url"] = ""
        self.assertEqual(self.run_check(sc.alert)["notes"], ["no alert source configured"])

    def test_source_that_does_not_return_a_list(self):
        with open(self.file, "w") as f:
            json.dump({"not": "a list"}, f)
        with self.assertRaises(ValueError):
            self.run_check(sc.alert)


class DriftTest(Home):
    def setUp(self):
        super().setUp()
        self.file = os.path.join(self.tmp, "drift.txt")
        self.cfg["drift_sources"] = [{"name": "canon", "file": self.file},
                                     {"name": "custodian", "file": os.path.join(self.tmp, "gone.txt")}]

    def write(self, *lines):
        with open(self.file, "w") as f:
            f.write("\n".join(lines) + "\n")

    def details(self):
        res = self.run_check(sc.drift)
        return [e["detail"] for e in res["events"]], res

    def test_new_drift_lines_are_events_once(self):
        self.write("row A differs", "row B differs")
        evs, res = self.details()
        self.assertEqual(evs, [])                                 # prime
        self.assertIn("custodian: source not present", " ".join(res["notes"]))
        self.write("row A differs", "row B differs", "row C differs")
        evs, res = self.details()
        self.assertEqual(evs, ["row C differs"])
        self.assertEqual(self.details()[0], [])
        ev = res["events"][0]
        self.assertEqual((ev["type"], ev["source"], ev["label"]), ("drift", "canon", "normal"))
        self.assertEqual(ev["board"], None)

    def test_lines_that_disappear_come_back_as_new(self):
        self.write("A")
        self.details()
        self.write()                                              # clean
        self.assertEqual(self.details()[0], [])
        self.write("A")                                           # drift again
        self.assertEqual(self.details()[0], ["A"])

    def test_more_than_twenty_new_items_are_capped(self):
        self.write("seed")
        self.details()                                            # prime
        self.write()
        self.details()
        self.write(*["line %d" % i for i in range(25)])
        res = self.run_check(sc.drift)
        self.assertEqual(len(res["events"]), 21)
        self.assertEqual(res["events"][-1]["detail"], "5 more new drift items")

    def test_a_failing_checker_is_a_problem(self):
        script = self.script("drift.sh", "#!/bin/sh\necho 'cannot reach the estate' >&2\nexit 3\n")
        os.chmod(script, 0o755)
        self.cfg["drift_sources"] = [{"name": "broken", "argv": [script]}]
        res = self.run_check(sc.drift)
        self.assertEqual(res["events"], [])
        self.assertIn("broken: exit 3", res["problem"])

    def test_checker_stdout_is_read_even_on_a_nonzero_exit(self):
        script = self.script("drift2.sh", "#!/bin/sh\necho 'two rows differ'\nexit 1\n")
        os.chmod(script, 0o755)
        self.cfg["drift_sources"] = [{"name": "reporting", "argv": [script]}]
        self.assertEqual(self.run_check(sc.drift)["events"], [])
        self.assertEqual(self.run_check(sc.drift)["events"], [])   # same line, not new


class GatewayTest(Home):
    def setUp(self):
        super().setUp()
        self.file = os.path.join(self.home, "state", "gateway.heartbeat")
        os.makedirs(os.path.dirname(self.file), exist_ok=True)
        self.cfg["gateway_heartbeat"] = self.file

    def boot(self, pid, start):
        common.write_json_atomic(self.file, {"pid": pid, "start_time": start})

    def test_new_boot_identity(self):
        self.boot(100, NOW - 5000)
        self.assertEqual(self.run_check(sc.gateway_restart)["events"], [])   # first sight
        res = self.run_check(sc.gateway_restart)
        self.assertEqual(res["events"], [])
        self.boot(200, NOW - 60)
        ev = self.run_check(sc.gateway_restart)["events"][0]
        self.assertEqual((ev["type"], ev["boot"], ev["previous_boot"]), ("gateway-restart", "200:%d" % int(NOW - 60),
                                                                        "100:%d" % int(NOW - 5000)))
        self.assertEqual(ev["booted_at"], common.iso(NOW - 60))
        self.assertEqual(self.run_check(sc.gateway_restart)["events"], [])

    def test_nothing_on_file(self):
        self.assertEqual(self.run_check(sc.gateway_restart)["notes"], ["no gateway boot identity on file"])
        self.boot(None, None)
        self.assertEqual(self.run_check(sc.gateway_restart)["notes"], ["no gateway boot identity on file"])


class WatchlistTest(Home):
    def setUp(self):
        super().setUp()
        self.file = os.path.join(self.home, "TECH-WATCHLIST.md")
        self.cfg["watchlist_file"] = self.file

    def write(self, *lines):
        with open(self.file, "w") as f:
            f.write("\n".join(lines) + "\n")

    def details(self):
        res = self.run_check(sc.watchlist)
        return [e["detail"] for e in res["events"]], res

    def test_new_items_only(self):
        self.write("# Watch list", "some prose", "- 2026-11-20|old item", "2. numbered old")
        self.assertEqual(self.details()[0], [])                   # baseline
        self.write("# Watch list", "some prose", "- 2026-11-20|old item", "2. numbered old",
                   "| a table row |", "- new item")
        evs, res = self.details()
        self.assertEqual(sorted(evs), ["- new item", "| a table row |"])
        self.assertEqual(self.details()[0], [])
        self.assertEqual(res["events"][0]["type"], "watchlist")

    def test_no_file(self):
        self.assertEqual(self.run_check(sc.watchlist)["notes"], ["no watchlist file"])


class HourlyTest(Home):
    def test_one_beat_per_hour(self):
        self.assertEqual([e["type"] for e in self.run_check(sc.hourly)["events"]], ["hourly"])
        self.assertEqual(self.run_check(sc.hourly, NOW + 30 * M)["events"], [])
        self.assertEqual([e["type"] for e in self.run_check(sc.hourly, NOW + 61 * M)["events"]], ["hourly"])


if __name__ == "__main__":
    unittest.main()
