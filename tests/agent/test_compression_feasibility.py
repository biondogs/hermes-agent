"""Tests for _check_compression_model_feasibility() — warns when the
auxiliary compression model's context is smaller than the main model's
compression threshold.

Two-phase design:
  1. __init__  → runs the check, prints via _vprint (CLI), stores warning
  2. run_conversation (first call) → replays stored warning through
     status_callback (gateway platforms)
"""

from unittest.mock import MagicMock, patch

import pytest

from run_agent import AIAgent
from agent.context_compressor import ContextCompressor


@pytest.fixture(autouse=True)
def _stable_aux_provider_config():
    """Keep feasibility tests independent from the developer's config.yaml."""
    with patch(
        "agent.auxiliary_client._resolve_task_provider_model",
        return_value=("auto", None, None, None, None),
    ):
        yield


def _make_agent(
    *,
    compression_enabled: bool = True,
    threshold_percent: float = 0.50,
    main_context: int = 200_000,
) -> AIAgent:
    """Build a minimal AIAgent with a compressor, skipping __init__."""
    agent = AIAgent.__new__(AIAgent)
    agent.model = "test-main-model"
    agent.provider = "openrouter"
    agent.base_url = "https://openrouter.ai/api/v1"
    agent.api_key = "sk-test"
    agent.api_mode = "chat_completions"
    agent.quiet_mode = True
    agent.log_prefix = ""
    agent.compression_enabled = compression_enabled
    agent._print_fn = None
    agent.suppress_status_output = False
    agent._stream_consumers = []
    agent._executing_tools = False
    agent._mute_post_response = False
    agent.status_callback = None
    agent.tool_progress_callback = None
    agent._compression_warning = None
    agent._aux_compression_context_length_config = None
    agent._custom_providers = []
    agent.tools = []

    compressor = MagicMock(spec=ContextCompressor)
    compressor.context_length = main_context
    compressor.threshold_tokens = int(main_context * threshold_percent)
    compressor.summary_target_ratio = 0.20
    compressor.tail_token_budget = int(
        compressor.threshold_tokens * compressor.summary_target_ratio
    )
    agent.context_compressor = compressor

    return agent


@pytest.mark.parametrize("main_context,aux_context", [(1_000_000, 512_000), (400_000, 80_000)])
def test_aux_sync_keeps_lean_tail_policy(main_context, aux_context):
    """Feasibility probe must not lower trigger: summariser input is bounded independent of main threshold."""
    agent = _make_agent(main_context=main_context)
    compressor = agent.context_compressor = ContextCompressor(
        "test-main-model", config_context_length=main_context,
        threshold_percent=0.85, quiet_mode=True,
    )
    before_threshold = compressor.threshold_tokens
    before = compressor.tail_token_budget
    agent._emit_warning = lambda message: None
    client = MagicMock(base_url="http://localhost/v1", api_key="test-key")
    with patch("agent.auxiliary_client.get_text_auxiliary_client", return_value=(client, "aux")), \
         patch("agent.model_metadata.get_model_context_length", return_value=aux_context):
        agent._check_compression_model_feasibility()
        assert compressor.threshold_tokens == before_threshold
        assert compressor._aux_context_ceiling is None
        assert compressor.tail_token_budget == before
        # Repeated feasibility and subsequent model recalibration retain policy.
        agent._check_compression_model_feasibility()
        assert compressor.threshold_tokens == before_threshold
        assert compressor.tail_token_budget == before
        compressor.update_model("test-main-model", context_length=main_context)
        assert compressor.threshold_tokens == before_threshold
        assert compressor.tail_token_budget == before


def test_aux_sync_legacy_tail_follows_lowered_threshold():
    """Legacy tail mode also no longer has its trigger lowered by the probe — input is bounded in all modes."""
    agent = _make_agent(main_context=1_000_000)
    compressor = agent.context_compressor = ContextCompressor(
        "test-main-model", config_context_length=1_000_000,
        threshold_percent=0.85, tail_mode="legacy", quiet_mode=True,
    )
    before_threshold = compressor.threshold_tokens
    before = compressor.tail_token_budget
    agent._emit_warning = lambda message: None
    client = MagicMock(base_url="http://localhost/v1", api_key="test-key")
    with patch("agent.auxiliary_client.get_text_auxiliary_client", return_value=(client, "aux")), \
         patch("agent.model_metadata.get_model_context_length", return_value=512_000):
        agent._check_compression_model_feasibility()
    assert compressor.threshold_tokens == before_threshold
    assert compressor.tail_token_budget == before


