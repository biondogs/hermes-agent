"""hw command tests."""
import tempfile, subprocess, sys, json, os
from pathlib import Path

ENV = dict(os.environ, PYTHONPATH="ci/estate-feed")
CWD = "/local/projects/software-co"

def _run_hw(*args, cwd="/local/projects/software-co/ci/estate-feed"):
    return subprocess.run([sys.executable, "-m", "hw.hw", *args], capture_output=True, text=True, cwd=cwd, env=dict(os.environ, PYTHONPATH="ci/estate-feed"))

def test_hw_list_and_add():
    with tempfile.TemporaryDirectory() as td:
        td = Path(td)
        r = _run_hw("--inventory-root", str(td), "list")
        assert r.returncode == 0, r.stderr
        r = _run_hw("--inventory-root", str(td), "add", "e03", "--environment", "core", "--address", "e03")
        assert r.returncode == 0, r.stderr
        r = _run_hw("--inventory-root", str(td), "list")
        assert "e03" in r.stdout

def test_hw_retire():
    with tempfile.TemporaryDirectory() as td:
        td=Path(td)
        _run_hw("--inventory-root", str(td), "add", "e03", "--environment", "core")
        r = _run_hw("--inventory-root", str(td), "retire", "e03", "--words", "retire e03", "--where", "c:1")
        assert r.returncode == 0, r.stderr

def test_hw_template_all_false():
    import yaml
    data = yaml.safe_load(Path("/local/projects/software-co/ci/estate-feed/templates/inventory-hardware.yaml.example").read_text())
    assert all(not m.get("watched") for m in data["machines"]), "template must be all watched:false"
    ids = {m["id"] for m in data["machines"]}
    assert "gpu413" not in ids and "gpu414" not in ids and "gpu415" not in ids

def test_hw_probe_no_state_changing():
    src = Path("/local/projects/software-co/ci/estate-feed/hwpulse/probe_linux.sh").read_text()
    for bad in ["docker ", "kubectl ", "systemctl restart", "nvidia-smi -r"]:
        assert bad not in src

def test_hw_prom_export():
    with tempfile.TemporaryDirectory() as td:
        td = Path(td)
        from hwpulse.export import export_prom
        hosts = [{"host":"e01","board":"default","state":"up","metrics":{"gpu_util":10,"gpu_temp":40,"disk_used_pct":30,"pool_healthy":True,"service_up":True},"age_seconds":5}]
        p = export_prom(td, hosts, {"gargantua01": 120})
        text = p.read_text()
        assert "estate_host_state" in text
        assert "estate_accel_util_percent" in text
        assert "estate_lane_age_seconds" in text

def test_hw_feedctl_hardware():
    with tempfile.TemporaryDirectory() as td:
        td=Path(td)
        p = td/"estate"/"hardware.json"
        p.parent.mkdir(parents=True)
        p.write_text(json.dumps({"generated_at":"2026-12-04T00:00:00+00:00","hosts":[{"host":"e01","state":"up","board":"default"}],"lane_age_seconds":{}}))
        r = subprocess.run([sys.executable, "/local/projects/software-co/ci/estate-feed/feedd/feedctl", "--feed-root", str(td), "hardware"], capture_output=True, text=True)
        assert r.returncode == 0 and "e01" in r.stdout, r.stderr+ r.stdout
