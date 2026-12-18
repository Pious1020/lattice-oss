from agent_orchestrator.requirement_extractor import extract_requirements_from_brief

def test_extract_geometric_requirements():
    text = "The part needs to have a length of 10mm and a width: 5.5cm. The height is 2m."
    reqs = extract_requirements_from_brief(text)
    
    geoms = [r for r in reqs if r["category"] == "geometric"]
    assert len(geoms) == 3
    
    assert geoms[0] == {"category": "geometric", "type": "length", "value": 10, "unit": "mm"}
    assert geoms[1] == {"category": "geometric", "type": "width", "value": 5.5, "unit": "cm"}
    assert geoms[2] == {"category": "geometric", "type": "height", "value": 2, "unit": "m"}

def test_extract_material_requirements():
    text = "Choose a design made of steel, but if that is too heavy, select material: aluminum."
    reqs = extract_requirements_from_brief(text)
    
    materials = [r for r in reqs if r["category"] == "material"]
    assert len(materials) == 2
    assert materials[0] == {"category": "material", "value": "steel"}
    assert materials[1] == {"category": "material", "value": "aluminum"}

def test_extract_fastener_requirements():
    text = "We need an M3 screw and maybe an M5 bolt for assembly."
    reqs = extract_requirements_from_brief(text)
    
    fasteners = [r for r in reqs if r["category"] == "fastener"]
    assert len(fasteners) == 2
    assert fasteners[0] == {"category": "fastener", "type": "screw", "spec": "M3"}
    assert fasteners[1] == {"category": "fastener", "type": "bolt", "spec": "M5"}

def test_empty_brief():
    assert extract_requirements_from_brief("") == []