def test_fallback_activation_on_never_probed_session_stays_lazy():
    """A session that never ran the feasibility probe does not resolve an auxiliary client while a
    fallback is being activated; the compaction-time probe still owns the first verdict (#114707)."""
    from agent.chat_completion_helpers import _update_fallback_context_compressor

    agent = _make_agent(main_context=200_000)
    agent.context_compressor = ContextCompressor(
        "test-main-model", config_context_length=200_000, threshold_percent=0.50, quiet_mode=True,
    )
    agent._config_context_length = None
    agent.model = "fallback-model"
    with patch("agent.auxiliary_client.get_text_auxiliary_client") as aux_client, \
         patch("agent.model_metadata.get_model_context_length", return_value=1_000_000):
        _update_fallback_context_compressor(agent)
    aux_client.assert_not_called()
    assert getattr(agent, "_compression_feasibility_checked", False) is False


def test_fallback_activation_reprobes_aux_ceiling_and_keeps_it_durable():
    """Re-probe on fallback no longer installs a ceiling: input is bounded independent of threshold (#126767)."""
    from agent.chat_completion_helpers import _update_fallback_context_compressor

    agent = _make_agent(main_context=200_000)
    compressor = agent.context_compressor = ContextCompressor(
        "test-main-model", config_context_length=200_000, threshold_percent=0.50, quiet_mode=True,
    )
    notices = 0

    def _count(_message):
        nonlocal notices
        notices += 1

    agent._emit_warning = _count
    agent._config_context_length = None
    agent._compression_feasibility_checked = True  # probed on the primary; aux fit there
    agent.model = "fallback-model"
    client = MagicMock(base_url="http://localhost/v1", api_key="test-key")
    with patch("agent.auxiliary_client.get_text_auxiliary_client", return_value=(client, "aux")), \
         patch("agent.model_metadata.get_model_context_length", side_effect=[1_000_000, 80_000]):
        _update_fallback_context_compressor(agent)
    assert compressor.context_length == 1_000_000
    # No longer clamped to aux window: bounded input fits any aux >= MINIMUM_CONTEXT_LENGTH
    assert compressor._aux_context_ceiling is None
    assert compressor.threshold_tokens == 500_000  # 1M * 0.50, no floor since >= 512K
    assert agent._compression_feasibility_checked is True
    # Same-runtime window correction keeps threshold from main window
    compressor.update_model(
        "fallback-model", context_length=800_000, base_url=agent.base_url, api_key=agent.api_key,
        provider=agent.provider, api_mode=agent.api_mode,
    )
    assert compressor.threshold_tokens == 400_000  # 800K * 0.50
    # No clamp installed, so no notice was emitted
    assert notices == 0


def test_unclamp_clears_stale_clamp_warning():
    """Re-probe no longer installs a clamp; stale ceiling from a prior manual clamp is not reinstalled."""
    from agent.chat_completion_helpers import _update_fallback_context_compressor

    agent = _make_agent(main_context=200_000)
    compressor = agent.context_compressor = ContextCompressor(
        "test-main-model", config_context_length=200_000, threshold_percent=0.50, quiet_mode=True,
    )
    agent._emit_warning = lambda message: None
    agent._config_context_length = None
    agent._compression_feasibility_checked = True
    client = MagicMock(base_url="http://localhost/v1", api_key="test-key")
    for main_ctx, aux_ctx, label in ((1_000_000, 80_000, "big"), (100_000, 80_000, "small")):
        agent.model = label
        with patch("agent.auxiliary_client.get_text_auxiliary_client", return_value=(client, "aux")), \
             patch("agent.model_metadata.get_model_context_length", side_effect=[main_ctx, aux_ctx]):
            _update_fallback_context_compressor(agent)
    assert compressor._aux_context_ceiling is None
    assert agent._compression_warning is None
    assert getattr(agent, "_last_feasibility_notice", None) is None


def test_near_threshold_probe_clamps_before_first_compaction():
    """A fresh instance probes at MINIMUM_CONTEXT_LENGTH to check aux minimum gate;
    below that stays probe-free (#28957). No threshold clamping occurs (bounded input)."""
    from agent.conversation_compression_feasibility import ensure_compression_feasibility_checked
    from agent.model_metadata import MINIMUM_CONTEXT_LENGTH

    agent = _make_agent(main_context=1_000_000)
    compressor = agent.context_compressor = ContextCompressor(
        "test-main-model", config_context_length=1_000_000, threshold_percent=0.75, quiet_mode=True,
    )
    before = compressor.threshold_tokens
    agent._emit_warning = lambda message: None
    agent._compression_feasibility_checked = False
    client = MagicMock(base_url="http://localhost/v1", api_key="test-key")
    with patch("agent.auxiliary_client.get_text_auxiliary_client", return_value=(client, "aux")) as aux_client, \
         patch("agent.model_metadata.get_model_context_length", return_value=80_000):
        ensure_compression_feasibility_checked(agent, MINIMUM_CONTEXT_LENGTH - 1)
        aux_client.assert_not_called()
        assert agent._compression_feasibility_checked is False
        ensure_compression_feasibility_checked(agent, MINIMUM_CONTEXT_LENGTH)
        ensure_compression_feasibility_checked(agent, 200_000)
    assert aux_client.call_count == 1
    assert agent._compression_feasibility_checked is True
    assert compressor.threshold_tokens == before
    assert compressor._aux_context_ceiling is None
    assert compressor.should_compress(200_000) is False  # 200K < threshold (750K)


