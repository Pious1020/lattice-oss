def design_ventilation_slots(bbox_mm: dict, protect_zones: list[dict], min_bridge_mm: float) -> list[dict]:
    """
    Design ventilation slots parallel to the x-axis that do not intersect protect zones,
    ensuring they are separated by at least min_bridge_mm.

    Args:
        bbox_mm: Bounding box of the ventilation area. Can contain 'min_x', 'max_x', 'min_y', 'max_y'
                 (or 'x_min', 'x_max', 'y_min', 'y_max') and optional 'slot_width'.
        protect_zones: List of bounding boxes for zones to protect.
        min_bridge_mm: Minimum bridge/spacing distance between slots and boundaries/zones.

    Returns:
        List of slot definitions: [{'center': [cx, cy], 'width': w, 'length': l}]
    """
    # 1. Parse bounding box
    def parse_box(box: dict):
        min_x = box.get('min_x')
        if min_x is None:
            min_x = box.get('x_min', box.get('xmin', box.get('x', 0.0)))
        max_x = box.get('max_x')
        if max_x is None:
            max_x = box.get('x_max', box.get('xmax', min_x + box.get('width', 0.0) if 'width' in box else 0.0))
        
        min_y = box.get('min_y')
        if min_y is None:
            min_y = box.get('y_min', box.get('ymin', box.get('y', 0.0)))
        max_y = box.get('max_y')
        if max_y is None:
            max_y = box.get('y_max', box.get('ymax', min_y + box.get('length', box.get('height', 0.0)) if ('length' in box or 'height' in box) else 0.0))
            
        return float(min_x), float(max_x), float(min_y), float(max_y)

    x_min, x_max, y_min, y_max = parse_box(bbox_mm)
    
    # 2. Extract slot width (thickness along y-axis)
    slot_width = float(bbox_mm.get('slot_width', 2.0))
    min_slot_length = float(bbox_mm.get('min_slot_length', min_bridge_mm))

    # We require min_bridge_mm clearance from the outer boundaries of the bbox
    x_start = x_min + min_bridge_mm
    x_end = x_max - min_bridge_mm
    y_start = y_min + min_bridge_mm + slot_width / 2.0
    y_end = y_max - min_bridge_mm - slot_width / 2.0

    if x_start >= x_end or y_start > y_end:
        return []

    # 3. Generate y-coordinates for rows
    y_coords = []
    y_curr = y_start
    while y_curr <= y_end + 1e-9:
        y_coords.append(y_curr)
        y_curr += slot_width + min_bridge_mm

    # Parse protect zones
    parsed_zones = []
    for zone in protect_zones:
        parsed_zones.append(parse_box(zone))

    slots = []

    # 4. Generate slots along each row
    for y_val in y_coords:
        # Start with the whole available x span
        intervals = [(x_start, x_end)]
        
        # Subtract overlapping protect zones
        for z_xmin, z_xmax, z_ymin, z_ymax in parsed_zones:
            # Check if this protect zone overlaps with the slot row at y_val in the y-dimension
            # (with min_bridge_mm clearance from the zone)
            # The slot spans [y_val - slot_width/2, y_val + slot_width/2].
            # The protect zone plus clearance spans [z_ymin - min_bridge_mm, z_ymax + min_bridge_mm].
            if (z_ymin - min_bridge_mm < y_val + slot_width / 2.0) and (z_ymax + min_bridge_mm > y_val - slot_width / 2.0):
                # The protect zone blocks the x-range [z_xmin - min_bridge_mm, z_xmax + min_bridge_mm]
                block_xmin = z_xmin - min_bridge_mm
                block_xmax = z_xmax + min_bridge_mm
                
                new_intervals = []
                for i_xmin, i_xmax in intervals:
                    # No overlap
                    if block_xmax <= i_xmin or block_xmin >= i_xmax:
                        new_intervals.append((i_xmin, i_xmax))
                    else:
                        # Overlap, potentially split
                        if i_xmin < block_xmin:
                            new_intervals.append((i_xmin, block_xmin))
                        if block_xmax < i_xmax:
                            new_intervals.append((block_xmax, i_xmax))
                intervals = new_intervals

        # For each remaining interval, if it's long enough, create a slot
        for i_xmin, i_xmax in intervals:
            length = i_xmax - i_xmin
            if length >= min_slot_length - 1e-9:
                slots.append({
                    'center': [float((i_xmin + i_xmax) / 2.0), float(y_val)],
                    'width': float(slot_width),
                    'length': float(length)
                })

    return slots
