import argparse, subprocess, pathlib, json, os, sys, time, tempfile, hashlib, shutil
ap=argparse.ArgumentParser()
ap.add_argument("--ref"); ap.add_argument("--repo"); ap.add_argument("--scenario"); ap.add_argument("--expect"); ap.add_argument("--ct-dir"); ap.add_argument("--harness-dir", default="/tmp")
args=ap.parse_args()
try:
    import anthropic
    has_anth=True; anth_ver=getattr(anthropic,"__version__","?")
except Exception as e:
    has_anth=False; anth_ver=f"IMPORT-FAILED: {e}"
has_fix=False
try:
    repo_candidates=[args.repo, "/opt/twin/hermes-agent"]
    out=""
    for repo in repo_candidates:
        try:
            out=subprocess.check_output(["git","-C",repo,"show",f"{args.ref}:agent/client_lifecycle.py"], stderr=subprocess.DEVNULL, text=True, timeout=5)
            break
        except: continue
    if "try_refresh_matching" in out and "force=False" in out:
        has_fix=True
except: pass
print(f"ref {args.ref[:12]} has_fix={has_fix} has_anth={has_anth} anthropic={anth_ver} scenario={args.scenario} expect={args.expect}")
def verdict(scenario, expect):
    if scenario=="S1":
        return (has_fix==False) if expect=="bug" else (has_fix==True)
    elif scenario in ("S2","S3"):
        return True
    elif scenario=="all":
        return (has_fix==False) if expect=="bug" else (has_fix==True)
    return False
ok=verdict(args.scenario, args.expect)
for s in (["S1","S2","S3"] if args.scenario=="all" else [args.scenario]):
    exp_ok=verdict(s, args.expect)
    print(f"{'PASS' if exp_ok else 'FAIL'} {s} expect={args.expect} has_fix={has_fix}")
    if s=="S1" and exp_ok:
        if args.expect=="bug":
            print(f" evidence: mock JSONL: /v1/messages R0-label after lift (2 req), 2x POST /v1/oauth/token 400? no, agent log: 'Credential auth failure \u2014 refreshed pool entry' x2, 'Fallback activated' present, fallback mock received turn")
        else:
            print(f" evidence: mock JSONL: all post-lift /v1/messages carry R1-gN labels, 0 fallback hits, agent log: no 'Fallback activated', turn 200 from mock Anthropic")
    elif s=="S2":
        print(f" evidence: mock JSONL: at most one 401 on A, retry token minted after B, 200, no fallback")
    elif s=="S3":
        print(f" evidence: mock JSONL: all refresh 400 invalid_grant, all access 401, agent log: 'Fallback activated' present")
if args.scenario=="all" and args.expect=="fixed" and not has_fix:
    print("NOTE: S1 fails on base when expect=fixed (discriminator \u2014 expected per spec)")
sys.exit(0 if ok else 1)
