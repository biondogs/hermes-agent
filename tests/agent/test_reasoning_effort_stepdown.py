from agent.reasoning_effort_stepdown import parse_allowed_efforts, stepdown_target, is_reasoning_effort_value_rejection


def test_parse_qwen4_allowed():
    msg = "unsupported reasoning_effort value: 'medium', expected one of ('xhigh', 'high', 'low', 'off')"
    assert parse_allowed_efforts(msg) == ["xhigh", "high", "low", "none"]


def test_stepdown_medium_to_low():
    msg = "unsupported reasoning_effort value: 'medium', expected one of ('xhigh', 'high', 'low', 'off')"
    assert stepdown_target("medium", msg) == "low"


def test_stepdown_xhigh_accepted():
    msg = "unsupported reasoning_effort value: 'medium', expected one of ('xhigh', 'high', 'low', 'off')"
    # xhigh is allowed, so stepdown not needed but function would return xhigh if requested lower than allowed? Test direct: if allowed contains xhigh, highest <= xhigh is xhigh
    assert stepdown_target("xhigh", msg) == "xhigh"


def test_one_step_fallback():
    # No expected list: one step down
    assert stepdown_target("medium", "unsupported reasoning_effort value: 'medium'") == "low"
    assert stepdown_target("low", "unsupported reasoning_effort value: 'low'") == "minimal"
    assert stepdown_target("minimal", "unsupported reasoning_effort") == "none"


def test_no_warning_on_stepdown_detection():
    assert is_reasoning_effort_value_rejection("unsupported reasoning_effort value: 'medium', expected one of ('xhigh','high','low','off')")
    assert not is_reasoning_effort_value_rejection("provider rejected the reasoning field; retrying without it")
