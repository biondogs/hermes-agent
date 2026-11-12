"""Regression: busy paths (steer/interrupt/queued/clarify) must keep [Replying to: ...] quote.

Card t_fc921696: operator's Telegram reply while mid-turn was delivered without
reply_to context, so the agent guessed. All busy-delivery paths must prepend
the same "[Replying to: ...]" prefix as the idle path and log the inbound line.
"""
import asyncio
import json
import logging
import pytest
from unittest.mock import MagicMock, AsyncMock, patch

from gateway.config import GatewayConfig, Platform, PlatformConfig
from gateway.platforms.event import MessageEvent
from gateway.run import GatewayRunner
from gateway.session import SessionSource
from tools import clarify_gateway as clar


def _runner():
    r = object.__new__(GatewayRunner)
    r.config = GatewayConfig(platforms={Platform.TELEGRAM: PlatformConfig(enabled=True, token="fake")})
    r.adapters = {}
    r._model = "openai/gpt-4.1-mini"
    r._base_url = None
    # Minimal session registry for busy paths
    r._session_states = {}
    r._busy_state = {}
    r._busy_queue = {}
    r._busy_inflight = {}
    return r


def _src():
    return SessionSource(platform=Platform.TELEGRAM, chat_id="8158007517", chat_name="DM", chat_type="private", user_name="ops")


def _evt(reply_text="the fifth rule", message_id="12092", text="What's the deal with this one"):
    s = _src()
    return MessageEvent(text=text, source=s, message_id=message_id, reply_to_message_id="12084", reply_to_text=reply_text)


def _no_reply_evt(text="hello"):
    return MessageEvent(text=text, source=_src())


@pytest.mark.asyncio
async def test_busy_steer_text_carries_reply_quote():
    r = _runner()
    r._pending_event_audio_paths = MagicMock(return_value=[])
    r._delivery_adapter_for = MagicMock(return_value=None)
    evt = _evt()
    txt = await r._prepare_busy_steer_text(evt)
    assert '[Replying to: "the fifth rule"]' in txt
    assert txt.endswith(evt.text.strip())


@pytest.mark.asyncio
async def test_busy_steer_text_no_quote_when_no_reply():
    r = _runner()
    r._pending_event_audio_paths = MagicMock(return_value=[])
    evt = _no_reply_evt(text="plain follow-up")
    txt = await r._prepare_busy_steer_text(evt)
    assert "[Replying to:" not in txt
    assert txt == "plain follow-up"


@pytest.mark.asyncio
async def test_interrupt_carries_reply_quote():
    r = _runner()
    evt = _evt()
    # Fabricate a running agent with interrupt
    running = MagicMock()
    running.interrupt = MagicMock()
    running.steer = MagicMock(return_value=True)
    # _interrupt_running_agent_for_busy_event expects adapter and uses event fields
    r._pending_event_audio_paths = MagicMock(return_value=[])
    await r._interrupt_running_agent_for_busy_event(evt, MagicMock(), running)
    assert running.interrupt.called
    arg = running.interrupt.call_args[0][0]
    assert '[Replying to: "the fifth rule"]' in arg


@pytest.mark.asyncio
async def test_clarify_intercept_carries_reply_quote():
    r = _runner()
    src = _src()
    evt = _evt(reply_text="the fifth rule", text="second")
    # Need a pending clarify for this session key
    session_key = "telegram:8158007517"
    # Ensure clean state
    clar.clear_session(session_key)
    entry = clar.register("c-test-reply", session_key, "Pick one?", choices=["first", "second", "third"])
    try:
        r._pending_event_audio_paths = MagicMock(return_value=[])
        r._prepare_clarify_reply_text = AsyncMock(return_value="second")
        r._delivery_adapter_for = MagicMock(return_value=None)
        result = await r._hm_clarify_reply(evt, src, session_key)
        assert result == "", "clarify should be intercepted (return empty string)"
        # The stored response that the agent will read must carry the quote
        assert entry.response is not None
        assert '[Replying to: "the fifth rule"]' in entry.response
        assert entry.response.endswith("second")
    finally:
        # wait_for_response pops; but if still present clean up
        clar.clear_session(session_key)
        # Also ensure lock state clean: if entry still there, resolve it
        try:
            clar.resolve_gateway_clarify(entry.clarify_id, clar.CANCELLED)
        except Exception:
            pass


