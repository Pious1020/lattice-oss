def build_blocked_state(clarifications: list[dict]) -> dict:
    blocking_questions = [c["question"] for c in clarifications if c.get("blocking")]
    return {
        "state": "BLOCKED",
        "packaged": False,
        "questions": blocking_questions,
        "actionable": len(blocking_questions) > 0
    }
