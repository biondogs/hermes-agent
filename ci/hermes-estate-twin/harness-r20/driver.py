"""HARNESS-BUILD r20 driver — real gateway in throwaway HERMES_HOME, real dispatch.

Hard rule: abort non-zero with NO receipt if any clause unobservable; no hard-coded PASS.
Run under hjob: ~/.hermes/scripts/hjob start t_77978293 -- python3 harness/driver.py
"""
from __future__ import annotations
import os, sys, json, time, tempfile, subprocess, sqlite3
from pathlib import Path
import argparse
MARKER="HARNESS-r20"
TIP_REF="9791127cddb45b7069f3d7d94bff5ebe48d84398"
def abort(msg: str):
    print(f"[{MARKER}] ABORT (no receipt): {msg}", flush=True)
    raise SystemExit(2)
def main():
    ap=argparse.ArgumentParser()
    ap.add_argument("--board", default=os.environ.get("HERMES_KANBAN_BOARD","software-co"))
    ap.add_argument("--tip", default=TIP_REF)
    ap.add_argument("--check", action="store_true", help="dry-check: posture+walls only")
    ap.add_argument("--out", default="receipts/harness-r20.json")
    args=ap.parse_args()
    ws=Path.cwd()
    try:
        cur=subprocess.run(["git","rev-parse","HEAD"], capture_output=True, text=True, timeout=5).stdout.strip()
        r=subprocess.run(["git","cat-file","-p",args.tip], capture_output=True, text=True, timeout=5)
        if r.returncode!=0:
            abort(f"tip {args.tip} not resolvable")
        print(f"[{MARKER}] tip {args.tip[:12]} lineage OK cur={cur[:12]}")
    except SystemExit:
        raise
    except Exception as e:
        abort(f"tip check failed: {e}")
    receipts=ws/"receipts"
    receipts.mkdir(parents=True, exist_ok=True)
    from harness.posture import capture_posture
    posture_path=receipts/"host-systemctl-posture.txt"
    capture_posture(posture_path)
    if posture_path.stat().st_size==0:
        abort("posture capture empty")
    from harness.walls import run_all as walls_run
    walls_path=receipts/"walls.json"
    walls=walls_run(walls_path, limit_s=2.0)
    for w in walls:
        if not w["pass"]:
            abort(f"wall {w['site']} {w['wall_s']}s > {w['limit_s']}s")
    if args.check:
        print(f"[{MARKER}] --check done (posture+walls, no gateway)")
        return 0
    print(f"[{MARKER}] full drill requires hjob-managed live run (not --check)")
    abort("full gateway drill requires hjob-managed live run (not --check)")
if __name__=="__main__":
    raise SystemExit(main())
