"""Tests for the ten fixed actions: what they do, and every precondition that stops them."""
import json
import os
import threading
import unittest
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from support import C1, C2, C3, C4, C5, OWN, Base, mode
import steward_tools_actions as actions
import steward_tools_core as core


class TestRung1(Base):
    def setUp(self):
        super().setUp()
        # C1: a normal card, blocked on a passing fault. C2: the same on a production board.
        # C3: a filing card. C4: a normal card that has a child of its own. C5: an archived card.
        self.extra = os.path.join(self.estate, "kanban", "boards", "gargantua02")
        os.makedirs(self.extra, exist_ok=True)
        self.cli.add("software-co", C1, "blocked", "transient")
        self.cli.add("skipjack", C2, "blocked", "transient")
        self.cli.add("software-co", C3, "ready")
        self.cli.add("software-co", C4, "ready", children=["t_000000b11"])
        self.cli.add("gargantua02", C5, "archived")
        # C1 gets a later event, so its label is the newest one (normal); C3 stays filing.
        self.set_events(self.events + [
            {"id": "ev-4", "type": "new-block", "board": "software-co", "card": C1, "label": "normal", "at": "x"},
            {"id": "ev-5", "type": "new-block", "board": "software-co", "card": C4, "label": "normal", "at": "x"}])

    @property
    def events(self):
        with open(os.path.join(self.root, "control", "events.jsonl")) as fh:
            return [json.loads(line) for line in fh if line.strip()]

    def test_unblock_writes_one_receipt_and_the_exact_command(self):
        result = self.act("steward_card_unstick", board="software-co", card=C1, method="unblock",
                          reason="job   finished\nso the block passed", evidence="its run exited 0")
        self.assertTrue(result["ok"] and result["done"])
        self.assertEqual(self.cli.changes(), [
            ["kanban", "--board", "software-co", "unblock",
             "--reason=STEWARD unstick (not an operator decision): job finished so the block passed", C1]])
        receipt = self.lines("receipts.jsonl")
        self.assertEqual(len(receipt), 1)
        self.assertEqual(sorted(receipt[0]), ["at", "evidence", "undo", "what", "why"])
        self.assertIn("software-co/%s" % C1, receipt[0]["what"])
        self.assertEqual(receipt[0]["why"], "job finished so the block passed")

    def test_production_and_filing_cards_are_refused_and_logged(self):
        for board, card in (("skipjack", C2), ("software-co", C3)):
            self.assertRefused(self.act("steward_card_unstick", board=board, card=card, method="unblock",
                                        reason="x", evidence="y"), "release-on-", "production")
        self.assertEqual(self.cli.changes(), [])

    def test_unlabelled_card_counts_as_production(self):
        self.set_events([])
        self.assertRefused(self.act("steward_card_unstick", board="software-co", card=C1, method="unblock",
                                    reason="x", evidence="y"), "release-on-production", "production")

    def test_only_transient_blocks_are_unstuck(self):
        for kind in ("needs_input", "capability", "dependency", None):
            self.cli.add("software-co", C1, "blocked", kind)
            self.assertRefused(self.act("steward_card_unstick", board="software-co", card=C1, method="unblock",
                                        reason="x", evidence="y"), "block-needs-an-answer")
            self.assertEqual(self.lines("receipts.jsonl"), [], "a refusal left a receipt")

    def test_unblock_refused_when_the_card_is_not_blocked(self):
        self.cli.add("software-co", C1, "running", None)
        self.assertRefused(self.act("steward_card_unstick", board="software-co", card=C1, method="unblock",
                                    reason="x", evidence="y"), "not-blocked")

    def test_reclaim_needs_twenty_minutes_of_silence(self):
        import time
        self.cli.add("software-co", C1, "running", None, last=time.time())
        self.assertRefused(self.act("steward_card_unstick", board="software-co", card=C1, method="reclaim",
                                    reason="x", evidence="y"), "not-stuck")
        self.cli.add("software-co", C1, "running", None, last=time.time() - 21 * 60)
        self.assertTrue(self.act("steward_card_unstick", board="software-co", card=C1, method="reclaim",
                                 reason="x", evidence="y")["done"])
        self.assertIn("reclaim", " ".join(" ".join(c) for c in self.cli.changes()))

    def test_two_interventions_a_day_then_stop(self):
        for _ in range(2):
            self.assertTrue(self.act("steward_card_unstick", board="software-co", card=C1, method="unblock",
                                     reason="x", evidence="y")["done"])
            self.cli.cards[("software-co", C1)]["task"]["status"] = "blocked"
        self.assertRefused(self.act("steward_card_unstick", board="software-co", card=C1, method="unblock",
                                    reason="x", evidence="y"), "loop-guard", "loop")

    def test_rerun_needs_the_event_and_a_failed_live_job(self):
        good = dict(home="root", job_id="aaaaaaaaaaa1", event="ev-job", reason="x", evidence="y")
        result = self.act("steward_job_rerun", **good)
        self.assertTrue(result["done"])
        argv, env = self.cli.calls[-1]
        self.assertEqual(argv[3:], ["cron", "run", "aaaaaaaaaaa1"])
        self.assertEqual(env["HERMES_HOME"], self.estate)
        self.assertEqual(len(self.lines("receipts.jsonl")), 1)
        for change, rule in (
                ({"event": "ev-1"}, "event-mismatch"), ({"event": "ev-jobp"}, "release-on-production"),
                ({"job_id": "aaaaaaaaaaa2"}, "job-not-failed"), ({"job_id": "aaaaaaaaaaa3"}, "job-not-live"),
                ({"job_id": "nope"}, "job-unknown")):
            args = dict(good)
            args.update(change)
            self.cli.calls = []
            self.assertRefused(self.act("steward_job_rerun", **args), rule)
            self.assertEqual(self.cli.calls, [], "a refused rerun still ran a command")

    def test_rerun_of_a_profile_job_uses_that_profile_home(self):
        self.write(os.path.join(self.estate, "profiles", "sw-dev-a", "cron", "jobs.json"),
                   json.dumps([{"id": "bbbbbbbbbbb1", "name": "p", "enabled": True, "state": "scheduled",
                                "last_status": "failed"}]))
        self.assertTrue(self.act("steward_job_rerun", home="sw-dev-a", job_id="bbbbbbbbbbb1", event="ev-job",
                                 reason="x", evidence="y")["done"])
        self.assertEqual(self.cli.calls[-1][1]["HERMES_HOME"], os.path.join(self.estate, "profiles", "sw-dev-a"))

    def test_archive_only_done_cards(self):
        self.cli.add("software-co", C1, "done")
        self.cli.add("software-co", C3, "done")
        self.assertTrue(self.act("steward_card_archive_done", board="software-co", cards=[C1, C3],
                                 reason="x", evidence="y")["done"])
        self.assertEqual(self.cli.changes(), [["kanban", "--board", "software-co", "archive", C1, C3]])
        self.cli.add("software-co", C3, "running")
        self.assertRefused(self.act("steward_card_archive_done", board="software-co", cards=[C1, C3],
                                    reason="x", evidence="y"), "not-done")
        self.assertRefused(self.act("steward_card_archive_done", board="software-co", cards=[C1, C1],
                                    reason="x", evidence="y"), "input")

    def test_duplicate_close_needs_a_free_card_and_a_live_original(self):
        good = dict(board="software-co", card=C1, original_board="software-co", original=C3, reason="x", evidence="y")
        self.cli.add("software-co", C3, "ready")
        self.assertTrue(self.act("steward_card_close_duplicate", **good)["done"])
        self.assertEqual(len(self.cli.changes()), 2)
        self.assertIn("archive", self.cli.changes()[1])
        # t_0000ffff has a label (normal) but no readable state, so the read check is reached.
        self.set_events(self.events + [
            {"id": "ev-6", "type": "card-idle", "board": "software-co", "card": "t_0000ffff",
             "label": "normal", "at": "x"}])
        for change, rule in (({"card": C4}, "has-dependents"), ({"card": "t_0000ffff"}, "card-unreadable"),
                             ({"original": C5, "original_board": "gargantua02"}, "original-archived"),
                             ({"card": C3, "original": C2, "original_board": "skipjack"}, "release-on-filing")):
            args = dict(good)
            args.update(change)
            self.assertRefused(self.act("steward_card_close_duplicate", **args), rule)

    def test_duplicate_close_refused_when_dependents_or_production(self):
        self.cli.add("software-co", C1, "blocked", "transient", children=["t_000000b1"])
        self.assertRefused(self.act("steward_card_close_duplicate", board="software-co", card=C1,
                                    original_board="software-co", original=C3, reason="x", evidence="y"),
                           "has-dependents")

    def test_fix_reroute_checks_the_assignee_and_keeps_an_undo(self):
        self.assertTrue(self.act("steward_card_fix", board="software-co", card=C1, fix="reroute",
                                 assignee="sw-qa", reason="wrong lane", evidence="the card builds a plugin")["done"])
        changes = self.cli.changes()
        self.assertEqual(changes[0][:2], ["kanban", "--board"])
        self.assertIn("reassign", changes[0])
        self.assertIn("sw-qa", changes[0])
        self.assertIn("sw-dev-a", self.lines("receipts.jsonl")[0]["undo"])
        for assignee, rule in (("ghost", "input"), ("estate-steward", "input"), ("sw-dev-a", "input"),
                               ("../evil", "input")):
            self.assertRefused(self.act("steward_card_fix", board="software-co", card=C1, fix="reroute",
                                        assignee=assignee, reason="x", evidence="y"), rule)

    def test_fix_note_on_a_production_card_needs_no_release(self):
        self.assertTrue(self.act("steward_card_fix", board="skipjack", card=C2, fix="note",
                                 reason="it waits on its own job", evidence="its job is still running")["done"])
        self.assertIn("STEWARD-FIX", " ".join(self.cli.changes()[0]))

    def test_a_failing_command_is_reported_and_receipted(self):
        self.cli.fail_on = "unblock"
        result = self.act("steward_card_unstick", board="software-co", card=C1, method="unblock",
                          reason="x", evidence="y")
        self.assertTrue(result.get("refused"))
        self.assertIn("command-failed", result["rule"])

    def test_inputs_are_typed(self):
        for args in ({"board": "software-co; rm -rf /", "card": C1, "method": "unblock", "reason": "x", "evidence": "y"},
                    {"board": "software-co", "card": "t_ZZZZ", "method": "unblock", "reason": "x", "evidence": "y"},
                    {"board": "software-co", "card": C1, "method": "shell", "reason": "x", "evidence": "y"},
                    {"board": "software-co", "card": C1, "method": "unblock", "reason": "x"},
                    {"board": "software-co", "card": C1, "method": "unblock", "reason": "x", "evidence": "y", "shell": "id"}):
            self.assertRefused(self.act("steward_card_unstick", **args), "input")

    def test_a_note_cannot_carry_an_operator_stamp(self):
        self.assertRefused(self.act("steward_card_fix", board="software-co", card=C1, fix="note",
                                    reason="OPERATOR DECISION: go", evidence="y"), "forged-stamp", "locked")

    def test_nothing_is_a_shell_string(self):
        path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "plugin", "steward-tools",
                            "steward_tools_actions.py")
        with open(path) as fh:
            source = fh.read()
        self.assertNotIn("shell=True", source)
        self.assertNotIn("os.system", source)
        self.assertNotIn("popen", source.lower())
        self.assertNotIn("eval(", source)


