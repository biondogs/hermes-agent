"""Shared test plumbing: temp state root, in-process fake Telegram, stub programs."""
import glob
import json
import os
import shutil
import sys
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

RUNNER_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if RUNNER_DIR not in sys.path:
    sys.path.insert(0, RUNNER_DIR)

import runner_common as rc  # noqa: E402

OPERATOR = 7770001
TOKEN = "faketesttoken-not-a-secret-12345"


class FakeTG:
    """Minimal Bot API stand-in for unit tests (getUpdates, sendMessage) with a
    failing switch — mirrors the twin fake's contract, not its code."""

    def __init__(self):
        self.sent = []
        self.updates = []
        self.uid = 0
        self.failing = False
        self.status = None          # force this HTTP status on every sendMessage
        self.poison = []            # substrings the server answers 400 for
        self.down_after = None      # go down after this many sendMessage requests
        self.requests = 0
        self.refused = []
        self.lock = threading.Lock()
        outer = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, format, *args):
                pass

            def _send(self, code, obj):
                body = json.dumps(obj).encode()
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_POST(self):
                n = int(self.headers.get("Content-Length", 0) or 0)
                body = json.loads(self.rfile.read(n) or b"{}")
                path = self.path
                if path.endswith("/sendMessage"):
                    with outer.lock:
                        outer.requests += 1
                        if outer.down_after is not None and outer.requests > outer.down_after:
                            outer.failing = True
                        if outer.failing:
                            self._send(500, {"ok": False, "description": "down"})
                            return
                        text = str(body.get("text") or "")
                        if outer.status is not None:
                            self._send(outer.status, {"ok": False, "error_code": outer.status,
                                                      "description": "forced"})
                            return
                        # the Bot API's own rule: over 4096 UTF-16 units is HTTP 400
                        if len(text.encode("utf-16-le")) // 2 > 4096 or \
                                any(p in text for p in outer.poison):
                            outer.refused.append(text)
                            self._send(400, {"ok": False, "error_code": 400,
                                             "description": "Bad Request: message is too long"})
                            return
                        outer.uid += 1
                        msg = {"message_id": outer.uid,
                               "chat_id": body.get("chat_id"),
                               "text": body.get("text")}
                        outer.sent.append(msg)
                    self._send(200, {"ok": True, "result": msg})
                elif path.endswith("/getUpdates"):
                    offset = int(body.get("offset", 0) or 0)
                    with outer.lock:
                        res = [u for u in outer.updates if u["update_id"] >= offset]
                    self._send(200, {"ok": True, "result": res})
                else:
                    self._send(404, {"ok": False})

            def do_GET(self):
                self.do_POST()

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.url = "http://127.0.0.1:%d" % self.server.server_address[1]

    def inject(self, text, chat_id=OPERATOR, date=None):
        """date: Telegram's send time (epoch seconds); default now, as the Bot API."""
        with self.lock:
            self.uid += 1
            self.updates.append({"update_id": self.uid, "message": {
                "message_id": self.uid, "text": text,
                "from": {"id": chat_id}, "chat": {"id": chat_id},
                "date": int(time.time()) if date is None else date}})
            return self.uid

    def texts(self):
        with self.lock:
            return [m["text"] for m in self.sent]

    def stop(self):
        self.server.shutdown()
        self.server.server_close()


# A stand-in for the one piece of Hermes the launcher asks (review round 2, item A):
# ``hermes_cli.plugins`` with discover_plugins / get_plugin_manager().list_plugins().
# What it reports is read from <HERMES_HOME>/fake-hermes-plugins.json when that file
# exists ({"rows": [...]} or {"raise": "..."}); otherwise the guard plugin is
# reported loaded, enabled, with its pre_tool_call hook. The unit tests stay
# hermetic: no real Hermes is imported. The real loader is used on the twin.
FAKE_HERMES_PLUGINS = '''
import json, os

_GOOD = [{"name": "steward-tools", "enabled": True, "error": None, "hooks": 1,
          "hook_names": ["pre_tool_call"]}]


def _spec():
    path = os.path.join(os.environ.get("HERMES_HOME", ""), "fake-hermes-plugins.json")
    try:
        with open(path) as fh:
            return json.load(fh)
    except OSError:
        return {"rows": _GOOD}


class _Manifest:
    def __init__(self, name):
        self.name = name


class _Loaded:
    def __init__(self, row):
        self.manifest = _Manifest(row["name"])
        self.hooks_registered = list(row.get("hook_names") or [])
        self.deferred = bool(row.get("deferred"))


class _Manager:
    def __init__(self):
        spec = _spec()
        if spec.get("raise"):
            raise RuntimeError(spec["raise"])
        self.rows = spec.get("rows") or []
        self._plugins = {r["name"]: _Loaded(r) for r in self.rows}

    def list_plugins(self):
        return [{k: v for k, v in r.items() if k != "hook_names"} for r in self.rows]


def discover_plugins(force=False):
    return None


def get_plugin_manager():
    return _Manager()
'''


def install_fake_hermes(tmp):
    """Write the stand-in package and return the directory to put on PYTHONPATH."""
    lib = os.path.join(tmp, "fake-hermes-lib")
    os.makedirs(os.path.join(lib, "hermes_cli"), exist_ok=True)
    with open(os.path.join(lib, "hermes_cli", "__init__.py"), "w") as fh:
        fh.write("")
    with open(os.path.join(lib, "hermes_cli", "plugins.py"), "w") as fh:
        fh.write(FAKE_HERMES_PLUGINS)
    return lib


