from design_state.resolution_policy import resolve_component_match

def test_exact_library_match():
    # Exact match case-insensitive
    assert resolve_component_match("Resistor", ["resistor", "capacitor"]) == "exact_library_match"
    assert resolve_component_match("capacitor", ["Resistor", "CAPACITOR"]) == "exact_library_match"

def test_supplied_geometry():
    # Starts with custom_
    assert resolve_component_match("custom_resistor", ["resistor", "capacitor"]) == "supplied_geometry"
    assert resolve_component_match("custom_something", []) == "supplied_geometry"

def test_candidate():
    # Close fuzzy match
    assert resolve_component_match("resiztor", ["resistor", "capacitor"]) == "candidate"

def test_ask_user():
    # No match
    assert resolve_component_match("something_completely_different", ["resistor", "capacitor"]) == "ask_user"