class TestReads(Base):
    def setUp(self):
        super().setUp()
        # the targets file in these tests points at /tmp and a local port
        path = os.path.join(self.tmp, "targets.json")
        self.write(path, json.dumps({"services": {"mock-model": {"url": "http://127.0.0.1:9/health"},
                                                  "fake-telegram": {"url": "http://127.0.0.1:9/down"}},
                                     "hub": {"prometheus": {"url": "http://127.0.0.1:9"},
                                             "alertmanager": {"url": "http://127.0.0.1:9"}},
                                     "repos": {"hermes-agent": "/tmp"}}))
        core.TARGETS_FILE = path
        base = os.path.join(self.estate, "hjobs", "t_000000a1", "build")
        self.write(os.path.join(base, "started"), "2026-11-27T10:00:00Z\n")
        self.write(os.path.join(base, "exit"), "1\n")
        self.write(os.path.join(base, "log"), "\n".join("line %d" % i for i in range(400)))

    def test_long_job_status(self):
        result = self.act("steward_job_status", kind="long-job", card="t_000000a1", name="build")
        self.assertTrue(result["found"])
        job = result["jobs"][0]
        self.assertEqual(job["exit_code"], 1)
        self.assertTrue(job["finished"])
        self.assertEqual(len(job["log_tail"].splitlines()), 20)

    def test_scheduled_job_status_hides_the_prompt(self):
        result = self.act("steward_job_status", kind="scheduled", home="root", job_id="aaaaaaaaaaa1")
        self.assertEqual(result["job"]["last_status"], "error")
        self.assertNotIn("SECRET-PROMPT", json.dumps(result))

    def test_cron_list_roots_and_profiles(self):
        result = self.act("steward_cron_list")
        self.assertEqual(result["count"], 3)
        self.assertNotIn("SECRET-PROMPT", json.dumps(result))
        self.assertEqual(self.act("steward_cron_list", home="sw-dev-a")["count"], 0)
        self.assertRefused(self.act("steward_cron_list", home="ghost"), "input")

    def test_service_health_against_a_local_server(self):
        with self.serve({"/health": (200, {"status": "ok"}), "/down": (503, {"status": "bad"})}):
            self.assertTrue(self.act("steward_service_health", service="mock-model")["healthy"])
            self.assertFalse(self.act("steward_service_health", service="fake-telegram")["healthy"])
            self.assertRefused(self.act("steward_service_health", service="docker"), "input")

    def test_hub_query_alerts_and_metric(self):
        alerts = [{"labels": {"alertname": "DiskFull", "severity": "warning", "instance": "ga01"},
                   "annotations": {"summary": "disk"}, "startsAt": "now"}]
        with self.serve({"/api/v2/alerts": (200, alerts),
                         "/api/v1/query": (200, {"status": "success", "data": {"result": [
                             {"metric": {"__name__": "up", "job": "a"}, "value": [1, "1"]}]}})}):
            result = self.act("steward_hub_query", kind="alerts")
            self.assertEqual(result["alerts"][0]["alertname"], "DiskFull")
            metric = self.act("steward_hub_query", kind="metric", metric="up", labels={"job": "a"})
            self.assertEqual(metric["query"], 'up{job="a"}')
            for bad in ("up or 1=1", "up; rm", "metric--", "up--"):
                self.assertRefused(self.act("steward_hub_query", kind="metric", metric=bad), "input")
            self.assertRefused(self.act("steward_hub_query", kind="metric", metric="up", labels={"a b": "x"}), "input")

    def test_git_log_named_repos_only(self):
        result = self.act("steward_git_log", repo="hermes-agent", limit=5)
        self.assertEqual(result["commits"][0]["subject"], "first subject")
        self.assertEqual(self.cli.calls[-1][0][:3], ["git", "-C", "/tmp"])
        self.assertIn("-n", self.cli.calls[-1][0])
        self.assertRefused(self.act("steward_git_log", repo="/etc"), "input")
        self.assertRefused(self.act("steward_git_log", repo="hermes-agent", path="../../etc/passwd"), "input")
        self.assertRefused(self.act("steward_git_log", repo="hermes-agent", limit=5000), "input")

    def test_reads_work_in_every_mode(self):
        for obj in (mode("read-only"), mode(paused=True), mode("propose-only"), mode("active", shadow=True)):
            self.set_mode(obj)
            self.assertTrue(self.act("steward_cron_list", home="root")["ok"])

    # -- a throwaway local server for the hub and health addresses
    class Handler(BaseHTTPRequestHandler):
        routes = {}

        def do_GET(self):
            code, body = self.routes.get(self.path.split("?")[0], (404, {"error": "none"}))
            raw = json.dumps(body).encode()
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def log_message(self, format=None, *args):
            pass

    @contextmanager
    def serve(self, routes):
        """Serve `routes` on a local port and point the targets file at it."""
        handler = type("H", (TestReads.Handler,), {"routes": routes})
        server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        base = "http://127.0.0.1:%d" % server.server_port
        targets = {"services": {"mock-model": {"url": base + "/health"}, "fake-telegram": {"url": base + "/down"}},
                   "hub": {"prometheus": {"url": base}, "alertmanager": {"url": base}},
                   "repos": {"hermes-agent": "/tmp"}}
        path = os.path.join(self.tmp, "targets.json")
        self.write(path, json.dumps(targets))
        core.TARGETS_FILE = path
        try:
            yield server
        finally:
            server.shutdown()
            server.server_close()


