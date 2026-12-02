"""Consumer-routing discriminator: profile-home kanban worker survives kill sweep,
root orphan dies. RED at r39 tip c262c8932a, GREEN at r41 tip."""
import json
import subprocess
import sys
import time
import types
from types import SimpleNamespace


def test_consumer_routing_profile_survives_root_orphan_dies(tmp_path, monkeypatch):
    from gateway.run_shutdown import GatewayShutdownMixin

    root = tmp_path / "root"
    root.mkdir()
    profile = tmp_path / "profileHome"
    profile.mkdir()

    kanban_uuid = "cccccccc-0000-4000-a000-000000000003"
    kanban_sid = "local-cccccccccccccccccccccccccccccccccccccccccccccccccccccccccccc"

    outbox = profile / "worker-outboxes" / "exec-probe5"
    outbox.mkdir(parents=True)
    (outbox / "scope.json").write_text(json.dumps({
        "session_id": kanban_sid,
        "execution_id": "exec-probe5",
        "kanban": {"task_id": kanban_uuid, "board": "test"},
    }))
    worker = subprocess.Popen(["sleep", "60"])
    (profile / "processes.json").write_text(json.dumps([{
        "pid": worker.pid,
        "session_id": "probe-worker-1",
        "session_key": "agent:main:local:dm:" + kanban_sid,
        "parent_session_id": kanban_sid,
        "owner_task_id": kanban_uuid,
    }]))

    orphan = subprocess.Popen(["sleep", "60"])
    (root / "processes.json").write_text(json.dumps([{
        "pid": orphan.pid,
        "session_id": "probe-orphan-1",
        "session_key": "orphan-key",
        "parent_session_id": "",
        "owner_task_id": "no-kanban-task",
    }]))

    fake_run = types.ModuleType("gateway.run")
    fake_run._multiplex_profile_homes = lambda cfg: [("probeProfile", profile)]
    fake_rt = types.ModuleType("gateway.run_runtime")
    fake_rt._authorities = lambda runner: []
    monkeypatch.setitem(sys.modules, "gateway.run", fake_run)
    monkeypatch.setitem(sys.modules, "gateway.run_runtime", fake_rt)
    monkeypatch.setattr("hermes_constants.get_hermes_home", lambda: root)

    import tools.process_registry as pr
    monkeypatch.setattr(pr, "kill_all", lambda **kw: 0, raising=False)
    monkeypatch.setattr("cron.scheduler.mark_running_jobs_interrupted", lambda reason: [])

    fake_cfg = SimpleNamespace()
    GatewayShutdownMixin._stop_kill_tool_subprocesses(
        "probe", runner=SimpleNamespace(config=fake_cfg)
    )

    deadline = time.time() + 20
    while time.time() < deadline and orphan.poll() is None:
        time.sleep(0.25)
    orphan_dead_via_gateway = orphan.poll() is not None
    time.sleep(0.3)
    worker_alive = worker.poll() is None
    # cleanup (after attribution)
    try:
        orphan.kill()
        orphan.wait(timeout=2)
    except Exception:
        pass
    try:
        worker.kill()
        worker.wait(timeout=2)
    except Exception:
        pass

    assert orphan_dead_via_gateway, (
        "F-2 regression: root orphan ckpt row survived gateway stop — "
        "_load_checkpoint_rows returned [] (dead sweep)"
    )
    assert worker_alive, (
        "F-3 regression: live profile-home kanban worker's ckpt row was KILLED — "
        "exclusion scans did not route through all_worker_homes "
        f"(kanban worker pid was SIGTERMed; sid=probe-worker-1 task={kanban_uuid})"
    )
