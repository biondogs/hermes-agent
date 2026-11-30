#!/usr/bin/env python3
"""Rehearse INSTALL-LIVE-SHADOW end to end INSIDE the estate twin (card
t_e9fd0702). Run as root in hermes-estate-twin (run_twin_tests.sh stages the
tree at /opt/qa-asm/src and the package at /opt/lsp/pkg first):

    python3 /opt/qa-asm/src/qa/assembly/rehearse_runbook.py

Legs (each prints a RESULT line):
  R1 the runbook from a seed-state estate: pre-checks, staged install to
     /opt/estate-steward (unit files sed-mapped, live->twin paths), parts
     verify, then the mode write with the INSTALLED steward-mode-write under
     the collector's mode lock, then start the units (ticker stand-in).
  R2 planted transient-blocked card + planted idle running card (REAL 20
     minute mark): each must produce an out/shadow.jsonl would-do line; the
     board must be unchanged for both cards (status, assignee, runs, events,
     comments); no out/receipts.jsonl; the digest lists both would-do lines
     under its shadow banner and the sender delivers it to the fake Telegram.
  R3 steward-ctl pause stops the next tool call, resume restores it.
  R4 ROLLBACK: mode.json back byte-exact to the seed bytes, units stopped,
     steward-ctl link removed, dead-man bytes restored — and the listener
     ticker (never touched) still alive.

Stand-ins (stated, as in every estate-steward twin leg): the systemd timers
are ticker.py loops that EXEC THE PARSED UNIT FILES (ExecStart/User/
EnvironmentFile read from the installed units — the unit text is the contract
under test, the missing init is not); the model is the twin's scripted mock
(STEWARD-RIG-STEPS); the bot is fake Telegram; the token is fake; the estate
account is `hermes` (live `arch`); traversal step B4 is not rehearsed (the
twin has no estate wall; the live pre-check P7/B4 covers it).
"""
import glob
import json
import os
import re
import shutil
import subprocess
import sys
import time

sys.path.insert(0, "/opt/qa-asm/src/qa/assembly")
from asm_lib import *   # noqa: F401,F403  (Rig, say, record, spawn, utc, jl, read_lines, PY, RESULTS...)

PKG = "/opt/lsp/pkg"                       # ci/estate-steward/live-shadow (byte copy)
SRC = "/opt/qa-asm/src"                    # asm_lib's default staging root
# Same env the QA assembly passes into the twin container's build (`-e
# XDG_CACHE_HOME=/tmp/qa-xdg-cache -e XDG_CONFIG_HOME=/tmp/qa-xdg-config -e
# XDG_DATA_HOME=/tmp/qa-xdg-data -e PYTHONPATH=/opt/twin/hermes-agent`): it
# keeps the plugin build inside the container's /tmp layout. The twin has no
# PID 1 and no user systemd daemon, so the rig keeps its tickers instead of
# real daemons; XDG_RUNTIME_DIR is set to the container's real runtime dir.
os.environ.setdefault("XDG_CACHE_HOME", "/tmp/qa-xdg-cache")
os.environ.setdefault("XDG_CONFIG_HOME", "/tmp/qa-xdg-config")
os.environ.setdefault("XDG_DATA_HOME", "/tmp/qa-xdg-data")
os.environ.setdefault("XDG_RUNTIME_DIR", "/run/user/0")
os.environ.setdefault("PYTHONPATH", "/opt/twin/hermes-agent")
ETC = "/tmp/lsp/etc-estate"
UNITS = "/tmp/lsp/etc-systemd"
SCRIPTS = "/tmp/lsp/scripts"
OPT = "/opt/estate-steward"
SEED_LINE = ('{"mode": "propose-only", "shadow": true, "paused": false, "demoted": null, '
             '"updated_by": "go-live", "updated_at": "2026-11-28T18:58:39Z"}\n')
DEADMAN_BASE_SHA = "2d6f917e94b58774f041a6d1c65027955e018c503946a25ca7cdbb448c14df32"
DEADMAN_DELIV_SHA = "8e292d2a2ac988311e029dce3212431688410120ce5a5255a0a1d0e85c702f94"

R = Rig("lsp", 18501, 18601)


def sha(path):
    import hashlib
    return hashlib.sha256(open(path, "rb").read()).hexdigest()