def test_a_moved_compression_route_reprobes_a_warm_agent_and_drops_the_old_ceiling():
    """A gateway session's side tasks follow the profile, so a warm agent can meet a new compression
    route mid-session. The new route is probed, as a main-model switch does; an unchanged route is not
    probed again. The probe no longer installs an aux ceiling (#126767), but a ceiling left by an
    older build / external ``_lower_threshold_to_aux_context`` caller is still dropped on the move."""
    from agent.auxiliary_task_config import session_auxiliary_scope
    from agent.conversation_compression_feasibility import ensure_compression_feasibility_checked

    agent = _make_agent(main_context=1_000_000)
    compressor = agent.context_compressor = ContextCompressor(
        "test-main-model", config_context_length=1_000_000, threshold_percent=0.75, quiet_mode=True,
    )
    agent._emit_warning = lambda message: None
    agent._compression_feasibility_checked = False
    client = MagicMock(base_url="http://localhost/v1", api_key="test-key")
    old = {"compression": {"provider": "custom", "model": "retired", "base_url": "http://localhost/v1"}}
    new = {"compression": {"provider": "custom", "model": "replacement", "base_url": "http://localhost/v1"}}
    with patch("agent.auxiliary_client.get_text_auxiliary_client", return_value=(client, "aux")) as aux_client, \
         patch("agent.model_metadata.get_model_context_length", side_effect=[80_000, 900_000]):
        with session_auxiliary_scope(old):
            ensure_compression_feasibility_checked(agent, 200_000)
            ensure_compression_feasibility_checked(agent, 200_000)
        assert aux_client.call_count == 1
        assert compressor.threshold_tokens == 750_000  # 80K aux no longer clamps the trigger
        # A ceiling installed by an older build (or an external _lower_threshold_to_aux_context call).
        compressor._aux_context_ceiling = 80_000
        compressor._apply_threshold_tokens_cap()
        assert compressor.threshold_tokens == 80_000
        with session_auxiliary_scope(new):
            ensure_compression_feasibility_checked(agent, 200_000)
    assert aux_client.call_count == 2
    assert compressor._aux_context_ceiling is None
    assert compressor.threshold_tokens == 750_000


@pytest.mark.parametrize("first_probe", ["main_model_switch", "first_compaction"])
def test_a_route_change_reprobes_after_any_path_that_latched_the_probe(first_probe):
    """A model switch (``revalidate``) and the first compaction (lazy probe) latch the probe too: they record
    the route they measured, so a later compression-route change still re-probes."""
    from agent.auxiliary_task_config import session_auxiliary_scope
    from agent.conversation_compression_feasibility import (
        ensure_compression_feasibility_checked, lazy_compression_feasibility_check, revalidate_compression_feasibility,
    )

    agent = _make_agent(main_context=1_000_000)
    compressor = agent.context_compressor = ContextCompressor(
        "test-main-model", config_context_length=1_000_000, threshold_percent=0.75, quiet_mode=True,
    )
    agent._emit_warning = lambda message: None
    agent._compression_feasibility_checked = False
    client = MagicMock(base_url="http://localhost/v1", api_key="test-key")
    old = {"compression": {"provider": "custom", "model": "small", "base_url": "http://localhost/v1"}}
    new = {"compression": {"provider": "custom", "model": "large", "base_url": "http://localhost/v1"}}
    first = revalidate_compression_feasibility if first_probe == "main_model_switch" else lazy_compression_feasibility_check
    with patch("agent.auxiliary_client.get_text_auxiliary_client", return_value=(client, "aux")) as aux_client, \
         patch("agent.model_metadata.get_model_context_length", side_effect=[80_000, 900_000]):
        with session_auxiliary_scope(old):
            first(agent)
        assert aux_client.call_count == 1
        assert compressor.threshold_tokens == 750_000  # no aux clamp (#126767)
        with session_auxiliary_scope(new):
            ensure_compression_feasibility_checked(agent, 200_000)
    assert aux_client.call_count == 2
    assert compressor._aux_context_ceiling is None
    assert compressor.threshold_tokens == 750_000


