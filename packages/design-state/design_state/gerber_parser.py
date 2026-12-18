import re

def parse_gerber_drill(text: str) -> list[dict]:
    """
    Parses a drill file (Gerber/Excellon NC drill format) and returns list of
    drill coordinates in mm: {'x_mm': float, 'y_mm': float, 'dia_mm': float}
    """
    # Detect unit
    # Default is METRIC (mm)
    is_inch = False
    if re.search(r'\bINCH\b', text, re.IGNORECASE):
        is_inch = True
    elif re.search(r'\bMETRIC\b', text, re.IGNORECASE):
        is_inch = False
    
    # Parse format specs if any (e.g. %FSLAX24Y24*%)
    # Default format: 3.3 for metric (3 decimals), 2.4 for inch (4 decimals)
    num_decimals = 3 if not is_inch else 4
    
    fs_match = re.search(r'%FSLAX(\d)(\d)Y\d\d\*%', text)
    if fs_match:
        num_decimals = int(fs_match.group(2))
        
    # Parse tools/apertures definition
    tools = {}
    
    # Excellon tool definitions
    # Matches T01C1.0, T1C0.039, T01F00S00C1.2, T01C0.5 etc.
    excellon_tool_re = re.compile(r'T(\d+)(?:[A-Z0-9.\-]+)?C(\d+\.?\d*)', re.IGNORECASE)
    for match in excellon_tool_re.finditer(text):
        t_num = int(match.group(1))
        dia = float(match.group(2))
        if is_inch:
            dia *= 25.4
        tools[t_num] = dia
        
    # Gerber aperture definitions
    gerber_tool_re = re.compile(r'%ADD(\d+)C,(\d+\.?\d*)\*%', re.IGNORECASE)
    for match in gerber_tool_re.finditer(text):
        t_num = int(match.group(1))
        dia = float(match.group(2))
        gerber_inch = is_inch
        if '%MOMM*%' in text:
            gerber_inch = False
        elif '%MOIN*%' in text:
            gerber_inch = True
        if gerber_inch:
            dia *= 25.4
        tools[t_num] = dia

    # Simple Excellon tool list definition (e.g. T01  1.0 or T1  0.035)
    simple_tool_re = re.compile(r'^\s*T(\d+)\s+([0-9.]+)\s*$', re.MULTILINE)
    for match in simple_tool_re.finditer(text):
        t_num = int(match.group(1))
        dia = float(match.group(2))
        if is_inch:
            dia *= 25.4
        tools[t_num] = dia

    current_dia = 0.0
    results = []
    
    # Track current position to support modal coordinates (where only X or Y is updated)
    current_x = 0.0
    current_y = 0.0
    
    statements = []
    for line in text.splitlines():
        line = line.strip()
        if not line:
            continue
        parts = line.split('*')
        for part in parts:
            part = part.strip()
            if part:
                statements.append(part)
                
    for stmt in statements:
        # Tool selection, e.g. T01 or T1 or D10
        t_sel_match = re.match(r'^T(\d+)$', stmt, re.IGNORECASE)
        if t_sel_match:
            t_num = int(t_sel_match.group(1))
            current_dia = tools.get(t_num, current_dia)
            continue
            
        d_sel_match = re.match(r'^D(\d+)$', stmt, re.IGNORECASE)
        if d_sel_match:
            d_num = int(d_sel_match.group(1))
            current_dia = tools.get(d_num, current_dia)
            continue
            
        # Parse coordinates
        x_match = re.search(r'X([+\-]?[0-9.]+)', stmt, re.IGNORECASE)
        y_match = re.search(r'Y([+\-]?[0-9.]+)', stmt, re.IGNORECASE)
        
        inline_t = re.search(r'T(\d+)', stmt, re.IGNORECASE)
        if inline_t:
            t_num = int(inline_t.group(1))
            current_dia = tools.get(t_num, current_dia)
            
        inline_d = re.search(r'D(\d+)', stmt, re.IGNORECASE)
        if inline_d:
            d_num = int(inline_d.group(1))
            current_dia = tools.get(d_num, current_dia)
            
        if x_match or y_match:
            def parse_val(val_str: str) -> float:
                if not val_str:
                    return 0.0
                if '.' in val_str:
                    val = float(val_str)
                else:
                    val = float(val_str) / (10 ** num_decimals)
                if is_inch:
                    val *= 25.4
                return val
                
            if x_match:
                current_x = parse_val(x_match.group(1))
            if y_match:
                current_y = parse_val(y_match.group(1))
                
            results.append({
                'x_mm': round(current_x, 4),
                'y_mm': round(current_y, 4),
                'dia_mm': round(current_dia, 4)
            })
            
    return results