def sed_map(text, r):
    # live -> twin mapping, longest target first (paths nest)
    pairs = [("/home/arch/.hermes/steward/runtime.env", R.st + "/runtime.env"),
             ("/home/arch/.local/bin/hermes", "/usr/bin/python3 -m hermes_cli.main"),
             ("/home/hermes-steward/.hermes", R.shome),
             ("/home/arch/.hermes", R.estate),
             ("/etc/estate-steward", ETC),
             ("User=arch", "User=hermes")]
    for a, b in pairs:
        text = text.replace(a, b)
    return text


def install_tree(src_rel, dst, mode="644"):
    sh(["rm", "-rf", dst])
    sh(["mkdir", "-p", dst])
    for root, dirs, files in os.walk(os.path.join(PKG, src_rel)):
        dirs[:] = [d for d in dirs if d != "__pycache__"]
        for f in files:
            if f.endswith(".pyc"):
                continue
            p = os.path.join(root, f)
            rel = os.path.relpath(p, os.path.join(PKG, src_rel))
            d = os.path.join(dst, os.path.dirname(rel))
            os.makedirs(d, exist_ok=True)
            text = sed_map(open(p).read(), R)
            with open(os.path.join(dst, rel), "w") as fh:
                fh.write(text)
            os.chmod(os.path.join(dst, rel), 0o755 if (f == "steward-ctl" or mode == "755") else 0o644)


def parse_unit(path, r):
    """ExecStart + User + EnvironmentFile from an installed unit file."""
    env = {}
    user, execv = None, None
    for line in open(path):
        line = line.strip()
        if line.startswith("User="):
            user = line.split("=", 1)[1]
        elif line.startswith("EnvironmentFile="):
            f = line.split("=", 1)[1].lstrip("-")
            for l in open(f):
                l = l.strip()
                if l and not l.startswith("#"):
                    k, _, v = l.partition("=")
                    env[k] = v
        elif line.startswith("ExecStart="):
            execv = line.split("=", 1)[1].split()
    assert user and execv, path
    return user, execv, env


def start_unit_tickers(r, every=60):
    procs = {}
    for name in ("launcher", "collector", "sender"):
        user, execv, env = parse_unit(os.path.join(UNITS, "estate-steward-%s.service" % name), r)
        if name == "launcher":
            env["STEWARD_PROMPT"] = steps_prompt(STEPS, "Steward shadow sweep.")
        env.setdefault("PATH", "/usr/local/bin:/usr/bin:/bin")
        procs[name] = spawn([PY, SRC + "/qa/assembly/ticker.py", "--every", str(every), "--timeout", "7200",
                             "--log", r.logs + "/%s-unit-ticker.log" % name, "--"] + execv,
                            user, env, r.logs + "/%s-unit-ticker.out" % name)
    return procs


def snapshot(r, board, card):
    """Logical board state of one card: status, assignee, runs, events, comments."""
    p = r.kanban("show", card, "--json", board=board)
    d = json.loads(p.stdout)
    t = d.get("task", d)
    return {"status": t.get("status"), "assignee": t.get("assignee"),
            "runs": d.get("runs"), "events": [e.get("kind") for e in d.get("events") or []],
            "comments": len(d.get("comments") or [])}


def shadow(r):
    return jl(R.out + "/shadow.jsonl")


def digest_text(r):
    files = sorted(glob.glob(R.out + "/notify/digest-*.json"))
    if not files:
        return None
    obj = json.load(open(files[-1]))
    return json.dumps(obj)


STEPS = []          # filled in R2 with the planted card ids


