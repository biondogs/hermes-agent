"""T12 leg3: preflight refuses on renamed column, passes on unchanged, warns on new kind."""
import subprocess, pathlib, tempfile, os, sys, json

REPO = str(pathlib.Path.home() / ".hermes/hermes-agent")
CHECKER = pathlib.Path(__file__).parent.parent.parent / "preflight" / "feedd_update_preflight.py"

def run_checker(ref):
    r = subprocess.run([sys.executable, str(CHECKER), "--repo", REPO, "--ref", ref], capture_output=True, text=True)
    return r.returncode, r.stdout, r.stderr

# We test via synthetic temp repos to avoid mutating live repo
def make_temp_repo_with_schema(tasks_cols):
    td = tempfile.mkdtemp()
    subprocess.check_call(["git","init","-q", td])
    subprocess.check_call(["git","-C", td, "config","user.email","t@t"], stdout=subprocess.DEVNULL)
    subprocess.check_call(["git","-C", td, "config","user.name","t"], stdout=subprocess.DEVNULL)
    os.makedirs(f"{td}/hermes_cli", exist_ok=True)
    cols_sql = ",\n".join(f"    {c} TEXT" for c in tasks_cols)
    # include task_events minimal
    src = f"CREATE TABLE tasks (\n{cols_sql}\n);\nCREATE TABLE task_events (id INTEGER PRIMARY KEY, task_id TEXT, kind TEXT, payload TEXT, created_at INTEGER);\nCREATE TABLE task_links (child_id TEXT, parent_id TEXT);\n"
    pathlib.Path(f"{td}/hermes_cli/kanban_db.py").write_text(src)
    subprocess.check_call(["git","-C", td, "add","."], stdout=subprocess.DEVNULL)
    subprocess.check_call(["git","-C", td, "commit","-qm","init"], stdout=subprocess.DEVNULL)
    sha = subprocess.check_output(["git","-C", td, "rev-parse","HEAD"], text=True).strip()
    return td, sha

def test_preflight_refuses_on_missing_column():
    full = ["id","title","assignee","status","block_kind","current_run_id","last_heartbeat_at","body","created_at","started_at"]
    missing = [c for c in full if c != "assignee"]  # remove assignee
    td, sha = make_temp_repo_with_schema(missing)
    # direct
    r = subprocess.run([sys.executable, str(CHECKER), "--repo", td, "--ref", sha], capture_output=True, text=True)
    assert r.returncode != 0, f"should refuse on missing assignee, got {r.returncode} {r.stderr}"
    assert "assignee" in r.stderr.lower(), f"reason must name column, got {r.stderr}"

def test_preflight_passes_on_unchanged():
    full = ["id","title","assignee","status","block_kind","current_run_id","last_heartbeat_at","body","created_at","started_at"]
    td, sha = make_temp_repo_with_schema(full)
    r = subprocess.run([sys.executable, str(CHECKER), "--repo", td, "--ref", sha], capture_output=True, text=True)
    assert r.returncode == 0, f"unchanged should pass: {r.stderr}"

def test_preflight_new_kind_warns_but_passes():
    full = ["id","title","assignee","status","block_kind","current_run_id","last_heartbeat_at","body","created_at","started_at"]
    td, sha = make_temp_repo_with_schema(full)
    # inject new kind marker into file and amend
    p = pathlib.Path(f"{td}/hermes_cli/kanban_db.py")
    p.write_text(p.read_text() + "\n# new_kind_test_marker frobnicate\n")
    subprocess.check_call(["git","-C", td, "commit","-qam","newkind"], stdout=subprocess.DEVNULL)
    sha2 = subprocess.check_output(["git","-C", td, "rev-parse","HEAD"], text=True).strip()
    r = subprocess.run([sys.executable, str(CHECKER), "--repo", td, "--ref", sha2], capture_output=True, text=True)
    assert r.returncode == 0, f"new kind should pass: {r.stderr}"
    assert "warning" in r.stderr.lower(), f"new kind should warn, got {r.stderr}"
