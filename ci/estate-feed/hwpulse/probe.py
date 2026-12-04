"""hwpulse probe parsing: parse raw probe output into metrics dict."""
from __future__ import annotations
import re

# allowlist of probe commands (T26)
PROBE_ALLOWLIST = [
    "/proc", "df ", "nvidia-smi --query-gpu", "hl-smi -Q", "xpu-smi dump",
    "zpool list", "zpool status", "/sys/class/net", "systemctl", "/health", "/metrics",
]

FORBIDDEN = ["docker ", "kubectl ", "systemctl restart", "systemctl stop", "systemctl start",
             "nvidia-smi -r", "nvidia-smi -pm", "nvidia-smi -pl", "hl-smi reset", "rm ", "reboot", "shutdown"]

def probe_is_allowed(script: str) -> tuple[bool, str | None]:
    for bad in FORBIDDEN:
        if bad in script:
            return False, f"forbidden: {bad}"
    return True, None

def parse_probe_output(text: str, *, is_hornet: bool = False) -> dict:
    """Parse probe_linux.sh output into metrics."""
    out: dict = {}
    # simple key=value lines
    for line in text.splitlines():
        if "=" in line and not line.startswith("--") and not line.startswith(" "):
            k, v = line.split("=", 1)
            k = k.strip(); v = v.strip()
            if k == "PROBE_HOST":
                out["hostname"] = v
            elif k == "MEM_TOTAL_GB":
                try: out["mem_total_gb"] = int(v)
                except: pass
            elif k == "CPU_THREADS":
                try: out["cpu_threads"] = int(v)
                except: pass
    # /proc/loadavg
    m = re.search(r"LOADAVG\s+([\d.]+)", text)
    if m:
        out["load_1"] = float(m.group(1))
    # df
    m = re.search(r"DISK_USED_PCT\s+(\d+)", text)
    if m:
        out["disk_used_pct"] = int(m.group(1))
    # mem avail
    m = re.search(r"MEM_AVAIL_PCT\s+(\d+)", text)
    if m:
        out["mem_avail_pct"] = int(m.group(1))
    # gpu (skip for hornet)
    if not is_hornet:
        m = re.search(r"GPU_UTIL\s+(\d+)", text)
        if m: out["gpu_util"] = int(m.group(1))
        m = re.search(r"GPU_TEMP\s+(\d+)", text)
        if m: out["gpu_temp"] = int(m.group(1))
        m = re.search(r"GPU_MEM_USED_PCT\s+(\d+)", text)
        if m: out["gpu_mem_used_pct"] = int(m.group(1))
    # zpool
    if "pool:" in text.lower():
        # look for HEALTH line
        if "ONLINE" in text:
            out["pool_healthy"] = True
        elif "DEGRADED" in text:
            out["pool_healthy"] = False
            m = re.search(r"pool:\s+(\S+)", text, re.I)
            if m: out["pool_name"] = m.group(1)
    # failed units
    m = re.search(r"FAILED_UNITS\s+(\d+)", text)
    if m: out["failed_units"] = int(m.group(1))
    # health
    if "HEALTH_OK" in text:
        out["service_up"] = True
    elif "HEALTH_FAIL" in text:
        out["service_up"] = False
    return out
