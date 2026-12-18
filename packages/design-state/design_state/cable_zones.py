def calculate_cable_clearance_zone(cable_dia_mm: float, bend_factor: float) -> dict:
    if cable_dia_mm <= 0 or bend_factor <= 0:
        raise ValueError("Inputs must be positive numbers.")
    
    min_bend_radius = float(cable_dia_mm * bend_factor)
    envelope = [float(2 * min_bend_radius), float(2 * min_bend_radius), float(3 * min_bend_radius)]
    
    return {
        'min_bend_radius_mm': min_bend_radius,
        'clearance_envelope_mm': envelope
    }
