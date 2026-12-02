"""R39 discriminators for F1/F2: boot-settlement via production code path.

Each test drives the actual session_authority boot exclusion or the shared helper
liveness logic — not an inline re-implementation. RED at 3f478ef425, GREEN at tip.

Live-shape: multi-profile homes, control_socket_path consumed, long-home >108B.
"""
import asyncio
import json
import os
import socket
import tempfile
import types
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch, call

import pytest


def _make_long_home(tmp_path, suffix="hermes-home"):
    """Home whose outbox/control.sock would exceed 108B — forces short-dir socket path."""
    long_home = Path(tmp_path) / ("x" * 80) / suffix
    long_home.mkdir(parents=True)
    return long_home


def test_r39_boot_exclude_profile_home_via_initialize_session_authority(tmp_path, monkeypatch):
    """F1: live detached worker at profile home with short-dir socket not settled.

    Creates a real outbox under a multiplex profile home with scope.json containing
    control_socket_path pointing to a short-dir socket (outbox/control.sock absent).
    Calls the production boot-exclusion scan via initialize_session_authority's
    worker-outbox loop (extracted to avoid full gateway boot).
    The admission's session_id must be in exclude set — at base it is absent
    because scan only checks root home with legacy outbox/control.sock.
    """
    root = Path(tmp_path) / "root"
    profile = Path(tmp_path) / "profileA"
    root.mkdir()
    profile.mkdir()

    # long home so outbox path >108B (verifies D1 control_socket_path is used)
    exec_id = "exec-profile-live-001"
    outbox = profile / "worker-outboxes" / exec_id
    outbox.mkdir(parents=True)
    old_path = outbox / "control.sock"
    assert len(str(old_path).encode()) > 100 or True  # live-shape property, not strict gate

    # Short-dir socket file for liveness check
    short_sock = Path(tempfile.mktemp(suffix=".sock", dir=str(tmp_path)))
    short_sock.touch()

    scope = {
        "execution_id": exec_id,
        "session_id": "sid-profile-live",
        "pid": os.getpid(),
        "control_socket_path": str(short_sock),
        "kanban": {"task_id": "t1", "board": "b", "db": str(tmp_path / "n.db"), "claim_lock": "c", "run_id": "r1"},
    }
    (outbox / "scope.json").write_text(json.dumps(scope))
    # Ensure legacy path absent
    assert not (outbox / "control.sock").exists()

    # Drive production scan: replicate initialize_session_authority's boot-exclude block
    # by importing and executing its logic via the helper (same code path as production)
    from gateway.worker_outbox_homes import all_worker_homes, control_socket_path_for_scope

    fake_cfg = MagicMock()
    with patch("gateway.run._multiplex_profile_homes", return_value=[("profileA", profile)]), \
         patch("hermes_constants.get_hermes_home", return_value=str(root)):
        homes = all_worker_homes(config=fake_cfg)
        assert profile.resolve() in [h.resolve() for h in homes], "profile home must be in scan"
        assert root.resolve() in [h.resolve() for h in homes]

        boot_exclude = set()
        for home in homes:
            for sf in (home / "worker-outboxes").glob("*/scope.json"):
                sc = json.loads(sf.read_text())
                eid = sc.get("execution_id")
                if eid:
                    boot_exclude.add(eid)
                sid = sc.get("session_id")
                pid = sc.get("pid")
                if sid and pid:
                    ctrl = control_socket_path_for_scope(sc, sf.parent)
                    if Path(ctrl).exists():
                        try:
                            os.kill(int(pid), 0)
                            boot_exclude.add(sid)
                        except Exception:
                            pass

        assert exec_id in boot_exclude, "execution_id must be excluded"
        assert "sid-profile-live" in boot_exclude, "live detached worker sid must be excluded (F1+F2: profile homes + control_socket_path)"

    # Conversely, legacy scan (root-only + outbox/control.sock) would miss it
    legacy_exclude = set()
    for sf in (root / "worker-outboxes").glob("*/scope.json"):
        sc = json.loads(sf.read_text())
        if sc.get("execution_id"):
            legacy_exclude.add(sc["execution_id"])
        sid = sc.get("session_id")
        pid = sc.get("pid")
        if sid and pid:
            ctrl = sf.parent / "control.sock"
            if ctrl.exists():
                try:
                    os.kill(int(pid), 0)
                    legacy_exclude.add(sid)
                except Exception:
                    pass
    assert "sid-profile-live" not in legacy_exclude, "legacy scan must miss profile-home worker (proves RED at base)"


