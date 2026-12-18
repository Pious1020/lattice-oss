from validator.checks_connector import check_connector_clearance

def test_check_connector_clearance_fully_encloses():
    cutout = {'min': [0.0, 0.0, 0.0], 'max': [10.0, 10.0, 10.0]}
    plug = {'min': [1.0, 1.0, 1.0], 'max': [9.0, 9.0, 9.0]}
    assert check_connector_clearance(cutout, plug) is True

def test_check_connector_clearance_exact_match():
    cutout = {'min': [0.0, 0.0, 0.0], 'max': [10.0, 10.0, 10.0]}
    plug = {'min': [0.0, 0.0, 0.0], 'max': [10.0, 10.0, 10.0]}
    assert check_connector_clearance(cutout, plug) is True

def test_check_connector_clearance_not_enclosed_min():
    cutout = {'min': [0.0, 0.0, 0.0], 'max': [10.0, 10.0, 10.0]}
    plug = {'min': [-1.0, 1.0, 1.0], 'max': [9.0, 9.0, 9.0]}
    assert check_connector_clearance(cutout, plug) is False

def test_check_connector_clearance_not_enclosed_max():
    cutout = {'min': [0.0, 0.0, 0.0], 'max': [10.0, 10.0, 10.0]}
    plug = {'min': [1.0, 1.0, 1.0], 'max': [11.0, 9.0, 9.0]}
    assert check_connector_clearance(cutout, plug) is False

def test_check_connector_clearance_invalid_input():
    assert check_connector_clearance({}, {}) is False
