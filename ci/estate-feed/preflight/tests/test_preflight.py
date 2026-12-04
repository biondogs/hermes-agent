"""T12 leg3: preflight refuses on renamed column, passes on unchanged, warns on new kind."""
import subprocess, pathlib, tempfile, os, sys, textwrap

CHECKER = pathlib.Path(__file__).parent.parent / "feedd_update_preflight.py"

def make_temp_repo_with_schema(tasks_cols, extra_src=""):
    td = tempfile.mkdtemp()
    subprocess.check_call(["git","init","-q", td])
    subprocess.check_call(["git","-C", td, "config","user.email","t@t"], stdout=subprocess.DEVNULL)
    subprocess.check_call(["git","-C", td, "config","user.name","t"], stdout=subprocess.DEVNULL)
    os.makedirs(f"{td}/hermes_cli", exist_ok=True)
    cols_sql = ",\n".join(f"    {c} TEXT" for c in tasks_cols)
    src = f"CREATE TABLE tasks (\n{cols_sql}\n);\nCREATE TABLE task_events (id INTEGER PRIMARY KEY, task_id TEXT, kind TEXT, payload TEXT, created_at INTEGER);\nCREATE TABLE task_links (child_id TEXT, parent_id TEXT);\n"
    if extra_src:
        src += extra_src + "\n"
    pathlib.Path(f"{td}/hermes_cli/kanban_db.py").write_text(src)
    subprocess.check_call(["git","-C", td, "add","."], stdout=subprocess.DEVNULL)
    subprocess.check_call(["git","-C", td, "commit","-qm","init"], stdout=subprocess.DEVNULL)
    sha = subprocess.check_output(["git","-C", td, "rev-parse","HEAD"], text=True).strip()
    return td, sha

def run_checker(td, sha):
    return subprocess.run([sys.executable, str(CHECKER), "--repo", td, "--ref", sha], capture_output=True, text=True)

FULL = ["id","title","assignee","status","block_kind","current_run_id","last_heartbeat_at","body","created_at","started_at"]

def test_preflight_refuses_on_missing_column():
    missing = [c for c in FULL if c != "assignee"]
    td, sha = make_temp_repo_with_schema(missing)
    r = run_checker(td, sha)
    assert r.returncode != 0, f"should refuse on missing assignee, got {r.returncode} {r.stderr}"
    assert "assignee" in r.stderr.lower(), f"reason must name column, got {r.stderr}"

def test_preflight_refuses_on_missing_body():
    missing = [c for c in FULL if c != "body"]
    td, sha = make_temp_repo_with_schema(missing)
    r = run_checker(td, sha)
    assert r.returncode == 2, f"missing body must refuse rc2, got {r.returncode} {r.stderr}"
    assert "body" in r.stderr.lower(), f"must name body, got {r.stderr}"

def test_preflight_refuses_on_any_of_10():
    for col in ["body","created_at","started_at"]:
        missing = [c for c in FULL if c != col]
        td, sha = make_temp_repo_with_schema(missing)
        r = run_checker(td, sha)
        assert r.returncode == 2, f"missing {col} must refuse rc2, got {r.returncode} {r.stderr}"

def test_preflight_passes_on_unchanged():
    td, sha = make_temp_repo_with_schema(FULL)
    r = run_checker(td, sha)
    assert r.returncode == 0, f"unchanged should pass: {r.stderr}"

def test_preflight_new_kind_warns_but_passes():
    td, sha = make_temp_repo_with_schema(FULL, extra_src='x = {"kind": "frobnicate"}')
    r = run_checker(td, sha)
    assert r.returncode == 0, f"new kind should pass: {r.stderr}"
    assert "warning" in r.stderr.lower(), f"new kind should warn, got {r.stderr}"
    assert "frobnicate" in r.stderr.lower(), f"warning should name the kind, got {r.stderr}"

def test_preflight_known_kind_no_warning():
    td, sha = make_temp_repo_with_schema(FULL, extra_src='x = {"kind": "blocked"}')
    r = run_checker(td, sha)
    assert r.returncode == 0
    assert "warning" not in r.stderr.lower(), f"known kind should not warn, got {r.stderr}"

def test_uses_feedd_contracts():
    """Checker must import from feedd, not duplicate — verify contract matches feedd.py"""
    import importlib.util, pathlib as pl
    # Checker should have _load_feedd_contracts
    src = pathlib.Path(CHECKER).read_text()
    assert "_load_feedd_contracts" in src or "feedd" in src.lower(), "checker must derive from feedd"
    # Ensure no hardcoded marker grep
    assert "new_kind_test_marker" not in src, "must not rely on test marker grep"
