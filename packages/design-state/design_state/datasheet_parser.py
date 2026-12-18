import re

def extract_dimensions_from_pdf_text(text: str) -> list[dict]:
    """
    Extracts dimensions from PDF text fragments.
    Returns list of dicts: {'value': float, 'unit': str, 'confidence': float, 'label': str}
    """
    results = []
    if not text:
        return results

    # Regex pattern to match dimensions
    # Capture groups:
    # 1. Label (optional, e.g., width, height, depth, etc.)
    # 2. Value (float or integer)
    # 3. Unit (mm, cm, m, in, inch, inches)
    pattern = re.compile(
        r'(?:'
        r'\b(width|height|depth|thickness|length|diameter|dimension|size)\b'
        r'(?:\s+(?:is|of|at|was|to))?'
        r'(?:\s*[:\-=]?\s*)'
        r')?'
        r'(\d+(?:\.\d+)?)\s*'
        r'(mm|in|inch|inches|cm|m)\b',
        re.IGNORECASE
    )

    for match in pattern.finditer(text):
        label_raw = match.group(1)
        value_str = match.group(2)
        unit_raw = match.group(3)

        label = label_raw.strip().lower() if label_raw else "dimension"
        value = float(value_str)
        unit = unit_raw.strip().lower()

        # Simple confidence logic: 1.0 if label is specified, 0.8 if generic/empty label
        confidence = 1.0 if label_raw else 0.8

        results.append({
            'value': value,
            'unit': unit,
            'confidence': confidence,
            'label': label
        })

    return results
