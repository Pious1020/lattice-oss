from agent_orchestrator.candidate_search import evaluate_tradeoffs

def test_evaluate_tradeoffs_basic():
    candidates = [
        {"id": "A", "cost": 10, "quality": 80},
        {"id": "B", "cost": 20, "quality": 95},
        {"id": "C", "cost": 5, "quality": 50},
    ]
    weights = {"cost": -2.0, "quality": 1.0}
    
    result = evaluate_tradeoffs(candidates, weights)
    
    assert result["scores"]["A"] == 60.0
    assert result["scores"]["B"] == 55.0
    assert result["scores"]["C"] == 40.0
    
    ranked = result["ranked_candidates"]
    assert ranked[0]["id"] == "A"
    assert ranked[1]["id"] == "B"
    assert ranked[2]["id"] == "C"

def test_evaluate_tradeoffs_missing_keys():
    candidates = [
        {"name": "X", "val": 10},
        {"name": "Y"},
    ]
    weights = {"val": 2.0}
    
    result = evaluate_tradeoffs(candidates, weights)
    assert result["scores"]["X"] == 20.0
    assert result["scores"]["Y"] == 0.0
