"""Advanced CAD operations exposed by the ``lattice.cad_tools.v1`` provider.

The implementation is deliberately explicit about capability tiers. Analytic and
OpenCascade-backed answers are identified separately from conservative mesh or
bounding-box evidence.
"""

from .construction import (
    ConstructionAxis,
    ConstructionPlane,
    ConstructionPoint,
    construct_axis,
    construct_plane,
    construct_point,
)
from .inspection import (
    Body,
    Edge,
    Face,
    InterferenceResult,
    MeasurementResult,
    PlaneFrame,
    SectionResult,
    Transform,
    interference,
    measure,
    section_analysis,
)

__all__ = [
    "Body",
    "ConstructionAxis",
    "ConstructionPlane",
    "ConstructionPoint",
    "Edge",
    "Face",
    "InterferenceResult",
    "MeasurementResult",
    "PlaneFrame",
    "SectionResult",
    "Transform",
    "construct_axis",
    "construct_plane",
    "construct_point",
    "interference",
    "measure",
    "section_analysis",
]
