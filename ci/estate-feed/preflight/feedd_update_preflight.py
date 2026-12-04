#!/usr/bin/env python3
"""W3(c) preflight: check feedd's expected kanban schema vs candidate Hermes commit."""
from __future__ import annotations
import argparse, re, subprocess, sys, pathlib

def _load_feedd_contracts():
    feedd_dir = pathlib.Path(__file__).parent.parent / "feedd"
    src = (feedd_dir / "feedd.py").read_text()
    m = re.search(r"def probe_board_schema.*?expected\s*=\s*\{([^}]+)\}", src, re.DOTALL)
    if m:
        expected_tasks = set(re.findall(r'"(\w+)"', m.group(1)))
    else:
        expected_tasks = {"id","title","body","assignee","status","created_at","started_at","block_kind","current_run_id","last_heartbeat_at"}
    csrc = (feedd_dir / "classify.py").read_text()
    m2 = re.search(r"KNOWN_EVENT_KINDS\s*=\s*\{([^}]+)\}", csrc, re.DOTALL)
    if m2:
        known_kinds = set(re.findall(r'"(\w+)"', m2.group(1)))
    else:
        known_kinds = set()
    return expected_tasks, known_kinds

EXPECTED_TASKS_COLS, KNOWN_EVENT_KINDS = _load_feedd_contracts()
EXPECTED_TASKS_COLS_REQUIRED = EXPECTED_TASKS_COLS
EXPECTED_TASK_EVENTS_COLS = {"id", "task_id", "kind", "payload", "created_at"}
EXPECTED_TASK_LINKS_COLS = {"child_id", "parent_id"}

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

def extract_emitted_kinds(src: str) -> set[str]:
    kinds = set()
    for pat in [
        r'"kind"\s*:\s*"([a-z_]+)"',
        r"'kind'\s*:\s*'([a-z_]+)'",
        r"\bkind\s*=\s*[\"']([a-z_]+)[\"']",
    ]:
        for mm in re.finditer(pat, src, re.IGNORECASE):
            kinds.add(mm.group(1).lower())
    return kinds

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
    missing = EXPECTED_TASKS_COLS - cand_tasks
    if missing:
        col = sorted(missing)[0]
        print(f"preflight REFUSED: candidate schema missing column '{col}' that feedd reads (tasks.{col})", file=sys.stderr)
        return 2
    missing_e = EXPECTED_TASK_EVENTS_COLS - cand_events if cand_events else set()
    if missing_e:
        col = sorted(missing_e)[0]
        print(f"preflight REFUSED: candidate schema missing column '{col}' in task_events", file=sys.stderr)
        return 2
    emitted = extract_emitted_kinds(src)
    new_kinds = emitted - KNOWN_EVENT_KINDS
    if new_kinds:
        print(f"preflight WARNING: new event kind(s) {sorted(new_kinds)} detected; feedd will mark cards unknown(new-kind) - safe to proceed", file=sys.stderr)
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