def r1_install_and_mode_write():
    say("=== R1: seed-state estate, runbook install, parts verify, mode write")
    R.build()
    # seed state: the live go-live seed line, byte as the pre-check records it
    # (live 2026-11-30: 138 bytes, sha256 fd024c64809bbb00f8a5214e0caa8ad2c18bdbbda0b49433d21f4a5428ff05f8)
    with open(R.control + "/mode.json", "w") as fh:
        fh.write(SEED_LINE)
    sh(["chown", "hermes:estate", R.control + "/mode.json"])
    sh(["chmod", "640", R.control + "/mode.json"])
    # runtime.env replica (fake token — the package never carries a value)
    write_as(R.st + "/runtime.env",
             "HERMES_KANBAN_HOME=%s\nSTEWARD_OPERATOR_CHAT_ID=%s\nSTEWARD_BOT_TOKEN=faketoken-lsp-not-a-secret\n"
             "STEWARD_TG_API=http://127.0.0.1:%d\n" % (R.estate, OPERATOR, R.tg_port),
             user="root", mode=0o640, group="hermes")
    record("R1a seed state (seed line byte-written, estate fresh)",
           open(R.control + "/mode.json").read() == SEED_LINE,
           "mode.json == the go-live seed bytes; estate %s, steward home %s" % (R.estate, R.shome))

    # --- pre-checks (P1..P7 twins): pins, listener, share probe
    live_sha = {"runner/launcher.py": "1a0b7a1942d4bb720e9bd8a48655904ad43c64b9ac9de5e6e79ea76b1b214712",
                "runner/runner_common.py": "0a36fb286851f2933c89fc847c809f3ae45d13217b5bc8d99a2740b6ff4b53ea",
                "runner/sender.py": "7bdd1023c1190ce4bb0a4610c9681c69768bc9720e9eca86160c5773d7d49cce"}
    bad = [k for k, v in live_sha.items() if sha(os.path.join(PKG, "stage", k)) != v]
    p = sh(["sha256sum", "-c", "../SHA256SUMS"], cwd=os.path.join(PKG, "stage"))
    ok_p = not bad and p.returncode == 0
    probe = sh([PY, "-B", "-c",
                "import os; os.umask(0o002); import sqlite3, json;"
                "p=os.environ['E']+'/kanban/boards/software-co/kanban.db';"
                "print(sqlite3.connect('file:'+p+'?mode=ro', uri=True).execute('select count(*) from tasks').fetchone())"],
               user="hermes-steward", env={"E": R.estate, "HERMES_KANBAN_HOME": R.estate})
    record("R1b pre-checks: pinned bytes + SHA256SUMS + steward DB read", ok_p and probe.returncode == 0,
           "pins bad=%s; sha256sum -c rc=%s; hermes-steward board DB read rc=%s out=%s"
           % (bad, p.returncode, probe.returncode, (probe.stdout or probe.stderr).strip()[:120]))

    # --- B1..B4 staged install
    sh(["mkdir", "-p", OPT, ETC, UNITS, SCRIPTS])
    install_tree("stage/runner", OPT + "/runner")
    sh(["chmod", "755", OPT + "/runner/steward-ctl"])
    install_tree("stage/collector", OPT + "/collector")
    install_tree("stage/digest", OPT + "/digest")
    install_tree("stage/mode", OPT + "/live-shadow")
    install_tree("stage/units", UNITS)
    install_tree("stage/env", ETC)
    # the live.env in the twin also needs the PYTHONPATH the container's hermes needs
    with open(ETC + "/live.env", "a") as fh:
        fh.write("PYTHONPATH=/opt/twin/hermes-agent\n")
    ctl = sed_map(open(os.path.join(PKG, "stage/bin/steward-ctl")).read(), R).replace("/usr/bin/python3", PY)
    with open("/usr/local/bin/steward-ctl", "w") as fh:
        fh.write(ctl)
    os.chmod("/usr/local/bin/steward-ctl", 0o755)
    # B4 twins: heartbeat file + hjobs link (traversal step N/A on the twin)
    if not os.path.exists(R.control + "/heartbeat-steward"):
        write_as(R.control + "/heartbeat-steward", "%d\n" % int(time.time()), mode=0o664)
    os.makedirs(R.estate + "/hjobs", exist_ok=True)
    sh(["ln", "-sfn", R.shome + "/launcher/jobs/steward-launcher", R.estate + "/hjobs/steward-launcher"])
    ok_b = all(os.path.exists(x) for x in (OPT + "/runner/launcher.py", OPT + "/runner/runner.json",
                                           OPT + "/collector/steward_collector/runner.py",
                                           OPT + "/digest/digest.py", OPT + "/live-shadow/steward-mode-write.py",
                                           "/usr/local/bin/steward-ctl", ETC + "/live.env",
                                           UNITS + "/estate-steward-launcher.service"))
    record("R1c B1-B4 staged install (/opt/estate-steward, units, env, ctl, heartbeat, hjobs link)", ok_b,
           "installed tree under %s; units under %s (User=arch->hermes sed-mapped)" % (OPT, UNITS))

    # --- B5 outside check: baseline -> diff -> delivered sha, wiring, dry-run
    shutil.copyfile(PKG + "/tests/fixtures/gateway-deadman.live.py", SCRIPTS + "/gateway-deadman.py")
    p = sh(["patch", SCRIPTS + "/gateway-deadman.py", PKG + "/stage/outside-check/gateway-deadman.diff"])
    cfg = sed_map(open(PKG + "/stage/outside-check/outside-check.json").read(), R)
    with open(SCRIPTS + "/outside-check.json", "w") as fh:
        fh.write(cfg)
    dry = sh([PY, "-B", SCRIPTS + "/gateway-deadman.py", "--dry-run"], user="hermes")
    ok_b5 = (sha(SCRIPTS + "/gateway-deadman.py") == DEADMAN_DELIV_SHA)
    record("R1d B5 outside check: diff applies to the measured baseline, result == delivered bytes",
           ok_b5, "base %s -> delivered %s (want %s); dry-run rc=%s tail=%s"
           % (DEADMAN_BASE_SHA[:8], sha(SCRIPTS + "/gateway-deadman.py")[:8], DEADMAN_DELIV_SHA[:8],
              dry.returncode, (dry.stdout + dry.stderr).strip().splitlines()[-1][:150] if (dry.stdout or dry.stderr) else ""))

    # --- B6 parts verify (all reads)
    imps = sh([PY, "-B", "-c", "import sys; sys.path[:0]=[%r,%r,%r]; import launcher, sender, runner_common, collector, digest"
               % (OPT + "/runner", OPT + "/collector", OPT + "/digest")])
    cl = sh([PY, "-B", OPT + "/collector/collector.py", "list"], user="hermes",
            env=dict(R.henv(), STEWARD_KANBAN_CMD=PY + " -m hermes_cli.main",
                     STEWARD_COLLECTOR_CONFIG=OPT + "/collector/collector.json",
                     PYTHONPATH="/opt/twin/hermes-agent"))
    dg = sh([PY, "-B", OPT + "/digest/digest.py", "text"], user="hermes",
            env=dict(R.henv(), PYTHONPATH="/opt/twin/hermes-agent"))
    ct = sh(["steward-ctl", "status"], env={"HERMES_KANBAN_HOME": R.estate})
    ok_b6 = imps.returncode == 0 and cl.returncode == 0 and dg.returncode == 0 and ct.returncode == 0
    record("R1e B6 parts verify: imports, collector list, digest text, steward-ctl status (seed state)",
           ok_b6, "import rc=%s; collector list rc=%s (%d checks); digest text rc=%s (%d chars); ctl rc=%s"
           % (imps.returncode, cl.returncode, len(cl.stdout.split()), dg.returncode, len(dg.stdout), ct.returncode))

    # --- (c) mode write with the INSTALLED script, as the collector account
    backup = R.st + "/mode.json.pre-m1a"
    mw = sh([PY, "-B", OPT + "/live-shadow/steward-mode-write.py", "live-shadow", "--backup-out", backup],
            user="hermes", env=dict(R.henv(), STEWARD_RUNNER_DIR=OPT + "/runner"))
    now = open(R.control + "/mode.json").read()
    try:
        m = json.loads(now)
    except ValueError:
        m = {}
    ok_mw = (mw.returncode == 0 and m.get("mode") == "active" and m.get("shadow") is True
             and m.get("paused") is False and m.get("demoted") is None
             and m.get("updated_by") == "m1a-live-shadow"
             and open(backup).read() == SEED_LINE
             and os.path.exists(R.control + "/mode.json.lock"))
    record("R1f mode write (installed script, collector account, under the mode lock)", ok_mw,
           "rc=%s now=%s; backup==seed bytes: %s; lock file used: %s"
           % (mw.returncode, now.strip()[:150], open(backup).read() == SEED_LINE,
              os.path.exists(R.control + "/mode.json.lock")))

    # --- (d) start: unit files drive the tickers. The LISTENER started before
    # the install (it stands for the already-live unit; this package never
    # touches it — same bytes, separate path, never restarted below).
    R.start_tg()
    R.start_mock()
    R.procs["listener"] = spawn([PY, "/tmp/lsp/installed/listener.py", "--max-seconds", "5400", "--poll-s", "1"],
                                "hermes", R.runner_env(), R.logs + "/listener.log")
    time.sleep(2)
    global STEPS
    R.procs.update(start_unit_tickers(R, every=60))
    record("R1d/d units started from their parsed unit files (launcher/collector/sender tickers; listener pre-existing)",
           all(n in R.procs for n in ("launcher", "collector", "sender", "listener")),
           "stand-in: ticker loops execute the unit ExecStart as the unit User with the unit EnvironmentFile")
    time.sleep(70)
    runs = jl(R.shome + "/launcher/launcher-runs.jsonl")
    hb_col = int(time.time()) - int(open(R.control + "/heartbeat-collector").read().strip())
    hb_stw_age = None
    try:
        hb_stw_age = int(time.time()) - int(open(R.control + "/heartbeat-steward").read().strip())
    except (OSError, ValueError):
        pass
    record("R1g post-install reads: first launcher run recorded, heartbeats fresh",
           bool(runs) and hb_col < 130 and hb_stw_age is not None and hb_stw_age < 200,
           "launcher-runs=%d first=%s; heartbeat-collector age=%ss heartbeat-steward age=%ss"
           % (len(runs), json.dumps(runs[0])[:200] if runs else None, hb_col, hb_stw_age))


