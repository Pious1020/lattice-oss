from agent_orchestrator.planning_policy import prioritize_requirements

def test_prioritize_requirements_ordering():
    requirements = [
        {"id": 1, "priority": "P2"},
        {"id": 2, "priority": "P0"},
        {"id": 3, "priority": "P1"},
        {"id": 4, "priority": "unknown"},
    ]
    
    sorted_reqs = prioritize_requirements(requirements)
    
    assert sorted_reqs[0]["priority"] == "P0"
    assert sorted_reqs[1]["priority"] == "P1"
    assert sorted_reqs[2]["priority"] == "P2"
    assert sorted_reqs[3]["priority"] == "unknown"
    
    assert sorted_reqs[0]["id"] == 2
    assert sorted_reqs[1]["id"] == 3
    assert sorted_reqs[2]["id"] == 1
    assert sorted_reqs[3]["id"] == 4
