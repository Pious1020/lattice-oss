import pytest
from cad_generation.ir_plan import generate_cad_ir_plan

def test_generate_cad_ir_plan_success():
    spec = {
        "operations": [
            {"tool": "box", "parameters": {"width": 10, "height": 20, "depth": 5}},
            {"tool": "cylinder", "parameters": {"radius": 5, "height": 15}},
            {"tool": "cutout", "parameters": {"target": "box", "tool": "cylinder"}}
        ]
    }
    result = generate_cad_ir_plan(spec)
    assert result["status"] == "success"
    assert len(result["operations"]) == 3
    assert result["operations"][0]["tool"] == "box"
    assert result["operations"][1]["tool"] == "cylinder"
    assert result["operations"][2]["tool"] == "cutout"

def test_generate_cad_ir_plan_invalid_tool():
    spec = {
        "operations": [
            {"tool": "invalid_tool_name"}
        ]
    }
    with pytest.raises(ValueError, match="Invalid tool name 'invalid_tool_name'"):
        generate_cad_ir_plan(spec)

def test_generate_cad_ir_plan_missing_tool():
    spec = {
        "operations": [
            {"parameters": {"width": 10}}
        ]
    }
    with pytest.raises(ValueError, match="Operation must specify a 'tool'"):
        generate_cad_ir_plan(spec)

def test_generate_cad_ir_plan_invalid_spec_type():
    with pytest.raises(ValueError, match="Specification must be a dictionary"):
        generate_cad_ir_plan([])

def test_generate_cad_ir_plan_invalid_operations_type():
    with pytest.raises(ValueError, match="Operations must be a list"):
        generate_cad_ir_plan({"operations": "not a list"})