def test_a_moved_providers_entry_reprobes_a_warm_agent():
    """The compression task names a ``providers:`` entry; moving that entry to another server moves the
    summariser even though the task block itself is unchanged."""
    from agent.auxiliary_task_config import session_auxiliary_scope
    from agent.conversation_compression_feasibility import ensure_compression_feasibility_checked

    agent = _make_agent(main_context=1_000_000)
    agent.context_compressor = ContextCompressor(
        "test-main-model", config_context_length=1_000_000, threshold_percent=0.75, quiet_mode=True,
    )
    agent._emit_warning = lambda message: None
    agent._compression_feasibility_checked = False
    client = MagicMock(base_url="http://localhost/v1", api_key="test-key")
    task = {"compression": {"provider": "work-gateway", "model": "small"}}
    entries = [{"base_url": "http://old.invalid/v1"}, {"base_url": "http://new.invalid/v1"}]
    with patch("agent.auxiliary_client.get_text_auxiliary_client", return_value=(client, "aux")) as aux_client, \
         patch("agent.model_metadata.get_model_context_length", side_effect=[80_000, 900_000]), \
         patch("hermes_cli.runtime_provider_custom._get_named_custom_provider", side_effect=lambda *a, **k: entries[0]):
        with session_auxiliary_scope(task):
            ensure_compression_feasibility_checked(agent, 200_000)
            entries.pop(0)
            ensure_compression_feasibility_checked(agent, 200_000)
    assert aux_client.call_count == 2


def test_a_replacement_summariser_is_measured_with_its_own_context_length_pin():
    """``auxiliary.compression.context_length`` belongs to the configured summariser: a replacement with
    its own pin is measured with that pin, not the one captured when the agent was built. With no aux
    clamp (#126767) the observable is the MINIMUM_CONTEXT_LENGTH gate: a 32K replacement pin is rejected
    (the probe defers, latch stays unset) even though the captured pin was 900K."""
    from agent.auxiliary_task_config import session_auxiliary_scope
    from agent.conversation_compression_feasibility import ensure_compression_feasibility_checked

    agent = _make_agent(main_context=1_000_000)
    compressor = agent.context_compressor = ContextCompressor(
        "test-main-model", config_context_length=1_000_000, threshold_percent=0.75, quiet_mode=True,
    )
    agent._emit_warning = lambda message: None
    agent._compression_feasibility_checked = False
    agent._aux_compression_context_length_config = 900_000  # captured at agent start, for the old summariser
    client = MagicMock(base_url="http://localhost/v1", api_key="test-key")
    old = {"compression": {"provider": "custom", "model": "large", "base_url": "http://localhost/v1",
                           "context_length": 900_000}}
    new = {"compression": {"provider": "custom", "model": "small", "base_url": "http://localhost/v1",
                           "context_length": 32_000}}
    with patch("agent.auxiliary_client.get_text_auxiliary_client", return_value=(client, "aux")):
        with session_auxiliary_scope(old):
            ensure_compression_feasibility_checked(agent, 200_000)
        assert agent._compression_feasibility_checked is True
        with session_auxiliary_scope(new):
            ensure_compression_feasibility_checked(agent, 200_000)
    assert agent._compression_feasibility_checked is False  # 32K pin measured → below-minimum rejection
    assert compressor._aux_context_ceiling is None
    assert compressor.threshold_tokens == 750_000


def test_an_unreadable_compression_route_never_stops_the_main_request():
    """A side-task entry the route check cannot read (``base_url: 123``) must not raise out of the main
    request's preflight; the probe is simply re-run."""
    from agent.conversation_compression_feasibility import ensure_compression_feasibility_checked

    agent = _make_agent(main_context=1_000_000)
    agent.context_compressor = ContextCompressor(
        "test-main-model", config_context_length=1_000_000, threshold_percent=0.75, quiet_mode=True,
    )
    agent._compression_feasibility_checked = True
    agent._compression_feasibility_route = ("custom", "small", "http://localhost/v1", "")
    with patch("agent.auxiliary_task_config._get_auxiliary_task_config", side_effect=AttributeError("strip")):
        ensure_compression_feasibility_checked(agent, 1_000)
    assert agent._compression_feasibility_checked is False


def test_the_probe_reads_provider_entries_as_configured_now(monkeypatch, tmp_path):
    """A provider entry's per-model ``context_length`` is read from config.yaml when the compression model
    is measured, not from the entry list captured at agent start: an edit that shrinks the summariser's
    pin is what the probe uses (observable via the MINIMUM_CONTEXT_LENGTH rejection — no aux clamp, #126767)."""
    from agent.conversation_compression import check_compression_model_feasibility
    import json
    home = tmp_path / "home"
    home.mkdir()
    entry = {"name": "work-gateway", "base_url": "http://gateway.invalid/v1",
             "models": {"small": {"context_length": 32_000}}}
    (home / "config.yaml").write_text(json.dumps({"custom_providers": [entry]}))
    monkeypatch.setenv("HERMES_HOME", str(home))

    agent = _make_agent(main_context=1_000_000)
    compressor = agent.context_compressor = ContextCompressor(
        "test-main-model", config_context_length=1_000_000, threshold_percent=0.75, quiet_mode=True,
    )
    agent._emit_warning = lambda message: None
    agent._custom_providers = [{**entry, "models": {"small": {"context_length": 900_000}}}]  # agent start
    client = MagicMock(base_url="http://gateway.invalid/v1", api_key="test-key")
    with patch("agent.auxiliary_client.get_text_auxiliary_client", return_value=(client, "small")), \
         pytest.raises(ValueError, match="small"):
        check_compression_model_feasibility(agent)
    assert compressor.threshold_tokens == 750_000


