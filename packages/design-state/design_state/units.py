import re
import math
from typing import Tuple

LENGTH_UNITS = {
    "mm": 1.0,
    "in": 25.4,
    "inch": 25.4,
    "inches": 25.4,
}

ANGLE_UNITS = {
    "deg": 1.0,
    "degree": 1.0,
    "degrees": 1.0,
    "rad": 180.0 / math.pi,
    "radian": 180.0 / math.pi,
    "radians": 180.0 / math.pi,
}

class UnitRegistry:
    @staticmethod
    def parse(value_str: str) -> Tuple[float, str]:
        """Parses a string like '10mm', '2.5 in', '90 deg' into (value, unit)."""
        value_str = value_str.strip()
        match = re.match(r"^([+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?)\s*([a-zA-Z]+)$", value_str)
        if not match:
            raise ValueError(f"Could not parse unit string: '{value_str}'")
        
        val_str, unit_str = match.groups()
        val = float(val_str)
        unit = unit_str.lower()
        
        if unit not in LENGTH_UNITS and unit not in ANGLE_UNITS:
            raise ValueError(f"Unknown unit: '{unit_str}'")
            
        return val, unit

    @staticmethod
    def convert(value: float, from_unit: str, to_unit: str) -> float:
        """Converts a value from one unit to another."""
        from_u = from_unit.lower()
        to_u = to_unit.lower()
        
        if from_u in LENGTH_UNITS and to_u in LENGTH_UNITS:
            val_in_base = value * LENGTH_UNITS[from_u]
            return val_in_base / LENGTH_UNITS[to_u]
        elif from_u in ANGLE_UNITS and to_u in ANGLE_UNITS:
            val_in_base = value * ANGLE_UNITS[from_u]
            return val_in_base / ANGLE_UNITS[to_u]
        else:
            raise ValueError(f"Cannot convert between incompatible units: '{from_unit}' and '{to_unit}'")

    @classmethod
    def parse_to(cls, value_str: str, target_unit: str) -> float:
        """Parses a unit string and converts it directly to target_unit."""
        val, unit = cls.parse(value_str)
        return cls.convert(val, unit, target_unit)
