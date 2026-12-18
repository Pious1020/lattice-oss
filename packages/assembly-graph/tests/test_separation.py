from assembly_graph.separation import check_pattern_separation

def test_coincident_points():
    points_a = [(0.0, 0.0), (10.0, 10.0)]
    points_b = [(10.0, 10.0), (20.0, 20.0)]
    # Coincident at (10, 10), which corresponds to index 1 in A and index 0 in B
    conflicts = check_pattern_separation(points_a, points_b, 1.0, 'PCB', 'Lid')
    assert len(conflicts) == 1
    assert conflicts[0]['a'] == 'PCB'
    assert conflicts[0]['b'] == 'Lid'
    assert conflicts[0]['pair'] == [1, 0]
    assert conflicts[0]['dist_mm'] == 0.0

def test_well_separated():
    points_a = [(0.0, 0.0)]
    points_b = [(10.0, 10.0)]
    conflicts = check_pattern_separation(points_a, points_b, 5.0, 'PCB', 'Lid')
    assert conflicts == []

def test_close_points_conflict():
    points_a = [(0.0, 0.0)]
    points_b = [(3.0, 4.0)] # Distance is 5.0
    conflicts_below = check_pattern_separation(points_a, points_b, 6.0, 'A', 'B')
    assert len(conflicts_below) == 1
    assert conflicts_below[0]['dist_mm'] == 5.0
    assert conflicts_below[0]['pair'] == [0, 0]

    conflicts_above = check_pattern_separation(points_a, points_b, 4.0, 'A', 'B')
    assert conflicts_above == []
