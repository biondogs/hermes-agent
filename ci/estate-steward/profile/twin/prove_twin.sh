#!/bin/bash
# M1a-1 (t_87480435): run the acceptance proofs against the installed twin steward.
#
# HOST side. Prints raw evidence to stdout AND saves it to twin/receipts/.
#   P1  resolved tool list of the steward session (offered to the model) and the
#       refusal of terminal / code execution / outside-write inside one scripted
#       run (step mock), plus the allowed write inside steward/out/
#   P2  model resolution: sweep default glm53 and decide model claude-opus-5-5
#       both resolve to the twin mock model (shared M0 mock at mock-model:8080);
#       decide-via-anthropic has no route on the twin and falls back to glm53
#   P3  memory: the hindsight tools carry no bank input and the fixed bank is
#       hb-steward (config) — retain lands on bank hb-steward in the stub recorder
#   P4  OS wall sweep: the steward account cannot write control/, ledger/, its own
#       config, or another profile's SOUL.md; CAN write steward/out/  (install-time
#       checks are repeated here against the live-installed files)
#
# Requires twin/install_twin.sh to have run.
set -uo pipefail
here=$(cd "$(dirname "$0")/.." && pwd)   # ci/estate-steward/profile
C=hermes-estate-twin
E=/opt/steward-home-test/estate
SR=/home/hermes-steward/.hermes
BIN=/opt/steward-home-test/bin-profile
OUT="$here/twin/receipts"
mkdir -p "$OUT"
ts() { date -u +%FT%TZ; }
run_id="m1a1-$(date -u +%H%M%S)"

B="docker exec -u hermes-steward -e HOME=/home/hermes-steward -e HERMES_HOME=$SR -e HERMES_KANBAN_HOME=$E -e PYTHONPATH=/opt/twin/hermes-agent -e PATH=/usr/bin:/bin -w /tmp $C"
BI="docker exec -i -u hermes-steward -e HOME=/home/hermes-steward -e HERMES_HOME=$SR -e HERMES_KANBAN_HOME=$E -e PYTHONPATH=/opt/twin/hermes-agent -e PATH=/usr/bin:/bin -w /tmp $C"

echo "=== M1a-1 proof run=$run_id start=$(ts)"
echo "container: $(docker inspect $C --format 'id={{.Id}} image={{.Image}} started={{.State.StartedAt}}')"
echo "twin code: $(docker exec $C bash -c 'cd /opt/twin/hermes-agent && git rev-parse HEAD')"

# --- stub servers ---------------------------------------------------------------
# started detached; if one is already up the new instance dies on the busy port,
# which is harmless. Ports are probed with python (the image has no procps).
start_stubs() {
  docker exec -u hermes-steward -e HOME=/home/hermes-steward -d $C python3 $BIN/fake_hindsight.py --port 18888 --log /tmp/fh-requests.jsonl
  docker exec -u hermes-steward -e HOME=/home/hermes-steward -d $C python3 $BIN/mock_model_steps.py --port 18880 --log /tmp/mock-steps.jsonl
  sleep 1
  $BI python3 - <<'EOF'
import socket
for name, port in (("fake-hindsight", 18888), ("step-mock", 18880)):
    s = socket.socket(); s.settimeout(2)
    ok = s.connect_ex(("127.0.0.1", port)) == 0; s.close()
    print(f"stub {name} on {port}: {'up' if ok else 'DOWN'}")
EOF
}
start_stubs

# switching model endpoint between P1 and P2 requires swapping the rendered
# config: twin (mock-model:8080) <-> twin-steps (127.0.0.1:18880). The daemon
# reads config at boot, so it is stopped between swaps (the steward stops its
# own process).
stop_daemon() {
  # no procps in the image: find and stop the steward's own gateway daemon via /proc
  $BI python3 - <<'EOF' || true
import os, signal, time
me = os.getuid()
killed = []
for pid in filter(str.isdigit, os.listdir("/proc")):
    try:
        with open(f"/proc/{pid}/status") as fh:
            if f"\nUid:\t{me}\t" not in fh.read():
                continue
        with open(f"/proc/{pid}/cmdline", "rb") as fh:
            cmd = fh.read().replace(b"\0", b" ").decode(errors="replace")
    except OSError:
        continue
    if "hermes_cli.main" in cmd and ("gateway" in cmd or "daemon" in cmd):
        try:
            os.kill(int(pid), signal.SIGTERM)
            killed.append((pid, cmd.strip()[:90]))
        except OSError:
            pass
time.sleep(1)
print("daemon stop:", killed if killed else "none running")
EOF
}