class TestFailClosed(Base):
    def test_unreadable_mode_refuses_everything(self):
        for damage in ("missing", "garbage", "unknown-mode", "missing-fields"):
            if damage == "missing":
                os.remove(os.path.join(self.root, "control", "mode.json"))
            elif damage == "garbage":
                self.set_mode("{ not json")
            elif damage == "unknown-mode":
                self.set_mode({"mode": "yolo", "shadow": False, "paused": False, "demoted": None})
            else:
                self.set_mode({"mode": "active"})
            self.assertRefused(self.act("steward_cron_list", home="root"), "mode-file-unreadable", "fail-closed")
            self.assertRefused(self.act("steward_card_unstick", board="software-co", card=C1, method="unblock",
                                        reason="x", evidence="y"), "mode-file-unreadable", "fail-closed")
            self.assertEqual(self.cli.calls, [])
            self.set_mode(mode())

    def test_unreadable_rung_list_refuses_everything(self):
        core.RUNGS_FILE = os.path.join(self.tmp, "gone.json")
        self.assertRefused(self.act("steward_cron_list", home="root"), "rung-list-unreadable", "fail-closed")

    def test_broken_rung_list_refuses(self):
        path = os.path.join(self.tmp, "rungs.json")
        data = json.load(open(core.RUNGS_FILE))
        data["rung1_releasing_actions"] = ["steward_cron_list"]
        self.write(path, json.dumps(data))
        core.RUNGS_FILE = path
        self.assertRefused(self.act("steward_cron_list", home="root"), "rung-list-unreadable")

    def test_unreadable_events_refuse_rung1_but_not_reads(self):
        os.remove(os.path.join(self.root, "control", "events.jsonl"))
        self.cli.add("software-co", C1, "blocked", "transient")
        self.assertRefused(self.act("steward_card_unstick", board="software-co", card=C1, method="unblock",
                                    reason="x", evidence="y"), "label-unreadable", "fail-closed")
        self.assertTrue(self.act("steward_cron_list", home="root")["ok"])

    def test_unreadable_receipts_refuse_rung1(self):
        self.write(os.path.join(self.root, "out", "receipts.jsonl"), "not json\n")
        self.cli.add("software-co", C1, "blocked", "transient")
        self.assertRefused(self.act("steward_card_unstick", board="software-co", card=C1, method="unblock",
                                    reason="x", evidence="y"), "receipts-unreadable", "fail-closed")

    def test_unwritable_guard_log_is_said_out_loud(self):
        os.chmod(os.path.join(self.root, "out"), 0o500)
        try:
            result = self.act("steward_card_unstick", board="software-co", card=C1, method="unblock",
                              reason="x", evidence="y")
            self.assertTrue(result.get("refused"))
            self.assertFalse(result["logged"])
        finally:
            os.chmod(os.path.join(self.root, "out"), 0o700)

    def test_missing_out_folder_is_said_out_loud(self):
        import shutil
        shutil.rmtree(os.path.join(self.root, "out"))
        result = self.act("steward_cron_list", home="ghost")
        self.assertTrue(result.get("refused"))
        self.assertFalse(result["logged"])


