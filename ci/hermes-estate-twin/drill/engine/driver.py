"""HARNESS-r20 driver — REAL S-12 gateway drill for durable-workers/v4.

hjob-managed on the HOST:
  ~/.hermes/scripts/hjob start <card> -- python3 harness/driver.py

The drill itself (harness/twin_drill.py) runs INSIDE the pinned
hermes-estate-twin container and boots REAL gateways from the SUT tip in
throwaway /tmp homes. This driver:

  1. verifies the container pin + hermes-agent tip lineages (abort otherwise);
  2. stages the tip as a git bundle into the twin and clones it at the exact tip;
  3. runs twin_drill.py under docker exec (this driver is the hjob process;
     drill gateway lifecycle is pure python SIGTERM from the drill — no
     systemctl, never estate gateway units/pids);
  4. copies receipts out ONLY if the drill emitted a fully-observable receipt
     set; any abort leaves receipts/ empty;
  5. --check performs posture capture to a throwaway dir and emits NOTHING.

walls.json is produced by twin_drill.py from monotonic deltas around the
ACTUAL SIGTERM→exit of real gateway processes. There is no sleep-based
measurement anywhere in this harness.
"""
from __future__ import annotations
import json, os, shutil, subprocess, sys, tempfile, time
from pathlib import Path
import argparse

MARKER = "HARNESS-r20"
TIP_REF = "a7b7f72cb1c33fed5cebd8dd558e05c22825a24a"
BASE = "657982d3b1"
TWIN = "hermes-estate-twin"
IMAGE = "hermes-estate-twin:latest"
IMAGE_SHA = "sha256:97f7e4b66147cff9143925ac1d2717f7e1bbb2469b2811257892e31548106e8b"
WT = Path("/tmp/wt-v25")
HERE = Path(__file__).resolve().parent

def log(msg):
    print(f"[{MARKER}] {msg}", flush=True)

def abort(msg):
    log(f"ABORT (no receipt): {msg}")
    raise SystemExit(2)