def test_a_bypass_session_measures_with_the_entries_from_agent_start(monkeypatch, tmp_path):
    """Inside a bypass session (its side tasks carry their own saved section) the probe never reads the
    profile's provider entries; it keeps the list captured at agent start (a 32K profile pin would trip the
    MINIMUM_CONTEXT_LENGTH rejection if it were read — there is no aux clamp to observe, #126767)."""
    from agent.auxiliary_task_config import session_auxiliary_scope
    from agent.conversation_compression import check_compression_model_feasibility
    import json
    home = tmp_path / "home"
    home.mkdir()
    entry = {"name": "work-gateway", "base_url": "http://gateway.invalid/v1",
             "models": {"small": {"context_length": 32_000}}}
    (home / "config.yaml").write_text(json.dumps({"custom_providers": [entry]}))
    monkeypatch.setenv("HERMES_HOME", str(home))

    agent = _make_agent(main_context=1_000_000)
    compressor = agent.context_compressor = ContextCompressor(
        "test-main-model", config_context_length=1_000_000, threshold_percent=0.75, quiet_mode=True,
    )
    agent._emit_warning = lambda message: None
    agent._custom_providers = [{**entry, "models": {"small": {"context_length": 900_000}}}]  # agent start
    client = MagicMock(base_url="http://gateway.invalid/v1", api_key="test-key")
    with patch("agent.auxiliary_client.get_text_auxiliary_client", return_value=(client, "small")), \
         session_auxiliary_scope({"compression": {}}):
        check_compression_model_feasibility(agent)  # no ValueError: the 900K agent-start pin is used
    assert compressor.threshold_tokens == 750_000


# ── Core warning logic ──────────────────────────────────────────────


@patch("agent.model_metadata.get_model_context_length", return_value=80_000)
@patch("agent.auxiliary_client.get_text_auxiliary_client")
def test_auto_corrects_threshold_when_aux_context_below_threshold(mock_get_client, mock_ctx_len):
    """Aux above MINIMUM but below old threshold no longer triggers auto-lower: bounded input fits (#126767)."""
    agent = _make_agent(main_context=200_000, threshold_percent=0.50)
    mock_client = MagicMock()
    mock_client.base_url = "https://openrouter.ai/api/v1"
    mock_client.api_key = "sk-aux"
    mock_get_client.return_value = (mock_client, "google/gemini-3-flash-preview")

    before = agent.context_compressor.threshold_tokens
    messages = []
    agent._emit_warning = lambda msg: messages.append(msg)

    agent._check_compression_model_feasibility()

    assert len(messages) == 0  # no warning: 80K aux fits bounded prompt
    assert agent._compression_warning is None
    assert agent.context_compressor.threshold_tokens == before


@patch("agent.model_metadata.get_model_context_length", return_value=32_768)
@patch("agent.auxiliary_client.get_text_auxiliary_client")
def test_rejects_aux_below_minimum_context(mock_get_client, mock_ctx_len):
    """Hard floor: aux context < MINIMUM_CONTEXT_LENGTH (64K) → session
    refuses to start (ValueError), mirroring the main-model rejection."""
    agent = _make_agent(main_context=200_000, threshold_percent=0.50)
    mock_client = MagicMock()
    mock_client.base_url = "https://openrouter.ai/api/v1"
    mock_client.api_key = "sk-aux"
    mock_get_client.return_value = (mock_client, "tiny-aux-model")

    agent._emit_warning = lambda msg: None

    with pytest.raises(ValueError) as exc_info:
        agent._check_compression_model_feasibility()

    assert "tiny-aux-model" in str(exc_info.value)




def test_feasibility_check_passes_live_main_runtime():
    """Compression feasibility should probe using the live session runtime."""
    agent = _make_agent(main_context=200_000, threshold_percent=0.50)
    agent.model = "gpt-5.4"
    agent.provider = "openai-codex"
    agent.base_url = "https://chatgpt.com/backend-api/codex"
    agent.api_key = "codex-token"
    agent.api_mode = "codex_responses"

    mock_client = MagicMock()
    mock_client.base_url = "https://chatgpt.com/backend-api/codex"
    mock_client.api_key = "codex-token"

    with patch("agent.auxiliary_client.get_text_auxiliary_client", return_value=(mock_client, "gpt-5.4")) as mock_get_client, \
         patch("agent.model_metadata.get_model_context_length", return_value=200_000):
        agent._emit_warning = lambda msg: None
        agent._check_compression_model_feasibility()

    mock_get_client.assert_called_once_with(
        "compression",
        main_runtime={
            "model": "gpt-5.4",
            "provider": "openai-codex",
            "base_url": "https://chatgpt.com/backend-api/codex",
            "api_key": "codex-token",
            "api_mode": "codex_responses",
            "auth_mode": "",
            "session_id": "",
        },
    )


