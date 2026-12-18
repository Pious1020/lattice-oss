def export_to_dxf(geometry_data: dict, filepath: str) -> str:
    """
    Generates a DXF representation of geometry_data and saves it to filepath.
    """
    if not isinstance(geometry_data, dict):
        raise TypeError("geometry_data must be a dictionary")
    if not isinstance(filepath, str) or not filepath:
        raise ValueError("filepath must be a non-empty string")
    
    if "entities" not in geometry_data:
        raise ValueError("geometry_data must contain 'entities'")
    if not isinstance(geometry_data["entities"], list):
        raise TypeError("entities must be a list")
    
    dxf_lines = [
        "  0", "SECTION",
        "  2", "HEADER",
        "  0", "ENDSEC",
        "  0", "SECTION",
        "  2", "ENTITIES"
    ]
    
    for entity in geometry_data["entities"]:
        if not isinstance(entity, dict) or "type" not in entity:
            raise ValueError("Each entity must be a dict with a 'type'")
        etype = entity["type"].upper()
        if etype == "LINE":
            start = entity.get("start")
            end = entity.get("end")
            if not isinstance(start, (list, tuple)) or len(start) < 2:
                raise ValueError("LINE entity must have start coordinate [x, y]")
            if not isinstance(end, (list, tuple)) or len(end) < 2:
                raise ValueError("LINE entity must have end coordinate [x, y]")
            dxf_lines.extend([
                "  0", "LINE",
                "  8", "0",
                " 10", f"{start[0]}",
                " 20", f"{start[1]}",
                " 11", f"{end[0]}",
                " 21", f"{end[1]}"
            ])
        elif etype == "POINT":
            coord = entity.get("coordinate")
            if not isinstance(coord, (list, tuple)) or len(coord) < 2:
                raise ValueError("POINT entity must have coordinate [x, y]")
            dxf_lines.extend([
                "  0", "POINT",
                "  8", "0",
                " 10", f"{coord[0]}",
                " 20", f"{coord[1]}"
            ])
        elif etype == "CIRCLE":
            center = entity.get("center")
            radius = entity.get("radius")
            if not isinstance(center, (list, tuple)) or len(center) < 2:
                raise ValueError("CIRCLE entity must have center coordinate [x, y]")
            if not isinstance(radius, (int, float)) or radius <= 0:
                raise ValueError("CIRCLE entity must have positive radius")
            dxf_lines.extend([
                "  0", "CIRCLE",
                "  8", "0",
                " 10", f"{center[0]}",
                " 20", f"{center[1]}",
                " 40", f"{radius}"
            ])
        else:
            raise ValueError(f"Unsupported entity type: {etype}")
            
    dxf_lines.extend([
        "  0", "ENDSEC",
        "  0", "EOF"
    ])
    
    dxf_content = "\n".join(dxf_lines) + "\n"
    
    with open(filepath, "w") as f:
        f.write(dxf_content)
        
    return dxf_content
