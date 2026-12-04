"""hubread: read ga01 Prometheus for nodes already in hub."""
from __future__ import annotations
import json, time, urllib.request, urllib.error
from datetime import datetime, timezone

HUB_URL = "http://127.0.0.1:9090"

def query_prom(query: str, hub_url: str = HUB_URL, timeout: int = 5) -> dict | None:
    url = f"{hub_url}/api/v1/query?query={query}"
    try:
        with urllib.request.urlopen(url, timeout=timeout) as r:
            return json.loads(r.read())
    except Exception:
        return None

def hub_samples_age(prom_data: dict | None) -> float | None:
    """Age of last sample in seconds, or None if no data."""
    if not prom_data or prom_data.get("status") != "success":
        return None
    result = prom_data.get("data", {}).get("result", [])
    if not result:
        return None
    # value is [timestamp, value]
    try:
        ts = float(result[0]["value"][0])
        return time.time() - ts
    except Exception:
        return None

def lane_age_seconds(cluster: str, hub_url: str = HUB_URL) -> float | None:
    """Per-cluster metrics-feed age: seconds since last up sample for cluster."""
    # query: max timestamp of up for that cluster
    q = f'max(up{{cluster="{cluster}"}})'
    data = query_prom(q, hub_url)
    return hub_samples_age(data)
