#!/usr/bin/env python3
"""Experiment (card t_c2870d63): can a twin estate gateway and the steward home's own gateway daemon coexist on one
host, and in which order does each start? Prints what Hermes says. Run in the twin as root."""
import sys

sys.path.insert(0, "/opt/qa-asm/src/qa/assembly")
from asm_lib import *   # noqa

R = Rig("g", 18107, 18207)
R.build()
R.start_tg()
R.start_mock()
env = R.henv()
env["HOME"] = "/home/hermes"


def gw_try(label, extra=None, wait=25):
    p = spawn([PY, "-m", "hermes_cli.main", "gateway", "run", "--quiet"] + (extra or []), "hermes", env, R.logs + "/gw-%s.log" % label)
    time.sleep(wait)
    alive = p.poll() is None
    try:
        st = json.load(open(R.estate + "/gateway_state.json"))
    except (OSError, ValueError):
        st = {}
    say("%s: process alive=%s rc=%s state pid=%s state=%s" % (label, alive, p.poll(), st.get("pid"), st.get("gateway_state")))
    say("   log: " + open(R.logs + "/gw-%s.log" % label).read().strip().replace("\n", " | ")[-420:])
    return p


say("ORDER A: estate gateway first, then the steward run (the live order)")
g1 = gw_try("a1")
names = R.collector("list").stdout.split()
R.collector("--only", ",".join(names))
p = R.launcher_tick(steps_prompt([{"tool": "steward_service_health", "args": {"service": "fake-telegram"}}]), limit=120)
say("steward launcher tick while the estate gateway is up: rc=%s out=%s" % (p.returncode, (p.stdout + p.stderr).strip()[-300:].replace("\n", " | ")))
runs = R.launcher_runs()
say("launcher record: %s" % (json.dumps(runs[-1])[:300] if runs else None))
say("steward daemons now: %s" % R.steward_daemons())
say("restart the estate gateway while the steward daemon is up")
kill_tree(g1, signal.SIGTERM)
time.sleep(8)
g2 = gw_try("a2")
kill_tree(g2, signal.SIGTERM)
R.stop_all()
say("done")
