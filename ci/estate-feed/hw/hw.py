#!/usr/bin/env python3
"""hw — estate hardware inventory CLI. Stdlib + pyyaml only. No Hermes imports."""
from __future__ import annotations
import argparse, json, sys
from pathlib import Path
from datetime import datetime, timezone

# allow running as ci/estate-feed/hw/hw.py
sys.path.insert(0, str(Path(__file__).parent.parent))
from hw.inventory import load_inventory, save_inventory, validate_entry, append_change, env_to_board, VALID_ENVS, VALID_KINDS, VALID_LOCKS, VALID_STATUS
from hw.election import election_required_error

DEFAULT_ROOT = Path.home() / ".hermes" / "inventory"

def _find_machine(data: dict, mid: str) -> dict | None:
    for m in data.get("machines", []):
        if m["id"] == mid:
            return m
    return None

def cmd_list(args):
    data = load_inventory(args.inventory_root and Path(args.inventory_root))
    machines = data.get("machines", [])
    if args.board:
        machines = [m for m in machines if env_to_board(m.get("environment","core")) == args.board]
    if not machines:
        print("no machines")
        return 0
    # include STATE column for watched hosts (F minor)
    print(f"{'ID':<16} {'BOARD':<20} {'WATCHED':<8} {'STATUS':<10} {'STATE':<12} NOTE")
    for m in sorted(machines, key=lambda x: x["id"]):
        board = env_to_board(m.get("environment","core"))
        state = m.get("observed_state", m.get("state","")) if m.get("watched") else ""
        # also show observed state if available
        obs = m.get("observed") or {}
        if obs.get("state"):
            state = obs["state"]
        print(f"{m['id']:<16} {board:<20} {str(m.get('watched',False)):<8} {m.get('status',''):<10} {state:<12} {m.get('note','')}")
    return 0

def cmd_watch(args):
    err = election_required_error(args.where, args.words)
    if err:
        print(f"error: {err}", file=sys.stderr); return 2
    root = Path(args.inventory_root) if args.inventory_root else None
    data = load_inventory(root)
    m = _find_machine(data, args.id)
    if not m:
        print(f"error: {args.id} not found", file=sys.stderr); return 1
    if m.get("status") == "retired":
        print(f"error: {args.id} is retired — cannot watch", file=sys.stderr); return 1
    # lock gate: production/frozen needs gate recorded
    lock = m.get("lock","none")
    if lock in ("production","frozen") and not m.get("gate"):
        print(f"error: {args.id} lock={lock} needs gate recorded before watch (ask board architect)", file=sys.stderr); return 1
    m["watched"] = True
    m["election"] = {"choice":"watch","by":"operator","at":datetime.now(timezone.utc).isoformat(),"words":args.words,"where":args.where}
    save_inventory(data, root)
    append_change("watch", args.id, args.words, args.where, root)
    print(f"{args.id} watched")
    return 0

def cmd_unwatch(args):
    err = election_required_error(args.where, args.words)
    if err:
        print(f"error: {err}", file=sys.stderr); return 2
    root = Path(args.inventory_root) if args.inventory_root else None
    data = load_inventory(root)
    m = _find_machine(data, args.id)
    if not m:
        print(f"error: {args.id} not found", file=sys.stderr); return 1
    m["watched"] = False
    m["election"] = {"choice":"unwatch","by":"operator","at":datetime.now(timezone.utc).isoformat(),"words":args.words,"where":args.where}
    save_inventory(data, root)
    append_change("unwatch", args.id, args.words, args.where, root)
    print(f"{args.id} unwatched")
    return 0

def cmd_add(args):
    root = Path(args.inventory_root) if args.inventory_root else None
    data = load_inventory(root)
    if _find_machine(data, args.id):
        print(f"error: {args.id} already exists", file=sys.stderr); return 1
    m = {
        "id": args.id,
        "kind": args.kind or "server",
        "environment": args.environment,
        "address": args.address or args.id,
        "access": args.access or "ssh",
        "lock": args.lock or "none",
        "credential": args.credential,
        "note": args.note or "",
        "status": "active",
        "watched": False,
        "election": {"choice":None,"by":None,"at":None,"words":None,"where":None},
        "observed": {},
    }
    verr = validate_entry(m)
    if verr:
        print(f"error: {verr}", file=sys.stderr); return 2
    data.setdefault("machines", []).append(m)
    save_inventory(data, root)
    append_change("add", args.id, None, None, root)
    print(f"{args.id} added (watched: false — say 'watch {args.id}' to start)")
    return 0

def cmd_retire(args):
    err = election_required_error(args.where, args.words)
    if err:
        print(f"error: {err}", file=sys.stderr); return 2
    root = Path(args.inventory_root) if args.inventory_root else None
    data = load_inventory(root)
    m = _find_machine(data, args.id)
    if not m:
        print(f"error: {args.id} not found", file=sys.stderr); return 1
    m["status"] = "retired"
    m["watched"] = False
    m["election"] = {"choice":"retire","by":"operator","at":datetime.now(timezone.utc).isoformat(),"words":args.words,"where":args.where}
    save_inventory(data, root)
    append_change("retire", args.id, args.words, args.where, root)
    print(f"{args.id} retired")
    return 0

def main():
    ap = argparse.ArgumentParser(prog="hw")
    ap.add_argument("--inventory-root", default=None, help="inventory dir (default ~/.hermes/inventory)")
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("list", help="list machines")
    p.add_argument("--board", default=None)
    p.set_defaults(fn=cmd_list)
    p = sub.add_parser("watch", help="watch a machine")
    p.add_argument("id"); p.add_argument("--words", default=None); p.add_argument("--where", default=None)
    p.set_defaults(fn=cmd_watch)
    p = sub.add_parser("unwatch", help="unwatch")
    p.add_argument("id"); p.add_argument("--words", default=None); p.add_argument("--where", default=None)
    p.set_defaults(fn=cmd_unwatch)
    p = sub.add_parser("add", help="add machine")
    p.add_argument("id"); p.add_argument("--environment", required=True); p.add_argument("--address", default=None)
    p.add_argument("--access", default="ssh"); p.add_argument("--kind", default="server"); p.add_argument("--lock", default="none")
    p.add_argument("--note", default=""); p.add_argument("--credential", default=None)
    p.set_defaults(fn=cmd_add)
    p = sub.add_parser("retire", help="retire")
    p.add_argument("id"); p.add_argument("--words", default=None); p.add_argument("--where", default=None)
    p.set_defaults(fn=cmd_retire)
    args = ap.parse_args()
    return args.fn(args)

if __name__ == "__main__":
    sys.exit(main() or 0)
