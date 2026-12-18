from agent_orchestrator.rationale_graph import build_rationale_link

def test_build_rationale_link():
    decision_id = "dec-123"
    request_id = "req-456"
    evidence = {"reason": "test evidence"}
    
    result = build_rationale_link(decision_id, request_id, evidence)
    
    assert result["decision_id"] == decision_id
    assert result["request_id"] == request_id
    assert result["evidence"] == evidence