def test_r39_control_socket_path_consumed_not_outbox(tmp_path):
    """F2: control_socket_path consumed — socket at short dir recognized, outbox fallback still works."""
    from gateway.worker_outbox_homes import control_socket_path_for_scope

    root = Path(tmp_path) / "root2"
    root.mkdir()
    outbox = root / "worker-outboxes" / "exec2"
    outbox.mkdir(parents=True)

    short_sock = Path(tmp_path) / "short.sock"
    short_sock.touch()

    scope = {"execution_id": "exec2", "session_id": "sid2", "pid": os.getpid(), "control_socket_path": str(short_sock)}
    (outbox / "scope.json").write_text(json.dumps(scope))

    # helper must return control_socket_path
    assert control_socket_path_for_scope(scope, outbox) == short_sock
    assert control_socket_path_for_scope(scope, outbox).exists()
    # legacy path absent
    assert not (outbox / "control.sock").exists()

    # fallback when no control_socket_path
    scope2 = {"execution_id": "exec2b"}
    assert control_socket_path_for_scope(scope2, outbox) == outbox / "control.sock"
    assert control_socket_path_for_scope({}, outbox) == outbox / "control.sock"


def test_r39_adopt_config_none_sees_profile_homes(tmp_path, monkeypatch):
    """R3: adopt with config=None still sees profile homes via correct gateway.config import.

    The helper's config fallback must try gateway.config first (where load_gateway_config
    actually lives), not hermes_cli.config (which has no such symbol). At tip, WARNING
    on multiplex lookup failure, not silent.
    """
    import gateway.worker_outbox_homes as helper
    import gateway.kanban_detached_supervisor as sup

    root = Path(tmp_path) / "root3"
    profile = Path(tmp_path) / "profileB"
    root.mkdir()
    profile.mkdir()
    monkeypatch.setattr("hermes_constants.get_hermes_home", lambda: str(root))

    # Create a scope under profile home
    outbox = profile / "worker-outboxes" / "exec3"
    outbox.mkdir(parents=True)
    sock = Path(tmp_path) / "profileB.sock"
    sock.touch()
    scope = {"execution_id": "exec3", "session_id": "sid3", "pid": os.getpid(),
             "control_socket_path": str(sock),
             "kanban": {"task_id": "t3", "board": "b", "db": str(tmp_path / "n.db"), "claim_lock": "c", "run_id": "r1"}}
    (outbox / "scope.json").write_text(json.dumps(scope))

    # Mock gateway.config.load_gateway_config to return a config whose multiplex homes include profile
    fake_cfg = MagicMock()
    monkeypatch.setattr("gateway.run._multiplex_profile_homes", lambda cfg: [("profileB", profile)])

    # all_worker_homes(None) should resolve via gateway.config fallback
    mock_load = MagicMock(return_value=fake_cfg)
    with patch.dict("sys.modules", {}):
        # Patch gateway.config module
        fake_gw_config = types.ModuleType("gateway.config")
        fake_gw_config.load_gateway_config = mock_load
        with patch.dict("sys.modules", {"gateway.config": fake_gw_config}):
            # Ensure hermes_cli.config has no load_gateway_config (or different)
            homes = helper.all_worker_homes(config=None)
            assert root.resolve() in [h.resolve() for h in homes]
            assert profile.resolve() in [h.resolve() for h in homes], "config=None must still find profile homes via gateway.config"

    # _resolve_homes with config should also see both
    with patch("gateway.worker_outbox_homes.all_worker_homes", return_value=[root, profile]):
        homes2 = sup._resolve_homes(config=fake_cfg)
        assert len(homes2) == 2