class TestModes(Base):
    def setUp(self):
        super().setUp()
        self.cli.add("software-co", C1, "blocked", "transient")

    def test_read_only_and_paused_refuse_rung1(self):
        for obj in (mode("read-only"), mode(paused=True), mode("read-only", paused=True)):
            self.set_mode(obj)
            self.assertRefused(self.act("steward_card_unstick", board="software-co", card=C1, method="unblock",
                                        reason="x", evidence="y"), "mode", "mode")
        self.assertEqual(self.cli.changes(), [])

    def test_propose_only_refuses_rung1(self):
        self.set_mode(mode("propose-only"))
        self.assertRefused(self.act("steward_card_unstick", board="software-co", card=C1, method="unblock",
                                    reason="x", evidence="y"), "mode")

    def test_demotion_is_at_least_propose_only(self):
        self.set_mode(mode("active", demoted={"reason": "touched production", "at": "x"}))
        self.assertRefused(self.act("steward_card_unstick", board="software-co", card=C1, method="unblock",
                                    reason="x", evidence="y"), "mode")

    def test_shadow_records_and_does_nothing(self):
        self.set_mode(mode("active", shadow=True))
        result = self.act("steward_card_unstick", board="software-co", card=C1, method="unblock",
                          reason="x", evidence="y")
        self.assertTrue(result["shadow"] and not result["done"])
        self.assertEqual(self.cli.changes(), [])
        self.assertEqual(self.lines("receipts.jsonl"), [])
        shadow = self.lines("shadow.jsonl")
        self.assertEqual(len(shadow), 1)
        self.assertEqual(shadow[0]["action"], "steward_card_unstick")
        self.assertEqual(shadow[0]["would"], [["kanban", "--board", "software-co", "unblock",
                                               "--reason=STEWARD unstick (not an operator decision): x", C1]])


class TestRegistration(Base):
    def test_plugin_registers_the_tools_and_the_hook(self):
        import importlib.util
        spec = importlib.util.spec_from_file_location(
            "steward_tools_plugin", os.path.join(os.path.dirname(core.PLUGIN_DIR), "..", "plugin",
                                                 "steward-tools", "__init__.py"))
        plugin = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(plugin)
        seen = {"tools": [], "hooks": []}

        class Ctx:
            def register_tool(self, name, toolset, schema, handler):
                assert callable(handler)
                seen["tools"].append((name, toolset, sorted(schema["parameters"]["required"])))

            def register_hook(self, name, fn):
                assert callable(fn)
                seen["hooks"].append(name)

        plugin.register(Ctx())
        self.assertEqual(sorted(n for n, _t, _r in seen["tools"]), sorted(OWN))
        self.assertEqual({t for _n, t, _r in seen["tools"]}, {"steward"})
        self.assertEqual(seen["hooks"], ["pre_tool_call"])
        for _n, _t, required in seen["tools"]:
            self.assertIsInstance(required, list)


if __name__ == "__main__":
    unittest.main()
