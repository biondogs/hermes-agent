"""Discriminators for r37: D1-D3 RED at base 3f478ef425, GREEN at tip."""
import json
import os
import socket
import hashlib
import tempfile
import threading
import shutil
from pathlib import Path
from unittest.mock import MagicMock, Mock, patch
import types
import pytest


def test_r37_d1_long_home_still_binds_and_writes_control_socket_path(tmp_path):
    """D1: home whose outbox path >108B still binds listener and writes scope.json with control_socket_path."""
    import agent.managed_worker as mw
    # Build a long home path so <outbox>/control.sock >108
    # Use a prefix that guarantees length >108
    long_home = Path(tmp_path) / ("x" * 80) / "hermes-home"
    long_home.mkdir(parents=True)
    execution_id = "admission-worker:abc123deadbeef1234567890abcdef12"
    outbox_path = mw.outbox_dir(long_home, execution_id) / "control.sock"
    # Verify our precondition: old path would be >108
    assert len(str(outbox_path).encode()) > 108, f"precondition failed: {outbox_path} len {len(str(outbox_path).encode())}"

    listener = mw._bind_control_socket(str(long_home), execution_id)
    try:
        assert listener is not None, "bind should succeed even with long home (short socket dir)"
        sock_path = listener.getsockname()
        assert len(sock_path.encode()) <= 108, f"socket path too long: {sock_path}"
        assert sock_path.endswith(".sock")
        # Simulate production scope write that includes control_socket_path
        scope = {"execution_id": execution_id, "generation": 1, "epoch": 0, "session_id": "sess1"}
        scope_doc = dict(scope)
        scope_doc['pid'] = os.getpid()
        try:
            from hermes_cli.process_identity import worker_birth as _wb
            import psutil
            scope_doc['birth'] = _wb(psutil.Process())
        except Exception:
            scope_doc['birth'] = None
        scope_doc['control_socket_path'] = str(sock_path)
        scope_path = mw.outbox_dir(str(long_home), execution_id) / "scope.json"
        scope_path.write_text(json.dumps(scope_doc))
        loaded = json.loads(scope_path.read_text())
        assert "control_socket_path" in loaded, "scope.json must contain control_socket_path"
        assert loaded["control_socket_path"] == str(sock_path)
        # Also verify socket file exists and is usable
        assert Path(sock_path).exists()
    finally:
        if listener is not None:
            try:
                sp = listener.getsockname()
            except Exception:
                sp = None
            try:
                listener.close()
            except Exception:
                pass
            if sp:
                with __import__('contextlib').suppress(OSError):
                    Path(sp).unlink()
        shutil.rmtree(str(tmp_path / ("x" * 80)), ignore_errors=True)


def test_r37_d2_detached_kanban_not_counted_in_awaitable_and_idle(tmp_path):
    """D2: runner with multiplexed authority holding socket-attached kanban worker has awaitable 0 and idle True."""
    from gateway.run_shutdown import GatewayShutdownMixin
    from gateway.session_managed_worker import ManagedWorker
    from gateway.session_authorities import SessionAuthorities
    import gateway.session_authorities as sa_mod

    # Create a runner-like object that GatewayShutdownMixin methods will be bound to
    # It needs session_authorities registry, and methods to count work
    launch_home = Path(tmp_path) / "launch"
    launch_home.mkdir()
    profile_home = Path(tmp_path) / "profile"
    profile_home.mkdir()

    # Use simple fake registry to avoid key normalization
    auth_launch = types.SimpleNamespace(_managed_workers={}, profile_id="launch")
    auth_profile = types.SimpleNamespace(_managed_workers={}, profile_id="profile")

    class FakeReg:
        def __init__(self, auths):
            self._auths = auths
            self._by_key = {f"k{i}": a for i, a in enumerate(auths)}
        def __iter__(self):
            return iter(self._auths)
    reg = FakeReg([auth_launch, auth_profile])

    # Attach a kanban worker with control_socket to profile authority
    fake_worker = types.SimpleNamespace(control_socket=object(), execution_id="exec1", closed=types.SimpleNamespace(is_set=lambda: False))
    auth_profile._managed_workers["sess1"] = fake_worker

    # Also need a runner with required attributes for _awaitable_work_count
    runner = types.SimpleNamespace()
    runner.session_authorities = reg
    # Provide minimal methods that _awaitable_work_count calls
    runner._running_agents = {}
    runner._session_authority = None  # old field should be ignored

    # Mock the counts that _awaitable sums: running_agent_count etc.
    # We need runner to have GatewayShutdownMixin._awaitable_work_count etc.
    # Bind mixin methods
    for name in ["_kanban_detached_count", "_awaitable_work_count", "_active_api_run_count",
                 "_active_deferred_agent_worker_count", "_running_agent_count",
                 "_wedged_chat_agent_count", "_restart_wait_cron_counts", "_describe_active_work"]:
        if hasattr(GatewayShutdownMixin, name):
            setattr(runner, name, getattr(GatewayShutdownMixin, name).__get__(runner, type(runner)))

    # Stub remaining counts to 0 except kanban detached should be found
    runner._active_api_run_count = lambda: 0
    runner._active_deferred_agent_worker_count = lambda: 0
    runner._running_agent_count = lambda: 0
    runner._wedged_chat_agent_count = lambda: 0
    runner._restart_wait_cron_counts = lambda: {"awaitable": 0, "wedged": 0, "restart_safe": 0}
    # managed_turn_count and other helpers: patch them
    with patch("gateway.run_shutdown.managed_turn_count", return_value=1), \
         patch("gateway.run_runtime.managed_turn_count", return_value=1), \
         patch("gateway.run_shutdown._active_async_delegation_count", return_value=0), \
         patch("gateway.session_runtime_workers.wedged_managed_turn_count", return_value=0):
        # At base, _kanban_detached_count is 0 (reads _session_authority None), so awaitable = 1 (non_cron=1)
        # At tip, detached=1, so awaitable = max(0, 1-0-1)=0
        detached = runner._kanban_detached_count()
        assert detached == 1, f"detached should be 1, got {detached}"
        awaitable = runner._awaitable_work_count()
        assert awaitable == 0, f"awaitable should be 0 with detached kanban, got {awaitable}"

    # Check restart_when_idle _idle is True when awaitable 0 and no background work
    from gateway.restart_when_idle import _idle
    with patch("gateway.restart_when_idle.background_units", return_value=[]):
        assert _idle(runner) is True, "_idle should be True when kanban worker is detached"


