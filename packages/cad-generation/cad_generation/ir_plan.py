VALID_TOOLS = {"box", "cylinder", "cutout", "sphere", "cone", "torus", "fillet", "chamfer", "extrude", "revolve"}

def generate_cad_ir_plan(spec: dict) -> dict:
    """
    Generate CAD IR plan from the given specification dictionary.
    Validates that the operations use tools from a constrained vocabulary.
    """
    if not isinstance(spec, dict):
        raise ValueError("Specification must be a dictionary")
    
    operations = spec.get("operations", [])
    if not isinstance(operations, list):
        raise ValueError("Operations must be a list")
    
    validated_operations = []
    for op in operations:
        if not isinstance(op, dict):
            raise ValueError("Operation must be a dictionary")
        
        tool = op.get("tool")
        if not tool:
            raise ValueError("Operation must specify a 'tool'")
        
        if tool not in VALID_TOOLS:
            raise ValueError(f"Invalid tool name '{tool}'. Must be one of {VALID_TOOLS}")
        
        validated_operations.append({
            "tool": tool,
            "parameters": op.get("parameters", {})
        })
        
    return {
        "status": "success",
        "operations": validated_operations
    }
