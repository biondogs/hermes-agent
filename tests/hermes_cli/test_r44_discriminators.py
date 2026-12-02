"""r44 discriminators: F1 owner boot wait, F2 early adopt, F3 host_restart accounting."""
import asyncio
from contextlib import asynccontextmanager
from types import SimpleNamespace

import pytest

from hermes_cli import gateway_client, kanban_worker_client
from hermes_cli.gateway_client import GatewayClientError, GatewayUnavailableError
from hermes_cli.kanban_db_dispatch import _classify_host_evidence, _HOST_RESTART_TEXT_RE


# ---- F1: worker survives 'starting' past 180s up to 900s ----

class _StillWaiting(Exception):
    pass


def _starting_connect(monkeypatch, state="starting"):
    @asynccontextmanager
    async def connect(*a, **kw):
        raise GatewayUnavailableError(f"Gateway {state}: not_ready", state)
        yield  # noqa: unreachable — makes this an async generator

    monkeypatch.setattr(gateway_client, "connect_gateway", connect)


@pytest.mark.asyncio
async def test_f1_starting_survives_past_180s(monkeypatch, tmp_path):
    """Worker under 'starting' owner must still be waiting at t=250 (past old 180 bound)."""
    t = [0.0]
    monkeypatch.setattr(kanban_worker_client.time, "monotonic", lambda: t[0])
    _starting_connect(monkeypatch)

    async def fake_sleep(s):
        t[0] += s
        if t[0] >= 250:
            raise _StillWaiting(f"still waiting at t={t[0]:.0f}")

    monkeypatch.setattr(kanban_worker_client.asyncio, "sleep", fake_sleep)
    monkeypatch.delenv("HERMES_TUI_GATEWAY_URL", raising=False)
    with pytest.raises(_StillWaiting):
        await kanban_worker_client.run({"task_id": "t1"}, str(tmp_path / "kanban.db"))


@pytest.mark.asyncio
async def test_f1_starting_hard_bound_900s(monkeypatch, tmp_path):
    """Hard bound: 'starting' owner that never gives a real answer must fail at ~900s."""
    t = [0.0]
    monkeypatch.setattr(kanban_worker_client.time, "monotonic", lambda: t[0])
    _starting_connect(monkeypatch)
    monkeypatch.delenv("HERMES_TUI_GATEWAY_URL", raising=False)

    async def fake_sleep(s):
        t[0] += s

    monkeypatch.setattr(kanban_worker_client.asyncio, "sleep", fake_sleep)
    with pytest.raises(GatewayClientError, match=r"Kanban owner silent for 9\d\ds: Gateway starting"):
        await kanban_worker_client.run({"task_id": "t1"}, str(tmp_path / "kanban.db"))
    assert t[0] >= 900, f"died at {t[0]:.0f}s, before 900s bound"
    assert t[0] < 1200, f"outlived 900s bound: {t[0]:.0f}s"


def test_f1_boot_wait_constant_exists():
    assert kanban_worker_client.OWNER_BOOT_WAIT_S == 900.0
    assert kanban_worker_client.OWNER_WAIT_S == 180.0


def test_f1_starting_extends_wait():
    c = kanban_worker_client._Claim(answered=0.0)
    assert c.owner_wait_s() == 180.0
    c.boot_deadline = 900.0
    import time as _t

    orig = _t.monotonic
    try:
        _t.monotonic = lambda: 100.0
        assert c.owner_wait_s() == 900.0
        _t.monotonic = lambda: 901.0
        assert c.owner_wait_s() == 180.0
    finally:
        _t.monotonic = orig


# ---- F2: adopt before adapter connects ----


@pytest.mark.asyncio
async def test_f2_early_adopt_before_prefilter(monkeypatch):
    """Behavioral F2: _start_impl must call adopt before _start_prefilter_platforms."""
    import gateway.kanban_detached_supervisor as kds
    from gateway.run_startup import GatewayStartupMixin

    calls: list[str] = []
    monkeypatch.setattr(kds, "adopt_detached_kanban_workers", lambda authority: calls.append("adopt"))

    class _Boot(GatewayStartupMixin):
        def __init__(self):
            self.adapters = {}
            self.delivery_router = SimpleNamespace(adapters={})
            self._running = False

        def _start_install_faulthandler(self):
            calls.append("faulthandler")

        async def _start_log_startup_environment(self):
            calls.append("log_env")

        async def _abort_startup_if_shutdown_requested(self, adapter=None, platform=None):  # type: ignore[override]
            return False

        def _start_check_access_policy(self):
            return False

        async def _start_recover_previous_run(self):
            calls.append("recover_prev")

        def _start_startup_warmup(self):
            calls.append("warmup")

        async def _start_prefilter_platforms(self):
            calls.append("prefilter")
            return (False, 0, [], [])

        async def _start_connect_pending(self, pending):
            return []

        async def _start_aggregate_connect_results(self, _raw, startup_retryable_errors, startup_nonretryable_errors):  # type: ignore[override]
            return 0

        async def _start_secondary_profiles(self, connected_count, _multiplex_skipped_platforms):  # type: ignore[override]
            return (False, connected_count)

        def _start_handle_no_connections(self, *a, **kw):
            return False

        def _update_runtime_status(self, state):
            calls.append("status")

        def _serving_state(self):
            return "serving"

        async def _start_finish_wiring(self, connected_count):  # type: ignore[override]
            calls.append("finish_wiring")

        def _start_spawn_background_watchers(self):
            calls.append("watchers")

        def _wire_teams_pipeline_runtime(self):
            calls.append("teams")

        def _install_plugin_message_injector(self):
            calls.append("injector")

    boot = _Boot()
    await boot._start_impl()
    assert "adopt" in calls, f"adopt never ran: {calls}"
    assert calls.index("adopt") < calls.index("prefilter"), f"adopt after prefilter: {calls}"
    assert "finish_wiring" in calls


# ---- F3: host_restart classification ----

def test_f3_verbatim_live_output_is_host_restart():
    verbatim = "Kanban owner refused: Kanban owner silent for 183s: Gateway starting: not_ready"
    assert _HOST_RESTART_TEXT_RE.search(verbatim)
    assert _classify_host_evidence(verbatim) == "host_restart"


def test_f3_starting_draining_absent_all_host_restart():
    for state in ("starting", "draining", "absent"):
        txt = f"Kanban owner silent for 10s: Gateway {state}: foo"
        assert _classify_host_evidence(txt) == "host_restart", state


def test_f3_kanban_owner_refused_in_bounce_is_host_restart(monkeypatch):
    from hermes_cli import kanban_db_dispatch as kdd

    monkeypatch.setattr(kdd, "_death_in_bounce_window", lambda death_epoch=None: True)
    assert _classify_host_evidence("Kanban owner refused: something") == "host_restart"
    monkeypatch.setattr(kdd, "_death_in_bounce_window", lambda death_epoch=None: False)
    assert _classify_host_evidence("Kanban owner refused: something") is None


def test_f3_genuine_error_not_host_restart():
    assert _classify_host_evidence("Traceback: ValueError bad input") is None