@patch("agent.model_metadata.get_model_context_length", return_value=1_000_000)
@patch("agent.auxiliary_client.get_text_auxiliary_client")
def test_feasibility_check_passes_config_context_length(mock_get_client, mock_ctx_len):
    """auxiliary.compression.context_length from config is forwarded to
    get_model_context_length so custom endpoints that lack /models still
    report the correct context window (fixes #8499)."""
    agent = _make_agent(main_context=200_000, threshold_percent=0.85)
    agent._aux_compression_context_length_config = 1_000_000
    mock_client = MagicMock()
    mock_client.base_url = "http://custom-endpoint:8080/v1"
    mock_client.api_key = "sk-custom"
    mock_get_client.return_value = (mock_client, "custom/big-model")

    agent._emit_warning = lambda msg: None
    from agent.auxiliary_task_config import session_auxiliary_scope
    with session_auxiliary_scope({"compression": {"context_length": 1_000_000}}):
        agent._check_compression_model_feasibility()

    mock_ctx_len.assert_called_once_with(
        "custom/big-model",
        base_url="http://custom-endpoint:8080/v1",
        api_key="sk-custom",
        config_context_length=1_000_000,
        provider="openrouter",
        custom_providers=[],
    )






@patch("agent.auxiliary_client.get_text_auxiliary_client")
def test_warns_when_no_auxiliary_provider(mock_get_client):
    """Warning emitted when no auxiliary provider is configured."""
    agent = _make_agent()
    mock_get_client.return_value = (None, None)

    messages = []
    agent._emit_warning = lambda msg: messages.append(msg)

    agent._check_compression_model_feasibility()

    assert len(messages) == 1
    assert agent._compression_warning is not None


def test_unavailable_provider_notice_is_a_warning_and_never_compaction_progress():
    """A summariser without credentials is a warning, and neither it nor its first-turn replay is
    compaction progress: a client shown one as such draws a "Compacting context" line for a
    compaction that never ran."""
    from agent.conversation_compression import compaction_status_kind

    agent = _make_agent()
    events = []
    agent.status_callback = lambda kind, msg: events.append((kind, msg))
    with patch("agent.auxiliary_client._resolve_task_provider_model",
               return_value=("nous", None, None, None, None)), \
         patch("agent.auxiliary_client.get_text_auxiliary_client", return_value=(None, None)), \
         patch("agent.auxiliary_client._try_configured_fallback_for_unavailable_client",
               return_value=(None, None, "")):
        agent._check_compression_model_feasibility()
    agent._replay_compression_warning()

    assert [kind for kind, _ in events] == ["warn", "lifecycle"]
    assert "provider 'nous' is unavailable" in events[0][1]
    assert "compacting" not in [compaction_status_kind(kind, msg) for kind, msg in events]


def test_no_unavailable_warning_when_configured_fallback_chain_resolves():
    """Primary compression provider can be down if configured fallback works."""
    agent = _make_agent(main_context=200_000, threshold_percent=0.50)
    fallback_client = MagicMock()
    fallback_client.base_url = "https://chatgpt.com/backend-api/codex"
    fallback_client.api_key = "codex-oauth-token"

    messages = []
    agent._emit_warning = lambda msg: messages.append(msg)

    with patch(
        "agent.auxiliary_client._resolve_task_provider_model",
        return_value=("ollama-cloud", "deepseek-v4-flash:cloud", None, None, None),
    ), patch(
        "agent.auxiliary_client.get_text_auxiliary_client",
        return_value=(None, None),
    ), patch(
        "agent.auxiliary_client._try_configured_fallback_for_unavailable_client",
        return_value=(fallback_client, "gpt-5.4-mini", "fallback_chain[0](openai-codex)"),
    ) as mock_fallback, patch(
        "agent.model_metadata.get_model_context_length",
        return_value=200_000,
    ) as mock_ctx_len:
        agent._check_compression_model_feasibility()

    assert messages == []
    assert agent._compression_warning is None
    mock_fallback.assert_called_once_with("compression", "ollama-cloud")
    mock_ctx_len.assert_called_once()
    assert mock_ctx_len.call_args.args == ("gpt-5.4-mini",)
    assert mock_ctx_len.call_args.kwargs["provider"] == "openai-codex"










# ── Two-phase: __init__ + run_conversation replay ───────────────────