def r2_shadow_evidence():
    say("=== R2: planted transient-blocked + idle cards (real 20-minute mark)")
    global STEPS
    STEPS  # set below; the launcher ticker is restarted with it so its runs carry the steps
    blocked = R.plant("software-co", "LSP planted transient block")
    R.kanban("block", blocked, "passing fault: worker crashed", "--kind", "transient", board="software-co")
    idle = R.plant("software-co", "LSP planted idle running card")
    R.kanban("claim", idle, board="software-co", check=False)
    R.reshare()
    snap0 = {c: snapshot(R, "software-co", c) for c in (blocked, idle)}
    created = R.card("software-co", idle).get("created_at")
    mark = float(created) + 1200
    STEPS = [{"tool": "steward_card_unstick", "args": {"board": "software-co", "card": blocked,
                                                       "method": "unblock", "reason": "worker crashed, passing fault",
                                                       "evidence": "block kind transient"}},
             {"tool": "steward_card_fix", "args": {"board": "software-co", "card": idle, "fix": "note",
                                                   "reason": "card idle 20 minutes: nobody is acting on it",
                                                   "evidence": "card-idle event for this card"}}]
    R.stop("launcher")            # restart the beat so its runs carry these steps
    R.procs["launcher"] = start_unit_tickers(R, every=60)["launcher"]
    say("planted blocked=%s idle=%s; 20-minute mark %s" % (blocked, idle, utc(mark)))
    ev_ok = False
    deadline = mark + 600
    while time.time() < deadline:
        evs = R.events()
        have_ev = ([e for e in evs if e.get("card") == blocked and e.get("type") == "new-block"] and
                   [e for e in evs if e.get("card") == idle and e.get("type") == "card-idle"])
        sh_lines = shadow(R)
        if have_ev and any(blocked in json.dumps(x) for x in sh_lines) and any(idle in json.dumps(x) for x in sh_lines):
            ev_ok = sh_ok = True
            break
        time.sleep(30)
    sh_lines = shadow(R)
    b_lines = [x for x in sh_lines if blocked in json.dumps(x)]
    i_lines = [x for x in sh_lines if idle in json.dumps(x)]
    no_receipts = not os.path.exists(R.out + "/receipts.jsonl")
    snap1 = {c: snapshot(R, "software-co", c) for c in (blocked, idle)}
    unchanged = snap0 == snap1
    record("R2a planted blocked + idle cards each produced an out/shadow.jsonl would-do line",
           ev_ok and bool(b_lines) and bool(i_lines),
           "blocked lines=%d idle lines=%d last=%s" % (len(b_lines), len(i_lines),
                                                       json.dumps((b_lines + i_lines)[-1])[:260]))
    record("R2b board byte-unchanged for both cards (status, assignee, runs, events, comments)",
           unchanged, "before=%s after=%s" % (json.dumps(snap0)[:400], json.dumps(snap1)[:400] if unchanged else json.dumps(snap1)[:400]))
    record("R2c no out/receipts.jsonl exists (shadow: nothing acted)", no_receipts,
           "exists=%s" % (not no_receipts))
    # digest under the shadow banner, sent through the sender to the fake Telegram
    p = sh([PY, "-B", OPT + "/digest/digest.py", "daily", "--force"], user="hermes",
           env=dict(R.henv(), PYTHONPATH="/opt/twin/hermes-agent"))
    txt = digest_text(R) or ""
    for _ in range(20):
        sh([PY, OPT + "/runner/sender.py", "sweep"], user="hermes", env=R.runner_env(), timeout=120)
        time.sleep(1)
    sent = jl(R.control + "/sender.jsonl")
    titles = "LSP planted transient block" in txt and "LSP planted idle running card" in txt
    record("R2d digest lists the would-do lines under its shadow banner and the sender sends it",
           p.returncode == 0 and bool(txt) and ("shadow" in txt.lower()) and titles,
           "digest rc=%s shadow-banner=%s titles-in-text=%s sender.jsonl entries=%d sent=%s"
           % (p.returncode, "shadow" in txt.lower(), titles, len(sent), json.dumps(sent[-1])[:140] if sent else None))


