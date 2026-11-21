"""AC7 host systemctl posture capture (twin has no systemctl)."""
from __future__ import annotations
import subprocess, pathlib, os
from pathlib import Path
def capture_posture(out: Path):
    out.parent.mkdir(parents=True, exist_ok=True)
    lines=[]
    for cmd in [
        ["systemctl","--user","show","hermes-gateway.service"],
        ["systemctl","--user","status","hermes-gateway.service"],
        ["systemctl","show","hermes-gateway.service"],
        ["systemctl","status","hermes-gateway.service"],
        ["ps","-o","pid,ppid,comm","-p","1"],
    ]:
        try:
            r=subprocess.run(cmd, capture_output=True, text=True, timeout=5)
            lines.append(f"$ {' '.join(cmd)}\nrc={r.returncode}\n{r.stdout[:4000]}\n{r.stderr[:2000]}\n---")
        except Exception as e:
            lines.append(f"$ {' '.join(cmd)}\nerror: {e}\n---")
    # twin forensics
    for cmd in [["cat","/proc/1/comm"],["ls","/run/systemd/system/"]]:
        try:
            r=subprocess.run(cmd, capture_output=True, text=True, timeout=5)
            lines.append(f"$ {' '.join(cmd)}\n{r.stdout[:2000]}{r.stderr[:2000]}\n---")
        except Exception as e:
            lines.append(f"$ {' '.join(cmd)}\nerror {e}\n---")
    out.write_text("\n".join(lines))
    print(f"[posture] wrote {out} ({out.stat().st_size} bytes)")
    return out

if __name__=="__main__":
    import argparse
    ap=argparse.ArgumentParser()
    ap.add_argument("--out", default="receipts/host-systemctl-posture.txt")
    args=ap.parse_args()
    capture_posture(Path(args.out))
