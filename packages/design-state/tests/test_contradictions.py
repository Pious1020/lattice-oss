from design_state.contradictions import detect_contradictions

def test_consistent_reqs():
    reqs = [
        {"kind": "clearance", "target": "bracket", "params": {"min_clearance_mm": 5.0}},
        {"kind": "geometric", "target": "bracket", "params": {"envelope_mm": [10.0, 20.0, 30.0]}},
        {"kind": "fastener", "target": "bolt1", "params": {"thread": "M3", "hole_dia_mm": 3.2}},
        {"kind": "fastener", "target": "bolt2", "params": {"thread": "M4"}},
        {"kind": "hole", "target": "bolt2", "params": {"hole_dia_mm": 4.5}},
    ]
    conflicts = detect_contradictions(reqs)
    assert conflicts == []

def test_clearance_envelope_conflict():
    reqs = [
        {"kind": "clearance", "target": "bracket", "params": {"min_clearance_mm": 12.0}},
        {"kind": "geometric", "target": "bracket", "params": {"envelope_mm": [10.0, 20.0, 30.0]}},
    ]
    conflicts = detect_contradictions(reqs)
    assert len(conflicts) == 1
    assert conflicts[0]["kind"] == "clearance_envelope_conflict"
    assert conflicts[0]["a"] == reqs[0]
    assert conflicts[0]["b"] == reqs[1]

def test_fastener_thread_conflict_single_req():
    reqs = [
        {"kind": "fastener", "target": "bolt1", "params": {"thread": "M3", "hole_dia_mm": 2.5}}
    ]
    conflicts = detect_contradictions(reqs)
    assert len(conflicts) == 1
    assert conflicts[0]["kind"] == "fastener_thread_conflict"
    assert conflicts[0]["a"] == reqs[0]
    assert conflicts[0]["b"] == reqs[0]

def test_fastener_thread_conflict_separate_reqs():
    reqs = [
        {"kind": "fastener", "target": "bolt1", "params": {"thread": "M4"}},
        {"kind": "hole", "target": "bolt1", "params": {"hole_dia_mm": 3.8}}
    ]
    conflicts = detect_contradictions(reqs)
    assert len(conflicts) == 1
    assert conflicts[0]["kind"] == "fastener_thread_conflict"
    assert conflicts[0]["a"] == reqs[0]
    assert conflicts[0]["b"] == reqs[1]

def test_envelope_mismatch():
    reqs = [
        {"kind": "geometric", "target": "bracket", "params": {"envelope_mm": [10.0, 20.0, 30.0]}},
        {"kind": "geometric", "target": "bracket", "params": {"envelope_mm": [10.0, 25.0, 30.0]}}
    ]
    conflicts = detect_contradictions(reqs)
    assert len(conflicts) == 1
    assert conflicts[0]["kind"] == "envelope_mismatch"
    assert conflicts[0]["a"] == reqs[0]
    assert conflicts[0]["b"] == reqs[1]
