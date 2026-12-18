from agent_orchestrator.blocked import build_blocked_state

def test_blocked_state_with_blocking_clarifications():
    clarifications = [
        {"question": "What is the design spec?", "blocking": True},
        {"question": "Should we support dark mode?", "blocking": False}
    ]
    res = build_blocked_state(clarifications)
    assert res == {
        "state": "BLOCKED",
        "packaged": False,
        "questions": ["What is the design spec?"],
        "actionable": True
    }

def test_blocked_state_empty_input():
    res = build_blocked_state([])
    assert res == {
        "state": "BLOCKED",
        "packaged": False,
        "questions": [],
        "actionable": False
    }
