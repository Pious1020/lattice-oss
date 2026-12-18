def check_connector_clearance(cutout_bbox: dict, plug_envelope_bbox: dict) -> bool:
    """
    Returns True if the cutout_bbox fully encloses/contains the plug_envelope_bbox.
    Otherwise returns False.
    Bboxes have 'min' and 'max' lists of 3 coordinates.
    """
    try:
        cutout_min = cutout_bbox['min']
        cutout_max = cutout_bbox['max']
        plug_min = plug_envelope_bbox['min']
        plug_max = plug_envelope_bbox['max']
        
        if len(cutout_min) != 3 or len(cutout_max) != 3 or len(plug_min) != 3 or len(plug_max) != 3:
            return False
            
        for i in range(3):
            if cutout_min[i] > plug_min[i] or cutout_max[i] < plug_max[i]:
                return False
        return True
    except (KeyError, TypeError, IndexError):
        return False
