def build_rationale_link(decision_id: str, request_id: str, evidence: dict) -> dict:
    """
    Build a link mapping a decision to the original request with supporting evidence.
    """
    return {
        "decision_id": decision_id,
        "request_id": request_id,
        "evidence": evidence
    }
