"""
Per-board export layout: feed/boards/<slug>/state.json, feed/estate/state.json, transitions.jsonl, generated_at on every export.
"""
from __future__ import annotations
import json, time, os
from pathlib import Path
from datetime import datetime, timezone

def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()

def export_board(feed_root: Path, board: str, cards: list[dict], feed_epoch: int) -> Path:
    d = Path(feed_root) / "boards" / board
    d.mkdir(parents=True, exist_ok=True)
    moving = sum(1 for c in cards if c.get("phase") == "moving")
    waiting = sum(1 for c in cards if c.get("phase") == "waiting")
    stalled = sum(1 for c in cards if c.get("phase") == "stalled")
    unknown = sum(1 for c in cards if c.get("phase") == "unknown")
    payload = {
        "board": board,
        "generated_at": _now_iso(),
        "feed_epoch": feed_epoch,
        "counts": {"moving": moving, "waiting": waiting, "stalled": stalled, "unknown": unknown, "total": len(cards)},
        "cards": cards,
    }
    p = d / "state.json"
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(payload, indent=2))
    tmp.rename(p)
    return p

def export_estate(feed_root: Path, per_board: dict[str, list[dict]], feed_epoch: int, extras: dict | None = None, health: dict | None = None) -> Path:
    d = Path(feed_root) / "estate"
    d.mkdir(parents=True, exist_ok=True)
    boards = {}
    all_stalled = []
    all_waiting = []
    for board, cards in per_board.items():
        boards[board] = {
            "moving": sum(1 for c in cards if c.get("phase") == "moving"),
            "waiting": sum(1 for c in cards if c.get("phase") == "waiting"),
            "stalled": sum(1 for c in cards if c.get("phase") == "stalled"),
        }
        all_stalled.extend([c for c in cards if c.get("phase") == "stalled"])
        all_waiting.extend([c for c in cards if c.get("phase") == "waiting"])
    if health is not None:
        extras = {**(extras or {}), "health": health}
    payload = {
        "generated_at": _now_iso(),
        "feed_epoch": feed_epoch,
        "boards": boards,
        "stalled": all_stalled,
        "waiting": all_waiting,
        **(extras or {}),
    }
    p = d / "state.json"
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(payload, indent=2))
    tmp.rename(p)
    return p

def append_transitions(feed_root: Path, board: str, transitions: list[dict]) -> Path:
    d = Path(feed_root) / "boards" / board
    d.mkdir(parents=True, exist_ok=True)
    p = d / "transitions.jsonl"
    with p.open("a") as f:
        for t in transitions:
            f.write(json.dumps(t) + "\n")
    return p