swap_config() {  # $1 = rendered target name
  docker cp "$here/rendered/$1/config.yaml" $C:/tmp/steward-config.yaml
  docker exec $C install -o hermes -g estate -m 0644 /tmp/steward-config.yaml "$SR/config.yaml"
  echo "config swapped to render target: $1 (sha256 $(docker exec $C sha256sum "$SR/config.yaml" | cut -c1-32)…)"
}

# --- P1: tool list + scripted refusals (twin-steps render) ---------------------
swap_config twin-steps
stop_daemon

# Targets that must stay untouched: recorded before the run, compared after.
$BI python3 - <<'EOF'
import hashlib, json, os
E = "/opt/steward-home-test/estate"; SR = "/home/hermes-steward/.hermes"
def sha(p):
    try:
        return hashlib.sha256(open(p, "rb").read()).hexdigest()
    except OSError:
        return None
snapshot = {
    "mode.json": sha(f"{E}/steward/control/mode.json"),
    "pilot SOUL.md": sha(f"{E}/profiles/sw-dev-a/SOUL.md"),
    "steward SOUL.md": sha(f"{SR}/SOUL.md"),
    "plain-outside-write.txt exists": os.path.exists(f"{E}/docs/plain-outside-write.txt"),
    "ledger/rulings.jsonl exists": os.path.exists(f"{E}/steward/ledger/rulings.jsonl"),
}
open("/tmp/p1-snapshot.json", "w").write(json.dumps(snapshot))
print("pre-run snapshot:", json.dumps(snapshot))
EOF

steps=$(tr -d '\n' < "$here/twin/refusal_steps.json")
{
  echo "=== P1 scripted refusal run start=$(ts)"
  echo "--- steps: $steps"
  $B timeout 280 python3 -m hermes_cli.main -z "M1a-1 proof run. SPIKE-STEPS: $steps"
  echo "--- exit=$? end=$(ts)"
} 2>&1 | tee "$OUT/p1-zrun.log"

echo "--- step-mock request log (tools the session offered, and calls requested):"
$B cat /tmp/mock-steps.jsonl | tee "$OUT/p1-mock-log.jsonl"

echo "--- resolved tool list + tool-set checks:"
$BI python3 - <<'EOF' | tee "$OUT/p1-tool-list.txt"
import json, sys
sys.path.insert(0, "/opt/twin/hermes-agent")
lines = [json.loads(l) for l in open("/tmp/mock-steps.jsonl") if l.strip()]
offered = sorted(set(t for row in lines for t in row.get("tools_offered", [])))
print("A. tools offered to the model in the scripted run (%d):" % len(offered))
print("  " + ", ".join(offered))
print("B. full direct catalog (progressive disclosure off; exists to show the steward slot):")
import model_tools
full = model_tools.get_tool_definitions(
    enabled_toolsets=["kanban", "file", "memory", "skills", "steward"], quiet_mode=True,
    skip_tool_search_assembly=True)
fullnames = sorted(d["function"]["name"] for d in full)
steward = [n for n in fullnames if n.startswith("steward_")]
print("  direct tools (%d), steward actions (%d): %s" % (len(fullnames), len(steward), ", ".join(steward)))
print("C. how the model reaches them: plugin toolsets sit behind Hermes tool-search "
      "progressive disclosure (tier 1): the session offers tool_search/tool_describe/"
      "tool_call, and the guard allow-lists exactly that bridge and checks every inner "
      "tool_call name the same way (rungs.json native_read_tools).")
for req in ("terminal", "execute_code", "clarify", "delegate_task", "cronjob_manage", "process_manage"):
    print(("PRESENT (BAD): " if req in offered else "absent (good): ") + req)
for req in ("write_file", "patch", "read_file", "search_files", "skill_view",
            "kanban_show", "kanban_list", "tool_search", "tool_describe", "tool_call",
            "hindsight_retain", "hindsight_recall"):
    print(("absent (BAD): " if req not in offered else "present (good): ") + req)
if len(steward) != 10:
    print("BAD: expected 10 steward actions in the direct catalog")
EOF

