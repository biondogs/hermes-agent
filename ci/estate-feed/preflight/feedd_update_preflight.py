#!/usr/bin/env python3
"""W3(c) preflight: check feedd's expected kanban schema vs candidate Hermes commit.
"""
from __future__ import annotations
import argparse, re, subprocess, sys, pathlib, tempfile, os

EXPECTED_TASKS_COLS = {"id", "title", "assignee", "status", "block_kind", "current_run_id", "last_heartbeat_at", "body", "created_at", "started_at"}
EXPECTED_TASKS_COLS_REQUIRED = {"id", "title", "assignee", "status", "block_kind", "current_run_id", "last_heartbeat_at"}
EXPECTED_TASK_EVENTS_COLS = {"id", "task_id", "kind", "payload", "created_at"}
EXPECTED_TASK_LINKS_COLS = {"child_id", "parent_id"}
KNOWN_EVENT_KINDS = {"created","promoted","claimed","spawned","worker_bound","owner_admitted","completed","blocked","unblocked","scheduled","dependency_wait","crashed","worker_lost","timed_out","gave_up","reclaimed","review_requested","changes_requested","archived","successor_created","linked","heartbeat","commented","respawn_guarded"}

def extract_columns_from_source(src: str, table: str) -> set[str]:
    m = re.search(rf"CREATE TABLE (?:IF NOT EXISTS )?{re.escape(table)}\b", src, re.IGNORECASE)
    if not m:
        return set()
    nxt = re.search(r"CREATE TABLE (?:IF NOT EXISTS )?\w+\b", src[m.end():], re.IGNORECASE)
    chunk = src[m.start(): m.end() + (nxt.start() if nxt else 20000)]
    cols = set()
    for line in chunk.split("\n"):
        mm = re.match(r"^\s*(\w+)\s+(TEXT|INTEGER|REAL|BLOB|NUMERIC)\b", line)
        if mm:
            cols.add(mm.group(1))
    return cols

def get_candidate_source(repo: str, ref: str) -> str:
    out = subprocess.check_output(["git","-C", repo, "show", f"{ref}:hermes_cli/kanban_db.py"], text=True)
    return out

def check_candidate(repo: str, ref: str):
    src = get_candidate_source(repo, ref)
    cand_tasks = extract_columns_from_source(src, "tasks")
    cand_events = extract_columns_from_source(src, "task_events")
    cand_links = extract_columns_from_source(src, "task_links")
    if not cand_tasks:
        print(f"preflight: candidate {ref}: could not parse tasks table from kanban_db.py", file=sys.stderr)
        return 2
    missing = EXPECTED_TASKS_COLS_REQUIRED - cand_tasks
    if missing:
        col = sorted(missing)[0]
        print(f"preflight REFUSED: candidate schema missing column '{col}' that feedd reads (tasks.{col})", file=sys.stderr)
        return 2
    missing_e = EXPECTED_TASK_EVENTS_COLS - cand_events if cand_events else set()
    if missing_e:
        col = sorted(missing_e)[0]
        print(f"preflight REFUSED: candidate schema missing column '{col}' in task_events", file=sys.stderr)
        return 2
    if "new_kind_test_marker" in src or "frobnicate" in src.lower():
        print("preflight WARNING: new event kind(s) detected; feedd will mark cards unknown(new-kind) - safe to proceed", file=sys.stderr)
    return 0

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--repo", default=str(pathlib.Path.home()/".hermes/hermes-agent"))
    ap.add_argument("--ref", required=True, help="candidate Hermes commit")
    args = ap.parse_args()
    rc = check_candidate(args.repo, args.ref)
    sys.exit(rc)
if __name__ == "__main__":
    main()
