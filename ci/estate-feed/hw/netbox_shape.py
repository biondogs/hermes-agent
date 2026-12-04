"""NetBox import shape: inv-v0 ↔ NetBox CSV, pure file test T33."""
from __future__ import annotations
import csv, io, json
from pathlib import Path

CSV_FIELDS = ["name","kind","environment","address","access","lock","status","watched","election_choice","election_by","election_at","election_words","election_where","note","credential","gate","observed"]

def to_csv(data: dict) -> str:
    out = io.StringIO()
    w = csv.DictWriter(out, fieldnames=CSV_FIELDS)
    w.writeheader()
    for m in data.get("machines", []):
        el = m.get("election") or {}
        obs = m.get("observed")
        obs_s = json.dumps(obs) if obs else ""
        w.writerow({
            "name": m.get("id",""),
            "kind": m.get("kind",""),
            "environment": m.get("environment",""),
            "address": m.get("address",""),
            "access": m.get("access",""),
            "lock": m.get("lock",""),
            "status": m.get("status",""),
            "watched": str(bool(m.get("watched"))).lower(),
            "election_choice": el.get("choice") or "",
            "election_by": el.get("by") or "",
            "election_at": el.get("at") or "",
            "election_words": el.get("words") or "",
            "election_where": el.get("where") or "",
            "note": m.get("note") or "",
            "credential": m.get("credential") or "",
            "gate": m.get("gate") or "",
            "observed": obs_s,
        })
    return out.getvalue()

def from_csv(text: str) -> dict:
    r = csv.DictReader(io.StringIO(text))
    machines = []
    for row in r:
        obs_raw = row.get("observed") or ""
        try:
            obs = json.loads(obs_raw) if obs_raw else {}
        except Exception:
            obs = {}
        m = {
            "id": row["name"],
            "kind": row["kind"] or "server",
            "environment": row["environment"] or "core",
            "address": row["address"] or row["name"],
            "access": row["access"] or "ssh",
            "lock": row["lock"] or "none",
            "status": row["status"] or "active",
            "watched": row["watched"].lower() == "true",
            "election": {
                "choice": row["election_choice"] or None,
                "by": row["election_by"] or None,
                "at": row["election_at"] or None,
                "words": row["election_words"] or None,
                "where": row["election_where"] or None,
            },
            "note": row["note"] or "",
            "credential": row["credential"] or None,
            "observed": obs,
        }
        if row.get("gate"):
            m["gate"] = row["gate"]
        machines.append(m)
    return {"schema": "inv-v0", "machines": machines}
