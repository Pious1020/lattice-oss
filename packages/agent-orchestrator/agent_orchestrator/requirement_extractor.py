import re

def extract_requirements_from_brief(brief_text: str) -> list[dict]:
    requirements = []
    
    # 1. Geometric specs: e.g., "length: 10mm", "diameter of 5cm", "height is 2m", "width: 12.5 inches"
    geom_pattern = re.compile(
        r'\b(length|width|height|depth|thickness|diameter|radius)\b(?:\s*[:=]\s*|\s+(?:is|of)\s+)?(\d+(?:\.\d+)?)\s*(mm|cm|m|inch|inches|in)\b',
        re.IGNORECASE
    )
    for match in geom_pattern.finditer(brief_text):
        val_str = match.group(2)
        val = float(val_str) if '.' in val_str else int(val_str)
        requirements.append({
            "category": "geometric",
            "type": match.group(1).lower(),
            "value": val,
            "unit": match.group(3).lower()
        })
        
    # 2. Material specs: e.g., "material: steel", "made of aluminum", "material is copper"
    mat_pattern = re.compile(
        r'\b(?:material\s*[:=]\s*|made\s+of\s+)\b([a-zA-Z]+)',
        re.IGNORECASE
    )
    for match in mat_pattern.finditer(brief_text):
        requirements.append({
            "category": "material",
            "value": match.group(1).lower()
        })
        
    # 3. Fastener specs: e.g., "M3 screw", "M5 bolt", "M6 fastener"
    fastener_pattern = re.compile(
        r'\b(M\d+)\s*(screw|bolt|rivet|nut|fastener)\b',
        re.IGNORECASE
    )
    for match in fastener_pattern.finditer(brief_text):
        requirements.append({
            "category": "fastener",
            "type": match.group(2).lower(),
            "spec": match.group(1).upper()
        })
        
    return requirements
