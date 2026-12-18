"""Combined dimensional reports for CadQuery/OpenCascade shapes.

The public helpers in this module deliberately accept a loaded shape object rather
than importing CadQuery.  This keeps the probe layer usable with both CadQuery
wrappers and compatible OpenCascade-backed test doubles.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Mapping

from .faces import FaceClassification, classify_faces
from .holes import CircularEdgeFeature, HoleFeature, extract_circular_edges, extract_cylindrical_holes
from .thickness import ThicknessMeasurement, measure_thickness


@dataclass(frozen=True)
class DimensionalProfile:
    """Structured geometry observations for a single shape.

    ``faces`` retains the original face handles for callers that need additional
    OpenCascade inspection.  :meth:`to_dict` intentionally removes those handles
    and returns only serialization-safe measurements.
    """

    faces: Mapping[str, tuple[FaceClassification, ...]]
    thicknesses: Mapping[str, ThicknessMeasurement]
    holes: tuple[HoleFeature, ...]
    circular_edges: tuple[CircularEdgeFeature, ...]

    def to_dict(self) -> dict[str, Any]:
        """Return a JSON-safe report without CadQuery/OpenCascade handles."""

        return {
            "faces": {
                direction: [
                    {
                        "direction": item.direction,
                        "face_index": item.face_index,
                        "center": list(item.center),
                        "normal": list(item.normal),
                        "area": item.area,
                        "surface_type": item.surface_type,
                    }
                    for item in items
                ]
                for direction, items in self.faces.items()
            },
            "thicknesses": {
                axis: {
                    "axis": item.axis,
                    "distance": item.distance,
                    "negative_direction": item.negative_direction,
                    "positive_direction": item.positive_direction,
                    "negative_face_indices": list(item.negative_face_indices),
                    "positive_face_indices": list(item.positive_face_indices),
                }
                for axis, item in self.thicknesses.items()
            },
            "holes": [
                {
                    "center": list(item.center),
                    "diameter": item.diameter,
                    "axis": list(item.axis),
                    "length": item.length,
                    "face_indices": list(item.face_indices),
                }
                for item in self.holes
            ],
            "circular_edges": [
                {
                    "edge_index": item.edge_index,
                    "center": list(item.center),
                    "diameter": item.diameter,
                    "axis": list(item.axis),
                    "is_closed": item.is_closed,
                    "sweep_radians": item.sweep_radians,
                }
                for item in self.circular_edges
            ],
        }


def analyze_shape(
    shape: Any,
    *,
    angular_tolerance_degrees: float = 5.0,
    boundary_tolerance: float = 1e-7,
    geometric_tolerance: float = 1e-7,
) -> DimensionalProfile:
    """Classify boundary faces, dimensions, circular edges, and cylindrical holes."""

    faces = classify_faces(
        shape,
        angular_tolerance_degrees=angular_tolerance_degrees,
        boundary_tolerance=boundary_tolerance,
    )
    frozen_faces = {direction: tuple(items) for direction, items in faces.items()}
    thicknesses = measure_thickness(
        shape,
        classifications=frozen_faces,
        angular_tolerance_degrees=angular_tolerance_degrees,
        boundary_tolerance=boundary_tolerance,
    )
    holes = extract_cylindrical_holes(shape, tolerance=geometric_tolerance)
    circular_edges = extract_circular_edges(shape, tolerance=geometric_tolerance)
    return DimensionalProfile(
        faces=frozen_faces,
        thicknesses=dict(thicknesses),
        holes=tuple(holes),
        circular_edges=tuple(circular_edges),
    )


def dimensional_report(shape: Any, **kwargs: Any) -> dict[str, Any]:
    """Compatibility wrapper returning a serialization-safe shape profile."""

    return analyze_shape(shape, **kwargs).to_dict()
