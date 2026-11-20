"""Milestone note convention (t_5a24d39f / t_81cc05bd).

Tests that the worker protocol and heartbeat schema carry the settled texts
A/B/C verbatim, served through the same path the model sees.
"""

from agent.prompt_builder import KANBAN_GUIDANCE

# Settled text A — exact string that must appear inside KANBAN_GUIDANCE.
SETTLED_A = (
    "3. **Heartbeat on long operations; note each milestone.** Call `kanban_heartbeat(note=...)` every few minutes; if the "
    "task may run >1 hour, at least once an hour. At each real milestone (a step finished, a result in, a change of course) "
    "and at least every 30 minutes of run time, make `note` one plain-language line a person can read cold: what is done and what "
    "comes next (e.g. `note=\"Build passed; running the three test suites next\"`). The board's bot relays these notes to the "
    "operator, so no card ids, rule numbers or jargon; a running card with no note for 45 minutes is treated as a possible stall. "
    "The dispatcher reclaims tasks past `kanban.dispatch_stale_timeout_seconds` (default 4 h) with no heartbeat in the last hour \u2014 a "
    "reclaim re-queues without penalty but loses your run's progress.\n"
)

SETTLED_B = (
    "Signal you're still alive during a long operation (training, encoding, crawls). Call every few minutes. "
    "At each real milestone, and at least every 30 minutes of run time, pass a one-line plain-language `note` "
    "(what is done, what comes next): the board's bot relays notes to the operator, and a running card with no "
    "note for 45 minutes counts as a possible stall. Pure side effect \u2014 no work changes."
)

SETTLED_C = (
    "One plain-language line: what is done and what comes next. Relayed to the operator by the board's bot, "
    "so no card ids or jargon. Shown in the event log."
)

OLD_SENTENCE = "3. **Heartbeat on long operations.** Call"


def test_guidance_contains_settled_A():
    assert SETTLED_A in KANBAN_GUIDANCE, "settled milestone-note step 3 text A not found in KANBAN_GUIDANCE"


def test_guidance_no_longer_contains_old_heartbeat_sentence():
    assert OLD_SENTENCE not in KANBAN_GUIDANCE, "old heartbeat sentence still present; should be replaced by A"


def test_heartbeat_schema_descriptions_via_registry(monkeypatch):
    """B and C as served to the model — through the tool registry / get_tool_definitions path."""
    import model_tools

    monkeypatch.setenv("HERMES_KANBAN_TASK", "t_milestone_probe")
    try:
        model_tools._clear_tool_defs_cache()
    except AttributeError:
        pass
    defs = model_tools.get_tool_definitions()
    hb = next((d for d in defs if d.get("function", {}).get("name") == "kanban_heartbeat"), None)
    assert hb is not None, "kanban_heartbeat not in get_tool_definitions()"
    assert hb["function"]["description"] == SETTLED_B, (
        f"heartbeat description mismatch:\n got: {hb['function']['description']!r}\n want: {SETTLED_B!r}"
    )
    note_desc = hb["function"]["parameters"]["properties"]["note"]["description"]
    assert note_desc == SETTLED_C, f"note description mismatch: got {note_desc!r} want {SETTLED_C!r}"


def test_heartbeat_schema_descriptions_via_constant():
    """Same check against the raw schema constant (tools/kanban_tools_schemas.py)."""
    from tools.kanban_tools_schemas import KANBAN_HEARTBEAT_SCHEMA

    assert KANBAN_HEARTBEAT_SCHEMA["description"] == SETTLED_B
    assert KANBAN_HEARTBEAT_SCHEMA["parameters"]["properties"]["note"]["description"] == SETTLED_C
