from cad_ir.ventilation import design_ventilation_slots

def test_design_ventilation_slots_no_protect_zones():
    bbox = {
        'min_x': 0.0,
        'max_x': 50.0,
        'min_y': 0.0,
        'max_y': 20.0,
        'slot_width': 2.0
    }
    protect_zones = []
    min_bridge = 2.0

    slots = design_ventilation_slots(bbox, protect_zones, min_bridge)
    # Expected:
    # x_start = 2.0, x_end = 48.0 -> length = 46.0
    # y_start = 2.0 + 1.0 = 3.0
    # Next y_curr = 3.0 + 2.0 + 2.0 = 7.0
    # Next y_curr = 11.0
    # Next y_curr = 15.0
    # Next y_curr = 19.0 (exceeds y_end = 20 - 2 - 1 = 17) -> So y-levels: 3.0, 7.0, 11.0, 15.0 (4 rows)
    # Total slots: 4 slots of length 46.0 centered at 25.0
    assert len(slots) == 4
    for slot in slots:
        assert slot['width'] == 2.0
        assert slot['length'] == 46.0
        assert slot['center'][0] == 25.0
    assert [s['center'][1] for s in slots] == [3.0, 7.0, 11.0, 15.0]

def test_design_ventilation_slots_with_protect_zones():
    bbox = {
        'min_x': 0.0,
        'max_x': 50.0,
        'min_y': 0.0,
        'max_y': 20.0,
        'slot_width': 2.0
    }
    # Protect zone blocks the middle of the first row
    # Row y is 3.0. Slot spans [2, 4] in y.
    # Protect zone in [20, 30] in x, [0, 5] in y.
    protect_zones = [
        {
            'min_x': 20.0,
            'max_x': 30.0,
            'min_y': 0.0,
            'max_y': 5.0
        }
    ]
    min_bridge = 2.0

    slots = design_ventilation_slots(bbox, protect_zones, min_bridge)
    # y-levels are still 3.0, 7.0, 11.0, 15.0.
    # For y = 3.0:
    # Protect zone y-range with clearance: [0 - 2, 5 + 2] = [-2, 7].
    # Row at 3.0 is affected.
    # Blocked x-range: [20 - 2, 30 + 2] = [18, 32].
    # Original x span: [2, 48].
    # Remaining: [2, 18] and [32, 48].
    # Length of [2, 18] is 16.0 (>= 2.0), center 10.0
    # Length of [32, 48] is 16.0 (>= 2.0), center 40.0
    # Other rows (7, 11, 15) are not affected?
    # Wait, for y = 7.0:
    # Slot spans [6, 8] in y.
    # Protect zone is [0, 5]. Clearance is [0 - 2, 5 + 2] = [-2, 7].
    # Since y_val + W/2 = 8.0 > -2, and y_val - W/2 = 6.0 < 7.0, they overlap!
    # Yes, 6.0 < 7.0 overlaps. So y = 7.0 is also affected and split!
    # For y = 11.0:
    # Slot spans [10, 12]. Protect clearance is [-2, 7]. No overlap (10 >= 7).
    # So y = 11.0 and y = 15.0 are not affected.
    # Total slots:
    # y = 3.0: 2 slots
    # y = 7.0: 2 slots
    # y = 11.0: 1 slot (len 46)
    # y = 15.0: 1 slot (len 46)
    # Total: 6 slots
    assert len(slots) == 6
    slots_y3 = [s for s in slots if s['center'][1] == 3.0]
    assert len(slots_y3) == 2
    assert slots_y3[0]['length'] == 16.0
    assert slots_y3[0]['center'][0] == 10.0
    assert slots_y3[1]['length'] == 16.0
    assert slots_y3[1]['center'][0] == 40.0

def test_design_ventilation_slots_too_small():
    # Bounding box is too small to fit any slot with bridge margins
    bbox = {
        'min_x': 0.0,
        'max_x': 5.0,
        'min_y': 0.0,
        'max_y': 5.0,
        'slot_width': 2.0
    }
    slots = design_ventilation_slots(bbox, [], 2.0)
    assert len(slots) == 0
