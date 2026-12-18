"""Real, capability-gated Gmsh/CalculiX static-stress workspace."""

from .capabilities import StaticStressCapability, detect_static_stress_capability
from .tool import build_static_stress_tool, static_stress_descriptor
from .workflow import StaticStressService

__all__ = [
    "StaticStressCapability",
    "StaticStressService",
    "build_static_stress_tool",
    "detect_static_stress_capability",
    "static_stress_descriptor",
]