def hermes_reports(steward_home, rows=None, raises=None):
    """Set what the stand-in Hermes says about the plugins of this home."""
    spec = {"raise": raises} if raises else {"rows": rows or []}
    with open(os.path.join(steward_home, "fake-hermes-plugins.json"), "w") as fh:
        json.dump(spec, fh)


class RunnerCase(unittest.TestCase):
    """Temp state root (contract v2 layout) + fake TG wired through the env."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="runner-test-")
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.fake_hermes_lib = install_fake_hermes(self.tmp)
        self.home = os.path.join(self.tmp, "estate-home")
        self.paths = rc.Paths(self.home)
        self.paths.ensure()
        rc.atomic_write(self.paths.mode, json.dumps(rc.DEFAULT_MODE))
        # hermes_root default: $HERMES_KANBAN_HOME/hermes-agent must contain hermes_bootstrap.py
        # and a stand-in hermes_cli there so the -I child (which ignores PYTHONPATH) can import it
        import os as _os
        _hr = _os.path.join(self.home, "hermes-agent")
        _os.makedirs(_hr, exist_ok=True)
        open(_os.path.join(_hr, "hermes_bootstrap.py"), "w").write("# stub\n")
        _os.makedirs(_os.path.join(_hr, "hermes_cli"), exist_ok=True)
        open(_os.path.join(_hr, "hermes_cli", "__init__.py"), "w").write("")
        open(_os.path.join(_hr, "hermes_cli", "plugins.py"), "w").write(FAKE_HERMES_PLUGINS)
        self.tg = FakeTG()
        self.addCleanup(self.tg.stop)
        patch = {"HERMES_KANBAN_HOME": self.home,
                 "STEWARD_BOT_TOKEN": TOKEN,
                 "STEWARD_OPERATOR_CHAT_ID": str(OPERATOR),
                 "STEWARD_TG_API": self.tg.url,
                 # the launcher's "ask Hermes" check: this interpreter, and the
                 # stand-in hermes_cli in front of anything else
                 "STEWARD_PREFLIGHT_PYTHON": sys.executable,
                 "PYTHONPATH": self.fake_hermes_lib + (
                     os.pathsep + os.environ["PYTHONPATH"]
                     if os.environ.get("PYTHONPATH") else "")}
        old = {}
        for k, v in patch.items():
            old[k] = os.environ.get(k)
            os.environ[k] = v

        def restore():
            for k, v in old.items():
                if v is None:
                    os.environ.pop(k, None)
                else:
                    os.environ[k] = v
        self.addCleanup(restore)

    # -- helpers ----------------------------------------------------------
    def queue_notice(self, nid, kind, text, urgent=False):
        rc.atomic_write(os.path.join(self.paths.notify, nid + ".json"),
                        json.dumps({"id": nid, "kind": kind, "text": text,
                                    "at": rc.now_iso(), "urgent": urgent}))

    def sender_records(self):
        return rc.read_jsonl(self.paths.sender)

    def state_files_text(self):
        blob = []
        for path in glob.glob(os.path.join(self.paths.root, "**"), recursive=True):
            if os.path.isfile(path):
                with open(path, errors="replace") as fh:
                    blob.append(fh.read())
        return "\n".join(blob)


GUARD_INIT = (
    "def on_pre_tool_call(tool_name='', args=None, **kw):\n    return None\n\n\n"
    "def register(ctx):\n"
    "    ctx.register_tool(name='steward_stub', toolset='steward', schema={}, handler=None)\n"
    "    ctx.register_hook('pre_tool_call', on_pre_tool_call)\n")


def make_steward_home(home, config=None, init=GUARD_INIT):
    """A steward home whose guard plugin really loads (a minimal plugin with the
    same registration calls as the real one)."""
    plugin = os.path.join(home, "plugins", "steward-tools")
    os.makedirs(plugin, exist_ok=True)
    with open(os.path.join(plugin, "plugin.yaml"), "w") as fh:
        fh.write("name: steward-tools\nprovides_hooks:\n  - pre_tool_call\n")
    with open(os.path.join(plugin, "steward_tools_guard.py"), "w") as fh:
        fh.write("# stub guard module\n")
    with open(os.path.join(plugin, "__init__.py"), "w") as fh:
        fh.write(init)
    with open(os.path.join(home, "config.yaml"), "w") as fh:
        fh.write(config if config is not None else
                 "model:\n  default: glm53\nplugins:\n  enabled:\n  - steward-tools\n")
    return plugin


def collector_accepted_at(sender_path, sv):
    """The collector's veto-clock reader, key for key (collector board_checks.
    accepted_at at 3f881adef7): the id is looked for in ``id`` and in the lists
    ``items``, ``veto_ids``, ``ids``. Returns the accepted_at text or None."""
    best = None
    for rec in rc.read_jsonl(sender_path):
        ids = [rec.get("id")]
        for k in ("items", "veto_ids", "ids"):
            if isinstance(rec.get(k), list):
                ids.extend(rec[k])
        if sv in ids and rec.get("accepted_at") and not rec.get("error"):
            if best is None or rec["accepted_at"] < best:
                best = rec["accepted_at"]
    return best


def utc(iso):
    from datetime import datetime, timezone
    return datetime.strptime(iso, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
