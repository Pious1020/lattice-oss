def generate_lid_spec(variant_type: str, base_dimensions: dict) -> dict:
    """
    Generates lid feature specification depending on type (screw_down, slide, snap_fit).
    Validates variant_type is one of those three or raises ValueError.
    """
    valid_types = {"screw_down", "slide", "snap_fit"}
    if variant_type not in valid_types:
        raise ValueError(f"Invalid variant_type: '{variant_type}'. Must be one of {valid_types}")

    if not isinstance(base_dimensions, dict):
        raise TypeError("base_dimensions must be a dictionary")

    # Simple calculations to base features on base_dimensions if they exist
    width = base_dimensions.get("width", 0.0)
    length = base_dimensions.get("length", 0.0)


    spec = {
        "variant_type": variant_type,
        "base_dimensions": base_dimensions,
    }

    if variant_type == "screw_down":
        # Calculate screw locations (e.g. four corners)
        spec["screw_count"] = 4
        spec["screw_diameter_mm"] = 3.0
        spec["screw_locations"] = [
            {"x": 2.0, "y": 2.0},
            {"x": width - 2.0, "y": 2.0},
            {"x": 2.0, "y": length - 2.0},
            {"x": width - 2.0, "y": length - 2.0},
        ]
    elif variant_type == "slide":
        spec["groove_depth_mm"] = 1.5
        spec["clearance_mm"] = 0.2
        spec["slide_direction"] = "length"
    elif variant_type == "snap_fit":
        spec["snap_count"] = 2
        spec["cantilever_length_mm"] = 4.0
        spec["deflection_mm"] = 0.5

    return spec