@patch("agent.model_metadata.get_model_context_length", return_value=80_000)
@patch("agent.auxiliary_client.get_text_auxiliary_client")
def test_warning_stored_for_gateway_replay(mock_get_client, mock_ctx_len):
    """No auto-lower warning is emitted: bounded input fits any aux >= MINIMUM (#126767)."""
    agent = _make_agent(main_context=200_000, threshold_percent=0.50)
    mock_client = MagicMock()
    mock_client.base_url = "https://openrouter.ai/api/v1"
    mock_client.api_key = "sk-aux"
    mock_get_client.return_value = (mock_client, "google/gemini-3-flash-preview")

    vprint_messages = []
    agent._emit_warning = lambda msg: vprint_messages.append(msg)
    agent._check_compression_model_feasibility()

    assert len(vprint_messages) == 0
    assert agent._compression_warning is None

    callback_events = []
    agent.status_callback = lambda ev, msg: callback_events.append((ev, msg))
    agent._replay_compression_warning()

    assert len(callback_events) == 0


@patch("agent.model_metadata.get_model_context_length", return_value=200_000)
@patch("agent.auxiliary_client.get_text_auxiliary_client")
def test_no_replay_when_no_warning(mock_get_client, mock_ctx_len):
    """_replay_compression_warning is a no-op when there's no stored warning."""
    agent = _make_agent(main_context=200_000, threshold_percent=0.50)
    mock_client = MagicMock()
    mock_client.base_url = "https://openrouter.ai/api/v1"
    mock_client.api_key = "sk-aux"
    mock_get_client.return_value = (mock_client, "big-model")

    agent._emit_warning = lambda msg: None
    agent._check_compression_model_feasibility()

    assert agent._compression_warning is None

    callback_events = []
    agent.status_callback = lambda ev, msg: callback_events.append((ev, msg))
    agent._replay_compression_warning()

    assert len(callback_events) == 0






# ── #67422: threshold suggestion must survive the small-context floor ────────




@patch("agent.model_metadata.get_model_context_length", return_value=300_000)
@patch("agent.auxiliary_client.get_text_auxiliary_client")
def test_threshold_suggestion_kept_for_large_context_main(mock_get_client, mock_ctx_len):
    """No auto-lower occurs even for large main windows: bounded input fits (#126767)."""
    agent = _make_agent(main_context=1_000_000, threshold_percent=0.50)
    mock_client = MagicMock()
    mock_client.base_url = "https://openrouter.ai/api/v1"
    mock_client.api_key = "sk-aux"
    mock_get_client.return_value = (mock_client, "google/gemini-3-flash-preview")

    before = agent.context_compressor.threshold_tokens
    messages = []
    agent._emit_warning = lambda msg: messages.append(msg)

    agent._check_compression_model_feasibility()

    assert len(messages) == 0
    assert agent.context_compressor.threshold_tokens == before




def _warm_agent_on(home, entries):
    """A warm agent whose compression task names the ``work-gateway`` custom provider in *home*."""
    import json
    (home / "config.yaml").write_text(json.dumps({
        "auxiliary": {"compression": {"provider": "work-gateway", "model": "small"}},
        "custom_providers": entries}))
    agent = _make_agent(main_context=1_000_000)
    agent.context_compressor = ContextCompressor(
        "test-main-model", config_context_length=1_000_000, threshold_percent=0.75, quiet_mode=True,
    )
    agent._emit_warning = lambda message: None
    agent._compression_feasibility_checked = False
    return agent


def test_a_changed_provider_context_pin_reprobes_a_warm_agent(monkeypatch, tmp_path):
    """Only the provider entry's per-model ``context_length`` changes (900K to 32K): the next request
    re-probes with the new pin, through the same path a turn takes. No aux clamp (#126767), so the
    observable is the MINIMUM_CONTEXT_LENGTH rejection: the re-probe defers and leaves the latch unset."""
    import json
    from agent.conversation_compression_feasibility import ensure_compression_feasibility_checked
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HERMES_HOME", str(home))
    entry = {"name": "work-gateway", "base_url": "http://gateway.invalid/v1",
             "models": {"small": {"context_length": 900_000}}}
    agent = _warm_agent_on(home, [entry])
    client = MagicMock(base_url="http://gateway.invalid/v1", api_key="test-key")
    with patch("agent.auxiliary_client.get_text_auxiliary_client", return_value=(client, "small")):
        ensure_compression_feasibility_checked(agent, 200_000)
        assert agent._compression_feasibility_checked is True
        assert agent.context_compressor.threshold_tokens == 750_000
        entry["models"]["small"]["context_length"] = 32_000
        (home / "config.yaml").write_text(json.dumps({
            "auxiliary": {"compression": {"provider": "work-gateway", "model": "small"}},
            "custom_providers": [entry]}))
        ensure_compression_feasibility_checked(agent, 200_000)
    assert agent._compression_feasibility_checked is False
    assert agent.context_compressor.threshold_tokens == 750_000