def collector_new_block():
    sh([PY, OPT + "/collector/collector.py", "--only", "new-block"], user="hermes",
       env=dict(R.henv(), STEWARD_COLLECTOR_CONFIG=OPT + "/collector/collector.json",
                STEWARD_KANBAN_CMD=PY + " -m hermes_cli.main", PYTHONPATH="/opt/twin/hermes-agent"))


def r3_ctl_pause_resume():
    """`steward-ctl pause` stops the next tool call. Resume restores it.

    The 60-second launcher beat already proved the unit wiring in R2; here the
    ticks are driven manually, each behind its OWN planted new-block event
    (the launcher runs only on events or the hourly), with the ticker stopped
    so it cannot sweep the event first."""
    say("=== R3: steward-ctl pause stops the next tool call; resume restores it")
    global STEPS
    R.stop("launcher")

    def plant_blocked(tag):
        c = R.plant("software-co", "LSP ctl-%s probe card" % tag)
        R.kanban("block", c, "passing fault: worker crashed", "--kind", "transient", board="software-co")
        STEPS.append({"tool": "steward_card_unstick", "args": {"board": "software-co", "card": c,
                                                               "method": "unblock", "reason": "probe",
                                                               "evidence": "new-block event"}})
        collector_new_block()
        return c

    pa = sh(["steward-ctl", "pause"], env={"HERMES_KANBAN_HOME": R.estate})
    card_p = plant_blocked("paused")
    g0, s0 = len(R.guard()), len(shadow(R))
    sh([PY, "-B", OPT + "/runner/launcher.py", "tick"], user="hermes-steward",
       env=dict(R.launcher_env(steps_prompt(STEPS)), PYTHONPATH="/opt/twin/hermes-agent"), timeout=900)
    g1 = [x for x in R.guard()[g0:] if x.get("class") == "mode"]
    p_lines = [x for x in shadow(R)[s0:] if card_p in json.dumps(x)]
    ok_paused = pa.returncode == 0 and bool(g1) and not p_lines
    rs = sh(["steward-ctl", "resume"], env={"HERMES_KANBAN_HOME": R.estate})
    card_q = plant_blocked("resumed")
    sh([PY, "-B", OPT + "/runner/launcher.py", "tick"], user="hermes-steward",
       env=dict(R.launcher_env(steps_prompt(STEPS)), PYTHONPATH="/opt/twin/hermes-agent"), timeout=900)
    q_lines = [x for x in shadow(R) if card_q in json.dumps(x)]
    ok = ok_paused and rs.returncode == 0 and bool(q_lines) and R.mode().get("paused") is False
    record("R3 steward-ctl pause stops the next tool call; resume restores it", ok,
           "pause rc=%s mode-refusals during pause=%d shadow lines for %s during pause=%d; resume rc=%s "
           "shadow lines for %s after resume=%d (%s)"
           % (pa.returncode, len(g1), card_p, len(p_lines), rs.returncode, card_q, len(q_lines),
              json.dumps(q_lines[:1])[:200]))


