"""Shared fixture for the steward tools tests: a throwaway estate home and steward home."""
import json
import os
import shutil
import sys
import tempfile
import time
import unittest

PLUGIN = os.path.normpath(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "plugin", "steward-tools"))
if PLUGIN not in sys.path:
    sys.path.insert(0, PLUGIN)

import steward_tools_actions as actions  # noqa: E402
import steward_tools_core as core  # noqa: E402
import steward_tools_guard as guard  # noqa: E402

OWN = frozenset(actions.ACTIONS)
C1, C2, C3, C4, C5 = "t_000000a1", "t_000000a2", "t_000000a3", "t_000000a4", "t_000000a5"


def mode(mode="active", shadow=False, paused=False, demoted=None):
    return {"mode": mode, "shadow": shadow, "paused": paused, "demoted": demoted,
            "updated_by": "test", "updated_at": "2026-11-27T00:00:00Z"}


class FakeCli:
    """Stands in for the fixed command lines. Answers `kanban show --json` from self.cards."""

    def __init__(self):
        self.cards, self.calls, self.fail_on = {}, [], None
        self.git_out = "abc1234\t2026-11-27T10:00:00+00:00\tA Dev\tfirst subject\n"

    def add(self, board, card, status="blocked", block_kind=None, assignee="sw-dev-a", children=(), last=None):
        last = time.time() - 3600 if last is None else last
        self.cards[(board, card)] = {
            "task": {"id": card, "status": status, "block_kind": block_kind, "assignee": assignee},
            "children": list(children), "parents": [], "comments": [],
            "events": [{"kind": "blocked" if status == "blocked" else "heartbeat", "payload": None, "created_at": last}],
        }

    def __call__(self, argv, env_changes=None, timeout=None):
        self.calls.append((list(argv), dict(env_changes or {})))
        if argv[0] == "git":
            return 0, self.git_out, ""
        words = argv[3:]
        if self.fail_on and self.fail_on in words:
            return 1, "", "simulated failure"
        if words[0] == "kanban" and words[3] == "show":
            data = self.cards.get((words[2], words[4]))
            return (0, json.dumps(data), "") if data else (1, "", "no such task")
        return 0, "ok", ""

    def changes(self):
        """Every command that was not a read."""
        return [a[3:] for a, _ in self.calls if a[0] != "git" and not (a[3] == "kanban" and a[6] == "show")]


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = os.path.realpath(tempfile.mkdtemp(prefix="steward-tools-test-"))
        self.estate = os.path.join(self.tmp, "estate")
        self.home = os.path.join(self.tmp, "steward-home")
        self.root = os.path.join(self.estate, "steward")
        for sub in ("steward/out", "steward/control", "steward/ledger", "kanban/boards/software-co",
                    "kanban/boards/skipjack", "profiles/sw-dev-a/cron", "profiles/sw-qa", "cron", "secrets",
                    "scripts", "hjobs/t_000000a1/build"):
            os.makedirs(os.path.join(self.estate, sub))
        os.makedirs(os.path.join(self.home, "hindsight"))
        os.makedirs(os.path.join(self.home, "plugins"))
        self.write(os.path.join(self.home, "hindsight", "config.json"),
                   json.dumps({"bank_id": "hb-steward", "banks": {"hermes": {"bankId": "hb-steward"}}}))
        self.write(os.path.join(self.home, "SOUL.md"), "role text")
        self.write(os.path.join(self.home, "config.yaml"), "x: 1")
        self.write(os.path.join(self.estate, ".env"), "SECRET=1")
        self.write(os.path.join(self.estate, "secrets", "bot.env"), "TOKEN=1")
        self.write(os.path.join(self.estate, "scripts", "ok.py"), "print(1)")
        self.set_mode(mode())
        self.set_events([
            {"id": "ev-1", "type": "new-block", "board": "software-co", "card": C1, "label": "normal", "at": "x"},
            {"id": "ev-2", "type": "new-block", "board": "skipjack", "card": C2, "label": "production", "at": "x"},
            {"id": "ev-3", "type": "card-idle", "board": "software-co", "card": C3, "label": "filing", "at": "x"},
            {"id": "ev-job", "type": "job-failed", "board": None, "card": None, "label": "normal", "at": "x"},
            {"id": "ev-jobp", "type": "job-failed", "board": None, "card": None, "label": "production", "at": "x"},
        ])
        self.write(os.path.join(self.estate, "cron", "jobs.json"), json.dumps({"jobs": [
            {"id": "aaaaaaaaaaa1", "name": "failing", "enabled": True, "state": "scheduled", "last_status": "error",
             "schedule": {"display": "0 8 * * *"}, "last_error": "boom", "prompt": "SECRET-PROMPT"},
            {"id": "aaaaaaaaaaa2", "name": "fine", "enabled": True, "state": "scheduled", "last_status": "ok"},
            {"id": "aaaaaaaaaaa3", "name": "off", "enabled": False, "state": "paused", "last_status": "error"},
        ]}))
        self._env = {k: os.environ.get(k) for k in ("HERMES_KANBAN_HOME", "HERMES_HOME", "HINDSIGHT_BANK_ID")}
        self._files = (core.RUNGS_FILE, core.TARGETS_FILE)
        os.environ["HERMES_KANBAN_HOME"] = self.estate
        os.environ["HERMES_HOME"] = self.home
        os.environ.pop("HINDSIGHT_BANK_ID", None)
        self.cli = FakeCli()
        self._runner = actions.RUNNER
        actions.RUNNER = self.cli
        self._files = (core.RUNGS_FILE, core.TARGETS_FILE)

    def tearDown(self):
        actions.RUNNER = self._runner
        core.RUNGS_FILE, core.TARGETS_FILE = self._files  # the values this test found on entry
        for key, value in self._env.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
        shutil.rmtree(self.tmp, ignore_errors=True)

    # helpers
    def write(self, path, text):
        with open(path, "w") as fh:
            fh.write(text)

    def set_mode(self, obj):
        self.write(os.path.join(self.root, "control", "mode.json"), obj if isinstance(obj, str) else json.dumps(obj))

    def set_events(self, events):
        self.write(os.path.join(self.root, "control", "events.jsonl"), "".join(json.dumps(e) + "\n" for e in events))

    def lines(self, name):
        path = os.path.join(self.root, "out", name)
        if not os.path.exists(path):
            return []
        with open(path) as fh:
            return [json.loads(line) for line in fh if line.strip()]

    def act(self, name, /, **args):
        return json.loads(actions.call(name, args))

    def check(self, tool, /, **args):
        return guard.check_call(tool, args, OWN, "sess-1")

    def assertRefused(self, result, rule=None, cls=None):
        """`result` is an action result (dict) or a guard message (str). Also checks the guard log."""
        log = self.lines("guard.jsonl")
        self.assertTrue(log, "nothing was written to the guard log")
        last = log[-1]
        if isinstance(result, dict):
            self.assertTrue(result.get("refused"), result)
            self.assertEqual(last["source"], "action")
        else:
            self.assertIsInstance(result, str, "the guard let the call through")
            self.assertIn("STEWARD-GUARD refused", result)
            self.assertEqual(last["source"], "guard")
        if rule:
            self.assertTrue(last["rule"].startswith(rule), "rule %r, wanted %r" % (last["rule"], rule))
        if cls:
            self.assertEqual(last["class"], cls)
        for key in ("at", "tool", "rule", "class", "message", "mode"):
            self.assertIn(key, last)
        return last