def test_a_changed_provider_pin_reprobes_a_task_that_sets_its_own_url(monkeypatch, tmp_path):
    """``provider: custom`` with the task's own ``base_url``: the probe still reads the pin of the
    provider entry at that URL, so lowering only that pin (900K to 32K) re-probes a warm agent
    (observable via the MINIMUM_CONTEXT_LENGTH rejection — no aux clamp, #126767)."""
    import json
    from agent.conversation_compression_feasibility import ensure_compression_feasibility_checked
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HERMES_HOME", str(home))
    url = "http://gateway.invalid/v1"
    task = {"provider": "custom", "model": "small", "base_url": url}
    entry = {"name": "work-gateway", "base_url": url, "models": {"small": {"context_length": 900_000}}}
    (home / "config.yaml").write_text(json.dumps({"auxiliary": {"compression": task}, "custom_providers": [entry]}))
    agent = _warm_agent_on(home, [entry])
    (home / "config.yaml").write_text(json.dumps({"auxiliary": {"compression": task}, "custom_providers": [entry]}))
    client = MagicMock(base_url=url, api_key="test-key")
    with patch("agent.auxiliary_client.get_text_auxiliary_client", return_value=(client, "small")):
        ensure_compression_feasibility_checked(agent, 200_000)
        assert agent._compression_feasibility_checked is True
        assert agent.context_compressor.threshold_tokens == 750_000
        entry["models"]["small"]["context_length"] = 32_000
        (home / "config.yaml").write_text(json.dumps({"auxiliary": {"compression": task}, "custom_providers": [entry]}))
        ensure_compression_feasibility_checked(agent, 200_000)
    assert agent._compression_feasibility_checked is False
    assert agent.context_compressor.threshold_tokens == 750_000

def test_a_route_edited_during_the_probe_is_probed_again(monkeypatch, tmp_path):
    """The latch records the route the probe measured: an edit that lands while the probe runs is
    probed on the next request instead of being labelled with the earlier measurement."""
    from agent.auxiliary_task_config import session_auxiliary_scope
    from agent.conversation_compression_feasibility import ensure_compression_feasibility_checked
    import agent.conversation_compression_feasibility as feas
    agent = _make_agent(main_context=1_000_000)
    agent.context_compressor = ContextCompressor(
        "test-main-model", config_context_length=1_000_000, threshold_percent=0.75, quiet_mode=True,
    )
    agent._emit_warning = lambda message: None
    agent._compression_feasibility_checked = False
    task = {"compression": {"provider": "custom", "model": "small", "base_url": "http://localhost/v1"}}
    probes = []
    real_probe = feas._probe

    def probe_then_edit(a):
        probes.append(task["compression"]["model"])
        real_probe(a)
        task["compression"]["model"] = "large"  # the edit lands while the probe runs
    client = MagicMock(base_url="http://localhost/v1", api_key="test-key")
    with patch("agent.auxiliary_client.get_text_auxiliary_client", return_value=(client, "aux")), \
         patch("agent.model_metadata.get_model_context_length", side_effect=[80_000, 900_000]), \
         patch.object(feas, "_probe", side_effect=probe_then_edit), session_auxiliary_scope(task):
        ensure_compression_feasibility_checked(agent, 200_000)
        ensure_compression_feasibility_checked(agent, 200_000)
    assert probes == ["small", "large"]


def test_a_moved_compression_route_clears_the_previous_summarisers_cooldown():
    """A failure cooldown belongs to the summariser that failed: switching the compression route clears
    it (in memory and in the session row), so preflight does not hold the replacement back."""
    from agent.auxiliary_task_config import session_auxiliary_scope
    from agent.conversation_compression_feasibility import ensure_compression_feasibility_checked
    import time
    agent = _make_agent(main_context=1_000_000)
    compressor = agent.context_compressor = ContextCompressor(
        "test-main-model", config_context_length=1_000_000, threshold_percent=0.75, quiet_mode=True,
    )
    agent._emit_warning = lambda message: None
    agent._compression_feasibility_checked = False
    session_db = MagicMock()
    session_db.get_compression_failure_cooldown.return_value = None
    compressor.bind_session_state(session_db, "s1")
    client = MagicMock(base_url="http://localhost/v1", api_key="test-key")
    old = {"compression": {"provider": "custom", "model": "retired", "base_url": "http://localhost/v1"}}
    new = {"compression": {"provider": "custom", "model": "replacement", "base_url": "http://localhost/v1"}}
    with patch("agent.auxiliary_client.get_text_auxiliary_client", return_value=(client, "aux")), \
         patch("agent.model_metadata.get_model_context_length", return_value=900_000):
        with session_auxiliary_scope(old):
            ensure_compression_feasibility_checked(agent, 200_000)
            compressor._summary_failure_cooldown_until = time.monotonic() + 300  # the retired model failed
            assert compressor.get_active_compression_failure_cooldown()
        with session_auxiliary_scope(new):
            ensure_compression_feasibility_checked(agent, 200_000)
    assert compressor.get_active_compression_failure_cooldown() is None
    session_db.clear_compression_failure_cooldown.assert_called_with("s1")