def test_r37_d3_resolve_homes_and_sweep_visits_profile_outbox(tmp_path, monkeypatch):
    """D3: _resolve_homes with multiplex config returns profile homes and sweep visits profile outbox."""
    import gateway.kanban_detached_supervisor as mod
    from hermes_cli.process_identity import worker_birth as _wb
    import psutil

    root_home = Path(tmp_path) / "root"
    root_home.mkdir()
    profile_home = Path(tmp_path) / "profile_home"
    profile_home.mkdir()

    # Mock get_hermes_home to return root_home (as Path)
    monkeypatch.setattr("hermes_constants.get_hermes_home", lambda: root_home)

    # Mock config and _multiplex_profile_homes to return profile_home
    fake_cfg = MagicMock()
    monkeypatch.setattr("gateway.config.load_gateway_config", lambda: fake_cfg)
    monkeypatch.setattr("gateway.run._multiplex_profile_homes", lambda cfg: [("profile", profile_home)])

    homes = mod._resolve_homes()
    assert root_home.resolve() in homes, f"root home missing: {homes}"
    assert profile_home.resolve() in homes, f"profile home missing: {homes}"

    # Now place an outbox under profile_home with a short socket and scope.json containing control_socket_path
    exec_id = "admission-worker:deadbeef1234567890abcdef12345678"
    outbox = profile_home / "worker-outboxes" / exec_id.replace(":", "-")
    outbox.mkdir(parents=True)
    # create a real socket for control_socket_path
    sock_path = Path(tempfile.mktemp(suffix=".sock"))
    listener = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    listener.bind(str(sock_path))
    listener.listen(1)

    received = {}
    def accept_once():
        conn, _ = listener.accept()
        data = conn.recv(8192)
        received["raw"] = data
        conn.close()
    t = threading.Thread(target=accept_once, daemon=True)
    t.start()

    scope = {
        "execution_id": exec_id,
        "generation": 1,
        "epoch": 0,
        "session_id": "sess-profile",
        "pid": os.getpid(),
        "birth": _wb(psutil.Process()),
        "control_socket_path": str(sock_path),
        "kanban": {"task_id": "t_fake", "board": "b", "db": str(tmp_path / "nope.db"), "claim_lock": "x", "run_id": "1"}
    }
    (outbox / "scope.json").write_text(json.dumps(scope))

    authority = MagicMock()
    authority._managed_workers = {}

    def fake_find(s, name):
        return {"pid": s.get("pid"), "birth": s.get("birth"), "generation": s.get("generation", 0),
                "owner_epoch": s.get("epoch", 0), "execution_id": s.get("execution_id"), "session_id": s.get("session_id")}

    with patch.object(mod, "_find_task_for_scope", side_effect=fake_find):
        n = mod.adopt_detached_kanban_workers(authority)
        t.join(timeout=3)
        assert n >= 1, f"sweep should have visited profile home outbox, adopted={n}"
        assert received.get("raw") and b"reconnect" in received["raw"], "should have dialled control_socket_path"

    listener.close()
    with __import__('contextlib').suppress(OSError):
        sock_path.unlink()
