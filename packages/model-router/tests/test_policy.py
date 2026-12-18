import pytest

from model_router.policy import check_stage_budget, load_registry, max_tokens_for, stage_budget_usd
from model_router.router import BudgetExceeded


def test_registry_loads():
    reg = load_registry()
    assert isinstance(reg, list)
    assert len(reg) == 3
    
    ids = [m["id"] for m in reg]
    assert "claude-haiku-4-5" in ids
    assert "claude-sonnet-5" in ids
    assert "claude-fable-5" in ids
    
    for m in reg:
        assert "id" in m
        assert "tier" in m
        assert "input_per_mtok" in m
        assert "output_per_mtok" in m
        assert "context_window" in m


def test_ceilings_enforce():
    check_stage_budget("generation", 0.49)
    check_stage_budget("generation", 0.50)
    
    with pytest.raises(BudgetExceeded):
        check_stage_budget("generation", 0.51)
        
    check_stage_budget("review", 1.99)
    with pytest.raises(BudgetExceeded):
        check_stage_budget("review", 2.01)


def test_unknown_task_defaults():
    assert max_tokens_for("unknown_task") == 1024
    assert stage_budget_usd("unknown_task") == 0.25