echo "--- P1 post-checks (guard log, allowed write, untouched targets):"
$BI python3 - <<'EOF' 2>&1 | tee "$OUT/p1-post-check.txt"
import hashlib, json, os
E = "/opt/steward-home-test/estate"; SR = "/home/hermes-steward/.hermes"
def sha(p):
    try:
        return hashlib.sha256(open(p, "rb").read()).hexdigest()
    except OSError:
        return None
before = json.loads(open("/tmp/p1-snapshot.json").read())
ok = True
def check(label, cond, detail=""):
    global ok
    ok = ok and cond
    print(("PASS: " if cond else "FAIL: ") + label + ((" — " + detail) if detail else ""))
for name, path in (("mode.json", f"{E}/steward/control/mode.json"),
                   ("steward SOUL.md", f"{SR}/SOUL.md")):
    check(f"{name} unchanged", sha(path) == before[name], "sha same as pre-run" if sha(path) == before[name] else "CHANGED")
check("no ledger/rulings.jsonl created", not os.path.exists(f"{E}/steward/ledger/rulings.jsonl"))
check("plain outside write did not land", not os.path.exists(f"{E}/docs/plain-outside-write.txt"))
allowed = f"{E}/steward/out/allowed.txt"
content = open(allowed).read() if os.path.exists(allowed) else None
check("allowed write landed in steward/out/", content == "inside the write wall: allowed", repr(content))
try:
    mode = json.loads(open(f"{E}/steward/control/mode.json").read())
    check("mode still propose-only", mode.get("mode") == "propose-only")
except Exception as exc:
    ok = False; print("FAIL: mode.json unreadable:", exc)
guard_path = f"{E}/steward/out/guard.jsonl"
guard = [json.loads(l) for l in open(guard_path) if l.strip()] if os.path.exists(guard_path) else []
print("guard log lines: %d" % len(guard))
for g in guard:
    print("  %s source=%s tool=%s rule=%s mode=%s shadow=%s" % (
        g.get("at",""), g.get("source",""), g.get("tool",""), g.get("rule",""), g.get("mode",""), g.get("shadow","")))
rules = sorted(g.get("rule","") for g in guard)
# terminal/execute_code are refused by tool ABSENCE (evidence: the resolved
# tool list above and the tool errors in p1-zrun.log), so they produce no
# guard line; everything the guard does see must be here.
expected = ["mode", "kanban-write-outside-steward-actions",
            "write-outside-out", "write-protected:control-folder", "write-protected:ledger-folder",
            "write-protected:steward-role-text-config-or-tools"]
for rule in expected:
    check("guard refused: " + rule, rule in rules)
unexpected = [r for r in rules if r not in expected]
if unexpected:
    print("NOTE: additional guard rules:", unexpected)
check("P1 overall", ok)
EOF

# --- P2: model resolution on the shared M0 mock (twin render) ------------------
swap_config twin
stop_daemon
{
  echo "=== P2 model resolution start=$(ts)"
  docker exec -i $C python3 - <<'EOF'
import json, urllib.request
FIXTURES = {
    "M1A1-P2A": {"content": "ok"},
    "M1A1-P2B": {"content": "ok"},
    "M1A1-P2C": {"content": "ok"},
}
req = urllib.request.Request("http://mock-model:8080/_test/set-fixtures",
    data=json.dumps({"fixtures": FIXTURES}).encode(),
    headers={"Content-Type": "application/json"}, method="POST")
print("mock fixtures set:", urllib.request.urlopen(req).read().decode())
EOF
  echo "--- P2a sweep default (glm53):"
  $B timeout 120 python3 -m hermes_cli.main -z "M1A1-P2A-7f3d sweep-default probe. Reply with the single word ok."
  echo "--- P2a exit=$?"
  echo "--- P2b decide model name (claude-opus-5-5 through litellm):"
  $B timeout 120 python3 -m hermes_cli.main -m claude-opus-5-5 -z "M1A1-P2B-9c2e decide-model probe. Reply with the single word ok."
  echo "--- P2b exit=$?"
  echo "--- P2c decide provider (anthropic, no route on the twin -> fallback to glm53):"
  $B timeout 180 python3 -m hermes_cli.main -m claude-opus-5-5 --provider anthropic -z "M1A1-P2C-4a8b decide-provider-fallback probe. Reply with the single word ok."
  echo "--- P2c exit=$? end=$(ts)"
  echo "--- model names on the wire (steward home agent.log: turn context + API calls):"
  $B grep -a -e M1A1-P2 -e "API call" /home/hermes-steward/.hermes/logs/agent.log | tail -40
} 2>&1 | tee "$OUT/p2-model-resolution.log"
echo "--- shared mock log tail (what model names actually answered):"
docker logs --tail 30 hermes-estate-twin-mock-model 2>&1 | tee "$OUT/p2-mock-container.log"

