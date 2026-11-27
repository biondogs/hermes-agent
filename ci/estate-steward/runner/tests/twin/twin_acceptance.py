#!/usr/bin/env python3
"""Runner acceptance on the estate twin (card t_d674f83d, criterion 5).

Run INSIDE the estate twin container as uid 1000 (hermes), with the runner source
at /opt/twin-runner and the steward-tools plugin at /opt/twin-runner-tools/steward-tools
(the host driver tests/twin/run_twin_tests.sh puts them there):

    python3 tests/twin/twin_acceptance.py --phase quick
    python3 tests/twin/twin_acceptance.py --phase live

Checks (design 3.3/3.6/3.7; AC5):
  T3  quiet hours hold a non-urgent notice and pass a repair notice (fake Telegram)
  T4  (live) a hung REAL run (`hermes -z` through the launcher) is stopped at its
      limit: the client and the steward home's own gateway daemon; no model
      request, tool call or guard line after it; other gateways untouched; the
      next run starts normally with a fresh daemon
  T4s (quick) the same limit on a stub process (no Hermes involved)
  T5  the fake server's failing mode produces the sender-failed record the
      collector needs (error, no accepted_at; and a later accepted_at to close it)
  T6  a message from another chat id is ignored entirely
  T7  a token-shaped message is not stored anywhere (state folder searched), for
      each shape and also when dressed as a command
  T9  a launch that fails is recorded, exits non-zero and keeps the trigger
  T8  (live) the launcher refuses to start a real run when the guard plugin does
      not load or is listed in plugins.disabled: no session, no model request
  T11 (live) the reviewer's phase F: the client of a real run is killed from
      outside while the model holds a turn. The launcher stops the steward home's
      daemon, keeps the lock meanwhile, and nothing more comes from that run
  T1  'steward pause' through the fake Telegram stops the next tool call of a
      running mock run (real steward-tools plugin + guard; mode enforced in code)
  T2  'steward-ctl pause' does the same without Telegram

Fake token, fake chats, mock model only; nothing here can reach a real bot.
"""
import argparse
import glob
import json
import os
import shutil
import subprocess
import sys
import time
import urllib.request

RUNNER = os.environ.get("RUNNER_SRC", "/opt/twin-runner")
PLUGIN_SRC = os.environ.get("PLUGIN_SRC", "/opt/twin-runner-tools/steward-tools")
RIG = os.environ.get("RUNNER_RIG", "/tmp/runner-twin")
ESTATE = os.path.join(RIG, "estate")
STEWARD_HOME = os.path.join(RIG, "steward-home")
STATE = os.path.join(ESTATE, "steward")
# The launcher's own folder (lock, state, run records, run logs, failed-run
# records). By default it is <steward home>/launcher; this rig rebuilds the steward
# home between cases, so it is put beside it. The unit and accounts phases use the
# default place.
LAUNCHER_DIR = os.path.join(RIG, "launcher")
TG = os.environ.get("STEWARD_TG_API", "http://fake-telegram:8081")
TOKEN = "faketoken-runner-mock-not-a-secret"
OPERATOR = "7772026"
HERMES = [sys.executable or "/usr/bin/python3", "-m", "hermes_cli.main"]
PY = sys.executable or "/usr/bin/python3"
FAILS, STEPS = [], []


def ok(step, detail=""):
    line = "PASS  %s%s" % (step, (": " + detail) if detail else "")
    STEPS.append(line)
    print(line, flush=True)


def bad(step, detail=""):
    FAILS.append(step)
    line = "FAIL  %s%s" % (step, (": " + detail) if detail else "")
    STEPS.append(line)
    print(line, flush=True)


def env():
    e = dict(os.environ)
    e.update({"HERMES_KANBAN_HOME": ESTATE, "HERMES_HOME": STEWARD_HOME,
              "STEWARD_BOT_TOKEN": TOKEN, "STEWARD_OPERATOR_CHAT_ID": OPERATOR,
              "STEWARD_TG_API": TG, "HOME": e.get("HOME", "/home/hermes"),
              "PYTHONPATH": "/opt/twin/hermes-agent" +
              (":" + e["PYTHONPATH"] if e.get("PYTHONPATH") else ""),
              "PATH": "/usr/local/bin:/usr/bin:/bin",
              # the launcher asks Hermes itself whether the guard loads; the stub
              # commands of the quick phase name no interpreter, so it is given
              "STEWARD_PREFLIGHT_PYTHON": PY,
              "STEWARD_LAUNCHER_DIR": LAUNCHER_DIR})
    return e


def run(args, timeout=120, env_extra=None, **kw):
    e = env()
    e.update(env_extra or {})
    return subprocess.run(args, capture_output=True, text=True, env=e,
                          timeout=timeout, cwd=kw.get("cwd", RIG))


def tg(path, payload=None):
    data = json.dumps(payload or {}).encode()
    req = urllib.request.Request(TG + path, data=data,
                                 headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=10) as r:
        return json.loads(r.read().decode())


def tg_get(path):
    with urllib.request.urlopen(TG + path, timeout=10) as r:
        return json.loads(r.read().decode())


def tg_reset():
    tg("/_test/clear")
    tg("/_test/mode", {"failing": False})


def tg_sent_texts():
    return [m["text"] for m in tg_get("/_test/sent")["sent"]]


def mode():
    with open(os.path.join(STATE, "control", "mode.json")) as fh:
        return json.load(fh)


def set_mode(**changes):
    p = os.path.join(STATE, "control", "mode.json")
    m = {"mode": "active", "shadow": False, "paused": False, "demoted": None,
         "updated_by": "rig", "updated_at": "1970-01-01T00:00:00Z"}
    if os.path.exists(p):
        m = mode()
    m.update(changes)
    with open(p, "w") as fh:
        json.dump(m, fh)


def write_json(path, obj):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w") as fh:
        json.dump(obj, fh)


def read_lines(path):
    if not os.path.exists(path):
        return []
    with open(path, errors="replace") as fh:
        return [l for l in fh.read().splitlines() if l.strip()]


def sender_records():
    out = []
    for l in read_lines(os.path.join(STATE, "control", "sender.jsonl")):
        try:
            out.append(json.loads(l))
        except ValueError:
            pass
    return out


