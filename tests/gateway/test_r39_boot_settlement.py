"""R39/R40 discriminators for F1/F2/F3/F4: boot-settlement via production code path.

Each test drives the actual production function — not an inline re-implementation.
RED at 3f478ef425 / at tip+session_authority reverted to r37 blob; GREEN at tip.

Live-shape: long home >108B via _make_long_home, multi-profile homes,
control_socket_path consumed, outbox path property preserved.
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


def test_r39_boot_exclude_profile_home_via_production(tmp_path, monkeypatch):
    """F1+F2+F4: live detached worker at long profile home excluded via production function.

    Uses _make_long_home so outbox path >108B; stages profile home with
    control_socket_path at short dir (outbox/control.sock absent); drives
    production collect_boot_excluded_ids directly; asserts revert-probe property
    (legacy root-only + outbox/control.sock) would miss it.
    """
    from gateway.session_authority import collect_boot_excluded_ids

    root = _make_long_home(tmp_path, suffix="root")
    profile = _make_long_home(tmp_path, suffix="profileA")

    exec_id = "exec-profile-live-001"
    outbox = profile / "worker-outboxes" / exec_id
    outbox.mkdir(parents=True)
    old_path = outbox / "control.sock"
    assert len(str(old_path).encode()) > 108, f"outbox path must exceed 108B live-shape, got {len(str(old_path).encode())}"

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
    assert not (outbox / "control.sock").exists()

    fake_cfg = MagicMock()
    fake_runner = MagicMock()
    fake_runner.config = fake_cfg
    with patch("gateway.run._multiplex_profile_homes", return_value=[("profileA", profile)]), \
         patch("hermes_constants.get_hermes_home", return_value=str(root)):
        excluded = collect_boot_excluded_ids(fake_runner)
        assert excluded is not None
        assert exec_id in excluded, "execution_id must be excluded"
        assert "sid-profile-live" in excluded, "live detached worker sid must be excluded (F1+F2: profile homes + control_socket_path)"

    # Legacy scan (root-only + outbox/control.sock) would miss it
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
    assert "sid-profile-live" not in legacy_exclude, "legacy scan must miss profile-home worker (proves RED at r37)"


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

    assert control_socket_path_for_scope(scope, outbox) == short_sock
    assert control_socket_path_for_scope(scope, outbox).exists()
    assert not (outbox / "control.sock").exists()

    scope2 = {"execution_id": "exec2b"}
    assert control_socket_path_for_scope(scope2, outbox) == outbox / "control.sock"
    assert control_socket_path_for_scope({}, outbox) == outbox / "control.sock"


def test_r39_adopt_config_none_sees_profile_homes(tmp_path, monkeypatch):
    """R3: adopt with config=None still sees profile homes via correct gateway.config import."""
    import gateway.worker_outbox_homes as helper
    import gateway.kanban_detached_supervisor as sup

    root = Path(tmp_path) / "root3"
    profile = Path(tmp_path) / "profileB"
    root.mkdir()
    profile.mkdir()
    monkeypatch.setattr("hermes_constants.get_hermes_home", lambda: str(root))

    outbox = profile / "worker-outboxes" / "exec3"
    outbox.mkdir(parents=True)
    sock = Path(tmp_path) / "profileB.sock"
    sock.touch()
    scope = {"execution_id": "exec3", "session_id": "sid3", "pid": os.getpid(),
             "control_socket_path": str(sock),
             "kanban": {"task_id": "t3", "board": "b", "db": str(tmp_path / "n.db"), "claim_lock": "c", "run_id": "r1"}}
    (outbox / "scope.json").write_text(json.dumps(scope))

    fake_cfg = MagicMock()
    monkeypatch.setattr("gateway.run._multiplex_profile_homes", lambda cfg: [("profileB", profile)])

    mock_load = MagicMock(return_value=fake_cfg)
    # patch dict to inject fake gateway.config; clear hermes_cli.config cache so helper retries
    with patch.dict("sys.modules", {}):
        fake_gw_config = types.ModuleType("gateway.config")
        setattr(fake_gw_config, "load_gateway_config", mock_load)
        with patch.dict("sys.modules", {"gateway.config": fake_gw_config}):
            homes = helper.all_worker_homes(config=None)
            assert root.resolve() in [h.resolve() for h in homes]
            assert profile.resolve() in [h.resolve() for h in homes], "config=None must still find profile homes via gateway.config"

    with patch("gateway.worker_outbox_homes.all_worker_homes", return_value=[root, profile]):
        homes2 = sup._resolve_homes(config=fake_cfg)
        assert len(homes2) == 2