def r4_rollback():
    say("=== R4: rollback returns the seed bytes; the listener stays running")
    listener_alive = bool(procs_with("listener.py"))
    p = sh([PY, "-B", OPT + "/live-shadow/steward-mode-write.py", "restore",
            "--from", R.st + "/mode.json.pre-m1a"], user="hermes",
           env=dict(R.henv(), STEWARD_RUNNER_DIR=OPT + "/runner"))
    exact = open(R.control + "/mode.json", "rb").read() == SEED_LINE.encode()
    for n in ("launcher", "collector", "sender"):     # the NEW units stop; the listener unit is never touched
        R.stop(n)
    if os.path.exists("/usr/local/bin/steward-ctl"):
        os.remove("/usr/local/bin/steward-ctl")
    shutil.copyfile(PKG + "/tests/fixtures/gateway-deadman.live.py", SCRIPTS + "/gateway-deadman.py")
    listener_alive_after = bool(procs_with("listener.py"))
    try:
        ctl_gone = subprocess.run(["steward-ctl", "status"], capture_output=True).returncode != 0
    except FileNotFoundError:      # removed from PATH entirely — that IS gone
        ctl_gone = True
    ok = (p.returncode == 0 and exact and ctl_gone and listener_alive and listener_alive_after
          and sha(SCRIPTS + "/gateway-deadman.py") == DEADMAN_BASE_SHA)
    record("R4 rollback: seed bytes exact, new units (tickers) stopped, steward-ctl removed, dead-man restored",
           ok, "restore rc=%s byte-exact=%s ctl-gone=%s listener alive before=%s after=%s deadman sha=%s "
               "(live rollback asserts systemctl is-active on the untouched listener unit)"
           % (p.returncode, exact, ctl_gone, listener_alive, listener_alive_after,
              sha(SCRIPTS + "/gateway-deadman.py")[:8]))


