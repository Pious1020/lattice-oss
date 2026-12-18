def plan_enclosure_dimensions(pcb_size_mm: list[float], clearance_mm: float) -> dict:
    if (
        not isinstance(pcb_size_mm, list)
        or len(pcb_size_mm) != 3
        or not all(isinstance(x, (int, float)) for x in pcb_size_mm)
    ):
        raise ValueError("pcb_size_mm must be a list of 3 floats")
    
    base_size_x = float(pcb_size_mm[0] + 2 * clearance_mm)
    base_size_y = float(pcb_size_mm[1] + 2 * clearance_mm)
    base_height = float(pcb_size_mm[2] + clearance_mm)
    
    return {
        'base_size_x': base_size_x,
        'base_size_y': base_size_y,
        'base_height': base_height
    }
