"""hwpulse exports: per-board hardware.json, estate hardware.json, estate-hw.prom"""
from __future__ import annotations
import json, time
from pathlib import Path
from datetime import datetime, timezone

def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()

def export_host_record(host_id: str, board: str, state: str, metrics: dict, source: str = "ssh", age_seconds: int | None = None) -> dict:
    if age_seconds is None:
        # try to compute from metrics timestamp if present
        age_seconds = 0
    return {
        "host": host_id,
        "board": board,
        "state": state,
        "metrics": metrics,
        "source": source,
        "generated_at": _now_iso(),
        "age_seconds": age_seconds,
    }

def export_board_hardware(feed_root: Path, board: str, hosts: list[dict], feed_epoch: int = 1) -> Path:
    d = Path(feed_root) / "boards" / board
    d.mkdir(parents=True, exist_ok=True)
    payload = {
        "board": board,
        "generated_at": _now_iso(),
        "feed_epoch": feed_epoch,
        "source": "hwpulse",
        "hosts": hosts,
    }
    p = d / "hardware.json"
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(payload, indent=2))
    tmp.rename(p)
    return p

def export_estate_hardware(feed_root: Path, all_hosts: list[dict], lane_ages: dict, feed_epoch: int = 1) -> Path:
    d = Path(feed_root) / "estate"
    d.mkdir(parents=True, exist_ok=True)
    payload = {
        "generated_at": _now_iso(),
        "feed_epoch": feed_epoch,
        "source": "hwpulse",
        "hosts": all_hosts,
        "lane_age_seconds": lane_ages,
    }
    p = d / "hardware.json"
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(payload, indent=2))
    tmp.rename(p)
    return p

def export_prom(textfile_dir: Path, hosts: list[dict], lane_ages: dict) -> Path:
    """Write estate-hw.prom gauges."""
    lines = ["# hwpulse estate-hw.prom"]
    for h in hosts:
        host = h.get("host","?"); board = h.get("board","?"); state = h.get("state","?")
        lines.append(f'estate_host_state{{host="{host}",board="{board}",state="{state}"}} 1')
        age = h.get("age_seconds", 0)
        lines.append(f'estate_host_pull_age_seconds{{host="{host}"}} {age}')
        m = h.get("metrics") or {}
        if "gpu_util" in m:
            lines.append(f'estate_accel_util_percent{{host="{host}"}} {m["gpu_util"]}')
        if "gpu_temp" in m:
            lines.append(f'estate_accel_temp_celsius{{host="{host}"}} {m["gpu_temp"]}')
        if "gpu_mem_used_pct" in m:
            lines.append(f'estate_accel_mem_used_percent{{host="{host}"}} {m["gpu_mem_used_pct"]}')
        if "disk_used_pct" in m:
            lines.append(f'estate_disk_used_percent{{host="{host}"}} {m["disk_used_pct"]}')
        if "pool_healthy" in m:
            lines.append(f'estate_pool_healthy{{host="{host}"}} {1 if m["pool_healthy"] else 0}')
        if "service_up" in m:
            lines.append(f'estate_service_up{{host="{host}"}} {1 if m["service_up"] else 0}')
    for cluster, age in lane_ages.items():
        if age is not None:
            lines.append(f'estate_lane_age_seconds{{cluster="{cluster}"}} {age}')
    textfile_dir.mkdir(parents=True, exist_ok=True)
    p = textfile_dir / "estate-hw.prom"
    tmp = p.with_suffix(".tmp")
    tmp.write_text("\n".join(lines) + "\n")
    tmp.rename(p)
    return p
