import re

class Dimension:
    def __init__(self, value: float, unit: str, source: str):
        self.value = value
        self.unit = unit
        self.source = source

    def to_mm(self) -> float:
        unit_lower = self.unit.lower()
        if unit_lower == "mm":
            return self.value
        elif unit_lower == "in":
            return self.value * 25.4
        elif unit_lower == "mil":
            return self.value * 0.0254
        elif unit_lower == "deg":
            raise ValueError("Angle unit 'deg' cannot be converted to length 'mm'")
        else:
            raise ValueError(f"Unknown unit '{self.unit}'")

    def __str__(self) -> str:
        return self.source

    def __repr__(self) -> str:
        return f"Dimension({self.value!r}, {self.unit!r}, {self.source!r})"


def parse_dimension(text: str) -> Dimension:
    # Matches a float/integer, optional space, and word unit
    match = re.match(r"^\s*([+-]?(?:\d+(?:\.\d*)?|\.\d+))\s*([a-zA-Z]+)\s*$", text)
    if not match:
        raise ValueError(f"Cannot parse dimension from '{text}'")
    
    val_str, unit_str = match.groups()
    val = float(val_str)
    
    unit_lower = unit_str.lower()
    if unit_lower not in {"mm", "in", "mil", "deg"}:
        raise ValueError(f"Unknown unit '{unit_str}'")
        
    return Dimension(value=val, unit=unit_str, source=text)