def main_smoke():
    """LSP_SMOKE=1: prep + build + install + mode write + ONE blocked card through a
    manual tick (no 20-min idle wait, no ctl leg) then rollback. Plumbing check."""
    say("live-shadow SMOKE; %s" % image_receipt())
    global STEPS
    try:
        r1_install_and_mode_write()
        blocked = R.plant("software-co", "LSP smoke blocked card")
        R.kanban("block", blocked, "passing fault: worker crashed", "--kind", "transient", board="software-co")
        STEPS = [{"tool": "steward_card_unstick", "args": {"board": "software-co", "card": blocked,
                                                           "method": "unblock", "reason": "worker crashed, passing fault",
                                                           "evidence": "block kind transient"}}]
        sh([PY, OPT + "/collector/collector.py", "--only", "new-block"], user="hermes",
           env=dict(R.henv(), STEWARD_COLLECTOR_CONFIG=OPT + "/collector/collector.json",
                    STEWARD_KANBAN_CMD=PY + " -m hermes_cli.main", PYTHONPATH="/opt/twin/hermes-agent"))
        r = sh([PY, "-B", OPT + "/runner/launcher.py", "tick"], user="hermes-steward",
               env=dict(R.launcher_env(steps_prompt(STEPS)), PYTHONPATH="/opt/twin/hermes-agent"), timeout=900)
        sh_lines = shadow(R)
        record("SMOKE blocked card produced a shadow line via manual tick",
               r.returncode == 0 and any(blocked in json.dumps(x) for x in sh_lines)
               and not os.path.exists(R.out + "/receipts.jsonl"),
               "tick rc=%s shadow=%d receipts-exists=%s last=%s"
               % (r.returncode, len(sh_lines), os.path.exists(R.out + "/receipts.jsonl"),
                  json.dumps(sh_lines[-1])[:220] if sh_lines else None))
    finally:
        r4_rollback()
        R.stop_all()
    fails = [x for x in RESULTS if x["result"] != "PASS"]
    print("SUMMARY %d RESULT lines, %d failed" % (len(RESULTS), len(fails)))
    sys.exit(1 if fails else 0)


def main():
    if os.environ.get("LSP_SMOKE"):
        return main_smoke()
    say("live-shadow runbook rehearsal; %s" % image_receipt())
    try:
        r1_install_and_mode_write()
        r2_shadow_evidence()
        r3_ctl_pause_resume()
    finally:
        r4_rollback()
        R.stop_all()
    fails = [x for x in RESULTS if x["result"] != "PASS"]
    print("SUMMARY %d RESULT lines, %d failed" % (len(RESULTS), len(fails)))
    sys.exit(1 if fails else 0)


if __name__ == "__main__":
    main()