def dexec(cmd, timeout=3600, check=True):
    """docker exec in the pinned twin."""
    r = subprocess.run(["docker", "exec", TWIN, "bash", "-lc", cmd],
                       capture_output=True, text=True, timeout=timeout)
    if check and r.returncode != 0:
        abort(f"twin exec failed rc={r.returncode}: {cmd[:120]} :: {r.stderr[-400:]}")
    return r

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--tip", default=TIP_REF)
    ap.add_argument("--check", action="store_true",
                    help="posture+lineage check only; emits NO receipts")
    ap.add_argument("--out", default="receipts")
    args = ap.parse_args()
    out_dir = Path(args.out).resolve()
    stage = Path(tempfile.mkdtemp(prefix=f"drill-r20-{os.getpid()}-", dir="/tmp"))

    # ---- 1. lineages (host-side, read-only) ----
    if not WT.exists():
        abort(f"worktree {WT} missing")
    head = subprocess.run(["git", "-C", str(WT), "rev-parse", "HEAD"],
                          capture_output=True, text=True).stdout.strip()
    if head != args.tip:
        abort(f"host worktree HEAD {head} != tip {args.tip}")
    mb = subprocess.run(["git", "-C", str(WT), "merge-base", "HEAD", BASE],
                        capture_output=True, text=True).stdout.strip()
    if not mb.startswith(BASE):
        abort(f"merge-base {mb} != {BASE}")
    img = subprocess.run(["docker", "image", "inspect", IMAGE, "--format", "{{.Id}}"],
                         capture_output=True, text=True).stdout.strip()
    if img != IMAGE_SHA:
        abort(f"container pin mismatch: {img} != {IMAGE_SHA}")
    log(f"lineage OK tip={head[:12]} base={BASE} pin={img[:19]}…")

    if args.check:
        # posture capture into a throwaway dir — NOTHING under receipts/
        from posture import capture_posture
        capture_posture(stage / "posture.txt")
        log("--check complete; no receipts emitted")
        return 0

    # ---- 2. stage tip + drill into twin ----
    bundle = stage / "tip.bundle"
    r = subprocess.run(["git", "-C", str(WT), "bundle", "create", str(bundle), "HEAD"],
                       capture_output=True, text=True)
    if r.returncode != 0:
        abort(f"bundle create failed: {r.stderr[-300:]}")
    rnd = str(int(time.time()) % 900 + 100)
    td = f"/tmp/drill-r20-{rnd}"
    dexec(f"mkdir -p {td}")
    for local, remote in [(bundle, f"{td}/tip.bundle"),
                          (HERE / "twin_drill.py", f"{td}/twin_drill.py"),
                          (HERE / "mock.py", f"{td}/proto_r20_mock.py"),
                          (HERE / "gw-config.yaml", f"{td}/proto_r20_config.yaml")]:
        r = subprocess.run(["docker", "cp", str(local), f"{TWIN}:{remote}"],
                           capture_output=True, text=True)
        if r.returncode != 0:
            abort(f"docker cp {local} -> {remote}: {r.stderr[-200:]}")
    dexec(f"git clone -q {td}/tip.bundle {td}/tip && git -C {td}/tip checkout -q {args.tip} && git -C {td}/tip rev-parse HEAD")
    tip_in_twin = dexec(f"git -C {td}/tip rev-parse HEAD").stdout.strip()
    if tip_in_twin != args.tip:
        abort(f"tip clone in twin {tip_in_twin} != {args.tip}")
    log(f"tip staged in twin at {td}/tip @ {tip_in_twin[:12]}")

    # ---- 3. run the real drill (this process is the hjob; drill manages its
    #         own gateway lifecycle from python via SIGTERM) ----
    rec = f"/tmp/dr-r20-{rnd}-receipts"
    env = f"DRILL_TIP={td}/tip DRILL_TIP_SHA={args.tip} DRILL_RECEIPTS={rec} DRILL_RND={rnd} DRILL_MOCK_SRC={td}/proto_r20_mock.py"
    r = subprocess.run(["docker", "exec", TWIN, "bash", "-lc",
                        f"{env} python3 {td}/twin_drill.py"], timeout=3000,
                       stdout=sys.stdout, stderr=sys.stderr)
    if r.returncode != 0:
        abort(f"twin drill rc={r.returncode} — no receipts copied")

    # ---- 4. copy receipts out and re-verify them here ----
    stage_rec = stage / "receipts"
    r = subprocess.run(["docker", "cp", f"{TWIN}:{rec}", str(stage_rec)],
                       capture_output=True, text=True)
    if r.returncode != 0:
        abort(f"receipt copy failed: {r.stderr[-200:]}")
    walls_p = stage_rec / "walls.json"
    receipt_p = stage_rec / "harness-r20.json"
    if not walls_p.exists() or not receipt_p.exists():
        abort("drill exited 0 without walls.json/harness-r20.json")
    walls = json.loads(walls_p.read_text())
    receipt = json.loads(receipt_p.read_text())
    from walls import validate_walls
    try:
        validate_walls(walls_p)
    except ValueError as e:
        abort(f"walls receipt failed validation: {e}")
    if any(c["verdict"] != "PASS" for c in receipt["clauses"].values()):
        abort("non-PASS clause in receipt")
    if receipt["tip"] != args.tip:
        abort("receipt tip mismatch")

    # ---- 5. AC7 posture on the host ----
    from posture import capture_posture
    capture_posture(stage_rec / "host-systemctl-posture.txt")

    # everything observable → publish atomically
    if out_dir.exists():
        shutil.rmtree(out_dir)
    shutil.copytree(stage_rec, out_dir)
    log(f"receipts published to {out_dir}")
    for name in ("walls.json", "harness-r20.json"):
        log(f"  {name}: {(out_dir / name).stat().st_size} bytes")
    return 0

if __name__ == "__main__":
    raise SystemExit(main())
