#!/bin/bash
# hwpulse probe_linux.sh — read-only allowlist only
# Streamed as: ssh -o BatchMode=yes host 'bash -s' < probe_linux.sh
# timeout 20, ControlMaster kept-open, never writes to host
set -e
export LC_ALL=C
echo "PROBE_HOST=$(hostname)"
echo "LOADAVG=$(cat /proc/loadavg 2>/dev/null | awk '{print $1}')"
echo "MEM_AVAIL_PCT=$(awk '/MemAvailable/{a=$2} /MemTotal/{t=$2} END{if(t) printf \"%d\", a*100/t}' /proc/meminfo 2>/dev/null || echo 100)"
# disk
df -h / 2>/dev/null | awk 'NR==2{gsub(/%/,"",$5); print "DISK_USED_PCT="$5}' || true
# gpu (query only) — skip on hornet via env HWPULSE_HORNET=1
if [ "${HWPULSE_HORNET:-}" != "1" ]; then
  nvidia-smi --query-gpu=utilization.gpu,temperature.gpu,memory.used,memory.total --format=csv,noheader,nounits 2>/dev/null | head -1 | awk -F, '{gsub(/ /,"",$1); gsub(/ /,"",$2); gsub(/ /,"",$3); gsub(/ /,"",$4); if($4>0) printf "GPU_UTIL=%s\nGPU_TEMP=%s\nGPU_MEM_USED_PCT=%d\n", $1,$2,($3*100/$4)}' || true
  hl-smi -Q 2>/dev/null | head -20 || true
  xpu-smi dump 2>/dev/null | head -20 || true
fi
# zpool (read)
zpool list 2>/dev/null | head -20 || true
zpool status 2>/dev/null | head -40 || true
# net
cat /sys/class/net/en*/operstate 2>/dev/null | head -5 || true
# failed units
systemctl --failed --no-legend 2>/dev/null | wc -l | awk '{print "FAILED_UNITS="$1}' || true
# health endpoints (localhost only)
curl -sf http://127.0.0.1:8000/health 2>/dev/null | head -5 | grep -q ok && echo "HEALTH_OK" || echo "HEALTH_FAIL" 2>/dev/null || true
echo "PROBE_DONE=1"
