import pytest
from agent_orchestrator.approval_gates import (
    submit_for_approval,
    get_approval_status,
    approve_request,
    reject_request,
    _approval_requests
)

def test_approval_flow():
    # Clear state for clean test
    _approval_requests.clear()
    
    # 1. Submit for approval
    req = submit_for_approval("entity-123", "admin-user")
    assert req["entity_id"] == "entity-123"
    assert req["approver"] == "admin-user"
    assert req["status"] == "pending"
    assert "id" in req
    
    # Check status
    assert get_approval_status(req["id"]) == "pending"
    
    # 2. Approve
    approved_req = approve_request(req["id"])
    assert approved_req["status"] == "approved"
    assert get_approval_status(req["id"]) == "approved"
    
    # 3. Reject a new request
    req2 = submit_for_approval("entity-456", "manager-user")
    assert req2["status"] == "pending"
    rejected_req = reject_request(req2["id"])
    assert rejected_req["status"] == "rejected"
    assert get_approval_status(req2["id"]) == "rejected"

def test_invalid_request():
    with pytest.raises(ValueError):
        get_approval_status("non-existent-id")
        
    with pytest.raises(ValueError):
        approve_request("non-existent-id")
        
    with pytest.raises(ValueError):
        reject_request("non-existent-id")
