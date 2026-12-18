from design_state.clarify import plan_clarifications

def test_underspecified_enclosure_pcb_size_first():
    # Underspecified case: missing everything
    brief = {}
    clarifications = plan_clarifications(brief)
    
    # Check that there are 3 clarifications
    assert len(clarifications) == 3
    
    # PCB size must come first and be blocking
    assert clarifications[0]['field'] == 'pcb_size_mm'
    assert clarifications[0]['blocking'] is True
    assert clarifications[0]['id'] == 'clq-pcb_size_mm'
    
    # Others are not blocking
    assert clarifications[1]['blocking'] is False
    assert clarifications[2]['blocking'] is False

def test_complete_brief():
    brief = {
        'pcb_size_mm': [100, 80, 1.6],
        'component_height_mm': 15,
        'connector_type': 'USB-C'
    }
    clarifications = plan_clarifications(brief)
    assert clarifications == []

def test_partial_brief_missing_pcb_size():
    brief = {
        'component_height_mm': 15,
        'connector_type': 'USB-C'
    }
    clarifications = plan_clarifications(brief)
    assert len(clarifications) == 1
    assert clarifications[0]['field'] == 'pcb_size_mm'
    assert clarifications[0]['blocking'] is True
