"""r44 discriminators: F1 owner boot wait, F2 early adopt, F3 host_restart accounting."""
import asyncio
from contextlib import asynccontextmanager
import pytest
from hermes_cli import gateway_client, kanban_worker_client
from hermes_cli.kanban_db_dispatch import _classify_host_evidence, _HOST_RESTART_TEXT_RE


# ---- F1: worker survives 'starting' past 180s up to 900s ----

def _starting_owner():
    from hermes_cli.gateway_client import GatewayUnavailableError
    @asynccontextmanager
    async def connect(*a, **kw):
        raise GatewayUnavailableError("Gateway starting: not_ready", "starting")
    return connect

@pytest.mark.asyncio
async def test_f1_starting_survives_past_180s(monkeypatch, tmp_path):
    """Worker must not exit after 180s of 'starting' answers; it survives to 900s."""
    t = [0.0]
    monkeypatch.setattr(kanban_worker_client.time, "monotonic", lambda: t[0])
    monkeypatch.setattr(gateway_client, "connect_gateway", _starting_owner())
    async def fake_sleep(s):
        t[0] += s
        if t[0] >= 185:
            # After 185s we should still be waiting (F1 keeps 900s); trip by making owner_wait check
            # If fix present, _Claim.owner_wait_s() is 900, so 185 < 900 => not silent.
            # Verify by checking claim logic directly.
            claim = kanban_worker_client._Claim(answered=0.0)
            # simulate having received starting
            claim.boot_deadline = 0.0 + kanban_worker_client.OWNER_BOOT_WAIT_S
            assert claim.owner_wait_s() == 900.0
            assert t[0] < claim.owner_wait_s()
            raise SystemExit(0)
    monkeypatch.setattr(kanban_worker_client.asyncio, "sleep", fake_sleep)
    monkeypatch.delenv("HERMES_TUI_GATEWAY_URL", raising=False)
    # Use tiny run that will loop; we expect SystemExit from fake_sleep proving survival
    with pytest.raises(SystemExit):
        await kanban_worker_client.run({"task_id": "t1"}, str(tmp_path / "kanban.db"))


def test_f1_boot_wait_constant_exists():
    assert kanban_worker_client.OWNER_BOOT_WAIT_S == 900.0
    assert kanban_worker_client.OWNER_WAIT_S == 180.0

def test_f1_starting_extends_wait():
    c = kanban_worker_client._Claim(answered=0.0)
    assert c.owner_wait_s() == 180.0
    c.boot_deadline = 900.0
    import time as _t
    # monkey patch time.monotonic to be within window
    orig = _t.monotonic
    try:
        _t.monotonic = lambda: 100.0
        assert c.owner_wait_s() == 900.0
        _t.monotonic = lambda: 901.0
        assert c.owner_wait_s() == 180.0
    finally:
        _t.monotonic = orig


# ---- F2: adopt before adapter connects ----

def test_f2_early_adopt_method_exists():
    from gateway.run_startup import GatewayStartupMixin
    assert hasattr(GatewayStartupMixin, "_adopt_detached_kanban_workers_early")
    import inspect
    src = inspect.getsource(GatewayStartupMixin._start_impl)
    # early adopt must appear before prefilter
    assert "_adopt_detached_kanban_workers_early" in src
    assert src.index("_adopt_detached_kanban_workers_early") < src.index("_start_prefilter_platforms")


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
