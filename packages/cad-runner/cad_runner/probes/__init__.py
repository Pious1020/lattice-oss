"""OpenCascade/CadQuery geometry classification and dimensional probes."""

from .faces import (
    BOUNDARY_DIRECTIONS,
    FaceClassification,
    classify_face_direction,
    classify_faces,
    parse_face_orientations,
)
from .holes import (
    CircularEdgeFeature,
    HoleFeature,
    extract_circular_edges,
    extract_cylindrical_holes,
    get_edge_coordinates,
)
from .report import DimensionalProfile, analyze_shape, dimensional_report
from .thickness import ThicknessMeasurement, measure_thickness, probe_dimensions

__all__ = [
    "BOUNDARY_DIRECTIONS",
    "CircularEdgeFeature",
    "DimensionalProfile",
    "FaceClassification",
    "HoleFeature",
    "ThicknessMeasurement",
    "analyze_shape",
    "classify_face_direction",
    "classify_faces",
    "dimensional_report",
    "extract_circular_edges",
    "extract_cylindrical_holes",
    "get_edge_coordinates",
    "measure_thickness",
    "parse_face_orientations",
    "probe_dimensions",
]