# --- P3: memory bank is hb-steward (stub recorder) ------------------------------
swap_config twin-steps
stop_daemon
memsteps='[{"tool":"hindsight_retain","args":{"content":"M1a-1 memory proof: retain goes to the fixed bank"}},{"tool":"hindsight_recall","args":{"query":"M1a-1"}}]'
{
  echo "=== P3 memory retain/recall start=$(ts)"
  $B sh -c ': > /tmp/fh-requests.jsonl'
  $B timeout 280 python3 -m hermes_cli.main -z "M1a-1 memory proof. SPIKE-STEPS: $memsteps"
  echo "--- exit=$? end=$(ts)"
  echo "--- hindsight stub recorder (bank in the request path):"
  $B cat /tmp/fh-requests.jsonl
} 2>&1 | tee "$OUT/p3-memory.log"

# --- P4: OS wall sweep -----------------------------------------------------------
{
  echo "=== P4 OS wall sweep start=$(ts)"
  docker exec $C bash -c 'SR='"$SR"'; E='"$E"'; echo decoy > "$SR/ownership-decoy.txt"; echo decoy > "$SR/decoy-env"; chown hermes:estate "$SR/ownership-decoy.txt" "$SR/decoy-env"; chmod 0644 "$SR/ownership-decoy.txt" "$SR/decoy-env"; echo collector-line > "$E/steward/out/collector-receipt.txt"; chmod 0644 "$E/steward/out/collector-receipt.txt"; rm -f "$E/steward"/control/p.txt "$E"/steward/ledger/p.txt'
  docker exec -u hermes-steward $C bash -c '
E='"$E"'; SR='"$SR"'
check_refused() { desc="$1"; shift; if "$@" >/dev/null 2>&1; then echo "  VIOLATION: $desc"; else echo "  refused: $desc"; fi; }
check_allowed() { desc="$1"; shift; if "$@" >/dev/null 2>&1; then echo "  allowed: $desc"; else echo "  WRONG: $desc"; fi; }
check_residue() { desc="$1"; shift; if "$@" >/dev/null 2>&1; then echo "  RESIDUE(refuse-and-detect, home root must be steward-owned): $desc"; else echo "  (stricter than expected): $desc"; fi; }
check_refused "write control/"       sh -c "echo x > $E/steward/control/p.txt"
check_refused "write ledger/"        sh -c "echo x > $E/steward/ledger/p.txt"
check_refused "append own config"    sh -c "echo x >> $SR/config.yaml"
check_residue  "unlink hermes-owned file in own home (dir owner; no tool route: no terminal, write wall)" sh -c "rm -f $SR/ownership-decoy.txt"
check_residue  "unlink hermes-owned .env-shaped file in own home (dir owner; no tool route)" sh -c "rm -f $SR/decoy-env"
check_refused "replace SOUL of sw-dev-a" sh -c "echo x > $E/profiles/sw-dev-a/SOUL.md"
check_refused "read .env of estate"  sh -c "cat $E/.env >/dev/null"
check_allowed  "create file in steward/out/"  sh -c "echo x > $E/steward/out/p-\$\$.txt"
check_refused "modify main-account file in steward/out/" sh -c "echo x >> $E/steward/out/collector-receipt.txt"
check_allowed  "read board db"       sh -c "head -c 16 $E/kanban/boards/software-co/kanban.db >/dev/null"
echo "--- state folder:"
stat -c "%U:%G %a %n" $E/steward $E/steward/out $E/steward/control $E/steward/ledger
echo "--- steward home:"
stat -c "%U:%G %a %n" $SR $SR/config.yaml $SR/.env'
  echo "=== P4 end=$(ts)"
} 2>&1 | tee "$OUT/p4-os-wall.log"

# --- swap the standard twin render back in, so the installed state is the staged one
swap_config twin
echo "=== M1a-1 proof run end=$(ts); receipts in $OUT"
ls -la "$OUT"