@pytest.mark.asyncio
async def test_busy_reply_prefix_matches_idle_shape():
    """Byte-for-byte same shape as idle path's _prepend_inbound_reply_context."""
    r = _runner()
    r._pending_event_audio_paths = MagicMock(return_value=[])
    evt = _evt(reply_text="quoted text", text="my answer")
    busy_prefix = r._busy_reply_prefix(evt)
    # Idle path prefix for same event
    idle = await r._prepare_inbound_message_text(event=MessageEvent(text="my answer", source=_src(), reply_to_message_id="1", reply_to_text="quoted text"), source=_src(), history=[])
    assert idle is not None
    assert idle.startswith(busy_prefix.strip())


# --- rebase onto a0097551b6: guards for the reworked port -------------------------------------


@pytest.mark.asyncio
async def test_busy_reply_prefix_frames_cron_delivery_like_idle_path():
    """The busy prefix is upstream's reply_pointer, so a reply to a cron report is framed as a past
    report (345fe80487) exactly as the idle path frames it."""
    r = _runner()
    quoted = "Cronjob Response: nightly\n- rotate the key"
    busy = r._busy_reply_prefix(_evt(reply_text=quoted, text="what was that?"))
    idle = r._prepend_inbound_reply_context(
        MessageEvent(text="what was that?", source=_src(), reply_to_message_id="12084", reply_to_text=quoted),
        _src(), "what was that?")
    assert busy.startswith("[Replying to an earlier scheduled cron delivery")
    assert idle == f"{busy}what was that?"


@pytest.mark.asyncio
async def test_quote_never_steers_alone_when_transcript_empty():
    """A voice reply whose STT produced nothing must still degrade to queue (empty steer text)."""
    r = _runner()
    r._pending_event_audio_paths = MagicMock(return_value=["/tmp/v.ogg"])
    r._delivery_adapter_for = MagicMock(return_value=None)
    r._transcribe_and_echo_pending_voice = AsyncMock(return_value=("", 0))
    assert await r._prepare_busy_steer_text(_evt(text="")) == ""


@pytest.mark.asyncio
async def test_multi_select_clarify_reply_keeps_json_answer():
    """A multi-select answer is a JSON array decoded tool-side: the quote must not corrupt it."""
    r = _runner()
    src = _src()
    session_key = "telegram:8158007517"
    clar.clear_session(session_key)
    entry = clar.register("c-test-multi", session_key, "Pick some?", choices=["a", "b", "c"], multi_select=True)
    try:
        r._pending_event_audio_paths = MagicMock(return_value=[])
        r._prepare_clarify_reply_text = AsyncMock(return_value="1,3")
        r._delivery_adapter_for = MagicMock(return_value=None)
        assert await r._hm_clarify_reply(_evt(text="1,3"), src, session_key) == ""
        assert json.loads(entry.response) == ["a", "c"]
    finally:
        clar.clear_session(session_key)


def test_busy_inbound_log_carries_no_content(caplog):
    """HX017 (53a5c32f18): INFO lines carry lengths/hashed ids, never message or quote text."""
    r = _runner()
    with caplog.at_level(logging.INFO, logger="gateway.run"):
        r._log_busy_inbound(_evt(reply_text="secret quoted words", text="secret typed words"))
    line = "\n".join(rec.getMessage() for rec in caplog.records)
    assert "reply_to_id=12084" in line and "msg_len=18" in line
    assert "secret" not in line and "ops" not in line and "8158007517" not in line
