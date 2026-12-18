from design_state.gerber_parser import parse_gerber_drill

def test_parse_gerber_drill_metric():
    # Metric drill file with standard T codes and integer coordinates
    drill_data = """
    M48
    METRIC,TZ
    T01C1.0
    T02C2.0
    %
    T01
    X010000Y020000
    X015000
    T02
    X020000Y030000
    M30
    """
    results = parse_gerber_drill(drill_data)
    assert len(results) == 3
    # X010000Y020000 -> 10.0, 20.0, dia 1.0 (with 3.3 metric format default)
    assert results[0] == {'x_mm': 10.0, 'y_mm': 20.0, 'dia_mm': 1.0}
    # X015000 (modal Y) -> 15.0, 20.0, dia 1.0
    assert results[1] == {'x_mm': 15.0, 'y_mm': 20.0, 'dia_mm': 1.0}
    # T02, X020000Y030000 -> 20.0, 30.0, dia 2.0
    assert results[2] == {'x_mm': 20.0, 'y_mm': 30.0, 'dia_mm': 2.0}

def test_parse_gerber_drill_inch():
    # Inch drill file with standard T codes, converted to mm
    drill_data = """
    M48
    INCH
    T01C0.03937
    %
    T01
    X010000Y020000
    M30
    """
    results = parse_gerber_drill(drill_data)
    assert len(results) == 1
    # 0.03937 inches * 25.4 = 0.999998 (~1.0 mm)
    # X010000 -> 1.0 inch = 25.4 mm (with 2.4 inch format default)
    # Y020000 -> 2.0 inch = 50.8 mm
    assert abs(results[0]['x_mm'] - 25.4) < 1e-3
    assert abs(results[0]['y_mm'] - 50.8) < 1e-3
    assert abs(results[0]['dia_mm'] - 1.0) < 1e-3

def test_parse_gerber_drill_decimals():
    # File using decimal coordinates directly
    drill_data = """
    METRIC
    T1C0.8
    T1
    X10.5Y-20.25
    """
    results = parse_gerber_drill(drill_data)
    assert len(results) == 1
    assert results[0] == {'x_mm': 10.5, 'y_mm': -20.25, 'dia_mm': 0.8}