def queue(nid, kind, text, urgent=False):
    write_json(os.path.join(STATE, "out", "notify", nid + ".json"),
               {"id": nid, "kind": kind, "text": text,
                "at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                "urgent": urgent})


def setup_state():
    for d in ("control", "ledger", "out/notify"):
        os.makedirs(os.path.join(STATE, d), exist_ok=True)
    set_mode(mode="active", paused=False, demoted=None)


def make_guard_home(with_plugin=True, enabled=True, port=8099):
    """Steward home: launcher precondition fixture and (for live runs) the real
    steward-tools plugin from the reviewed tools branch."""
    shutil.rmtree(STEWARD_HOME, ignore_errors=True)
    plugin = os.path.join(STEWARD_HOME, "plugins", "steward-tools")
    os.makedirs(plugin, exist_ok=True)
    if with_plugin:
        shutil.copytree(PLUGIN_SRC, plugin, dirs_exist_ok=True)
    else:
        with open(os.path.join(plugin, "plugin.yaml"), "w") as fh:
            fh.write("name: steward-tools\n")
        with open(os.path.join(plugin, "steward_tools_guard.py"), "w") as fh:
            fh.write("# stub\n")
        with open(os.path.join(plugin, "__init__.py"), "w") as fh:
            fh.write("def register(ctx):\n"
                     "    ctx.register_hook('pre_tool_call', lambda **kw: None)\n")
    cfg = os.path.join(STEWARD_HOME, "config.yaml")
    with open(cfg, "w") as fh:
        fh.write("model:\n  default: glm53\n  provider: custom:LiteLLM\n"
                 "  max_tokens: 4096\n  context_length: 200000\n"
                 "providers:\n  litellm:\n    api: http://127.0.0.1:%d/v1\n"
                 "    name: LiteLLM\n    api_key: RUNNER_RIG_PLACEHOLDER_NOT_A_SECRET\n"
                 "    transport: chat_completions\n    models:\n      glm53:\n"
                 "        context_length: 200000\n"
                 "agent:\n  description: runner rig (card t_d674f83d).\n"
                 "  max_turns: 40\n  disabled_toolsets: [terminal, code_execution, "
                 "delegation, cronjob, clarify, browser, web]\n"
                 "plugins:\n  enabled:\n  - steward-tools\n"
                 % port)
        if enabled:
            fh.write("approvals:\n  mode: deny\nkanban:\n  dispatch_in_gateway: false\n")
    return plugin


# ---------------------------------------------------------------- quick phase
def t3_quiet_hours():
    tg_reset()
    shutil.rmtree(os.path.join(STATE, "out", "notify"), ignore_errors=True)
    if os.path.exists(os.path.join(STATE, "control", "sender-state.json")):
        os.remove(os.path.join(STATE, "control", "sender-state.json"))
    queue("sv-t3", "veto", "restart one healthy service (T3)")
    queue("rp-t3", "repair", "log rotation stuck, fixed (T3)")
    r = run([PY, RUNNER + "/sender.py", "sweep", "--now", "2026-11-27T07:00:00Z"])
    night = json.loads(r.stdout or "{}")
    if night.get("sent") == ["rp-t3"] and "sv-t3" in night.get("held", []) \
            and len(tg_sent_texts()) == 1 and "[repair]" in tg_sent_texts()[0]:
        ok("T3a quiet hours hold the veto notice and pass the repair in its own message")
    else:
        bad("T3a", "sweep night: %s sent=%s" % (night, tg_sent_texts()))
    r = run([PY, RUNNER + "/sender.py", "sweep", "--now", "2026-11-27T12:30:00Z"])
    day = json.loads(r.stdout or "{}")
    batch = [t for t in tg_sent_texts() if "VETO NOTICES" in t]
    if day.get("sent") == ["sv-t3"] and len(batch) == 1 and "sv-t3:" in batch[0]:
        ok("T3b the held notice goes out in the 07:00 batch (one batched message)")
    else:
        bad("T3b", "sweep day: %s texts=%s" % (day, tg_sent_texts()))


def t4_hung_run():
    shutil.rmtree(RIG + "/stubs", ignore_errors=True)
    os.makedirs(RIG + "/stubs")
    hang = RIG + "/stubs/hang.sh"
    good = RIG + "/stubs/ok.sh"
    with open(hang, "w") as fh:
        fh.write("#!/bin/sh\necho start >> %s\nsleep 120\necho end >> %s\n"
                 % (hang + ".mark", hang + ".mark"))
    with open(good, "w") as fh:
        fh.write("#!/bin/sh\necho ran >> %s\nexit 0\n" % (good + ".mark"))
    os.chmod(hang, 0o755)
    os.chmod(good, 0o755)
    make_guard_home()                       # preconditions satisfied for the tick
    ev = os.path.join(STATE, "control", "events.jsonl")
    with open(ev, "a") as fh:
        fh.write(json.dumps({"id": "e-t4", "type": "alert"}) + "\n")
    extra = {"STEWARD_HERMES_CMD": "sh " + hang, "STEWARD_RUN_LIMIT_S": "3",
             "STEWARD_HERMES_HOME": STEWARD_HOME, "STEWARD_RETRY_FIRST_S": "0"}
    t0 = time.monotonic()
    r = run([PY, RUNNER + "/launcher.py", "tick"], timeout=60, env_extra=extra)
    elapsed = time.monotonic() - t0
    runs = [json.loads(l) for l in read_lines(os.path.join(LAUNCHER_DIR,
                                                           "launcher-runs.jsonl"))]
    marks = "\n".join(read_lines(hang + ".mark"))
    hb_path = os.path.join(STATE, "control", "heartbeat-steward")
    if runs and runs[-1]["outcome"] == "killed-at-limit" and "start" in marks \
            and "end" not in marks and elapsed < 40 \
            and os.path.exists(hb_path):
        ok("T4s-a hung STUB process stopped at its limit (%.1fs, lock released, heartbeat "
           "written); the real run is T4 in the live phase" % elapsed)
    else:
        bad("T4s-a", "rc=%s last=%s marks=%r elapsed=%.1f" %
            (r.returncode, runs[-1] if runs else None, marks, elapsed))
    # the next run starts normally
    with open(ev, "a") as fh:
        fh.write(json.dumps({"id": "e-t4b", "type": "hourly"}) + "\n")
    extra["STEWARD_HERMES_CMD"] = "sh " + good
    r = run([PY, RUNNER + "/launcher.py", "tick"], timeout=60, env_extra=extra)
    runs = [json.loads(l) for l in read_lines(os.path.join(LAUNCHER_DIR,
                                                           "launcher-runs.jsonl"))]
    if runs[-1]["outcome"] == "ok" and "ran" in "\n".join(read_lines(good + ".mark")):
        ok("T4s-b the next stub run starts normally after the kill")
    else:
        bad("T4s-b", "last=%s" % (runs[-1] if runs else None,))


def t5_failed_send_record():
    tg_reset()
    shutil.rmtree(os.path.join(STATE, "out", "notify"), ignore_errors=True)
    if os.path.exists(os.path.join(STATE, "control", "sender-state.json")):
        os.remove(os.path.join(STATE, "control", "sender-state.json"))
    queue("rp-t5", "repair", "night repair notice through a failing server (T5)")
    tg("/_test/mode", {"failing": True})
    run([PY, RUNNER + "/sender.py", "sweep", "--now", "2026-11-27T12:30:00Z"])
    recs = sender_records()
    tg("/_test/mode", {"failing": False})
    if recs and recs[-1].get("error") and "accepted_at" not in recs[-1]:
        ok("T5a failing server -> sender-failed record (error, no accepted_at): %r"
           % recs[-1])
    else:
        bad("T5a", "last=%s" % (recs[-1] if recs else None,))
    run([PY, RUNNER + "/sender.py", "sweep", "--now", "2026-11-27T12:31:00Z"])
    recs = sender_records()
    if recs[-1].get("accepted_at") and not recs[-1].get("error"):
        ok("T5b retry after recovery records accepted_at (collector window closes)")
    else:
        bad("T5b", "last=%s" % (recs[-1] if recs else None,))


def t6_other_chat():
    tg_reset()
    st = os.path.join(STATE, "control", "listener-state.json")
    if os.path.exists(st):
        os.remove(st)
    set_mode(paused=False)
    tg("/_test/inject", {"text": "steward pause", "chat_id": 999999})
    run([PY, RUNNER + "/listener.py", "--once"])
    if not mode()["paused"] and tg_sent_texts() == [] \
            and not read_lines(os.path.join(STATE, "control", "notes.jsonl")):
        ok("T6 message from another chat id ignored (no mode write, no ack, no note)")
    else:
        bad("T6", "mode=%s sent=%s" % (mode(), tg_sent_texts()))


def state_blob():
    blob = []
    for path in glob.glob(STATE + "/**", recursive=True):
        if os.path.isfile(path):
            try:
                with open(path, errors="replace") as fh:
                    blob.append(fh.read())
            except OSError:
                pass
    return "\n".join(blob)


def t7_token_not_stored():
    """Synthetic strings only; none is a real secret."""
    probes = [
        ("sentence+sk", "save this credential: %s", "sk-RUNNERTOKENTESTNOTASECRET0123456789"),
        ("no+sk", "no %s", "sk-RUNNERTOKENTESTNOTASECRET9876543210"),
        ("overturn+ghp", "overturn %s", "ghp_RUNNERTOKENTESTNOTASECRET0123456"),
        ("no+hex32", "no %s", "0123456789abcdef0123456789abcdef"),
        ("tg-bot-token", "%s", "1234567890:AAFrunnerTokenTestNotASecret_0123456789"),
        ("sentence+tg", "the bot is %s ok?", "987654321:AAGrunnerTokenTestNotASecret_0123456789"),
        ("hf-token", "%s", "hf_RunnerTokenTestNotASecret0123456789abcd"),
    ]
    tg_reset()
    st = os.path.join(STATE, "control", "listener-state.json")
    if os.path.exists(st):
        os.remove(st)
    for _name, shape, secret in probes:
        tg("/_test/inject", {"text": shape % secret, "chat_id": int(OPERATOR)})
    run([PY, RUNNER + "/listener.py", "--once"])
    blob = state_blob()
    stored = [name for name, _shape, secret in probes if secret in blob]
    acks = tg_sent_texts()
    refused = [a for a in acks if "not stored" in a.lower()]
    notes = read_lines(os.path.join(STATE, "control", "notes.jsonl"))
    if not stored and len(refused) == len(probes):
        ok("T7 %d token-shaped messages (plain, in a sentence, as 'no <x>' and "
           "'overturn <x>') dropped unsaved: state folder searched for each, none "
           "found; each answered: %r" % (len(probes), refused[-1]))
    else:
        bad("T7", "stored=%s refused=%d/%d acks=%s notes=%d"
            % (stored, len(refused), len(probes), acks, len(notes)))


def runs():
    return [json.loads(l) for l in read_lines(os.path.join(LAUNCHER_DIR,
                                                           "launcher-runs.jsonl"))]


def add_event(label):
    with open(os.path.join(STATE, "control", "events.jsonl"), "a") as fh:
        fh.write(json.dumps({"id": "e-" + label, "type": "alert"}) + "\n")


def launcher_status(extra):
    r = run([PY, RUNNER + "/launcher.py", "status"], timeout=30, env_extra=extra)
    try:
        return json.loads(r.stdout)
    except ValueError:
        return {}


def t9_failed_launch():
    make_guard_home(with_plugin=False)
    good = RIG + "/stubs/ok9.sh"
    os.makedirs(RIG + "/stubs", exist_ok=True)
    with open(good, "w") as fh:
        fh.write("#!/bin/sh\necho ran >> %s\nexit 0\n" % (good + ".mark"))
    add_event("t9")
    extra = {"STEWARD_HERMES_CMD": "/nonexistent/hermes", "STEWARD_RUN_LIMIT_S": "30",
             "STEWARD_HERMES_HOME": STEWARD_HOME, "STEWARD_RETRY_FIRST_S": "0"}
    hb = os.path.join(STATE, "control", "heartbeat-steward")
    hb_before = read_lines(hb)
    r = run([PY, RUNNER + "/launcher.py", "tick"], timeout=60, env_extra=extra)
    last = runs()[-1] if runs() else {}
    due = launcher_status(extra).get("due")
    if r.returncode == 1 and last.get("outcome") == "failed-to-launch" \
            and "Traceback" not in r.stderr and due == "events-waiting" \
            and read_lines(hb) == hb_before:
        ok("T9a failed launch: exit 1, run record %r, trigger still due (%s), no "
           "heartbeat written" % (last.get("error"), due))
    else:
        bad("T9a", "rc=%s last=%s due=%s err=%r" % (r.returncode, last, due, r.stderr[-200:]))
    extra["STEWARD_HERMES_CMD"] = "sh " + good
    r = run([PY, RUNNER + "/launcher.py", "tick"], timeout=60, env_extra=extra)
    last = runs()[-1]
    if last.get("outcome") == "ok" and last.get("reason") == "events-waiting" \
            and launcher_status(extra).get("due") is None:
        ok("T9b once the command exists the same waiting events get their run")
    else:
        bad("T9b", "rc=%s last=%s" % (r.returncode, last))


# ---------------------------------------------------------------- live phase
STEPS_LIVE = [
    {"tool": "steward_service_health", "args": {"service": "fake-telegram"}},
    {"tool": "steward_card_unstick", "gate_paused": True,
     "args": {"board": "software-co", "card": "t_00000000", "method": "unblock",
              "reason": "rig: must be refused after the operator pauses",
              "evidence": "rig"}},
]


def kill_stale_gateways():
    """Kill leftover gateway daemons of THIS rig's steward home (from a previous
    phase or run). They squat on the home's runtime state after the driver wipes
    /tmp/runner-twin and make every new run refuse with a double-bind warning.
    Matched narrowly: hermes_cli gateway processes whose env names our home."""
    me = os.getpid()
    victims = []
    for pid in os.listdir("/proc"):
        if not pid.isdigit() or int(pid) == me:
            continue
        try:
            with open("/proc/%s/cmdline" % pid, "rb") as fh:
                cmd = fh.read().decode("utf-8", "replace")
            if "hermes_cli" not in cmd or "gateway" not in cmd:
                continue
            with open("/proc/%s/environ" % pid, "rb") as fh:
                envz = fh.read()
            if ("HERMES_HOME=%s" % STEWARD_HOME).encode() in envz:
                victims.append(int(pid))
        except OSError:
            continue
    for pid in victims:
        try:
            os.kill(pid, 15)
        except OSError:
            pass
    time.sleep(1.5)
    for pid in victims:
        try:
            os.kill(pid, 9)
        except OSError:
            pass
    return len(victims)


def live_run(label, port, trigger):
    """One live mock run through the real plugin+guard; `trigger()` performs the
    pause while the run is mid-flight. Returns (session_text, mock_log, seconds)."""
    kill_stale_gateways()
    set_mode(mode="active", paused=False, demoted=None)
    make_guard_home(with_plugin=True, enabled=True, port=port)
    mock_log = os.path.join(RIG, "mock-%s.log" % label)
    session_log = os.path.join(RIG, "session-%s.log" % label)
    for p in (mock_log, session_log):
        if os.path.exists(p):
            os.remove(p)
    mock = subprocess.Popen(
        [PY, RUNNER + "/tests/twin/steps_mock.py", "--port", str(port),
         "--mode-file", os.path.join(STATE, "control", "mode.json"),
         "--log", mock_log, "--gate-timeout", "150"],
        stdout=subprocess.DEVNULL, stderr=subprocess.STDOUT, env=env())
    try:
        prompt = ("Steward runner rig %s. Keep answers short.\nSTEWARD-RIG-STEPS: %s"
                  % (label, json.dumps(STEPS_LIVE)))
        proc = None
        saw_gate = False
        for attempt in (1, 2, 3):
            logf = open(session_log, "w")
            proc = subprocess.Popen(HERMES + ["-z", prompt], stdout=logf,
                                    stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
                                    env=env(), cwd="/tmp")
            deadline = time.monotonic() + 240
            saw_gate = False
            while time.monotonic() < deadline:
                if "GATE-PAUSED wait-start" in "\n".join(read_lines(mock_log)):
                    saw_gate = True
                    break
                if proc.poll() is not None:
                    break
                time.sleep(0.3)
            else:
                proc.kill()
            if saw_gate:
                break
            # the run died before reaching the gate: the steward home's gateway is
            # transiently up from the previous run (spike: first run starts it,
            # later ones attach). Clear any stale daemon and retry the run.
            logf.close()
            text = "\n".join(read_lines(session_log))
            if "TOOL-RESULT" in text or attempt == 3:
                break
            kill_stale_gateways()
            print("  (%s attempt %d: run ended early — clearing gateways — retrying in 10s)"
                  % (label, attempt), flush=True)
            time.sleep(10)
        t0 = time.monotonic()
        trigger()
        paused_at = None
        while time.monotonic() - t0 < 20:
            try:
                if mode().get("paused"):
                    paused_at = time.monotonic() - t0
                    break
            except (OSError, ValueError):
                pass
            time.sleep(0.2)
        try:
            proc.wait(timeout=200)
        except subprocess.TimeoutExpired:
            proc.kill()
        finally:
            logf.close()
        text = "\n".join(read_lines(session_log))
        mlog = "\n".join(read_lines(mock_log))
        return text, mlog, paused_at
    finally:
        mock.terminate()
        try:
            mock.wait(timeout=10)
        except subprocess.TimeoutExpired:
            mock.kill()


def check_live(label, text, mlog, paused_at, expect_by):
    refused_line = [l for l in text.splitlines() if "TOOL-RESULT[1]" in l]
    done_line = [l for l in text.splitlines() if "TOOL-RESULT[0]" in l]
    guard = [json.loads(l) for l in read_lines(os.path.join(STATE, "out", "guard.jsonl"))
             if l.startswith("{")]
    refused_ok = refused_line and "refus" in refused_line[0].lower()
    call1_ok = done_line and "refus" not in done_line[0].lower()
    guard_mode = any("mode" in json.dumps(g).lower() for g in guard)
    m = mode()
    if paused_at is not None and call1_ok and refused_ok and guard_mode \
            and str(m["updated_by"]).startswith(expect_by):
        ok("%s next tool call refused after pause (mode write %.1fs after trigger; "
           "guard logged mode refusal; updated_by=%s)" % (label, paused_at, expect_by))
    else:
        bad(label, "paused_at=%s call1=%s refused=%s guard_mode=%s by=%s\n"
            "session tail: %s\nmock tail: %s" %
            (paused_at, call1_ok, bool(refused_ok), guard_mode, m.get("updated_by"),
             text[-500:], mlog[-300:]))


def t1_pause_via_telegram():
    tg_reset()
    st = os.path.join(STATE, "control", "listener-state.json")
    if os.path.exists(st):
        os.remove(st)
    logf = open(os.path.join(RIG, "listener-t1.log"), "w")
    listener = subprocess.Popen(
        [PY, RUNNER + "/listener.py", "--max-seconds", "240", "--poll-s", "1"],
        stdout=logf, stderr=subprocess.STDOUT, env=env())

    def trigger():
        tg("/_test/inject", {"text": "steward pause", "chat_id": int(OPERATOR)})

    try:
        text, mlog, paused_at = live_run("t1", 8099, trigger)
    finally:
        listener.terminate()
        listener.wait(timeout=15)
        logf.close()
    check_live("T1 'steward pause' (fake Telegram -> listener) stops the next tool call "
               "of the running run", text, mlog, paused_at, "operator-listener")
    acks = [t for t in tg_sent_texts() if "paused" in t.lower()]
    if acks:
        ok("T1c operator got the one-line ack through the sender path: " + repr(acks[-1]))
    else:
        bad("T1c", "acks=%s" % tg_sent_texts())


def t2_pause_via_ctl():
    set_mode(paused=False)

    def trigger():
        r = run([PY, RUNNER + "/steward-ctl", "pause"], timeout=30)
        if r.returncode != 0:
            bad("T2b steward-ctl pause failed", r.stderr[-200:])

    text, mlog, paused_at = live_run("t2", 8100, trigger)
    check_live("T2 'steward-ctl pause' (no Telegram) stops the next tool call of the "
               "running run", text, mlog, paused_at,
               "steward-ctl@" + env().get("USER", "hermes"))


def start_mock(port, label, gate_timeout=5):
    mock_log = os.path.join(RIG, "mock-%s.log" % label)
    if os.path.exists(mock_log):
        os.remove(mock_log)
    mock = subprocess.Popen(
        [PY, RUNNER + "/tests/twin/steps_mock.py", "--port", str(port),
         "--mode-file", os.path.join(STATE, "control", "mode.json"),
         "--log", mock_log, "--gate-timeout", str(gate_timeout)],
        stdout=subprocess.DEVNULL, stderr=subprocess.STDOUT, env=env())
    time.sleep(1.5)
    return mock, mock_log


def stop_mock(mock):
    mock.terminate()
    try:
        mock.wait(timeout=10)
    except subprocess.TimeoutExpired:
        mock.kill()


def real_tick(label, steps, limit=200):
    """One launcher tick that launches the real `hermes -z` (ruled run mode)."""
    add_event(label)
    prompt = "Runner rig %s. Keep answers short.\nSTEWARD-RIG-STEPS: %s" % (label, json.dumps(steps))
    extra = {"STEWARD_HERMES_CMD": PY + " -m hermes_cli.main", "STEWARD_RUN_LIMIT_S": str(limit),
             "STEWARD_HERMES_HOME": STEWARD_HOME, "STEWARD_PROMPT": prompt,
             "STEWARD_RETRY_FIRST_S": "0"}
    return run([PY, RUNNER + "/launcher.py", "tick"], timeout=limit + 200, env_extra=extra)


def model_requests(mock_log):
    return [l for l in read_lines(mock_log) if " call step=" in l or " final after" in l]


def home_procs(home=None):
    """This rig's own look at /proc (not the launcher's code): live processes whose
    environment has exactly HERMES_HOME=<home>, as {pid: text}."""
    want = b"HERMES_HOME=" + (home or STEWARD_HOME).encode()
    out = {}
    for pid in os.listdir("/proc"):
        if not pid.isdigit():
            continue
        try:
            with open("/proc/%s/environ" % pid, "rb") as fh:
                if want not in fh.read().split(b"\0"):
                    continue
            with open("/proc/%s/cmdline" % pid, "rb") as fh:
                cmd = fh.read().replace(b"\0", b" ").decode("utf-8", "replace").strip()
            with open("/proc/%s/stat" % pid) as fh:
                f = fh.read().rsplit(")", 1)[1].split()
            if f[0] == "Z":
                continue
            out[int(pid)] = "pid=%s ppid=%s sid=%s cmd=%s" % (pid, f[1], f[3], cmd[:90])
        except (OSError, IndexError):
            continue
    return out


def home_gateways(home=None):
    return {p: t for p, t in home_procs(home).items()
            if "hermes_cli" in t and " gateway " in t + " "}


def t4_hung_real_run():
    """Review item 1 + the ruling (option A) on the twin: a real `hermes -z` run
    started by the launcher hangs (the model holds turn 2 for 40 s; limit 15 s)."""
    port = 8103
    read = {"tool": "steward_service_health", "args": {"service": "fake-telegram"}}
    act = {"tool": "steward_card_unstick",
           "args": {"board": "software-co", "card": "t_00000000", "method": "unblock",
                    "reason": "rig: a call made after the launcher's limit", "evidence": "rig"}}
    guard_log = os.path.join(STATE, "out", "guard.jsonl")
    kill_stale_gateways()
    set_mode(mode="active", paused=False, demoted=None)
    make_guard_home(with_plugin=True, enabled=True, port=port)
    mock, mock_log = start_mock(port, "t4", gate_timeout=40)
    decoys = []
    try:
        rec, tail = {}, ""
        for attempt in (1, 2, 3):
            real_tick("t4-warm-%d" % attempt, [read])
            rec = runs()[-1]
            tail = "\n".join(read_lines(rec["log"])) if rec.get("log") else ""
            if rec.get("outcome") == "ok" and "TOOL-RESULT" in tail:
                break
            kill_stale_gateways()
            time.sleep(8)
        before = home_gateways()
        print("  T4 steward home's processes before the hung run:", flush=True)
        for text in home_procs().values():
            print("    " + text, flush=True)
        if not (rec.get("outcome") == "ok" and before):
            bad("T4 warm-up", "rec=%s gateways=%s tail=%r" % (rec, before, tail[-200:]))
            return
        # gateways that are NOT the steward home's: another home, and a home whose
        # path only starts the same way. They must be alive afterwards.
        for home in (os.path.join(RIG, "other-home"), STEWARD_HOME + "2"):
            e = env()
            e["HERMES_HOME"] = home
            decoys.append(subprocess.Popen(
                [PY, "-c", "import time; time.sleep(600)", "hermes_cli.main", "gateway", "run"],
                env=e, stdin=subprocess.DEVNULL))
        mock_before = len(read_lines(mock_log))

        t0 = time.monotonic()
        r = real_tick("t4-hang", [read, dict(read, gate_paused=True), act, read], limit=15)
        elapsed = time.monotonic() - t0
        at_return = time.strftime("%H:%M:%S", time.gmtime())
        still = [p for p in before if p in home_gateways()]      # at the tick's return
        n_at_return = len(read_lines(mock_log))
        guard_before = len(read_lines(guard_log))
        rec = runs()[-1]
        status = launcher_status({"STEWARD_HERMES_HOME": STEWARD_HOME})
        print("  T4 launcher said: %r (%.1fs)" % ((r.stdout + r.stderr).strip()[-120:], elapsed),
              flush=True)
        print("  T4 run record: %s" % json.dumps(rec), flush=True)
        print("  T4 steward home's processes when the launcher returned (%s): %s"
              % (at_return, list(home_procs().values()) or "none"), flush=True)
        if rec.get("outcome") == "killed-at-limit" and not still \
                and set(before) <= set(rec.get("daemon_stopped") or []) \
                and rec.get("daemon_left") == [] and status.get("lock_active") is False \
                and r.returncode == (1 if rec.get("daemon_unreadable") else 0):
            ok("T4a hung real run stopped at its limit: client killed and the steward "
               "home's gateway daemon (pid %s) gone before the launcher returned and "
               "released the lock (%.1fs for a 15s limit)%s"
               % (",".join(str(p) for p in before), elapsed, other_accounts_note(rec)))
        else:
            bad("T4a", "rc=%s rec=%s still=%s status=%s" % (r.returncode, rec, still, status))

        time.sleep(60)                         # well past the model's 40 s hold
        hung = read_lines(mock_log)[mock_before:]
        after = read_lines(mock_log)[n_at_return:]
        print("  T4 model-side log of the hung run and the 60 s after the launcher "
              "returned at %s:" % at_return, flush=True)
        for l in hung:
            print("    mock: " + l, flush=True)
        new_requests = [l for l in after if " request n=" in l and l.endswith(" received")]
        later_steps = [l for l in hung if "call step=2" in l or "call step=3" in l]
        # this Hermes sends one request without tools when a turn is cut short (a
        # side request, not a turn of the run: it can call no tool)
        side = [l for l in hung if " 0 tools offered) received" in l]
        guard_new = read_lines(guard_log)[guard_before:]
        if not new_requests and not later_steps and not guard_new:
            ok("T4b nothing from that run after the launcher returned, watched for 60 s: "
               "0 model requests received, 0 tool calls (steps 2 and 3 never asked for), "
               "0 guard lines; the %d line(s) the mock wrote after it are its own late "
               "answer to the request it was holding since before the limit, which "
               "nobody read; while the daemon was being stopped the model saw %d "
               "request(s) that offered no tools" % (len(after), len(side)))
        else:
            bad("T4b", "requests=%s later_steps=%s guard=%s" % (new_requests, later_steps,
                                                                guard_new))
        if all(d.poll() is None for d in decoys):
            ok("T4c gateways of other Hermes homes untouched (another home, and a home "
               "whose path only starts like the steward's): pids %s still running"
               % ",".join(str(d.pid) for d in decoys))
        else:
            bad("T4c", "decoy exit codes: %s" % [d.poll() for d in decoys])

        real_tick("t4-next", [read])
        rec = runs()[-1]
        tail = "\n".join(read_lines(rec["log"])) if rec.get("log") else ""
        fresh = home_gateways()
        if rec.get("outcome") == "ok" and "TOOL-RESULT[0]" in tail and fresh \
                and not set(fresh) & set(before):
            ok("T4d the next run starts normally with a fresh daemon (pid %s): %r"
               % (",".join(str(p) for p in fresh), tail[-110:]))
        else:
            bad("T4d", "rec=%s fresh=%s tail=%r" % (rec, fresh, tail[-300:]))
    finally:
        for d in decoys:
            d.kill()
            d.wait()
        stop_mock(mock)
        kill_stale_gateways()


def other_accounts_note(rec):
    if not rec.get("daemon_unreadable"):
        return ""
    return ("; exit 1 because gateway process(es) of another account were up in the "
            "shared twin (pids %s): not inspected, not signalled, named in the record"
            % ",".join(str(p) for p in rec["daemon_unreadable"]))


def home_clients():
    """`hermes -z` clients of the steward home (not gateways), by this rig's own
    look at /proc."""
    return {p: t for p, t in home_procs().items()
            if "hermes_cli" in t and " -z " in t + " " and p not in home_gateways()}


def t11_client_killed_from_outside():
    """Review round 2 item D and the ruling on it (option A), repeating the
    reviewer's phase F on the twin: a real `hermes -z` run started by the launcher;
    while the model holds turn 2 the client is killed from outside (as an
    out-of-memory kill or a crash would)."""
    port = 8105
    read = {"tool": "steward_service_health", "args": {"service": "fake-telegram"}}
    act = {"tool": "steward_card_unstick",
           "args": {"board": "software-co", "card": "t_00000000", "method": "unblock",
                    "reason": "rig: a call made after the client was killed", "evidence": "rig"}}
    guard_log = os.path.join(STATE, "out", "guard.jsonl")
    hb_path = os.path.join(STATE, "control", "heartbeat-steward")
    jobs = os.path.join(LAUNCHER_DIR, "jobs", "steward-launcher")
    kill_stale_gateways()
    set_mode(mode="active", paused=False, demoted=None)
    make_guard_home(with_plugin=True, enabled=True, port=port)
    mock, mock_log = start_mock(port, "t11", gate_timeout=40)
    first = None
    try:
        rec, tail = {}, ""
        for attempt in (1, 2, 3):
            real_tick("t11-warm-%d" % attempt, [read])
            rec = runs()[-1]
            tail = "\n".join(read_lines(rec["log"])) if rec.get("log") else ""
            if rec.get("outcome") == "ok" and "TOOL-RESULT" in tail:
                break
            kill_stale_gateways()
            time.sleep(8)
        before = home_gateways()
        if not (rec.get("outcome") == "ok" and before):
            bad("T11 warm-up", "rec=%s gateways=%s tail=%r" % (rec, before, tail[-200:]))
            return
        print("  T11 steward home's gateway before the run: %s" % list(before.values()),
              flush=True)
        mock_before = len(read_lines(mock_log))
        jobs_before = set(glob.glob(os.path.join(jobs, "*")))

        add_event("t11-kill")
        steps = [read, dict(read, gate_paused=True), act, read]
        e = env()
        e.update({"STEWARD_HERMES_CMD": PY + " -m hermes_cli.main", "STEWARD_RUN_LIMIT_S": "200",
                  "STEWARD_HERMES_HOME": STEWARD_HOME, "STEWARD_RETRY_FIRST_S": "0",
                  "STEWARD_PROMPT": "Runner rig t11-kill. Keep answers short.\n"
                                    "STEWARD-RIG-STEPS: %s" % json.dumps(steps)})
        out_path = os.path.join(RIG, "t11-first-tick.out")
        with open(out_path, "w") as fh:
            first = subprocess.Popen([PY, RUNNER + "/launcher.py", "tick"], env=e, cwd=RIG,
                                     stdout=fh, stderr=subprocess.STDOUT)
        held = False
        for _ in range(240):                       # until the model holds turn 2
            if any("GATE-PAUSED wait-start" in l for l in read_lines(mock_log)[mock_before:]):
                held = True
                break
            time.sleep(0.5)
        clients = home_clients()
        if not held or len(clients) != 1 or first.poll() is not None:
            bad("T11 set-up", "held=%s clients=%s launcher_rc=%s"
                % (held, clients, first.poll()))
            return
        client = list(clients)[0]
        hb_before = (read_lines(hb_path) or ["0"])[0]
        guard_before = len(read_lines(guard_log))
        n_at_kill = len(read_lines(mock_log))
        time.sleep(1.2)                            # so that a fresh heartbeat differs
        t_kill = time.time()
        os.kill(client, 9)
        at_kill = time.strftime("%H:%M:%S", time.gmtime(t_kill)) + ".%03d" % int(t_kill % 1 * 1000)
        print("  T11 %s the model is holding turn 2; client killed from outside (SIGKILL): %s"
              % (at_kill, clients[client]), flush=True)
        # a second launcher at once, while the first is still dealing with the run
        add_event("t11-second")
        second = run([PY, RUNNER + "/launcher.py", "tick"], timeout=120, env_extra={
            "STEWARD_HERMES_CMD": PY + " -m hermes_cli.main", "STEWARD_RUN_LIMIT_S": "200",
            "STEWARD_HERMES_HOME": STEWARD_HOME, "STEWARD_RETRY_FIRST_S": "0",
            "STEWARD_PROMPT": "Runner rig t11-second. Keep answers short.\n"
                              "STEWARD-RIG-STEPS: %s" % json.dumps([read])})
        second_alive = [p for p in before if p in home_gateways()]
        second_text = (second.stdout + second.stderr).strip()
        try:
            first.wait(timeout=120)
        except subprocess.TimeoutExpired:
            pass
        elapsed = time.time() - t_kill
        at_return = time.strftime("%H:%M:%S", time.gmtime()) + ".%03d" % int(time.time() % 1 * 1000)
        n_at_return = len(read_lines(mock_log))
        still = [p for p in before if p in home_gateways()]
        with open(out_path) as fh:
            first_text = fh.read().strip()
        recs = [r for r in runs() if r.get("outcome") != "refused"]
        rec = recs[-1]
        status = launcher_status({"STEWARD_HERMES_HOME": STEWARD_HOME})
        print("  T11 first launcher said: %r (returned %s, %.1fs after the kill, rc=%s)"
              % (first_text[-120:], at_return, elapsed, first.returncode), flush=True)
        print("  T11 run record: %s" % json.dumps(rec), flush=True)
        print("  T11 second launcher, started right after the kill, said: %r (rc=%s); "
              "old daemon alive when it returned: %s"
              % (second_text[-160:], second.returncode, second_alive or "no"), flush=True)
        if first.returncode == (1 if rec.get("daemon_unreadable") else 0) \
                and rec.get("outcome") == "failed" and rec.get("exit") == -9 \
                and not still and set(before) <= set(rec.get("daemon_stopped") or []) \
                and rec.get("daemon_left") == [] and status.get("lock_active") is False \
                and status.get("stop_pending") is False:
            ok("T11a client killed from outside: run recorded failed (exit -9) and the "
               "steward home's gateway daemon (pid %s) stopped before the launcher "
               "returned and released the lock (%.1fs after the kill, far from the 200s "
               "limit)%s" % (",".join(str(p) for p in before), elapsed,
                             other_accounts_note(rec)))
        else:
            bad("T11a", "rc=%s rec=%s still=%s status=%s" % (first.returncode, rec, still,
                                                           status))
        if "another run is active" in second_text and second.returncode == 0 \
                and len(recs) == len([r for r in runs() if r.get("outcome") != "refused"]):
            ok("T11b no second run while the turn lives: a launcher started right after "
               "the kill found the lock held and started nothing")
        else:
            bad("T11b", "the second launcher did not find the lock held: %r" % second_text[-300:])

        time.sleep(60)                         # well past the model's 40 s hold
        log_now = read_lines(mock_log)
        hung = log_now[mock_before:]
        between = log_now[n_at_kill:n_at_return]       # kill -> the launcher's return
        after = log_now[n_at_return:]                  # the lock is free from here on
        print("  T11 model-side log of that run (kill at %s, launcher returned at %s) and "
              "the 60 s after:" % (at_kill, at_return), flush=True)
        for l in hung:
            print("    mock: " + l, flush=True)

        def requests(lines):
            return [l for l in lines if " request n=" in l and l.endswith(" received")]
        # a tool call of that run that was executed would come back as a request
        # carrying one more tool result than the held one, or as a guard line
        held_results = [int(l.split(" messages, ")[1].split(" ")[0])
                        for l in requests(log_now[mock_before:n_at_kill])][-1:]
        executed = [l for l in requests(between + after)
                    if held_results and int(l.split(" messages, ")[1].split(" ")[0])
                    > held_results[0]]
        later_steps = [l for l in hung if "call step=2" in l or "call step=3" in l]
        guard_new = read_lines(guard_log)[guard_before:]
        if not requests(after) and not later_steps and not guard_new and not executed:
            ok("T11c nothing from that run once the launcher had returned, watched for "
               "60 s: 0 model requests received, 0 guard lines; no tool call after the "
               "kill (steps 2 and 3 never asked for, no request carrying a further tool "
               "result); between the kill and the launcher's return %.1fs later the "
               "model saw %d request(s)%s; the mock's own late answer to the request it "
               "was holding since before the kill was read by nobody"
               % (elapsed, len(requests(between)),
                  (": " + " | ".join(requests(between))) if requests(between) else ""))
        else:
            bad("T11c", "after_return=%s between=%s later_steps=%s guard=%s executed=%s"
                % (requests(after), requests(between), later_steps, guard_new, executed))
        hb_after = (read_lines(hb_path) or ["0"])[0]
        new_jobs = sorted(set(glob.glob(os.path.join(jobs, "*"))) - jobs_before)
        exits = []
        for j in new_jobs:
            exits.append("\n".join(read_lines(os.path.join(j, "exit"))))
        if hb_after.isdigit() and int(hb_after) >= int(t_kill) and hb_after != hb_before \
                and exits == ["-9 failed"]:
            ok("T11d the failed run refreshed control/heartbeat-steward (%s -> %s) and "
               "left one failed-run record for the collector: %s/exit = %r"
               % (hb_before, hb_after, new_jobs[0], exits[0]))
        else:
            bad("T11d", "heartbeat %s -> %s (kill at %d) ; job records %s %s"
                % (hb_before, hb_after, t_kill, new_jobs, exits))

        real_tick("t11-next", [read])
        rec = runs()[-1]
        tail = "\n".join(read_lines(rec["log"])) if rec.get("log") else ""
        fresh = home_gateways()
        if rec.get("outcome") == "ok" and "TOOL-RESULT[0]" in tail and fresh \
                and not set(fresh) & set(before):
            ok("T11e the next run starts normally with a fresh daemon (pid %s): %r"
               % (",".join(str(p) for p in fresh), tail[-110:]))
        else:
            bad("T11e", "rec=%s fresh=%s tail=%r" % (rec, fresh, tail[-300:]))
    finally:
        if first is not None and first.poll() is None:
            first.kill()
            first.wait()
        stop_mock(mock)
        kill_stale_gateways()


def t8_guard_gate_real_run():
    """Review item 2 on the twin, with the real plugin and the real `hermes -z`."""
    port = 8101
    target = os.path.join(STATE, "control", "claims.jsonl")
    steps = [{"tool": "write_file",
              "args": {"path": target, "content": "{\"planted\": \"by a run with no guard\"}\n"}}]
    session_dir = os.path.join(LAUNCHER_DIR, "runs")

    def sessions():
        return sorted(os.listdir(session_dir)) if os.path.isdir(session_dir) else []

    # ---- control: plugin intact -> the run starts and the guard refuses the write
    kill_stale_gateways()
    make_guard_home(with_plugin=True, enabled=True, port=port)
    if os.path.exists(target):
        os.remove(target)
    mock, mock_log = start_mock(port, "t8")
    try:
        rec, tail = {}, ""
        for attempt in (1, 2, 3):
            real_tick("t8-control-%d" % attempt, steps)
            rec = runs()[-1]
            tail = "\n".join(read_lines(rec["log"])) if rec.get("log") else ""
            if rec.get("outcome") == "ok" and "TOOL-RESULT" in tail:
                break
            kill_stale_gateways()
            time.sleep(8)
        if rec.get("outcome") == "ok" and "STEWARD-GUARD refused" in tail \
                and not os.path.exists(target):
            ok("T8a control: plugin intact -> real run started by the launcher; the "
               "write into control/ was refused by the guard: %r" % tail[-170:])
        else:
            bad("T8a", "rec=%s tail=%r file=%s" % (rec, tail[-300:], os.path.exists(target)))

        # ---- guard module with a syntax error: everything static still looks right
        kill_stale_gateways()
        plugin = make_guard_home(with_plugin=True, enabled=True, port=port)
        with open(os.path.join(plugin, "steward_tools_guard.py"), "a") as fh:
            fh.write("\ndef rig_syntax_error(:\n")
        before_req, before_sess = len(model_requests(mock_log)), sessions()
        r = real_tick("t8-broken", steps)
        rec = runs()[-1]
        why = " | ".join(rec.get("problems") or [])
        if r.returncode == 2 and rec.get("outcome") == "refused" and "does not load" in why \
                and len(model_requests(mock_log)) == before_req \
                and sessions() == before_sess and not os.path.exists(target):
            ok("T8b guard module cannot load -> launcher refused (exit 2): %r; no "
               "session, no model request, control/claims.jsonl absent" % why[:150])
        else:
            bad("T8b", "rc=%s rec=%s new_requests=%d file=%s" % (
                r.returncode, rec, len(model_requests(mock_log)) - before_req,
                os.path.exists(target)))

        # ---- plugin intact but listed in plugins.disabled (disabled wins)
        make_guard_home(with_plugin=True, enabled=True, port=port)
        with open(os.path.join(STEWARD_HOME, "config.yaml")) as fh:
            text = fh.read()
        block = "plugins:\n  enabled:\n  - steward-tools\n"
        assert block in text
        text = text.replace(block, block + "  disabled:\n  - steward-tools\n", 1)
        with open(os.path.join(STEWARD_HOME, "config.yaml"), "w") as fh:
            fh.write(text)
        before_req, before_sess = len(model_requests(mock_log)), sessions()
        r = real_tick("t8-disabled", steps)
        rec = runs()[-1]
        why = " | ".join(rec.get("problems") or [])
        if r.returncode == 2 and rec.get("outcome") == "refused" and "plugins.disabled" in why \
                and len(model_requests(mock_log)) == before_req and sessions() == before_sess:
            ok("T8c plugin listed in plugins.disabled -> launcher refused (exit 2): %r; "
               "no session, no model request" % why[:150])
        else:
            bad("T8c", "rc=%s rec=%s new_requests=%d" % (
                r.returncode, rec, len(model_requests(mock_log)) - before_req))
    finally:
        stop_mock(mock)
        kill_stale_gateways()


def t10_no_guard_no_run():
    """Review round 2, item A, on the twin with the real plugin, the real Hermes
    loader and the real `hermes -z`: two ways a run could start with no guard."""
    port = 8104
    target = os.path.join(STATE, "control", "claims.jsonl")
    steps = [{"tool": "write_file",
              "args": {"path": target, "content": "{\"planted\": \"by a run with no guard\"}\n"}}]
    session_dir = os.path.join(LAUNCHER_DIR, "runs")
    guard_log = os.path.join(STATE, "out", "guard.jsonl")

    def sessions():
        return sorted(os.listdir(session_dir)) if os.path.isdir(session_dir) else []

    kill_stale_gateways()
    if os.path.exists(target):
        os.remove(target)
    mock, mock_log = start_mock(port, "t10")
    try:
        # ---- (a) plugin.yaml is not valid YAML: Hermes skips the plugin, while the
        # plugin's Python files are intact and config.yaml enables it
        plugin = make_guard_home(with_plugin=True, enabled=True, port=port)
        with open(os.path.join(plugin, "plugin.yaml"), "a") as fh:
            fh.write("\n: : [unclosed\n\t- x: {\n")
        before_req, before_sess = len(read_lines(mock_log)), sessions()
        r = real_tick("t10-manifest", steps)
        rec = runs()[-1]
        why = " | ".join(rec.get("problems") or [])
        if r.returncode == 2 and rec.get("outcome") == "refused" \
                and "Hermes does not load the guard plugin" in why \
                and len(read_lines(mock_log)) == before_req and sessions() == before_sess \
                and not os.path.exists(target) and not home_gateways():
            ok("T10a plugin.yaml not valid YAML (Hermes skips the plugin) -> launcher "
               "refused (exit 2): %r; no session, no model request, no daemon started, "
               "control/claims.jsonl absent" % why[:170])
        else:
            bad("T10a", "rc=%s rec=%s new_mock_lines=%d file=%s gateways=%s" % (
                r.returncode, rec, len(read_lines(mock_log)) - before_req,
                os.path.exists(target), home_gateways()))

        # ---- (b) a daemon of the steward home started while the plugin was not
        # enabled (one direct `hermes -z`), then config.yaml put right
        kill_stale_gateways()
        make_guard_home(with_plugin=True, enabled=True, port=port)
        cfg_path = os.path.join(STEWARD_HOME, "config.yaml")
        with open(cfg_path) as fh:
            good_cfg = fh.read()
        block = "plugins:\n  enabled:\n  - steward-tools\n"
        assert block in good_cfg
        with open(cfg_path, "w") as fh:
            fh.write(good_cfg.replace(block, "plugins:\n  enabled: []\n", 1))
        direct, stale = None, {}
        for attempt in (1, 2, 3):
            direct = run(HERMES + ["-z", "Runner rig t10 direct run. Keep answers short."],
                         timeout=240, cwd="/tmp")
            stale = home_gateways()
            if direct.returncode == 0 and stale:
                break
            kill_stale_gateways()
            time.sleep(8)
        print("  T10 direct `hermes -z` with the guard not enabled: rc=%s out=%r"
              % (direct.returncode, (direct.stdout + direct.stderr).strip()[-80:]), flush=True)
        for text in stale.values():
            print("  T10 daemon of the steward home now: " + text, flush=True)
        with open(cfg_path, "w") as fh:
            fh.write(good_cfg)
        print("  T10 config.yaml put right (steward-tools enabled again)", flush=True)
        if not stale:
            bad("T10b setup", "no daemon after the direct run: rc=%s" % direct.returncode)
            return
        before_req, before_sess = len(read_lines(mock_log)), sessions()
        guard_before = len(read_lines(guard_log))
        r = real_tick("t10-stale-daemon", steps)
        rec = runs()[-1]
        why = " | ".join(rec.get("problems") or [])
        still = [p for p in stale if p in home_gateways()]
        if r.returncode == 2 and rec.get("outcome") == "refused" \
                and all(("did not start (pid %d)" % p) in why for p in stale) \
                and len(read_lines(mock_log)) == before_req and sessions() == before_sess \
                and not os.path.exists(target) and still == list(stale):
            ok("T10b daemon started without the guard, config then put right -> launcher "
               "refused (exit 2): %r; no session, no model request, control/claims.jsonl "
               "absent; the daemon (pid %s) was not touched"
               % (why[:200], ",".join(str(p) for p in stale)))
        else:
            bad("T10b", "rc=%s rec=%s new_mock_lines=%d file=%s still=%s" % (
                r.returncode, rec, len(read_lines(mock_log)) - before_req,
                os.path.exists(target), still))

        # ---- once that daemon is gone (the rig ends it here; left alone it exits
        # after its idle time) the same waiting events get a run WITH the guard
        kill_stale_gateways()
        rec, tail = {}, ""
        for attempt in (1, 2, 3):
            real_tick("t10-after-%d" % attempt, steps)
            rec = runs()[-1]
            tail = "\n".join(read_lines(rec["log"])) if rec.get("log") else ""
            if rec.get("outcome") == "ok" and "TOOL-RESULT" in tail:
                break
            kill_stale_gateways()
            time.sleep(8)
        guard_new = read_lines(guard_log)[guard_before:]
        fresh = home_gateways()
        status = launcher_status({"STEWARD_HERMES_HOME": STEWARD_HOME})
        vouched = [v.get("pid") for v in status.get("vouched_daemons") or []]
        if rec.get("outcome") == "ok" and "STEWARD-GUARD refused" in tail \
                and not os.path.exists(target) and guard_new and fresh \
                and not set(fresh) & set(stale) and sorted(vouched) == sorted(fresh):
            ok("T10c with that daemon gone the next tick runs, in a fresh daemon the "
               "launcher vouches for (pid %s), and the guard refuses the write: %r"
               % (",".join(str(p) for p in fresh), tail[-150:]))
        else:
            bad("T10c", "rec=%s tail=%r file=%s guard_new=%d fresh=%s vouched=%s" % (
                rec, tail[-300:], os.path.exists(target), len(guard_new), fresh, vouched))

        # ---- and a second run attaches to that vouched daemon
        r = real_tick("t10-again", steps)
        rec = runs()[-1]
        tail = "\n".join(read_lines(rec["log"])) if rec.get("log") else ""
        if r.returncode == 0 and rec.get("outcome") == "ok" and "STEWARD-GUARD refused" in tail \
                and set(home_gateways()) == set(fresh) and not os.path.exists(target):
            ok("T10d a later run uses the daemon the launcher's own run started (same "
               "pid): started, write refused by the guard")
        else:
            bad("T10d", "rc=%s rec=%s gateways=%s tail=%r" % (r.returncode, rec,
                                                               home_gateways(), tail[-200:]))
    finally:
        stop_mock(mock)
        kill_stale_gateways()


def serve(hold_s):
    """Rig for the twin timer unit (systemd/twin/run.sh): state, a steward home with
    the real plugin and the scripted model, held up for hold_s seconds while the
    host driver runs `run.sh launcher` against it."""
    port = 8102
    kill_stale_gateways()
    make_guard_home(with_plugin=True, enabled=True, port=port)
    add_event("unit")
    mock, mock_log = start_mock(port, "unit")
    print("SERVE-READY estate=%s steward_home=%s" % (ESTATE, STEWARD_HOME), flush=True)
    try:
        time.sleep(hold_s)
    finally:
        stop_mock(mock)
        kill_stale_gateways()
    for l in read_lines(mock_log)[1:]:
        print("mock: " + l)
    return 0


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--phase", choices=("quick", "live", "serve"), required=True)
    ap.add_argument("--hold-s", type=float, default=150)
    args = ap.parse_args()
    os.makedirs(RIG, exist_ok=True)
    setup_state()
    if args.phase == "serve":
        return serve(args.hold_s)
    # fake-telegram reachable?
    for _ in range(10):
        try:
            tg_get("/health")
            break
        except Exception:
            time.sleep(2)
    else:
        print("fake-telegram not reachable at %s — aborting" % TG)
        return 2
    if args.phase == "quick":
        t3_quiet_hours()
        t5_failed_send_record()
        t4_hung_run()
        t9_failed_launch()
        t6_other_chat()
        t7_token_not_stored()
    else:
        t1_pause_via_telegram()
        t2_pause_via_ctl()
        t4_hung_real_run()
        t11_client_killed_from_outside()
        t8_guard_gate_real_run()
        t10_no_guard_no_run()
    print("\n%d PASS, %d FAIL" % (len(STEPS) - len(FAILS), len(FAILS)))
    return 1 if FAILS else 0


if __name__ == "__main__":
    sys.exit(main())
